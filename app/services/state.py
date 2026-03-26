from __future__ import annotations

import asyncio
from datetime import datetime

from app.core.config import HCMC_TZ

weather_refresh_lock: asyncio.Lock | None = None
last_dynamic_refresh_at: datetime | None = None
cached_epicenters: dict[str, list[list[float]]] | None = None
cached_weather_info: dict | None = None
cached_weather_zones: list[dict] | None = None


def get_weather_refresh_lock() -> asyncio.Lock:
    global weather_refresh_lock
    if weather_refresh_lock is None:
        weather_refresh_lock = asyncio.Lock()
    return weather_refresh_lock


def set_last_dynamic_refresh(ts: datetime | None = None):
    global last_dynamic_refresh_at
    last_dynamic_refresh_at = ts or datetime.now(HCMC_TZ)

