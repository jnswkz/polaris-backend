"""
fetch_pois.py — Scalable Spatial POI Pipeline with Buffer Dissolve
====================================================================
Fetches POIs from OpenStreetMap, classifies them into traffic-impact
categories, creates 200m metric buffers, then DISSOLVES overlapping
buffers per category into unified "mega-zones".

The dissolve step is the key to scalability: instead of cleaning
individual POI names or deduplicating node/way pairs, we let geometry
do the work. Overlapping buffers from 5 duplicate OSM entries for the
same campus simply merge into one polygon. No hardcoded name filters.

Usage:
    python fetch_pois.py
"""

import sys
import os
import osmnx as ox
import geopandas as gpd
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches

# Fix Windows console encoding for Unicode output
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

# ─── Configuration ───────────────────────────────────────────────────────────
CENTER_POINT = (10.8700, 106.8031)   # (lat, lng) — VNU-HCM center
RADIUS_M = 1500                       # must match generate_graph.py
BUFFER_M = 200                        # traffic impact radius in meters

GRAPHML_PATH = "vnu_campus.graphml"
POI_GPKG_OUT = "pois.gpkg"           # dissolved zones for Phase 2 penalty calc
PNG_OUT = "robust_poi_zones.png"

# UTM zone 48N — covers southern Vietnam including HCMC
PROJECTED_CRS = "EPSG:32648"
WGS84 = "EPSG:4326"

# OSM tags to fetch
POI_TAGS = {
    "amenity": ["university", "college", "school", "marketplace"],
    "building": ["apartments", "residential"],
}

# Map raw OSM tag values → traffic-impact category for dissolve grouping
CATEGORY_MAP = {
    # amenity values
    "university": "Education",
    "college": "Education",
    "school": "Education",
    "marketplace": "Market",
    # building values
    "apartments": "Residential",
    "residential": "Residential",
}


# ─── Step 1: Fetch ──────────────────────────────────────────────────────────
def fetch_pois(center, dist, tags):
    """Download POI features from OpenStreetMap."""
    print(f"[1/5] Fetching POIs within {dist}m of {center} ...")
    try:
        gdf = ox.features_from_point(center, tags=tags, dist=dist)
    except Exception as exc:
        print(f"ERROR: Failed to fetch POIs — {exc}")
        sys.exit(1)

    if gdf.empty:
        print("WARNING: No POIs found. Check tags or increase radius.")
        sys.exit(0)

    print(f"       -> {len(gdf)} raw features fetched")
    return gdf


# ─── Step 2: Classify & Clean Attributes ────────────────────────────────────
def classify_and_clean(gdf):
    """
    Assign a traffic-impact category and drop unusable rows.

    We merge university/college/school into "Education" since their
    traffic pattern (rush at bell times) is identical. This also means
    the dissolve step merges adjacent school + university buffers into
    one contiguous education zone — which is the real-world behavior.
    """
    # Drop rows without valid geometry
    before = len(gdf)
    gdf = gdf[gdf.geometry.notnull() & (~gdf.geometry.is_empty)].copy()
    no_geom = before - len(gdf)

    # Drop rows without a name (unnamed POIs are almost always OSM noise)
    before2 = len(gdf)
    gdf = gdf[gdf["name"].notna()].copy()
    no_name = before2 - len(gdf)

    print(f"[2/5] Attribute cleaning ...")
    print(f"       -> Dropped {no_geom} features with invalid geometry")
    print(f"       -> Dropped {no_name} features with no name")

    # Classify: check amenity first, then building
    def _categorize(row):
        for col in ("amenity", "building"):
            val = row.get(col)
            if val in CATEGORY_MAP:
                return CATEGORY_MAP[val]
        return "Other"

    gdf["category"] = gdf.apply(_categorize, axis=1)
    gdf = gdf[gdf["category"] != "Other"].copy()

    print(f"       -> {len(gdf)} named POIs after cleaning:")
    for cat, count in gdf["category"].value_counts().items():
        print(f"          {cat}: {count}")

    return gdf


# ─── Step 3: Buffer & Dissolve ──────────────────────────────────────────────
def buffer_and_dissolve(gdf):
    """
    Create metric buffers, then dissolve overlapping polygons per category.

    This is the core scalability fix: instead of deduplicating individual
    POIs by name, we let geometry handle it. Five duplicate OSM entries
    for "Đại học Bách Khoa" produce five overlapping 200m buffers that
    dissolve into ONE polygon. Works for 30 POIs or 30,000.
    """
    print(f"[3/5] Buffering ({BUFFER_M}m) & dissolving by category ...")

    # Project to metric CRS for accurate buffering
    gdf_proj = gdf.to_crs(PROJECTED_CRS)
    gdf_proj["geometry"] = gdf_proj.geometry.buffer(BUFFER_M)

    before = len(gdf_proj)

    # Dissolve: merge all overlapping buffers within the same category
    # into contiguous mega-zones. unary_union handles the geometry merge.
    dissolved = gdf_proj.dissolve(by="category").reset_index()

    # A single dissolve row may contain a MultiPolygon with disjoint parts.
    # Explode them so each contiguous zone is its own row.
    dissolved = dissolved.explode(index_parts=False).reset_index(drop=True)

    # Reproject back to WGS84
    dissolved = dissolved.to_crs(WGS84)

    print(f"       -> {before} individual buffers dissolved into "
          f"{len(dissolved)} contiguous zones:")
    for cat, count in dissolved["category"].value_counts().items():
        print(f"          {cat}: {count} zone(s)")

    return dissolved


# ─── Step 4: Save ────────────────────────────────────────────────────────────
def save_zones(zones, filepath):
    """Persist dissolved zones as GeoPackage for penalty calculation."""
    print(f"[4/5] Saving dissolved zones -> {filepath} ...")
    export = zones[["category", "geometry"]].copy()
    export.to_file(filepath, driver="GPKG")
    print(f"       -> {len(export)} zones saved")


# ─── Step 5: Visualize ──────────────────────────────────────────────────────
def plot_zones(zones, graph, filepath):
    """Overlay dissolved mega-zones on the road network."""
    print(f"[5/5] Plotting dissolved zones -> {filepath} ...")

    fig, ax = ox.plot_graph(
        graph,
        figsize=(14, 14),
        bgcolor="#1a1a2e",
        node_size=0,
        edge_color="#555555",
        edge_linewidth=0.8,
        show=False,
        close=False,
    )

    color_map = {
        "Education": "#e94560",    # red — schools, universities
        "Market": "#f5e642",       # yellow — marketplaces
        "Residential": "#0ea5e9",  # blue — apartments
    }

    legend_handles = []
    for cat, color in color_map.items():
        subset = zones[zones["category"] == cat]
        if subset.empty:
            continue
        subset.plot(
            ax=ax,
            color=color,
            alpha=0.3,
            edgecolor=color,
            linewidth=1.2,
        )
        legend_handles.append(
            mpatches.Patch(facecolor=color, alpha=0.3, edgecolor=color,
                           label=f"{cat} ({len(subset)} zone(s))")
        )

    if legend_handles:
        ax.legend(handles=legend_handles, loc="upper left", fontsize=10,
                  facecolor="#1a1a2e", edgecolor="white", labelcolor="white")

    fig.savefig(filepath, dpi=200, bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"       -> Saved.")


# ─── Main ────────────────────────────────────────────────────────────────────
def main():
    print("=" * 60)
    print("  Spatial POI Pipeline — Buffer & Dissolve")
    print("=" * 60)

    # Pipeline
    raw = fetch_pois(CENTER_POINT, RADIUS_M, POI_TAGS)
    cleaned = classify_and_clean(raw)
    zones = buffer_and_dissolve(cleaned)
    save_zones(zones, POI_GPKG_OUT)

    # Load graph and plot
    print(f"       Loading graph from {GRAPHML_PATH} ...")
    try:
        graph = ox.load_graphml(GRAPHML_PATH)
    except FileNotFoundError:
        print(f"ERROR: {GRAPHML_PATH} not found. Run generate_graph.py first.")
        sys.exit(1)

    plot_zones(zones, graph, PNG_OUT)

    # Summary
    print()
    print("=" * 60)
    print("  PIPELINE SUMMARY")
    print("-" * 60)
    print(f"  Raw OSM features   : {len(raw)}")
    print(f"  After cleaning     : {len(cleaned)}")
    print(f"  Dissolved zones    : {len(zones)}")
    for cat, count in zones["category"].value_counts().items():
        print(f"    {cat:20s}: {count} contiguous zone(s)")
    print(f"  Output GeoPackage  : {POI_GPKG_OUT}")
    print(f"  Output preview     : {PNG_OUT}")
    print("=" * 60)


if __name__ == "__main__":
    main()
