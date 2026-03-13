"""
gemini_decay_router.py — Gemini LLM + Distance-Decay A* Routing
=================================================================
Full pipeline: Real Gemini LLM → Distance-Decay Penalties → A* Routing

Instead of flat "inside/outside zone" penalties, this uses a linear
distance-decay function: penalty is strongest at the POI epicenter
and fades to zero at max_radius. Combined with real Gemini structured
output for context-aware penalty scoring.

Usage:
    export GOOGLE_API_KEY="your-key-here"
    python gemini_decay_router.py
"""

import sys
import os
import math
import json
import networkx as nx
import osmnx as ox
import geopandas as gpd
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from shapely.geometry import Point
from pydantic import BaseModel, Field

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import PromptTemplate
from dotenv import load_dotenv

# Load .env file (picks up GOOGLE_API_KEY)
load_dotenv()

# Fix Windows console encoding for Unicode output
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

# ─── Configuration ───────────────────────────────────────────────────────────
GRAPHML_PATH = "vnu_campus.graphml"
PNG_OUT = "gemini_decay_route.png"

CENTER_POINT = (10.8700, 106.8031)
RADIUS_M = 1500
DECAY_RADIUS_M = 300  # penalty drops to 0 beyond this distance from epicenter

ORIGIN_POINT = (10.8782, 106.8063)
DESTINATION_POINT = (10.8700, 106.8031)

EARTH_RADIUS_M = 6_371_000
PROJECTED_CRS = "EPSG:32648"
WGS84 = "EPSG:4326"

# OSM tags per category — used to fetch epicenters
CATEGORY_TAGS = {
    "Education": {"amenity": ["university", "college"]},
    "Residential": {"building": ["apartments"]},
    "Market": {"amenity": ["marketplace"]},
}

# Test context for the LLM
LLM_CONTEXT = (
    "Bây giờ là 15h00 chiều Thứ Sáu. Trời đang mưa. "
    "Sinh viên UIT đang trú mưa ở trường rất đông, "
    "KTX bắt đầu lác đác sinh viên về, "
    "chợ đêm ế ẩm không ai ra đường."
)


# ─── Step 1: Gemini Structured Output ───────────────────────────────────────
class TrafficPenalties(BaseModel):
    """Penalty scores from an LLM traffic analysis."""
    Education: int = Field(
        description="Penalty for Education zones (0=clear, 10000=gridlock)")
    Residential: int = Field(
        description="Penalty for Residential zones (0=clear, 10000=gridlock)")
    Market: int = Field(
        description="Penalty for Market zones (0=clear, 10000=gridlock)")


TRAFFIC_PROMPT = PromptTemplate.from_template(
    "You are an AI traffic analyzer for VNU-HCM campus in Di An, Vietnam. "
    "Analyze the following real-time context and assign penalty scores "
    "from 0 (clear roads, no congestion) to 10000 (extremely heavy traffic, "
    "gridlock) for each of the 3 zone types. Consider time of day, weather, "
    "events, and any other factors.\n\n"
    "Context: {context}"
)


def get_gemini_penalties(context):
    """
    Call Gemini via LangChain with structured output.
    Falls back to mock penalties if GOOGLE_API_KEY is not set.
    """
    print(f"[1/6] Calling Gemini LLM ...")
    print(f'       Context: "{context}"')

    api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")

    if not api_key:
        print("       -> GOOGLE_API_KEY not set — using mock LLM response")
        penalties = {"Education": 7000, "Residential": 2000, "Market": 500}
    else:
        llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash", temperature=0)
        structured_llm = llm.with_structured_output(TrafficPenalties)
        chain = TRAFFIC_PROMPT | structured_llm
        result = chain.invoke({"context": context})
        penalties = {
            "Education": result.Education,
            "Residential": result.Residential,
            "Market": result.Market,
        }

    print(f"       -> {'Gemini' if api_key else 'Mock'} response:")
    for cat, score in penalties.items():
        bar = "#" * (score // 200)
        print(f"          {cat:15s}: {score:>5}  {bar}")

    return penalties


# ─── Step 2: Fetch POI Epicenters ───────────────────────────────────────────
def fetch_epicenters(center, dist):
    """Fetch POIs and extract their centroids as epicenters per category."""
    print(f"[2/6] Fetching POI epicenters ...")

    epicenters = {}  # category -> list of Point objects in PROJECTED_CRS

    for category, tags in CATEGORY_TAGS.items():
        try:
            gdf = ox.features_from_point(center, tags=tags, dist=dist)
        except Exception:
            gdf = gpd.GeoDataFrame()

        if gdf.empty:
            epicenters[category] = []
            print(f"       -> {category}: 0 epicenters")
            continue

        # Drop invalid geometries and unnamed POIs (noise)
        gdf = gdf[gdf.geometry.notnull() & (~gdf.geometry.is_empty)].copy()
        if "name" in gdf.columns:
            gdf = gdf[gdf["name"].notna()].copy()

        # Project to metric CRS for accurate centroid + distance calculations
        gdf_proj = gdf.to_crs(PROJECTED_CRS)
        centroids = gdf_proj.geometry.centroid.tolist()
        epicenters[category] = centroids
        print(f"       -> {category}: {len(centroids)} epicenters")

    return epicenters


# ─── Step 3: Distance-Decay Penalty Function ────────────────────────────────
def calculate_decay_penalty(edge_geom, epicenters, max_penalty, max_radius):
    """
    Linear distance-decay penalty for a single edge geometry.

    For each epicenter, compute the minimum distance from the edge to
    that epicenter. If within max_radius, apply linear decay:

        penalty = max_penalty * (1 - dist / max_radius)

    Returns the maximum penalty across all epicenters in the category
    (the worst congestion source dominates).
    """
    if not epicenters or max_penalty == 0:
        return 0.0

    worst_penalty = 0.0
    for epicenter in epicenters:
        dist = edge_geom.distance(epicenter)
        if dist < max_radius:
            penalty = max_penalty * (1 - dist / max_radius)
            worst_penalty = max(worst_penalty, penalty)

    return worst_penalty


def build_decay_penalties(G, epicenters, gemini_scores, max_radius):
    """
    Build the full dynamic_penalties dict using distance-decay.

    For every edge in the graph, compute the sum of decay penalties
    across all categories (Education + Residential + Market).
    """
    print(f"[3/6] Computing distance-decay penalties (radius={max_radius}m) ...")

    # Convert edges to GeoDataFrame in projected CRS
    _, edges_gdf = ox.graph_to_gdfs(G)
    edges_gdf = edges_gdf.reset_index()
    edges_proj = edges_gdf.to_crs(PROJECTED_CRS)
    print(f"       -> {len(edges_proj)} edges to process")

    dynamic_penalties = {}
    stats = {cat: 0 for cat in CATEGORY_TAGS}

    for idx, row in edges_proj.iterrows():
        u, v, key = row["u"], row["v"], row["key"]
        edge_geom = row["geometry"]
        total_penalty = 0.0

        for category, max_penalty in gemini_scores.items():
            cat_epicenters = epicenters.get(category, [])
            p = calculate_decay_penalty(
                edge_geom, cat_epicenters, max_penalty, max_radius)
            if p > 0:
                stats[category] += 1
            total_penalty += p

        if total_penalty > 0:
            dynamic_penalties[(u, v, key)] = total_penalty

    for cat, count in stats.items():
        print(f"       -> {cat}: {count} edges with non-zero penalty")
    print(f"       -> {len(dynamic_penalties)} total penalized edges")

    return dynamic_penalties


# ─── Step 4: Heuristic & Weight ─────────────────────────────────────────────
def make_heuristic(G):
    """Haversine heuristic closure."""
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


def make_weight_fn(penalties):
    """Weight function closure: length + decay penalty."""
    def custom_weight(u, v, edge_data):
        min_cost = float("inf")
        for key, data in edge_data.items():
            length = float(data.get("length", 0))
            penalty = penalties.get((u, v, key), 0)
            cost = length + penalty
            if cost < min_cost:
                min_cost = cost
        return min_cost
    return custom_weight


def route_physical_length(G, route):
    """Pure physical distance of a route (no penalties)."""
    return sum(
        min(float(d.get("length", 0)) for d in G[route[i]][route[i + 1]].values())
        for i in range(len(route) - 1)
    )


# ─── Step 5: Routing ────────────────────────────────────────────────────────
def run_routing(G, orig, dest, heuristic, weight_fn, label=""):
    """Run A* and return (route, weighted_cost)."""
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


# ─── Step 6: Visualization ──────────────────────────────────────────────────
def plot_result(G, epicenters_wgs, baseline, detour, gemini_scores, filepath):
    """Plot road network + epicenters + both routes."""
    print(f"[6/6] Plotting -> {filepath} ...")

    fig, ax = ox.plot_graph(
        G, figsize=(14, 14), bgcolor="#1a1a2e",
        node_size=0, edge_color="#333333", edge_linewidth=0.8,
        show=False, close=False,
    )

    # Epicenter colors and sizes
    epi_style = {
        "Education":   {"c": "#e94560", "marker": "^", "label": "Education POI"},
        "Residential": {"c": "#0ea5e9", "marker": "s", "label": "Residential POI"},
        "Market":      {"c": "#f5e642", "marker": "D", "label": "Market POI"},
    }

    legend_handles = []
    for cat, points in epicenters_wgs.items():
        if not points:
            continue
        style = epi_style[cat]
        xs = [p.x for p in points]
        ys = [p.y for p in points]
        ax.scatter(xs, ys, c=style["c"], marker=style["marker"],
                   s=80, zorder=5, edgecolors="white", linewidths=0.8)
        score = gemini_scores.get(cat, 0)
        legend_handles.append(
            plt.Line2D([0], [0], marker=style["marker"], color="w",
                       markerfacecolor=style["c"], markersize=8,
                       label=f'{style["label"]} (+{score})')
        )

    # Baseline route (thin cyan)
    xs_b = [G.nodes[n]["x"] for n in baseline]
    ys_b = [G.nodes[n]["y"] for n in baseline]
    base_line, = ax.plot(xs_b, ys_b, color="cyan", linewidth=2, alpha=0.6,
                         zorder=6, label="Baseline (shortest)")

    # Gemini + decay route (bold magenta)
    xs_d = [G.nodes[n]["x"] for n in detour]
    ys_d = [G.nodes[n]["y"] for n in detour]
    det_line, = ax.plot(xs_d, ys_d, color="#ff00ff", linewidth=4, alpha=0.9,
                        zorder=7, label="Gemini + Decay route")

    # Origin / Destination markers
    orig_dot = ax.scatter(
        [G.nodes[baseline[0]]["x"]], [G.nodes[baseline[0]]["y"]],
        c="lime", s=150, marker="o", zorder=8,
        edgecolors="white", linewidths=2, label="Origin")
    dest_dot = ax.scatter(
        [G.nodes[baseline[-1]]["x"]], [G.nodes[baseline[-1]]["y"]],
        c="red", s=150, marker="*", zorder=8,
        edgecolors="white", linewidths=2, label="Destination")

    all_handles = legend_handles + [base_line, det_line, orig_dot, dest_dot]
    ax.legend(handles=all_handles, loc="upper left", fontsize=9,
              facecolor="#1a1a2e", edgecolor="white", labelcolor="white")

    fig.savefig(filepath, dpi=200, bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"       -> Saved.")


# ─── Main ────────────────────────────────────────────────────────────────────
def main():
    print("=" * 60)
    print("  Gemini + Distance-Decay A* Router")
    print("=" * 60)

    # 1. Gemini LLM
    gemini_scores = get_gemini_penalties(LLM_CONTEXT)

    # 2. Fetch epicenters
    epicenters = fetch_epicenters(CENTER_POINT, RADIUS_M)

    # 3. Load graph and build decay penalties
    print(f"[3/6] Loading graph ...")
    try:
        G = ox.load_graphml(GRAPHML_PATH)
    except FileNotFoundError:
        print(f"ERROR: {GRAPHML_PATH} not found. Run generate_graph.py first.")
        sys.exit(1)
    print(f"       -> {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")

    dynamic_penalties = build_decay_penalties(
        G, epicenters, gemini_scores, DECAY_RADIUS_M)

    # 4. Snap origin / destination
    print(f"[4/6] Snapping origin & destination ...")
    orig = ox.nearest_nodes(G, X=ORIGIN_POINT[1], Y=ORIGIN_POINT[0])
    dest = ox.nearest_nodes(G, X=DESTINATION_POINT[1], Y=DESTINATION_POINT[0])
    print(f"       Origin      : {orig}")
    print(f"       Destination : {dest}")

    heuristic = make_heuristic(G)

    # 5. Run both routes
    print(f"[5/6] Running A* ...")
    weight_none = make_weight_fn({})
    baseline, _ = run_routing(G, orig, dest, heuristic, weight_none, "baseline")
    base_dist = route_physical_length(G, baseline)
    print(f"       Baseline      : {len(baseline)} nodes, ~{base_dist:.0f}m")

    weight_decay = make_weight_fn(dynamic_penalties)
    detour, detour_cost = run_routing(
        G, orig, dest, heuristic, weight_decay, "decay")
    detour_dist = route_physical_length(G, detour)
    print(f"       Gemini+Decay  : {len(detour)} nodes, ~{detour_dist:.0f}m "
          f"(weighted: {detour_cost:.0f})")

    # 6. Visualize — convert epicenters back to WGS84 for plotting
    epicenters_wgs = {}
    for cat, pts in epicenters.items():
        if not pts:
            epicenters_wgs[cat] = []
            continue
        gs = gpd.GeoSeries(pts, crs=PROJECTED_CRS).to_crs(WGS84)
        epicenters_wgs[cat] = gs.tolist()

    plot_result(G, epicenters_wgs, baseline, detour, gemini_scores, PNG_OUT)

    # Summary
    rerouted = baseline != detour
    delta = detour_dist - base_dist
    print()
    print("=" * 60)
    print("  ROUTING SUMMARY")
    print("-" * 60)
    print(f"  LLM context  : \"{LLM_CONTEXT}\"")
    print(f"  Gemini scores: {json.dumps(gemini_scores, ensure_ascii=False)}")
    print(f"  Decay radius : {DECAY_RADIUS_M}m")
    print(f"  Baseline     : {len(baseline):>3} nodes | {base_dist:>7,.0f}m")
    print(f"  Gemini+Decay : {len(detour):>3} nodes | {detour_dist:>7,.0f}m "
          f"| weighted {detour_cost:>7,.0f}")
    print(f"  Detour delta : {'+' if delta >= 0 else ''}{delta:,.0f}m "
          f"({(detour_dist / base_dist - 1) * 100:+.1f}%)")
    print(f"  Rerouted     : {'YES' if rerouted else 'NO'}")
    print("=" * 60)


if __name__ == "__main__":
    main()
