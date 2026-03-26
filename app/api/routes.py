from __future__ import annotations

from fastapi import APIRouter

from app.core.db import get_conn, put_conn, rollback_conn
from app.schemas.route import RouteRequest, RouteResponse
from app.services.routing import compute_route_response
from app.services.temporal import compute_temporal_multipliers
from app.services.weather import get_cached_weather_view

router = APIRouter()


@router.get("/api/status")
async def get_status():
    conn = get_conn()
    try:
        cur = conn.cursor()
        weather_info, zones = get_cached_weather_view(cur)
        cur.close()

        return {
            "last_update": weather_info.get("last_update"),
            "weather_main": weather_info.get("weather_main", "Unknown"),
            "weather_desc": weather_info.get("weather_desc", ""),
            "traffic_multiplier": weather_info.get("traffic_multiplier", 1.0),
            "zones": [
                {
                    "zone_name": z["zone_name"],
                    "weather_main": z["weather_main"],
                    "multiplier": z["multiplier"],
                }
                for z in zones
            ],
            "temporal_multipliers": compute_temporal_multipliers(),
        }
    except Exception:
        rollback_conn(conn)
        raise
    finally:
        put_conn(conn)


@router.post("/api/route", response_model=RouteResponse, response_model_exclude_none=True)
async def compute_route(req: RouteRequest):
    return await compute_route_response(req)

