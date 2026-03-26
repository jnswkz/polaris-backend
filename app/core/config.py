import logging
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("uvicorn.error")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _default_enriched_response(app_env: str) -> bool:
    return app_env in {"dev", "local", "staging", "test"}


APP_ENV = os.getenv("APP_ENV", "local").strip().lower()

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
    "user": os.getenv("DB_USER", "tizu_admin"),
    "password": os.getenv("DB_PASSWORD", "secret_password"),
    "dbname": os.getenv("DB_NAME", "hcmc_routing"),
}

OWM_API_KEY = os.getenv("OWM_API_KEY", "")
OWM_URL = "https://api.openweathermap.org/data/2.5/weather"
WEATHER_CACHE_MINUTES = int(os.getenv("WEATHER_CACHE_MINUTES", "5"))
ROUTING_SEGMENT_LENGTH_M = float(os.getenv("ROUTING_SEGMENT_LENGTH_M", "100"))
WEATHER_HTTP_TIMEOUT_SECONDS = float(os.getenv("WEATHER_HTTP_TIMEOUT_SECONDS", "10"))
WEATHER_MAX_RETRIES = int(os.getenv("WEATHER_MAX_RETRIES", "2"))
WEATHER_RETRY_BACKOFF_SECONDS = float(os.getenv("WEATHER_RETRY_BACKOFF_SECONDS", "0.4"))

ROUTING_USE_ZONE_ID = env_bool("ROUTING_USE_ZONE_ID", False)
ROUTE_ENRICHED_RESPONSE = env_bool(
    "ROUTE_ENRICHED_RESPONSE",
    _default_enriched_response(APP_ENV),
)
DB_ASYNC_ENABLED = env_bool("DB_ASYNC_ENABLED", False)
ROUTING_ZONE_COVERAGE_THRESHOLD = float(
    os.getenv("ROUTING_ZONE_COVERAGE_THRESHOLD", "0.98")
)

HCMC_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
HCMC_CENTER = (10.7769, 106.7009)
HCMC_RADIUS_M = 20_000

WEATHER_MULTIPLIERS = {
    "Thunderstorm": 2.5,
    "Rain": 2.5,
    "Drizzle": 1.5,
    "Snow": 2.0,
    "Clear": 1.0,
    "Clouds": 1.0,
}

PENALTY_MODEL_VERSION = "midpoint-v1"
ROUTING_GRAPH_VERSION = f"segmented-v1-{int(ROUTING_SEGMENT_LENGTH_M)}m"

PENALTY_COLS = [
    "penalty_edu",
    "penalty_mkt",
    "penalty_res",
    "penalty_off",
    "penalty_hsp",
    "penalty_mal",
    "penalty_ind",
]

ALLOWED_COST_COLUMNS = {"length_m", "dynamic_cost"}
ROUTING_EDGE_TABLE = "routing_edges"
ROUTING_VERTEX_TABLE = "routing_edges_vertices_pgr"

