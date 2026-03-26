from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import httpx
from psycopg2.extras import execute_values

from app.core.config import (
    HCMC_TZ,
    OWM_API_KEY,
    OWM_URL,
    ROUTING_EDGE_TABLE,
    ROUTING_USE_ZONE_ID,
    ROUTING_ZONE_COVERAGE_THRESHOLD,
    WEATHER_CACHE_MINUTES,
    WEATHER_HTTP_TIMEOUT_SECONDS,
    WEATHER_MAX_RETRIES,
    WEATHER_MULTIPLIERS,
    WEATHER_RETRY_BACKOFF_SECONDS,
    logger,
)
from app.core.db import get_conn, put_conn, rollback_conn
from app.core.metrics import RequestMetrics, elapsed_ms, now_s
from app.services import state
from app.services.geometry import _parse_polygon_geojson
from app.services.temporal import compute_temporal_multipliers


def _is_timestamp_fresh(ts, max_age_minutes: int = WEATHER_CACHE_MINUTES) -> bool:
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=HCMC_TZ)
    age = datetime.now(ts.tzinfo) - ts
    return age <= timedelta(minutes=max_age_minutes)


def _dynamic_factors_refresh_due(max_age_minutes: int = WEATHER_CACHE_MINUTES) -> bool:
    return not _is_timestamp_fresh(state.last_dynamic_refresh_at, max_age_minutes)


async def ensure_dynamic_factors_fresh(max_age_minutes: int = WEATHER_CACHE_MINUTES) -> bool:
    if not _dynamic_factors_refresh_due(max_age_minutes):
        return False

    lock = state.get_weather_refresh_lock()
    async with lock:
        if not _dynamic_factors_refresh_due(max_age_minutes):
            return False
        logger.info("[Weather] Refreshing dynamic factors for /api/route because cache is stale.")
        await update_dynamic_factors()
        return True


async def _fetch_zone_weather(client: httpx.AsyncClient, zone: tuple) -> tuple | None:
    zone_id, zone_name, lat, lon = zone

    for attempt in range(1, WEATHER_MAX_RETRIES + 2):
        try:
            resp = await client.get(
                OWM_URL,
                params={
                    "lat": lat,
                    "lon": lon,
                    "appid": OWM_API_KEY,
                    "units": "metric",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            w_main = data["weather"][0]["main"]
            w_desc = data["weather"][0]["description"]
            w_mult = WEATHER_MULTIPLIERS.get(w_main, 1.0)
            return zone_id, zone_name, w_main, w_desc, w_mult
        except Exception as exc:
            if attempt > WEATHER_MAX_RETRIES:
                logger.warning(f"[Weather] Failed for {zone_name} after retries: {exc}")
                return None
            backoff = WEATHER_RETRY_BACKOFF_SECONDS * attempt
            await asyncio.sleep(backoff)


def _zone_id_coverage(cur) -> float:
    cur.execute(
        f"""
        SELECT
            COALESCE(COUNT(*) FILTER (WHERE zone_id IS NOT NULL)::float / NULLIF(COUNT(*), 0), 0.0)
        FROM {ROUTING_EDGE_TABLE}
        """
    )
    row = cur.fetchone()
    return float(row[0]) if row and row[0] is not None else 0.0


def _has_zone_id_column(cur) -> bool:
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_name = %s AND column_name = 'zone_id'
        )
        """,
        (ROUTING_EDGE_TABLE,),
    )
    return bool(cur.fetchone()[0])


def _should_use_zone_id(cur) -> bool:
    if not ROUTING_USE_ZONE_ID:
        return False
    if not _has_zone_id_column(cur):
        logger.warning("[Weather] ROUTING_USE_ZONE_ID is enabled but zone_id column is missing.")
        return False

    coverage = _zone_id_coverage(cur)
    if coverage < ROUTING_ZONE_COVERAGE_THRESHOLD:
        logger.warning(
            "[Weather] zone_id coverage is %.2f%% < threshold %.2f%%. Falling back to spatial join.",
            coverage * 100,
            ROUTING_ZONE_COVERAGE_THRESHOLD * 100,
        )
        return False

    return True


def _load_weather_info(cur) -> dict:
    cur.execute(
        """
        SELECT weather_main, weather_desc, traffic_multiplier, last_update
        FROM system_status WHERE id = 1
        """
    )
    row = cur.fetchone()
    return {
        "weather_main": row[0] if row else "Unknown",
        "weather_desc": row[1] if row else "",
        "traffic_multiplier": row[2] if row else 1.0,
        "last_update": row[3].isoformat() if row and row[3] else None,
    }


def _get_weather_zones(cur) -> list[dict]:
    cur.execute(
        """
        SELECT zone_name, weather_main, multiplier,
               ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, 0.002)) AS geom_json
        FROM weather_zones WHERE geom IS NOT NULL ORDER BY id
        """
    )
    zones = []
    for name, weather, mult, geom_json in cur.fetchall():
        coords = _parse_polygon_geojson(geom_json)
        if coords:
            zones.append(
                {
                    "zone_name": name,
                    "weather_main": weather,
                    "multiplier": mult,
                    "coords": coords,
                }
            )
    return zones


def _refresh_cached_weather_view(cur):
    state.cached_weather_info = _load_weather_info(cur)
    state.cached_weather_zones = _get_weather_zones(cur)


def get_cached_weather_view(cur) -> tuple[dict, list[dict]]:
    if state.cached_weather_info is None or state.cached_weather_zones is None:
        _refresh_cached_weather_view(cur)
    return state.cached_weather_info, state.cached_weather_zones


async def update_dynamic_factors():
    metrics = RequestMetrics("dynamic_refresh")
    start = now_s()
    tm = compute_temporal_multipliers()
    logger.info(
        f"[Temporal] edu={tm['edu']} off={tm['off']} mal={tm['mal']} "
        f"hsp={tm['hsp']} mkt={tm['mkt']} ind={tm['ind']} res={tm['res']}"
    )

    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, zone_name, ST_Y(centroid) AS lat, ST_X(centroid) AS lon
            FROM weather_zones ORDER BY id
            """
        )
        zones = cur.fetchall()
        if not zones:
            logger.warning("[Weather] No weather zones in DB.")
            cur.close()
            return

        weather_fetch_start = now_s()
        updates: list[tuple[int, str, str, float]] = []
        if OWM_API_KEY:
            async with httpx.AsyncClient(timeout=WEATHER_HTTP_TIMEOUT_SECONDS) as client:
                results = await asyncio.gather(*[_fetch_zone_weather(client, zone) for zone in zones])

            for result in results:
                if result is None:
                    continue
                zone_id, zone_name, w_main, w_desc, w_mult = result
                updates.append((zone_id, w_main, w_desc, w_mult))
                logger.info(f"[Weather] {zone_name}: {w_main} → x{w_mult}")

            if updates:
                execute_values(
                    cur,
                    """
                    UPDATE weather_zones AS wz
                    SET weather_main = v.weather_main,
                        weather_desc = v.weather_desc,
                        multiplier = v.multiplier,
                        last_update = now()
                    FROM (VALUES %s) AS v(id, weather_main, weather_desc, multiplier)
                    WHERE wz.id = v.id
                    """,
                    updates,
                )
            logger.info(f"[Weather] Updated {len(updates)}/{len(zones)} zones.")
        else:
            logger.warning("[Weather] No OWM_API_KEY — using existing zone multipliers.")
        metrics.set("weather_fetch_ms", elapsed_ms(weather_fetch_start))

        cost_update_start = now_s()
        params = (
            tm["edu"],
            tm["mkt"],
            tm["res"],
            tm["off"],
            tm["hsp"],
            tm["mal"],
            tm["ind"],
        )
        cur.execute(
            f"""
            UPDATE {ROUTING_EDGE_TABLE} SET dynamic_cost = length_m + (
                penalty_edu * %s + penalty_mkt * %s + penalty_res * %s +
                penalty_off * %s + penalty_hsp * %s + penalty_mal * %s +
                penalty_ind * %s
            )
            """,
            params,
        )

        if _should_use_zone_id(cur):
            cur.execute(
                f"""
                UPDATE {ROUTING_EDGE_TABLE} w
                SET dynamic_cost = w.length_m + (
                    wz.multiplier * (
                        w.penalty_edu * %s + w.penalty_mkt * %s + w.penalty_res * %s +
                        w.penalty_off * %s + w.penalty_hsp * %s + w.penalty_mal * %s +
                        w.penalty_ind * %s
                    )
                )
                FROM weather_zones wz
                WHERE w.zone_id = wz.id
                """,
                params,
            )
            logger.info("[Update] Dynamic costs recomputed with zone_id join.")
        else:
            cur.execute(
                f"""
                UPDATE {ROUTING_EDGE_TABLE} w
                SET dynamic_cost = w.length_m + (
                    wz.multiplier * (
                        w.penalty_edu * %s + w.penalty_mkt * %s + w.penalty_res * %s +
                        w.penalty_off * %s + w.penalty_hsp * %s + w.penalty_mal * %s +
                        w.penalty_ind * %s
                    )
                )
                FROM weather_zones wz
                WHERE ST_Intersects(
                    ST_SetSRID(ST_Point((w.x1 + w.x2) / 2.0, (w.y1 + w.y2) / 2.0), 4326),
                    wz.geom
                )
                """,
                params,
            )
            logger.info("[Update] Dynamic costs recomputed with spatial join fallback.")
        metrics.set("dynamic_cost_update_ms", elapsed_ms(cost_update_start))

        status_update_start = now_s()
        cur.execute(
            """
            UPDATE system_status SET
                last_update = now(),
                weather_main = COALESCE(
                    (SELECT weather_main FROM weather_zones
                     GROUP BY weather_main ORDER BY count(*) DESC LIMIT 1),
                    'Clear'),
                weather_desc = COALESCE(
                    (SELECT weather_desc FROM weather_zones
                     GROUP BY weather_desc ORDER BY count(*) DESC LIMIT 1),
                    'clear sky'),
                traffic_multiplier = COALESCE(
                    (SELECT ROUND(AVG(multiplier)::numeric, 2) FROM weather_zones),
                    1.0)
            WHERE id = 1
            """
        )
        metrics.set("status_update_ms", elapsed_ms(status_update_start))

        conn.commit()
        state.set_last_dynamic_refresh()
        _refresh_cached_weather_view(cur)
        cur.close()
        metrics.set("db_total_ms", elapsed_ms(start))
        metrics.stop_and_log()
    except Exception as exc:
        rollback_conn(conn)
        state.cached_weather_info = None
        state.cached_weather_zones = None
        logger.error(f"[Update] Failed: {exc}")
    finally:
        put_conn(conn)
