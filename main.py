"""
main.py — FastAPI Backend for Smart Routing Web App
=====================================================
Serves a Leaflet frontend and exposes a POST /api/route endpoint
that runs the Gemini + Distance-Decay A* routing pipeline.

Graph and POI epicenters are loaded ONCE at startup for performance.

Usage:
    uvicorn main:app --reload --port 8000
"""

import os
import ast
import math
import json
import time
import random
import sqlite3
import logging
from datetime import datetime
from contextlib import asynccontextmanager

import networkx as nx
import osmnx as ox
import geopandas as gpd
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import PromptTemplate

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from apscheduler.schedulers.asyncio import AsyncIOScheduler

# ─── Load .env ───────────────────────────────────────────────────────────────
load_dotenv()

logger = logging.getLogger("uvicorn.error")

# ─── Constants ───────────────────────────────────────────────────────────────
GRAPHML_PATH = "hcmc_full.graphml"
CENTER_POINT = (10.7769, 106.7009)
RADIUS_M = 20000
DECAY_RADIUS_M = 1000
EARTH_RADIUS_M = 6_371_000
PROJECTED_CRS = "EPSG:32648"

CATEGORY_TAGS = {
    "Education": {"amenity": ["university", "college"]},
    "Residential": {"building": ["apartments"]},
    "Market": {"amenity": ["marketplace"]},
}

# ─── SQLite DB Layer ─────────────────────────────────────────────────────────
DB_PATH = "traffic_state.db"


def init_db():
    """Create the current_penalties table if it doesn't exist."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS current_penalties (
            id INTEGER PRIMARY KEY,
            timestamp TEXT,
            context_log TEXT,
            edu_penalty INTEGER DEFAULT 0,
            res_penalty INTEGER DEFAULT 0,
            mkt_penalty INTEGER DEFAULT 0,
            avoid_roads TEXT DEFAULT '[]'
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO current_penalties (id, timestamp, context_log)
        VALUES (1, '', 'Waiting for first update...')
    """)
    conn.commit()
    conn.close()


def read_penalties() -> dict:
    """Read current penalty state from DB."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM current_penalties WHERE id = 1"
    ).fetchone()
    conn.close()
    if row is None:
        return {
            "timestamp": "", "context_log": "",
            "edu_penalty": 0, "res_penalty": 0, "mkt_penalty": 0,
            "avoid_roads": "[]",
        }
    return dict(row)


def write_penalties(timestamp: str, context_log: str,
                    edu: int, res: int, mkt: int,
                    avoid_roads: list[str]):
    """Update the single penalty row in the DB."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        UPDATE current_penalties
        SET timestamp = ?, context_log = ?,
            edu_penalty = ?, res_penalty = ?, mkt_penalty = ?,
            avoid_roads = ?
        WHERE id = 1
    """, (timestamp, context_log, edu, res, mkt, json.dumps(avoid_roads)))
    conn.commit()
    conn.close()

# ─── Global State (populated at startup) ─────────────────────────────────────
G = None              # NetworkX MultiDiGraph
epicenters = None     # {category: [Point in PROJECTED_CRS]}
edges_proj = None     # GeoDataFrame of edges in PROJECTED_CRS


# ─── Pydantic Models ────────────────────────────────────────────────────────
class TrafficPenalties(BaseModel):
    """Structured output schema for Gemini."""
    Education: int = Field(description="Penalty 0-10000 for Education zones")
    Residential: int = Field(description="Penalty 0-10000 for Residential zones")
    Market: int = Field(description="Penalty 0-10000 for Market zones")
    avoid_roads: list[str] = Field(
        default_factory=list,
        description="Specific road names to avoid due to incidents, accidents, "
                    "or closures mentioned in the context. Use exact road names."
    )


class LatLon(BaseModel):
    lat: float
    lon: float


class RouteRequest(BaseModel):
    origin: LatLon
    destination: LatLon


class RouteInfo(BaseModel):
    coords: list[list[float]]  # [[lon, lat], ...]
    distance_m: float


class RouteResponse(BaseModel):
    baseline: RouteInfo
    smart_route: RouteInfo
    penalties: dict[str, int]
    rerouted: bool
    epicenters: dict[str, list[list[float]]]  # {category: [[lon, lat], ...]}
    avoid_roads: list[str]  # road names avoided due to incidents
    context_log: str
    last_updated: str


# ─── LLM ─────────────────────────────────────────────────────────────────────
TRAFFIC_PROMPT = PromptTemplate.from_template(
    "You are an AI traffic analyzer for VNU-HCM campus in Di An, Vietnam. "
    "Analyze the following real-time context and assign penalty scores "
    "from 0 (clear roads, no congestion) to 10000 (extremely heavy traffic, "
    "gridlock) for each of the 3 zone types. Consider time of day, weather, "
    "events, and any other factors.\n\n"
    "If the context mentions specific road names with incidents, accidents, "
    "closures, or severe congestion, list those road names in avoid_roads. "
    "Use the exact road name only (e.g. 'Marie Curie', not 'đường Marie Curie').\n\n"
    "Context: {context}"
)


def get_gemini_penalties(context: str) -> tuple[dict[str, int], list[str]]:
    """Call Gemini for structured traffic penalties, with retry + mock fallback.
    Returns (category_penalties, avoid_roads)."""
    api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")

    if not api_key:
        logger.warning("No GOOGLE_API_KEY — using mock penalties")
        return {"Education": 7000, "Residential": 2000, "Market": 500}, []

    llm = ChatGoogleGenerativeAI(model="gemini-2.0-flash", temperature=0)
    structured_llm = llm.with_structured_output(TrafficPenalties)
    chain = TRAFFIC_PROMPT | structured_llm

    # Retry up to 3 times with exponential backoff for rate-limit (429) errors
    for attempt in range(3):
        try:
            result = chain.invoke({"context": context})
            penalties = {
                "Education": result.Education,
                "Residential": result.Residential,
                "Market": result.Market,
            }
            return penalties, result.avoid_roads
        except Exception as exc:
            if "429" in str(exc) and attempt < 2:
                wait = (attempt + 1) * 15  # 15s, 30s
                logger.warning(f"Rate limited (429), retrying in {wait}s ...")
                time.sleep(wait)
                continue
            raise


# ─── Background Crawler ──────────────────────────────────────────────────────
def update_traffic_data():
    """Generate synthetic Vietnamese traffic context and update DB via Gemini."""
    now = datetime.now()
    hour = now.hour
    weekday = now.strftime("%A")
    day_vn = {
        "Monday": "Thứ Hai", "Tuesday": "Thứ Ba", "Wednesday": "Thứ Tư",
        "Thursday": "Thứ Năm", "Friday": "Thứ Sáu",
        "Saturday": "Thứ Bảy", "Sunday": "Chủ Nhật",
    }.get(weekday, weekday)

    weather = random.choice([
        "trời nắng, tầm nhìn tốt",
        "mưa nhẹ, đường hơi trơn",
        "mưa lớn, ngập nhẹ một số đoạn",
        "trời râm mát, không mưa",
    ])

    events = []
    if 6 <= hour <= 8:
        events.append("giờ cao điểm sáng, sinh viên đến trường đông")
    if 11 <= hour <= 13:
        events.append("giờ nghỉ trưa, sinh viên di chuyển về KTX và quán ăn")
    if 16 <= hour <= 18:
        events.append("sinh viên tan học, đường Tạ Quang Bửu và Xa Lộ Hà Nội rất đông")
    if 18 <= hour <= 22:
        events.append("chợ đêm Làng Đại Học đang hoạt động, đường nội bộ đông")
    if hour >= 22 or hour < 5:
        events.append("khuya vắng, giao thông thưa thớt")
    if 5 <= hour < 6:
        events.append("sáng sớm, đường thoáng")

    # Random incidents (~20% chance)
    incidents = []
    if random.random() < 0.2:
        incident_road = random.choice([
            "Tạ Quang Bửu", "Xa Lộ Hà Nội", "Đặng Văn Bi",
            "Võ Văn Ngân", "Nguyễn Du",
        ])
        incident_type = random.choice([
            "tai nạn nhỏ", "xe hư chắn đường", "ngập nước",
        ])
        incidents.append(f"{incident_type} trên đường {incident_road}")

    parts = [
        f"Bây giờ là {hour}h {day_vn}.",
        f"Thời tiết: {weather}.",
    ]
    if events:
        parts.append(" ".join(events) + ".")
    if incidents:
        parts.append("Sự cố: " + "; ".join(incidents) + ".")
    parts.append("Khu vực: VNU-HCM, Dĩ An, Bình Dương.")

    context = " ".join(parts)
    logger.info(f"[Crawler] Generated context: {context}")

    # LLM disabled — using mock penalties for map testing
    penalties = {"Education": 5000, "Residential": 1000, "Market": 0}
    avoid_roads = []

    timestamp = now.strftime("%Y-%m-%d %H:%M:%S")
    write_penalties(
        timestamp, context,
        penalties.get("Education", 0),
        penalties.get("Residential", 0),
        penalties.get("Market", 0),
        avoid_roads,
    )
    logger.info(
        f"[Crawler] DB updated — Edu:{penalties.get('Education',0)} "
        f"Res:{penalties.get('Residential',0)} Mkt:{penalties.get('Market',0)} "
        f"Avoid:{avoid_roads}"
    )


# ─── POI Epicenters ─────────────────────────────────────────────────────────
def fetch_epicenters(center, dist):
    """Fetch POI centroids per category (projected CRS)."""
    result = {}
    for category, tags in CATEGORY_TAGS.items():
        try:
            gdf = ox.features_from_point(center, tags=tags, dist=dist)
        except Exception:
            gdf = gpd.GeoDataFrame()

        if gdf.empty:
            result[category] = []
            continue

        gdf = gdf[gdf.geometry.notnull() & (~gdf.geometry.is_empty)].copy()
        if "name" in gdf.columns:
            gdf = gdf[gdf["name"].notna()].copy()

        gdf_proj = gdf.to_crs(PROJECTED_CRS)
        result[category] = gdf_proj.geometry.centroid.tolist()
        logger.info(f"  {category}: {len(result[category])} epicenters")

    return result


# ─── Distance-Decay ─────────────────────────────────────────────────────────
def calculate_decay_penalty(edge_geom, epi_list, max_penalty, max_radius):
    """Linear decay: strongest at epicenter, zero at max_radius."""
    if not epi_list or max_penalty == 0:
        return 0.0
    worst = 0.0
    for ep in epi_list:
        d = edge_geom.distance(ep)
        if d < max_radius:
            worst = max(worst, max_penalty * (1 - d / max_radius))
    return worst


def build_decay_penalties(gemini_scores: dict, max_radius: float) -> dict:
    """Build {(u,v,key): penalty} using global edges_proj and epicenters."""
    penalties = {}
    for idx, row in edges_proj.iterrows():
        u, v, key = row["u"], row["v"], row["key"]
        total = 0.0
        for cat, max_p in gemini_scores.items():
            total += calculate_decay_penalty(
                row["geometry"], epicenters.get(cat, []), max_p, max_radius)
        if total > 0:
            penalties[(u, v, key)] = total
    return penalties


# ─── Road-Name Penalties ───────────────────────────────────────────────────
ROAD_PENALTY = 100_000  # very high to force A* away from named roads


def _edge_name_matches(edge_name, avoid_roads: list[str]) -> bool:
    """Check if an edge's name attribute matches any avoided road name."""
    if not edge_name or (isinstance(edge_name, float) and math.isnan(edge_name)):
        return False
    name_str = str(edge_name)
    # Handle Python list-format names like "['Đường số 18', 'Đường Số 18']"
    if name_str.startswith("["):
        try:
            names = ast.literal_eval(name_str)
        except (ValueError, SyntaxError):
            names = [name_str]
    else:
        names = [name_str]
    for name in names:
        name_lower = name.lower()
        for avoid in avoid_roads:
            if avoid.lower() in name_lower:
                return True
    return False


def build_road_penalties(avoid_roads: list[str]) -> dict:
    """Build {(u,v,key): penalty} for edges matching avoided road names."""
    if not avoid_roads:
        return {}
    penalties = {}
    matched_count = 0
    for idx, row in edges_proj.iterrows():
        if _edge_name_matches(row.get("name"), avoid_roads):
            u, v, key = row["u"], row["v"], row["key"]
            penalties[(u, v, key)] = ROAD_PENALTY
            matched_count += 1
    logger.info(f"  Road penalties: {matched_count} edges blocked for {avoid_roads}")
    return penalties


# ─── Heuristic & Weight ─────────────────────────────────────────────────────
def make_heuristic():
    """Haversine heuristic closure over global G."""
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
    """Weight function: length + decay penalty."""
    def custom_weight(u, v, edge_data):
        min_cost = float("inf")
        for key, data in edge_data.items():
            length = float(data.get("length", 0))
            cost = length + penalties.get((u, v, key), 0)
            if cost < min_cost:
                min_cost = cost
        return min_cost
    return custom_weight


def route_physical_length(route):
    """Pure physical distance (no penalties)."""
    return sum(
        min(float(d.get("length", 0)) for d in G[route[i]][route[i + 1]].values())
        for i in range(len(route) - 1)
    )


# Cached WGS84 epicenters for API responses (computed once at startup)
epicenters_wgs: dict[str, list[list[float]]] = {}


def _build_epicenters_wgs():
    """Convert projected epicenters to [[lon, lat], ...] for the frontend."""
    for cat, pts in epicenters.items():
        if not pts:
            epicenters_wgs[cat] = []
            continue
        gs = gpd.GeoSeries(pts, crs=PROJECTED_CRS).to_crs("EPSG:4326")
        epicenters_wgs[cat] = [[p.x, p.y] for p in gs]


def route_to_coords(route) -> list[list[float]]:
    """Convert node ID list to [[lon, lat], ...] using detailed edge geometries."""
    coords: list[list[float]] = []
    for u, v in zip(route[:-1], route[1:]):
        edge_data = G.get_edge_data(u, v)
        # MultiDiGraph: pick the first (key=0) edge
        data = edge_data[min(edge_data)]
        if "geometry" in data:
            segment = list(data["geometry"].coords)  # [(x,y), ...]
            # Ensure segment direction matches u→v
            u_xy = (G.nodes[u]["x"], G.nodes[u]["y"])
            if segment[0] != u_xy:
                segment = segment[::-1]
        else:
            segment = [
                (G.nodes[u]["x"], G.nodes[u]["y"]),
                (G.nodes[v]["x"], G.nodes[v]["y"]),
            ]
        # Skip first point of each segment after the first to avoid duplicates
        start = 1 if coords else 0
        for lon, lat in segment[start:]:
            coords.append([lon, lat])
    # Single-node path edge case
    if not coords and route:
        coords.append([G.nodes[route[0]]["x"], G.nodes[route[0]]["y"]])
    return coords


# ─── App Lifecycle ───────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Load graph and epicenters once at startup, start background crawler."""
    global G, epicenters, edges_proj

    logger.info("Initializing SQLite DB ...")
    init_db()

    logger.info("Loading road graph ...")
    G = ox.load_graphml(GRAPHML_PATH)
    logger.info(f"  Graph: {G.number_of_nodes()} nodes, {G.number_of_edges()} edges")

    logger.info("Fetching POI epicenters ...")
    epicenters = fetch_epicenters(CENTER_POINT, RADIUS_M)

    logger.info("Pre-computing projected edge geometries ...")
    _, edf = ox.graph_to_gdfs(G)
    edges_proj = edf.reset_index().to_crs(PROJECTED_CRS)
    logger.info(f"  {len(edges_proj)} edges ready")

    logger.info("Converting epicenters to WGS84 ...")
    _build_epicenters_wgs()
    total_epi = sum(len(v) for v in epicenters_wgs.values())
    logger.info(f"  {total_epi} epicenters ready for frontend")

    # Run initial traffic data update
    logger.info("Running initial traffic data crawl ...")
    update_traffic_data()

    # Start background scheduler (every 15 minutes)
    scheduler = AsyncIOScheduler()
    scheduler.add_job(update_traffic_data, "interval", minutes=15)
    scheduler.start()
    logger.info("Background crawler scheduled (every 15 min)")

    logger.info("Startup complete.")
    yield

    # Shutdown
    scheduler.shutdown(wait=False)
    logger.info("Scheduler shut down.")


# ─── FastAPI App ─────────────────────────────────────────────────────────────
app = FastAPI(title="TizuHCMC Smart Router", lifespan=lifespan)

# Serve static files (frontend)
os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def index():
    """Serve the frontend."""
    return FileResponse("static/index.html")


def _snap_to_edge_node(lat: float, lon: float):
    """Snap to the closer endpoint of the nearest edge.

    Better than nearest_nodes for long segments (e.g. 500m Nguyễn Du)
    where the nearest node may be far from the click point.
    """
    u, v, _key = ox.nearest_edges(G, X=lon, Y=lat)
    du = (G.nodes[u]["y"] - lat) ** 2 + (G.nodes[u]["x"] - lon) ** 2
    dv = (G.nodes[v]["y"] - lat) ** 2 + (G.nodes[v]["x"] - lon) ** 2
    return u if du <= dv else v


@app.get("/api/status")
async def get_status():
    """Return current traffic state from DB for the frontend dashboard."""
    state = read_penalties()
    return {
        "timestamp": state["timestamp"],
        "context_log": state["context_log"],
        "penalties": {
            "Education": state["edu_penalty"],
            "Residential": state["res_penalty"],
            "Market": state["mkt_penalty"],
        },
        "avoid_roads": json.loads(state["avoid_roads"]),
    }


@app.post("/api/route", response_model=RouteResponse)
async def compute_route(req: RouteRequest):
    """
    Full pipeline: DB Penalties → Decay Penalties → A* → GeoJSON coords.
    """
    # 1. Read penalties from DB (set by background crawler)
    state = read_penalties()
    penalties = {
        "Education": state["edu_penalty"],
        "Residential": state["res_penalty"],
        "Market": state["mkt_penalty"],
    }
    avoid_roads = json.loads(state["avoid_roads"])
    context_log = state["context_log"]
    last_updated = state["timestamp"]

    # 2. Build decay penalties + road-name penalties
    dynamic_penalties = build_decay_penalties(penalties, DECAY_RADIUS_M)
    road_penalties = build_road_penalties(avoid_roads)
    dynamic_penalties.update(road_penalties)  # road penalties override (much higher)

    # 3. Snap to nearest edge, then pick the closer endpoint
    #    (nearest_nodes can land far away on long segments like Nguyễn Du)
    orig = _snap_to_edge_node(req.origin.lat, req.origin.lon)
    dest = _snap_to_edge_node(req.destination.lat, req.destination.lon)

    if orig == dest:
        raise HTTPException(400, "Origin and destination snap to the same node. "
                            "Pick points further apart.")

    heuristic = make_heuristic()

    # 4a. Baseline (no penalties)
    try:
        baseline_route = nx.astar_path(G, orig, dest,
                                       heuristic=heuristic,
                                       weight=make_weight_fn({}))
    except nx.NetworkXNoPath:
        raise HTTPException(404, "No path exists between the selected points.")

    # 4b. Smart route (with decay penalties)
    try:
        smart_route = nx.astar_path(G, orig, dest,
                                    heuristic=heuristic,
                                    weight=make_weight_fn(dynamic_penalties))
    except nx.NetworkXNoPath:
        smart_route = baseline_route

    base_dist = route_physical_length(baseline_route)
    smart_dist = route_physical_length(smart_route)

    # Visual bridges: anchor polylines to exact user click points
    origin_pt = [float(req.origin.lon), float(req.origin.lat)]
    dest_pt = [float(req.destination.lon), float(req.destination.lat)]

    base_coords = route_to_coords(baseline_route)
    base_coords.insert(0, origin_pt)
    base_coords.append(dest_pt)

    smart_coords = route_to_coords(smart_route)
    smart_coords.insert(0, origin_pt)
    smart_coords.append(dest_pt)

    return RouteResponse(
        baseline=RouteInfo(
            coords=base_coords,
            distance_m=round(base_dist, 1),
        ),
        smart_route=RouteInfo(
            coords=smart_coords,
            distance_m=round(smart_dist, 1),
        ),
        penalties=penalties,
        rerouted=baseline_route != smart_route,
        epicenters=epicenters_wgs,
        avoid_roads=avoid_roads,
        context_log=context_log,
        last_updated=last_updated,
    )
