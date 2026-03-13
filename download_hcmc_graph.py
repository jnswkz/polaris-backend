"""
download_hcmc_graph.py — One-time script to download the HCMC road network.

Downloads the full driveable road network for Ho Chi Minh City via osmnx
and saves it as a GraphML file for the routing backend.

Usage:
    python download_hcmc_graph.py
"""

import osmnx as ox

print("Downloading Ho Chi Minh City road network (this may take several minutes)...")
G = ox.graph_from_place("Ho Chi Minh City, Vietnam", network_type="drive")
print(f"Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")

ox.save_graphml(G, "hcmc_full.graphml")
print("Saved to hcmc_full.graphml")
