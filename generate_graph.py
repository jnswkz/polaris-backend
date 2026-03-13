"""
generate_graph.py — VNU-HCM Campus Road Network Generator
===========================================================
Fetches the drivable road network around Vietnam National University HCMC
(UIT campus area) from OpenStreetMap, visualizes it, and saves the graph
for downstream A* routing and dynamic weight updates.

Usage:
    python generate_graph.py
"""

import sys
import os
import osmnx as ox
import matplotlib.pyplot as plt

# Fix Windows console encoding for Unicode output
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

# ─── Configuration ───────────────────────────────────────────────────────────
CENTER_LAT = 10.8700          # VNU-HCM latitude
CENTER_LNG = 106.8031         # VNU-HCM longitude
RADIUS_M = 1500               # capture radius in meters
NETWORK_TYPE = "drive"         # drivable roads only

GRAPHML_OUT = "vnu_campus.graphml"
PNG_OUT = "map_preview.png"


def fetch_road_network(point, dist, network_type):
    """Download the road network graph from OpenStreetMap via Overpass API."""
    print(f"[1/3] Fetching '{network_type}' road network within {dist}m of {point} ...")
    try:
        graph = ox.graph_from_point(point, dist=dist, network_type=network_type)
    except ox._errors.InsufficientResponseError:
        print("ERROR: No drivable roads found for the given area. "
              "Try increasing RADIUS_M or changing NETWORK_TYPE.")
        sys.exit(1)
    except Exception as exc:
        # Covers Overpass API timeouts, connection errors, etc.
        print(f"ERROR: Failed to fetch graph from OSM — {exc}")
        print("Hint: The Overpass API may be overloaded. Wait a minute and retry.")
        sys.exit(1)

    node_count = graph.number_of_nodes()
    edge_count = graph.number_of_edges()
    print(f"       ✓ Graph loaded: {node_count} nodes, {edge_count} edges")
    return graph


def plot_and_save(graph, filepath):
    """Render the road network and save as a PNG image."""
    print(f"[2/3] Plotting graph → {filepath} ...")
    fig, ax = ox.plot_graph(
        graph,
        figsize=(14, 14),
        bgcolor="#1a1a2e",        # dark background for contrast
        node_color="#00d4ff",     # cyan nodes
        node_size=12,
        node_zorder=3,
        edge_color="#e94560",     # red-pink edges
        edge_linewidth=1.0,
        edge_alpha=0.8,
        show=False,               # don't pop up a window
        close=False,
    )
    fig.savefig(filepath, dpi=200, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"       ✓ Map preview saved to {filepath}")


def save_graphml(graph, filepath):
    """Persist the graph as GraphML for later loading."""
    print(f"[3/3] Saving graph → {filepath} ...")
    ox.save_graphml(graph, filepath)
    print(f"       ✓ GraphML saved to {filepath}")


def main():
    print("=" * 60)
    print("  VNU-HCM Road Network Generator")
    print("=" * 60)

    center = (CENTER_LAT, CENTER_LNG)

    graph = fetch_road_network(center, RADIUS_M, NETWORK_TYPE)
    plot_and_save(graph, PNG_OUT)
    save_graphml(graph, GRAPHML_OUT)

    print("-" * 60)
    print("Done. You can now load the graph with:")
    print(f'    G = ox.load_graphml("{GRAPHML_OUT}")')
    print("=" * 60)


if __name__ == "__main__":
    main()
