"""
llm_router.py — LLM-Aware Dynamic A* Routing
===============================================
Bridges LLM intelligence with the A* routing engine:

  LLM (brain)  →  Spatial Join (bridge)  →  A* (legs)

The LLM analyzes context ("Friday afternoon, students finishing class")
and outputs penalty scores per zone category. A spatial join maps those
penalties onto individual road edges, and A* routes around the hot zones.

Usage:
    python llm_router.py
"""

import sys
import os
import json
import math
import networkx as nx
import osmnx as ox
import geopandas as gpd
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches

# Fix Windows console encoding for Unicode output
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

# ─── Configuration ───────────────────────────────────────────────────────────
GRAPHML_PATH = "vnu_campus.graphml"
ZONES_PATH = "pois.gpkg"
PNG_OUT = "llm_aware_route.png"

ORIGIN_POINT = (10.8782, 106.8063)        # (lat, lng) — near UIT gate
DESTINATION_POINT = (10.8700, 106.8031)   # (lat, lng) — VNU-HCM center

EARTH_RADIUS_M = 6_371_000

# ─── Simulated LLM Output ───────────────────────────────────────────────────
LLM_CONTEXT = "Friday afternoon, university students in Di An are finishing classes for the weekend."

LLM_PENALTIES = json.loads("""{
    "Education":   5000,
    "Residential": 1000,
    "Market":      0
}""")


# ─── Step 1: Load Data ──────────────────────────────────────────────────────
def load_data():
    """Load the road graph and dissolved POI zones."""
    print(f"[1/5] Loading data ...")

    try:
        G = ox.load_graphml(GRAPHML_PATH)
    except FileNotFoundError:
        print(f"ERROR: {GRAPHML_PATH} not found. Run generate_graph.py first.")
        sys.exit(1)
    print(f"       Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")

    try:
        zones = gpd.read_file(ZONES_PATH)
    except Exception as exc:
        print(f"ERROR: Cannot load {ZONES_PATH} — {exc}")
        print("       Run fetch_pois.py first.")
        sys.exit(1)
    print(f"       Zones: {len(zones)} dissolved mega-zones from {ZONES_PATH}")

    return G, zones


# ─── Step 2: Spatial Join — Map Edge → Zone → Penalty ───────────────────────
def build_penalty_table(G, zones, penalties):
    """
    Spatial join between road edges and POI zones to build the penalty dict.

    For each edge that intersects a zone polygon, we assign the LLM penalty
    for that zone's category. If an edge crosses multiple zones, it gets
    the maximum penalty (worst congestion wins).

    Returns:
        dict mapping (u, v, key) -> penalty score
    """
    print(f"[2/5] Spatial join: edges × zones ...")

    # Convert graph edges to a GeoDataFrame
    # graph_to_gdfs returns (nodes_gdf, edges_gdf)
    _, edges_gdf = ox.graph_to_gdfs(G)
    print(f"       -> {len(edges_gdf)} edge geometries (LineStrings)")

    # edges_gdf index is (u, v, key) — preserve it
    edges_gdf = edges_gdf.reset_index()

    # Spatial join: find which edges intersect which zones
    # predicate="intersects" catches edges that cross or touch a zone boundary
    joined = gpd.sjoin(
        edges_gdf[["u", "v", "key", "geometry"]],
        zones[["category", "geometry"]],
        how="inner",
        predicate="intersects",
    )
    print(f"       -> {len(joined)} edge–zone intersections found")

    # Map each intersection to its LLM penalty
    joined["penalty"] = joined["category"].map(penalties).fillna(0)

    # Group by edge (u, v, key) and take the MAX penalty
    # (if an edge crosses Education + Residential, it gets the higher one)
    edge_penalties = (
        joined.groupby(["u", "v", "key"])["penalty"]
        .max()
        .to_dict()
    )

    # Count affected edges per category for reporting
    affected = joined.groupby("category")["u"].count()
    for cat, count in affected.items():
        score = penalties.get(cat, 0)
        print(f"       -> {cat}: {count} edges affected (penalty: +{score}m)")

    total = len(edge_penalties)
    clean = len(edges_gdf) - total
    print(f"       -> {total} penalized edges, {clean} penalty-free edges")

    return edge_penalties


# ─── Step 3: Heuristic & Weight Functions ────────────────────────────────────
def make_heuristic(G):
    """Return a Haversine heuristic closure over the graph."""
    def heuristic(u, v):
        lat1 = math.radians(G.nodes[u]["y"])
        lon1 = math.radians(G.nodes[u]["x"])
        lat2 = math.radians(G.nodes[v]["y"])
        lon2 = math.radians(G.nodes[v]["x"])
        dlat, dlon = lat2 - lat1, lon2 - lon1
        a = (math.sin(dlat / 2) ** 2
             + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2)
        return EARTH_RADIUS_M * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return heuristic


def make_weight_fn(dynamic_penalties):
    """
    Return a weight function closure that reads from dynamic_penalties.

    The penalty dict is keyed by (u, v, key). For a MultiDiGraph,
    edge_data is {key: attr_dict}. We iterate over parallel edges,
    add the penalty for each specific (u, v, key) triple, and return
    the minimum total cost.
    """
    def custom_weight(u, v, edge_data):
        min_cost = float("inf")
        for key, data in edge_data.items():
            length = float(data.get("length", 0))
            penalty = dynamic_penalties.get((u, v, key), 0)
            cost = length + penalty
            if cost < min_cost:
                min_cost = cost
        return min_cost
    return custom_weight


# ─── Step 4: Run A* ─────────────────────────────────────────────────────────
def run_routing(G, orig, dest, heuristic, weight_fn, label=""):
    """Run A* and return (route, cost)."""
    try:
        route = nx.astar_path(G, orig, dest,
                              heuristic=heuristic, weight=weight_fn)
    except nx.NetworkXNoPath:
        print(f"ERROR: No path found ({label}).")
        sys.exit(1)

    cost = sum(
        weight_fn(route[i], route[i + 1], G[route[i]][route[i + 1]])
        for i in range(len(route) - 1)
    )
    return route, cost


def route_physical_length(G, route):
    """Compute pure physical distance of a route (no penalties)."""
    total = 0
    for i in range(len(route) - 1):
        u, v = route[i], route[i + 1]
        total += min(
            float(data.get("length", 0))
            for data in G[u][v].values()
        )
    return total


# ─── Step 5: Visualize ──────────────────────────────────────────────────────
def plot_result(G, zones, baseline, detour, penalties, filepath):
    """Plot zones + baseline + LLM-aware route."""
    print(f"[5/5] Plotting -> {filepath} ...")

    fig, ax = ox.plot_graph(
        G, figsize=(14, 14), bgcolor="#1a1a2e",
        node_size=0, edge_color="#333333", edge_linewidth=0.8,
        show=False, close=False,
    )

    # Overlay dissolved zones with category colors
    color_map = {
        "Education": "#e94560",
        "Market": "#f5e642",
        "Residential": "#0ea5e9",
    }

    legend_handles = []
    for cat, color in color_map.items():
        subset = zones[zones["category"] == cat]
        if subset.empty:
            continue
        subset.plot(ax=ax, color=color, alpha=0.15, edgecolor=color,
                    linewidth=0.8)
        score = penalties.get(cat, 0)
        legend_handles.append(
            mpatches.Patch(facecolor=color, alpha=0.15, edgecolor=color,
                           label=f"{cat} (+{score}m)")
        )

    # Plot baseline route (thin cyan)
    xs_base = [G.nodes[n]["x"] for n in baseline]
    ys_base = [G.nodes[n]["y"] for n in baseline]
    ax.plot(xs_base, ys_base, color="cyan", linewidth=2, alpha=0.7,
            zorder=4, label="Baseline (shortest)")

    # Plot LLM-aware detour route (bold magenta)
    xs_det = [G.nodes[n]["x"] for n in detour]
    ys_det = [G.nodes[n]["y"] for n in detour]
    ax.plot(xs_det, ys_det, color="#ff00ff", linewidth=4, alpha=0.9,
            zorder=5, label="LLM-aware route")

    # Mark origin and destination
    ax.scatter([G.nodes[baseline[0]]["x"]], [G.nodes[baseline[0]]["y"]],
               c="lime", s=150, marker="o", zorder=6, edgecolors="white",
               linewidths=2, label="Origin")
    ax.scatter([G.nodes[baseline[-1]]["x"]], [G.nodes[baseline[-1]]["y"]],
               c="red", s=150, marker="*", zorder=6, edgecolors="white",
               linewidths=2, label="Destination")

    ax.legend(handles=legend_handles + ax.get_legend_handles_labels()[0],
              labels=[h.get_label() for h in legend_handles]
                     + ax.get_legend_handles_labels()[1],
              loc="upper left", fontsize=9,
              facecolor="#1a1a2e", edgecolor="white", labelcolor="white")

    fig.savefig(filepath, dpi=200, bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"       -> Saved.")


# ─── Main ────────────────────────────────────────────────────────────────────
def main():
    print("=" * 60)
    print("  LLM-Aware Dynamic A* Routing")
    print("=" * 60)
    print(f'  Context: "{LLM_CONTEXT}"')
    print(f"  LLM penalties: {json.dumps(LLM_PENALTIES)}")
    print()

    # 1. Load
    G, zones = load_data()

    # 2. Spatial join → penalty table
    dynamic_penalties = build_penalty_table(G, zones, LLM_PENALTIES)

    # 3. Snap origin / destination
    print(f"[3/5] Snapping origin & destination ...")
    orig = ox.nearest_nodes(G, X=ORIGIN_POINT[1], Y=ORIGIN_POINT[0])
    dest = ox.nearest_nodes(G, X=DESTINATION_POINT[1], Y=DESTINATION_POINT[0])
    print(f"       Origin      : {orig}")
    print(f"       Destination : {dest}")

    heuristic = make_heuristic(G)

    # 4a. Baseline A* (no penalties)
    print(f"[4/5] Running A* ...")
    weight_none = make_weight_fn({})
    baseline, baseline_cost = run_routing(
        G, orig, dest, heuristic, weight_none, label="baseline")
    base_dist = route_physical_length(G, baseline)
    print(f"       Baseline : {len(baseline)} nodes, ~{base_dist:.0f}m")

    # 4b. LLM-aware A* (with penalties)
    weight_llm = make_weight_fn(dynamic_penalties)
    detour, detour_cost = run_routing(
        G, orig, dest, heuristic, weight_llm, label="LLM-aware")
    detour_dist = route_physical_length(G, detour)
    print(f"       LLM-aware: {len(detour)} nodes, ~{detour_dist:.0f}m "
          f"(weighted cost: {detour_cost:.0f})")

    # 5. Visualize
    plot_result(G, zones, baseline, detour, LLM_PENALTIES, PNG_OUT)

    # Summary
    rerouted = baseline != detour
    delta_m = detour_dist - base_dist
    print()
    print("=" * 60)
    print("  ROUTING SUMMARY")
    print("-" * 60)
    print(f'  LLM context : "{LLM_CONTEXT}"')
    print(f"  Penalties   : {json.dumps(LLM_PENALTIES)}")
    print(f"  Baseline    : {len(baseline):>3} nodes | {base_dist:>7,.0f}m physical")
    print(f"  LLM-aware   : {len(detour):>3} nodes | {detour_dist:>7,.0f}m physical "
          f"| {detour_cost:>7,.0f}m weighted")
    print(f"  Detour delta: {'+' if delta_m >= 0 else ''}{delta_m:,.0f}m "
          f"({(detour_dist / base_dist - 1) * 100:+.1f}%)")
    print(f"  Rerouted    : {'YES — avoiding education zones' if rerouted else 'NO — same route'}")
    print("=" * 60)


if __name__ == "__main__":
    main()
