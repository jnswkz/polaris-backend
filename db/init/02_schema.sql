-- 02_schema.sql — Tables for system state, dynamic POIs, and weather zones

-- ── system_status: city-wide summary (aggregated from zones) ──
CREATE TABLE IF NOT EXISTS system_status (
    id          INTEGER PRIMARY KEY DEFAULT 1,
    last_update TIMESTAMPTZ DEFAULT now(),
    weather_main TEXT DEFAULT 'Clear',
    weather_desc TEXT DEFAULT 'clear sky',
    traffic_multiplier FLOAT DEFAULT 1.0,
    penalty_model_version TEXT DEFAULT '',
    routing_graph_version TEXT DEFAULT '',
    CONSTRAINT single_row CHECK (id = 1)
);
INSERT INTO system_status (id) VALUES (1)
ON CONFLICT (id) DO NOTHING;

-- ── pois: dynamic POI epicenters fetched from OSM ──
CREATE TABLE IF NOT EXISTS pois (
    id       SERIAL PRIMARY KEY,
    category TEXT NOT NULL,
    name     TEXT,
    geom     GEOMETRY(Point, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pois_geom     ON pois USING GIST(geom);
CREATE INDEX IF NOT EXISTS idx_pois_category ON pois (category);

-- ── weather_zones: spatial grid with per-zone weather data ──
-- centroid = the point we query OWM with
-- geom     = Voronoi polygon covering this zone's territory
CREATE TABLE IF NOT EXISTS weather_zones (
    id           SERIAL PRIMARY KEY,
    zone_name    TEXT NOT NULL,
    centroid     GEOMETRY(Point, 4326) NOT NULL,
    geom         GEOMETRY(Polygon, 4326),
    weather_main TEXT    DEFAULT 'Clear',
    weather_desc TEXT    DEFAULT 'clear sky',
    multiplier   FLOAT  DEFAULT 1.0,
    last_update  TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_wz_geom ON weather_zones USING GIST(geom);

-- ── Seed 12 zone centroids covering HCMC metro ──
-- Only insert if table is empty (idempotent)
INSERT INTO weather_zones (zone_name, centroid)
SELECT zone_name, centroid FROM (VALUES
    ('Quận 1',       ST_SetSRID(ST_Point(106.7009, 10.7756), 4326)),
    ('Thủ Đức',      ST_SetSRID(ST_Point(106.7530, 10.8500), 4326)),
    ('Bình Thạnh',   ST_SetSRID(ST_Point(106.7100, 10.8100), 4326)),
    ('Gò Vấp',       ST_SetSRID(ST_Point(106.6500, 10.8380), 4326)),
    ('Tân Bình',     ST_SetSRID(ST_Point(106.6520, 10.8020), 4326)),
    ('Bình Chánh',   ST_SetSRID(ST_Point(106.5900, 10.6800), 4326)),
    ('Củ Chi',        ST_SetSRID(ST_Point(106.5000, 11.0200), 4326)),
    ('Cần Giờ',      ST_SetSRID(ST_Point(106.8800, 10.4100), 4326)),
    ('Hóc Môn',      ST_SetSRID(ST_Point(106.5900, 10.8900), 4326)),
    ('Quận 7',       ST_SetSRID(ST_Point(106.7200, 10.7350), 4326)),
    ('TP Thủ Đức',   ST_SetSRID(ST_Point(106.8000, 10.8700), 4326)),
    ('Bình Tân',     ST_SetSRID(ST_Point(106.6000, 10.7650), 4326))
) AS v(zone_name, centroid)
WHERE NOT EXISTS (SELECT 1 FROM weather_zones);
