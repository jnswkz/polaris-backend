from __future__ import annotations

from app.core.config import (
    ALLOWED_COST_COLUMNS,
    ROUTE_ENRICHED_RESPONSE,
    ROUTING_EDGE_TABLE,
    ROUTING_VERTEX_TABLE,
    logger,
)
from app.core.db import get_conn, put_conn, rollback_conn
from app.core.metrics import RequestMetrics, elapsed_ms, now_s
from app.schemas.route import RouteInfo, RouteRequest, RouteResponse, WeatherInfo, WeatherZone
from app.services import state
from app.services.geometry import _parse_linestring_geojson, _pts_close
from app.services.weather import ensure_dynamic_factors_fresh, get_cached_weather_view


def _check_routing_graph_exists(cur):
    cur.execute(
        """
        SELECT count(*) FROM information_schema.tables
        WHERE table_name IN (%s, %s)
        """,
        (ROUTING_EDGE_TABLE, ROUTING_VERTEX_TABLE),
    )
    if cur.fetchone()[0] < 2:
        from fastapi import HTTPException

        raise HTTPException(503, "Routing graph is not ready yet.")


def _snap_to_node(cur, lat: float, lon: float) -> int:
    cur.execute(
        f"""
        SELECT id FROM {ROUTING_VERTEX_TABLE}
        ORDER BY the_geom <-> ST_SetSRID(ST_Point(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat),
    )
    row = cur.fetchone()
    if row is None:
        from fastapi import HTTPException

        raise HTTPException(400, "Could not snap point to road network.")
    return row[0]


def _run_astar(cur, start: int, end: int, cost_col: str) -> list:
    if cost_col not in ALLOWED_COST_COLUMNS:
        raise ValueError(f"Unsupported cost column: {cost_col}")

    sql = f"""
        SELECT seq, node, edge, agg_cost
        FROM pgr_astar(
            'SELECT gid AS id, source, target,
                    {cost_col} AS cost,
                    {cost_col} AS reverse_cost,
                    x1, y1, x2, y2
             FROM {ROUTING_EDGE_TABLE}
             WHERE {cost_col} IS NOT NULL AND {cost_col} > 0',
            %s, %s,
            directed := false,
            heuristic := 2
        )
    """
    cur.execute(sql, (start, end))
    return cur.fetchall()


def _build_geojson(cur, astar_rows: list) -> tuple[list[list[float]], float]:
    if not astar_rows:
        return [], 0.0

    edge_steps = [(row[2], row[1]) for row in astar_rows if row[2] != -1]
    if not edge_steps:
        return [], 0.0

    edge_gids = [gid for gid, _ in edge_steps]

    cur.execute(
        f"""
        SELECT w.gid, ST_AsGeoJSON(w.the_geom), w.length_m, w.source, w.target
        FROM {ROUTING_EDGE_TABLE} w WHERE w.gid = ANY(%s)
        """,
        (edge_gids,),
    )

    geom_map = {}
    for row in cur.fetchall():
        geom_map[row[0]] = (row[1], row[2], row[3], row[4])

    coords = []
    total_length = 0.0
    for gid, from_node in edge_steps:
        if gid not in geom_map:
            continue
        geom_json, length, src, tgt = geom_map[gid]
        total_length += length or 0.0
        line_coords = _parse_linestring_geojson(geom_json)
        if not line_coords:
            continue

        if from_node == tgt and from_node != src:
            line_coords = line_coords[::-1]

        start_idx = 1 if coords and _pts_close(coords[-1], line_coords[0]) else 0
        coords.extend(line_coords[start_idx:])

    return coords, round(total_length, 1)


def _get_epicenters(cur) -> dict[str, list[list[float]]]:
    cur.execute("SELECT category, ST_X(geom), ST_Y(geom) FROM pois")
    result: dict[str, list[list[float]]] = {}
    category_map = {
        "education": "Education",
        "market": "Market",
        "residential": "Residential",
        "office": "Office",
        "hospital": "Hospital",
        "mall": "Mall",
        "industrial": "Industrial",
    }
    for cat, lon, lat in cur.fetchall():
        key = category_map.get(cat, cat)
        result.setdefault(key, []).append([lon, lat])
    return result


def _get_cached_epicenters(cur) -> dict[str, list[list[float]]]:
    if state.cached_epicenters is None:
        state.cached_epicenters = _get_epicenters(cur)
    return state.cached_epicenters


async def compute_route_response(req: RouteRequest) -> RouteResponse:
    refresh_start = now_s()
    refreshed = await ensure_dynamic_factors_fresh()
    refresh_ms = elapsed_ms(refresh_start)

    metrics = RequestMetrics("route_request")
    metrics.set("dynamic_refresh_ms", refresh_ms)

    conn = get_conn()
    try:
        cur = conn.cursor()
        _check_routing_graph_exists(cur)

        snap_start = now_s()
        start_node = _snap_to_node(cur, req.origin.lat, req.origin.lon)
        end_node = _snap_to_node(cur, req.destination.lat, req.destination.lon)
        metrics.set("snap_ms", elapsed_ms(snap_start))

        if start_node == end_node:
            from fastapi import HTTPException

            raise HTTPException(400, "Origin and destination snap to the same node.")

        baseline_start = now_s()
        baseline_rows = _run_astar(cur, start_node, end_node, "length_m")
        metrics.set("astar_baseline_ms", elapsed_ms(baseline_start))
        if not baseline_rows:
            from fastapi import HTTPException

            raise HTTPException(404, "No path found between the selected points.")

        smart_start = now_s()
        smart_rows = _run_astar(cur, start_node, end_node, "dynamic_cost")
        metrics.set("astar_smart_ms", elapsed_ms(smart_start))
        if not smart_rows:
            smart_rows = baseline_rows

        build_start = now_s()
        base_coords, base_dist = _build_geojson(cur, baseline_rows)
        smart_coords, smart_dist = _build_geojson(cur, smart_rows)
        metrics.set("build_geojson_ms", elapsed_ms(build_start))

        weather_payload = None
        weather_zones_payload = None
        epicenters_payload = None

        if ROUTE_ENRICHED_RESPONSE:
            weather_info, weather_zones = get_cached_weather_view(cur)
            weather_payload = WeatherInfo(**weather_info)
            weather_zones_payload = [WeatherZone(**z) for z in weather_zones]
            epicenters_payload = _get_cached_epicenters(cur)

        cur.close()
        origin_pt = [float(req.origin.lon), float(req.origin.lat)]
        dest_pt = [float(req.destination.lon), float(req.destination.lat)]

        if base_coords:
            base_coords.insert(0, origin_pt)
            base_coords.append(dest_pt)
        else:
            base_coords = [origin_pt, dest_pt]

        if smart_coords:
            smart_coords.insert(0, origin_pt)
            smart_coords.append(dest_pt)
        else:
            smart_coords = [origin_pt, dest_pt]

        resp = RouteResponse(
            baseline=RouteInfo(coords=base_coords, distance_m=base_dist),
            smart_route=RouteInfo(coords=smart_coords, distance_m=smart_dist),
            rerouted=(base_coords != smart_coords),
            weather=weather_payload,
            weather_zones=weather_zones_payload,
            epicenters=epicenters_payload,
        )

        metrics.stop_and_log(refreshed=refreshed, start_node=start_node, end_node=end_node)
        return resp
    except Exception:
        rollback_conn(conn)
        raise
    finally:
        put_conn(conn)

