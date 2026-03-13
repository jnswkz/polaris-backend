"""
custom_astar.py — Custom A* Pathfinding on VNU-HCM Road Network
=================================================================
Runs a fully customizable A* search on the saved GraphML road network,
then validates dynamic rerouting by simulating a roadblock at the
midpoint of the baseline route.

Usage:
    python custom_astar.py
"""

import sys
import os
import math
import networkx as nx
import osmnx as ox
import matplotlib.pyplot as plt

# Fix Windows console encoding for Unicode output
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

# ─── Configuration ───────────────────────────────────────────────────────────
GRAPHML_PATH = "vnu_campus.graphml"
ASTAR_PNG = "astar_preview.png"
DETOUR_PNG = "detour_test.png"

# Origin: near UIT main gate | Destination: VNU-HCM center
ORIGIN_POINT = (10.8782, 106.8063)        # (lat, lng)
DESTINATION_POINT = (10.8700, 106.8031)   # (lat, lng)

EARTH_RADIUS_M = 6_371_000  # mean Earth radius in meters

# ─── Dynamic Penalty Table ───────────────────────────────────────────────────
# Keyed by node ID. Any node present here adds its penalty value to every
# edge that touches it. Populated at runtime for the detour test;
# Phase 2 (POI) and Phase 3 (LLM/RAG) will write into this same dict.
penalty_table = {}


# ─── Haversine Heuristic ────────────────────────────────────────────────────
def heuristic(u, v):
    """
    Admissible A* heuristic: Haversine (great-circle) distance in meters.

    Uses node attributes 'y' (latitude) and 'x' (longitude) that OSMnx
    stores on every node when loading from GraphML.

    The Haversine distance is always <= true road distance, so the
    heuristic never overestimates and A* remains optimal.
    """
    lat1, lon1 = math.radians(G.nodes[u]["y"]), math.radians(G.nodes[u]["x"])
    lat2, lon2 = math.radians(G.nodes[v]["y"]), math.radians(G.nodes[v]["x"])

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return EARTH_RADIUS_M * c


# ─── Custom Weight Function ─────────────────────────────────────────────────
def custom_weight(u, v, edge_data):
    """
    Compute the traversal cost of an edge for A*.

    IMPORTANT: OSMnx graphs are MultiDiGraphs — edge_data is a dict of
    {edge_key: attr_dict}, NOT a single edge's attributes. We iterate
    over all parallel edges and return the minimum cost.

    Cost = physical length + node penalty

    If either endpoint (u or v) appears in penalty_table, its penalty is
    added to the base cost. This makes the node "expensive to visit",
    effectively simulating roadblocks, congestion, or POI-based penalties.
    """
    # Look up node-level penalties for both endpoints
    node_penalty = penalty_table.get(u, 0) + penalty_table.get(v, 0)

    min_cost = float("inf")
    for _key, data in edge_data.items():
        length = data.get("length", 0)
        cost = float(length) + node_penalty
        if cost < min_cost:
            min_cost = cost

    return min_cost


# ─── Helpers ─────────────────────────────────────────────────────────────────
def compute_route_cost(route):
    """Sum the custom_weight along a route's edges."""
    return sum(
        custom_weight(route[i], route[i + 1], G[route[i]][route[i + 1]])
        for i in range(len(route) - 1)
    )


def run_astar(orig, dest, label="A*"):
    """Run A* and return the route, or exit on failure."""
    try:
        route = nx.astar_path(G, orig, dest,
                              heuristic=heuristic, weight=custom_weight)
    except nx.NetworkXNoPath:
        print(f"ERROR: No path found ({label}). Network may be disconnected.")
        sys.exit(1)
    return route


# ─── Main ────────────────────────────────────────────────────────────────────
def main():
    global G  # heuristic() reads node coords from the graph

    print("=" * 60)
    print("  A* Pathfinding + Detour Test — VNU-HCM Road Network")
    print("=" * 60)

    # 1. Load graph
    print(f"[1/6] Loading graph from {GRAPHML_PATH} ...")
    try:
        G = ox.load_graphml(GRAPHML_PATH)
    except FileNotFoundError:
        print(f"ERROR: {GRAPHML_PATH} not found. Run generate_graph.py first.")
        sys.exit(1)
    print(f"       -> {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")

    # 2. Snap origin / destination to nearest graph nodes
    print("[2/6] Snapping origin & destination to nearest nodes ...")
    orig_node = ox.nearest_nodes(G, X=ORIGIN_POINT[1], Y=ORIGIN_POINT[0])
    dest_node = ox.nearest_nodes(G, X=DESTINATION_POINT[1], Y=DESTINATION_POINT[0])
    print(f"       Origin      : {orig_node}  "
          f"({G.nodes[orig_node]['y']:.5f}, {G.nodes[orig_node]['x']:.5f})")
    print(f"       Destination : {dest_node}  "
          f"({G.nodes[dest_node]['y']:.5f}, {G.nodes[dest_node]['x']:.5f})")

    # ── PHASE 1: Baseline A* (no penalties) ──────────────────────────────
    print("[3/6] Running baseline A* search (no penalties) ...")
    penalty_table.clear()
    baseline_route = run_astar(orig_node, dest_node, label="baseline")
    baseline_cost = compute_route_cost(baseline_route)
    print(f"       -> Baseline route: {len(baseline_route)} nodes, ~{baseline_cost:.0f}m")

    # Dijkstra sanity check
    dijkstra_route = nx.shortest_path(G, orig_node, dest_node, weight="length")
    match = "MATCH" if baseline_route == dijkstra_route else "MISMATCH"
    print(f"       -> Dijkstra check: [{match}]")

    # Save baseline preview
    print(f"[4/6] Saving baseline route -> {ASTAR_PNG} ...")
    fig, ax = ox.plot_graph_route(
        G, baseline_route,
        figsize=(14, 14),
        bgcolor="#1a1a2e",
        node_size=8, node_color="#444444", node_zorder=2,
        edge_color="#333333", edge_linewidth=0.8,
        route_color="cyan", route_linewidth=3, route_alpha=0.9,
        orig_dest_size=120,
        show=False, close=False,
    )
    fig.savefig(ASTAR_PNG, dpi=200, bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"       -> Saved.")

    # ── PHASE 2: Detour Test (simulated roadblock) ───────────────────────
    blocked_node = baseline_route[len(baseline_route) // 2]
    blocked_coords = (G.nodes[blocked_node]["y"], G.nodes[blocked_node]["x"])
    print(f"[5/6] Simulating roadblock at node: {blocked_node}  "
          f"({blocked_coords[0]:.5f}, {blocked_coords[1]:.5f})")

    # Inject massive penalty — any edge touching this node becomes ~100km
    penalty_table[blocked_node] = 100_000
    print(f"       -> penalty_table = {{{blocked_node}: {penalty_table[blocked_node]}}}")

    detour_route = run_astar(orig_node, dest_node, label="detour")
    detour_cost = compute_route_cost(detour_route)

    # Check that the detour actually avoids the blocked node
    avoided = blocked_node not in detour_route
    print(f"       -> Detour route : {len(detour_route)} nodes, ~{detour_cost:.0f}m")
    print(f"       -> Blocked node avoided: {avoided}")
    print(f"       -> Cost delta   : +{detour_cost - baseline_cost:.0f}m "
          f"({(detour_cost / baseline_cost - 1) * 100:+.1f}%)")

    # ── PHASE 3: Plot both routes side-by-side ───────────────────────────
    print(f"[6/6] Plotting baseline (cyan) + detour (red) -> {DETOUR_PNG} ...")
    fig, ax = ox.plot_graph_routes(
        G,
        routes=[baseline_route, detour_route],
        route_colors=["cyan", "red"],
        route_linewidths=[2, 4],
        figsize=(14, 14),
        bgcolor="#1a1a2e",
        node_size=8, node_color="#444444", node_zorder=2,
        edge_color="#333333", edge_linewidth=0.8,
        orig_dest_size=120,
        show=False, close=False,
    )

    # Mark the blocked node with a prominent marker
    bx, by = G.nodes[blocked_node]["x"], G.nodes[blocked_node]["y"]
    ax.scatter([bx], [by], c="yellow", s=200, marker="X",
               zorder=5, edgecolors="black", linewidths=1.5,
               label=f"Roadblock ({blocked_node})")
    ax.legend(loc="upper left", fontsize=10, facecolor="#1a1a2e",
              edgecolor="white", labelcolor="white")

    fig.savefig(DETOUR_PNG, dpi=200, bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"       -> Saved.")

    # ── Summary ──────────────────────────────────────────────────────────
    print()
    print("=" * 60)
    print("  DETOUR TEST SUMMARY")
    print("-" * 60)
    print(f"  Baseline : {len(baseline_route):>3} nodes | ~{baseline_cost:,.0f}m")
    print(f"  Detour   : {len(detour_route):>3} nodes | ~{detour_cost:,.0f}m")
    print(f"  Overhead : +{detour_cost - baseline_cost:,.0f}m "
          f"({(detour_cost / baseline_cost - 1) * 100:+.1f}%)")
    print(f"  Blocked node avoided: {avoided}")
    print("-" * 60)
    print("  Dynamic rerouting: VALIDATED" if avoided
          else "  WARNING: Detour still passes through blocked node!")
    print("=" * 60)


if __name__ == "__main__":
    main()
