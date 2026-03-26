-- Online migration for routing zone optimization.
-- Run manually in staging/prod (outside transaction block for CONCURRENTLY).

ALTER TABLE IF EXISTS routing_edges
ADD COLUMN IF NOT EXISTS zone_id INTEGER;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_routing_edges_zone_id
ON routing_edges(zone_id);

