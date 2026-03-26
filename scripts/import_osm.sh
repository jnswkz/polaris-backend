#!/usr/bin/env bash
# import_osm.sh — Download Vietnam OSM extract, clip to HCMC bbox, import via osm2pgrouting
set -euo pipefail

PBF_URL="https://download.geofabrik.de/asia/vietnam-latest.osm.pbf"
PBF_FILE="/data/vietnam-latest.osm.pbf"
HCMC_PBF="/data/hcmc.osm.pbf"
HCMC_OSM="/data/hcmc.osm"
BBOX="106.35,10.35,107.05,11.15"

# osm2pgrouting mapconfig (ships with the package)
MAPCONFIG="/usr/share/osm2pgrouting/mapconfig_for_cars.xml"

echo "=== HCMC OSM Data Import Pipeline ==="

# ── 1. Download Vietnam PBF if not cached ──
if [ ! -f "$PBF_FILE" ]; then
    echo "[1/4] Downloading Vietnam OSM extract (~120 MB) ..."
    wget -q --show-progress -O "$PBF_FILE" "$PBF_URL"
else
    echo "[1/4] Using cached Vietnam PBF."
fi

# ── 2. Extract HCMC bounding box ──
echo "[2/4] Extracting HCMC bounding box ($BBOX) ..."
osmium extract --bbox="$BBOX" --strategy=smart "$PBF_FILE" -o "$HCMC_PBF" --overwrite

# ── 3. Convert to .osm (XML) for osm2pgrouting ──
echo "[3/4] Converting PBF to OSM XML ..."
osmium cat "$HCMC_PBF" -o "$HCMC_OSM" --overwrite

# ── 4. Wait for PostgreSQL and import ──
echo "[4/4] Importing into PostgreSQL via osm2pgrouting ..."
echo "       (This may take 5-15 minutes for HCMC data)"

osm2pgrouting \
    --file "$HCMC_OSM" \
    --conf "$MAPCONFIG" \
    --dbname "$PGDATABASE" \
    --username "$PGUSER" \
    --password "$PGPASSWORD" \
    --host "$PGHOST" \
    --port "$PGPORT" \
    --clean

echo ""
echo "=== Import complete! ==="
echo "Verifying ..."

EDGE_COUNT=$(psql -h "$PGHOST" -U "$PGUSER" -d "$PGDATABASE" -t -c "SELECT count(*) FROM ways;" | tr -d ' ')
NODE_COUNT=$(psql -h "$PGHOST" -U "$PGUSER" -d "$PGDATABASE" -t -c "SELECT count(*) FROM ways_vertices_pgr;" | tr -d ' ')

echo "  Edges (ways):  $EDGE_COUNT"
echo "  Nodes:         $NODE_COUNT"
echo "Done."
