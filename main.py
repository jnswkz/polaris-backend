"""
Backward-compatible module entrypoint.

The runtime app is now organized under the `app/` package while preserving:
    uvicorn main:app --reload --port 8000
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.core.config import HCMC_TZ, WEATHER_CACHE_MINUTES
from app.core.db import get_conn, put_conn, rollback_conn
from app.main import app
from app.schemas.route import LatLon, RouteInfo, RouteRequest, RouteResponse
from app.services.geometry import (
    _normalize_position,
    _parse_linestring_geojson,
    _parse_polygon_geojson,
    _pts_close,
)
from app.services.routing import _build_geojson, _run_astar
from app.services.temporal import compute_temporal_multipliers
from app.services.weather import ensure_dynamic_factors_fresh, update_dynamic_factors

# Compatibility variable used by legacy unit tests.
last_dynamic_refresh_at: datetime | None = None


def _is_timestamp_fresh(ts, max_age_minutes: int = WEATHER_CACHE_MINUTES) -> bool:
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=HCMC_TZ)
    age = datetime.now(ts.tzinfo) - ts
    return age <= timedelta(minutes=max_age_minutes)


def _dynamic_factors_refresh_due(max_age_minutes: int = WEATHER_CACHE_MINUTES) -> bool:
    return not _is_timestamp_fresh(last_dynamic_refresh_at, max_age_minutes)

