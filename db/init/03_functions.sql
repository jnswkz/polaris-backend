-- 03_functions.sql — segmented routing graph, per-category decay, temporal+spatial cost
--
-- Penalty columns: penalty_edu, penalty_mkt, penalty_res, penalty_off,
--                  penalty_hsp, penalty_mal, penalty_ind
-- Each stores the static distance-decay value for its POI category on the
-- derived routing_edges table, which may split one imported ways row into
-- multiple shorter routing segments.
-- dynamic_cost is recomputed every refresh by multiplying each column by
-- its temporal multiplier, summing, scaling by the local weather zone
-- multiplier, and adding the base length_m.

-- ─── Ensure columns on ways (idempotent) ────────────────────────────────────
DO $$
BEGIN
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS length_m      FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS dynamic_cost  FLOAT DEFAULT 0;
    -- 7 category penalty columns
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_edu   FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_mkt   FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_res   FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_off   FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_hsp   FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_mal   FLOAT DEFAULT 0;
    ALTER TABLE ways ADD COLUMN IF NOT EXISTS penalty_ind   FLOAT DEFAULT 0;
    -- Drop legacy monolithic column if present
    ALTER TABLE ways DROP COLUMN IF EXISTS base_penalty;
END $$;

-- ─── Compute length_m from geometry ─────────────────────────────────────────
CREATE OR REPLACE FUNCTION compute_lengths() RETURNS void AS $$
BEGIN
    UPDATE ways SET length_m = ST_Length(the_geom::geography)
    WHERE length_m = 0 OR length_m IS NULL;
END;
$$ LANGUAGE plpgsql;

-- Build a segmented routing graph from imported ways so long road edges are
-- split into smaller routing units with their own topology and costs.
CREATE OR REPLACE FUNCTION rebuild_routing_edges(
    max_segment_length_m FLOAT DEFAULT 100.0
) RETURNS void AS $$
BEGIN
    DROP TABLE IF EXISTS routing_edges_vertices_pgr;
    DROP TABLE IF EXISTS routing_edges;

    CREATE TABLE routing_edges (
        gid BIGSERIAL PRIMARY KEY,
        original_way_gid BIGINT NOT NULL,
        segment_no INTEGER NOT NULL,
        source BIGINT,
        target BIGINT,
        zone_id INTEGER,
        x1 FLOAT,
        y1 FLOAT,
        x2 FLOAT,
        y2 FLOAT,
        length_m FLOAT DEFAULT 0,
        dynamic_cost FLOAT DEFAULT 0,
        penalty_edu FLOAT DEFAULT 0,
        penalty_mkt FLOAT DEFAULT 0,
        penalty_res FLOAT DEFAULT 0,
        penalty_off FLOAT DEFAULT 0,
        penalty_hsp FLOAT DEFAULT 0,
        penalty_mal FLOAT DEFAULT 0,
        penalty_ind FLOAT DEFAULT 0,
        the_geom GEOMETRY(LineString, 4326) NOT NULL
    );

    WITH base AS (
        SELECT
            gid AS original_way_gid,
            the_geom,
            GREATEST(
                1,
                CEIL(ST_Length(the_geom::geography) / max_segment_length_m)::INTEGER
            ) AS segment_count
        FROM ways
        WHERE the_geom IS NOT NULL
    ),
    expanded AS (
        SELECT
            original_way_gid,
            the_geom,
            segment_count,
            generate_series(1, segment_count) AS segment_no
        FROM base
    ),
    segments AS (
        SELECT
            original_way_gid,
            segment_no,
            ST_LineSubstring(
                the_geom,
                (segment_no - 1)::FLOAT / segment_count,
                segment_no::FLOAT / segment_count
            ) AS segment_geom
        FROM expanded
    )
    INSERT INTO routing_edges (original_way_gid, segment_no, the_geom, length_m)
    SELECT
        original_way_gid,
        segment_no,
        segment_geom,
        ST_Length(segment_geom::geography) AS length_m
    FROM segments
    WHERE segment_geom IS NOT NULL
      AND ST_NPoints(segment_geom) >= 2
      AND ST_Length(segment_geom::geography) > 0;

    CREATE INDEX idx_routing_edges_geom ON routing_edges USING GIST(the_geom);
    CREATE INDEX idx_routing_edges_original_way_gid ON routing_edges (original_way_gid);
    CREATE INDEX idx_routing_edges_zone_id ON routing_edges (zone_id);

    PERFORM pgr_createTopology(
        'routing_edges',
        0.0000001,
        'the_geom',
        'gid',
        'source',
        'target',
        rows_where := 'true',
        clean := true
    );

    UPDATE routing_edges
    SET
        x1 = ST_X(ST_StartPoint(the_geom)),
        y1 = ST_Y(ST_StartPoint(the_geom)),
        x2 = ST_X(ST_EndPoint(the_geom)),
        y2 = ST_Y(ST_EndPoint(the_geom));
END;
$$ LANGUAGE plpgsql;

-- Backfill routing_edges.zone_id in batches using segment midpoint spatial join.
-- Designed to be safe for online runs with repeat calls.
CREATE OR REPLACE FUNCTION backfill_routing_zone_ids(
    batch_size INTEGER DEFAULT 50000
) RETURNS INTEGER AS $$
DECLARE
    updated_total INTEGER := 0;
    batch_updated INTEGER := 0;
BEGIN
    LOOP
        WITH candidate AS (
            SELECT
                re.gid,
                wz.id AS zone_id
            FROM routing_edges re
            JOIN weather_zones wz
              ON ST_Intersects(
                  ST_SetSRID(ST_Point((re.x1 + re.x2) / 2.0, (re.y1 + re.y2) / 2.0), 4326),
                  wz.geom
              )
            WHERE re.zone_id IS NULL
            LIMIT batch_size
        )
        UPDATE routing_edges re
        SET zone_id = c.zone_id
        FROM candidate c
        WHERE re.gid = c.gid;

        GET DIAGNOSTICS batch_updated = ROW_COUNT;
        updated_total := updated_total + batch_updated;
        EXIT WHEN batch_updated = 0;
    END LOOP;

    RETURN updated_total;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION routing_zone_coverage()
RETURNS TABLE(total_count BIGINT, assigned_count BIGINT, coverage_pct NUMERIC) AS $$
BEGIN
    RETURN QUERY
    SELECT
        COUNT(*)::BIGINT AS total_count,
        COUNT(*) FILTER (WHERE zone_id IS NOT NULL)::BIGINT AS assigned_count,
        CASE
            WHEN COUNT(*) = 0 THEN 0
            ELSE ROUND(
                (COUNT(*) FILTER (WHERE zone_id IS NOT NULL)::NUMERIC * 100) / COUNT(*),
                2
            )
        END AS coverage_pct
    FROM routing_edges;
END;
$$ LANGUAGE plpgsql;

-- ─── Build Voronoi polygons for weather zones ───────────────────────────────
CREATE OR REPLACE FUNCTION init_weather_zone_polygons() RETURNS void AS $$
DECLARE
    hcmc_bbox GEOMETRY;
BEGIN
    hcmc_bbox := ST_SetSRID(ST_MakeEnvelope(106.35, 10.35, 107.05, 11.15), 4326);
    UPDATE weather_zones wz
    SET geom = ST_Intersection(v.voronoi_poly, hcmc_bbox)
    FROM (
        SELECT (ST_Dump(
            ST_VoronoiPolygons(
                (SELECT ST_Collect(centroid) FROM weather_zones),
                0.0, hcmc_bbox
            )
        )).geom AS voronoi_poly
    ) v
    WHERE ST_Contains(v.voronoi_poly, wz.centroid);
END;
$$ LANGUAGE plpgsql;

-- ─── Per-category distance-decay penalties ──────────────────────────────────
-- Performance: uses geometry ST_DWithin with a degree threshold (~0.0045° ≈ 500m
-- at 10.8°N) so it hits the native GiST index. Exact metre distance is then
-- computed via ::geography only for the small set of candidate pairs.
-- We use the routing segment midpoint, not the whole line, so nearby parts of
-- the same named road can receive different penalties based on their position.
CREATE OR REPLACE FUNCTION apply_poi_penalties(
    max_radius  FLOAT DEFAULT 500.0,
    max_penalty FLOAT DEFAULT 50.0
) RETURNS void AS $$
DECLARE
    cat_rec    RECORD;
    deg_thresh FLOAT;
BEGIN
    -- 500 m ≈ 0.0045° at HCMC latitude; add 10% safety margin
    deg_thresh := (max_radius / 111320.0) * 1.1;

    -- Reset all penalty columns to zero
    UPDATE routing_edges SET
        penalty_edu = 0, penalty_mkt = 0, penalty_res = 0,
        penalty_off = 0, penalty_hsp = 0, penalty_mal = 0,
        penalty_ind = 0;

    IF (SELECT count(*) FROM pois) = 0 THEN
        RAISE NOTICE 'pois table is empty — skipping penalty computation';
        RETURN;
    END IF;

    FOR cat_rec IN
        SELECT * FROM (VALUES
            ('education',   'penalty_edu'),
            ('market',      'penalty_mkt'),
            ('residential', 'penalty_res'),
            ('office',      'penalty_off'),
            ('hospital',    'penalty_hsp'),
            ('mall',        'penalty_mal'),
            ('industrial',  'penalty_ind')
        ) AS t(category, col_name)
    LOOP
        IF (SELECT count(*) FROM pois WHERE category = cat_rec.category) = 0 THEN
            RAISE NOTICE 'No POIs for category %; skipping', cat_rec.category;
            CONTINUE;
        END IF;

        RAISE NOTICE 'Computing penalties for % → %', cat_rec.category, cat_rec.col_name;

        -- 1) geometry ST_DWithin (degrees) on segment midpoint for fast index scan
        -- 2) geography ST_Distance (metres) on the same midpoint for accurate decay
        EXECUTE format(
            'UPDATE routing_edges w SET %I = sub.total_penalty
             FROM (
                 SELECT re.gid,
                        COALESCE(SUM(
                            %s * (1.0 - ST_Distance(
                                ST_LineInterpolatePoint(re.the_geom, 0.5)::geography,
                                p.geom::geography
                            ) / %s)
                        ), 0) AS total_penalty
                 FROM routing_edges re
                 JOIN pois p ON p.category = %L
                            AND ST_DWithin(ST_LineInterpolatePoint(re.the_geom, 0.5), p.geom, %s)
                 WHERE ST_Distance(
                     ST_LineInterpolatePoint(re.the_geom, 0.5)::geography,
                     p.geom::geography
                 ) < %s
                 GROUP BY re.gid
             ) sub
             WHERE w.gid = sub.gid',
            cat_rec.col_name,   -- %I  column
            max_penalty,        -- %s  penalty value
            max_radius,         -- %s  radius divisor
            cat_rec.category,   -- %L  category literal
            deg_thresh,         -- %s  degree-based pre-filter (uses GiST)
            max_radius          -- %s  exact metre filter
        );
    END LOOP;
END;
$$ LANGUAGE plpgsql;

-- ─── Legacy fallback: global multiplier ─────────────────────────────────────
CREATE OR REPLACE FUNCTION update_dynamic_costs(multiplier FLOAT DEFAULT 1.0)
RETURNS void AS $$
BEGIN
    UPDATE routing_edges SET dynamic_cost = length_m + (
        (penalty_edu + penalty_mkt + penalty_res +
         penalty_off + penalty_hsp + penalty_mal + penalty_ind) * multiplier
    );
END;
$$ LANGUAGE plpgsql;
