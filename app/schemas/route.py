from __future__ import annotations

from pydantic import BaseModel, Field


class LatLon(BaseModel):
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)


class RouteRequest(BaseModel):
    origin: LatLon
    destination: LatLon


class RouteInfo(BaseModel):
    coords: list[list[float]]
    distance_m: float


class WeatherInfo(BaseModel):
    weather_main: str
    weather_desc: str
    traffic_multiplier: float
    last_update: str | None = None


class WeatherZone(BaseModel):
    zone_name: str
    weather_main: str
    multiplier: float
    coords: list[list[float]]


class RouteResponse(BaseModel):
    baseline: RouteInfo
    smart_route: RouteInfo
    rerouted: bool
    weather: WeatherInfo | None = None
    weather_zones: list[WeatherZone] | None = None
    epicenters: dict[str, list[list[float]]] | None = None

