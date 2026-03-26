from __future__ import annotations

from app.core.config import (
    HCMC_CENTER,
    HCMC_RADIUS_M,
    PENALTY_COLS,
    PENALTY_MODEL_VERSION,
    ROUTING_EDGE_TABLE,
    ROUTING_GRAPH_VERSION,
    ROUTING_SEGMENT_LENGTH_M,
    logger,
)
from app.core.db import get_conn, put_conn, rollback_conn, run_autocommit
from app.services import state


def init_dynamic_pois():
    conn = get_conn()
    try:
        cur = conn.cursor()

        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables WHERE table_name = 'pois'
            )
            """
        )
        if not cur.fetchone()[0]:
            logger.warning("[POI] pois table missing — run SQL init scripts first.")
            cur.close()
            return

        cur.execute("SELECT DISTINCT category FROM pois")
        existing_cats = {r[0] for r in cur.fetchall()}

        try:
            import osmnx as ox
        except ImportError:
            logger.error("[POI] osmnx not installed. Run: pip install osmnx")
            cur.close()
            return

        tags_map = {
            "education": {"amenity": ["university", "college", "school"]},
            "market": {"amenity": ["marketplace"]},
            "residential": {"building": ["apartments"]},
            "office": {"office": True, "landuse": ["commercial"]},
            "hospital": {"amenity": ["hospital", "clinic"]},
            "mall": {"shop": ["mall", "department_store"]},
            "industrial": {
                "landuse": ["industrial"],
                "amenity": ["bus_station"],
                "aeroway": ["terminal"],
            },
        }

        missing = {k: v for k, v in tags_map.items() if k not in existing_cats}
        if not missing:
            logger.info("[POI] All 7 categories already in DB. Skipping.")
            cur.close()
            return

        logger.info(f"[POI] Fetching {len(missing)} missing categories: {list(missing.keys())}")

        for category, tags in missing.items():
            try:
                gdf = ox.features_from_point(HCMC_CENTER, dist=HCMC_RADIUS_M, tags=tags)
                gdf = gdf[gdf.geometry.notnull() & ~gdf.geometry.is_empty]

                if category == "residential" and "name" in gdf.columns:
                    gdf = gdf[gdf["name"].notna()]

                centroids = gdf.geometry.centroid
                count = 0
                for i, pt in enumerate(centroids):
                    name = None
                    if "name" in gdf.columns:
                        try:
                            val = gdf.iloc[i].get("name")
                            if isinstance(val, str):
                                name = val
                        except Exception:
                            pass
                    cur.execute(
                        "INSERT INTO pois (category, name, geom) "
                        "VALUES (%s, %s, ST_SetSRID(ST_Point(%s, %s), 4326))",
                        (category, name, pt.x, pt.y),
                    )
                    count += 1
                logger.info(f"[POI] {category}: {count} POIs ingested")
            except Exception as exc:
                logger.warning(f"[POI] Failed to fetch {category}: {exc}")

        conn.commit()
        state.cached_epicenters = None
        cur.close()
    except Exception:
        rollback_conn(conn)
        raise
    finally:
        put_conn(conn)


def init_weather_zones():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables WHERE table_name = 'weather_zones'
            )
            """
        )
        if not cur.fetchone()[0]:
            logger.warning("[Zones] weather_zones table missing.")
            cur.close()
            return

        cur.execute("SELECT count(*) FROM weather_zones WHERE geom IS NOT NULL")
        if cur.fetchone()[0] > 0:
            logger.info("[Zones] Voronoi polygons already exist. Skipping.")
            cur.close()
            return

        logger.info("[Zones] Building Voronoi polygons ...")
        cur.execute("SELECT init_weather_zone_polygons()")
        conn.commit()

        cur.execute("SELECT count(*) FROM weather_zones WHERE geom IS NOT NULL")
        logger.info(f"[Zones] {cur.fetchone()[0]} zone polygons created.")
        cur.close()
    except Exception:
        rollback_conn(conn)
        raise
    finally:
        put_conn(conn)


def _ensure_zone_id_column():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables WHERE table_name = %s
            )
            """,
            (ROUTING_EDGE_TABLE,),
        )
        if not cur.fetchone()[0]:
            cur.close()
            return
        cur.execute(f"ALTER TABLE {ROUTING_EDGE_TABLE} ADD COLUMN IF NOT EXISTS zone_id INTEGER")
        conn.commit()
        cur.close()
    except Exception:
        rollback_conn(conn)
        raise
    finally:
        put_conn(conn)


def ensure_zone_id_online_index():
    _ensure_zone_id_column()
    try:
        run_autocommit(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_{ROUTING_EDGE_TABLE}_zone_id "
            f"ON {ROUTING_EDGE_TABLE}(zone_id)"
        )
        logger.info("[Init] Ensured online index for routing_edges.zone_id.")
    except Exception as exc:
        logger.warning(f"[Init] Could not create zone_id index concurrently: {exc}")


def backfill_routing_zone_ids(batch_size: int = 50_000):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = %s AND column_name = 'zone_id'
            )
            """,
            (ROUTING_EDGE_TABLE,),
        )
        if not cur.fetchone()[0]:
            logger.info("[Init] zone_id column not found on routing edges. Skip backfill.")
            cur.close()
            return

        cur.execute("SELECT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'backfill_routing_zone_ids')")
        if not cur.fetchone()[0]:
            logger.warning("[Init] backfill_routing_zone_ids() function missing. Skip backfill.")
            cur.close()
            return

        cur.execute("SELECT backfill_routing_zone_ids(%s)", (batch_size,))
        updated = cur.fetchone()[0]

        cur.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE zone_id IS NOT NULL),
                COUNT(*)
            FROM {ROUTING_EDGE_TABLE}
            """
        )
        assigned, total = cur.fetchone()
        coverage = (assigned / total) if total else 0.0
        logger.info(
            "[Init] zone_id backfill updated=%s coverage=%s/%s (%.2f%%)",
            updated,
            assigned,
            total,
            coverage * 100,
        )
        conn.commit()
        cur.close()
    except Exception as exc:
        rollback_conn(conn)
        logger.warning(f"[Init] zone_id backfill failed: {exc}")
    finally:
        put_conn(conn)


def init_ways_costs():
    conn = get_conn()
    try:
        cur = conn.cursor()

        cur.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables WHERE table_name = 'ways'
            )
            """
        )
        if not cur.fetchone()[0]:
            logger.warning("[Init] 'ways' table not found — run 'docker compose run import' first.")
            cur.close()
            return

        cur.execute("ALTER TABLE ways ADD COLUMN IF NOT EXISTS length_m FLOAT DEFAULT 0")
        cur.execute("ALTER TABLE ways ADD COLUMN IF NOT EXISTS dynamic_cost FLOAT DEFAULT 0")
        for col in PENALTY_COLS:
            cur.execute(f"ALTER TABLE ways ADD COLUMN IF NOT EXISTS {col} FLOAT DEFAULT 0")
        cur.execute("ALTER TABLE ways DROP COLUMN IF EXISTS base_penalty")
        cur.execute(
            "ALTER TABLE system_status "
            "ADD COLUMN IF NOT EXISTS penalty_model_version TEXT DEFAULT ''"
        )
        cur.execute(
            "ALTER TABLE system_status "
            "ADD COLUMN IF NOT EXISTS routing_graph_version TEXT DEFAULT ''"
        )
        conn.commit()

        cur.execute("SELECT penalty_model_version FROM system_status WHERE id = 1")
        row = cur.fetchone()
        current_model_version = row[0] if row and row[0] else ""

        cur.execute("SELECT routing_graph_version FROM system_status WHERE id = 1")
        row = cur.fetchone()
        current_graph_version = row[0] if row and row[0] else ""

        logger.info("[Init] Computing way lengths ...")
        cur.execute("SELECT compute_lengths()")

        rebuild_graph = current_graph_version != ROUTING_GRAPH_VERSION
        if rebuild_graph:
            logger.info(
                "[Init] Rebuilding segmented routing graph "
                f"with max segment length {ROUTING_SEGMENT_LENGTH_M:.0f}m ..."
            )
            cur.execute(
                "SELECT rebuild_routing_edges(%s::float)",
                (ROUTING_SEGMENT_LENGTH_M,),
            )
            cur.execute(
                "UPDATE system_status SET routing_graph_version = %s WHERE id = 1",
                (ROUTING_GRAPH_VERSION,),
            )
        else:
            logger.info(
                f"[Init] Routing graph already built with version {ROUTING_GRAPH_VERSION}. "
                "Skipping rebuild."
            )

        rebuild_penalties = rebuild_graph or (current_model_version != PENALTY_MODEL_VERSION)
        if rebuild_penalties:
            logger.info(
                "[Init] Applying 7-category POI distance-decay penalties "
                f"with model {PENALTY_MODEL_VERSION} ..."
            )
            cur.execute("SELECT apply_poi_penalties(500.0::float, 50.0::float)")
            cur.execute(
                "UPDATE system_status SET penalty_model_version = %s WHERE id = 1",
                (PENALTY_MODEL_VERSION,),
            )
        else:
            logger.info(
                f"[Init] Penalties already computed with model {PENALTY_MODEL_VERSION}. "
                "Skipping rebuild."
            )

        logger.info("[Init] Setting initial dynamic costs (all temporal mults = 1.0) ...")
        cur.execute("SELECT update_dynamic_costs(1.0)")
        conn.commit()
        cur.close()

        ensure_zone_id_online_index()
        logger.info("[Init] Way costs initialized.")
    except Exception:
        rollback_conn(conn)
        raise
    finally:
        put_conn(conn)

