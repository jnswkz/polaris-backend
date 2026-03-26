from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.core.config import (
    DB_ASYNC_ENABLED,
    WEATHER_CACHE_MINUTES,
    logger,
)
from app.core.db import close_db_pool, init_db_pool
from app.services.bootstrap import (
    backfill_routing_zone_ids,
    init_dynamic_pois,
    init_weather_zones,
    init_ways_costs,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Connecting to PostgreSQL ...")
    init_db_pool(minconn=2, maxconn=10)
    logger.info("  Connected.")

    if DB_ASYNC_ENABLED:
        logger.warning(
            "[Config] DB_ASYNC_ENABLED=true but async DB pool is not enabled in this build. "
            "Using psycopg2 sync pool."
        )

    if not os.getenv("SKIP_POI_FETCH"):
        init_dynamic_pois()
    else:
        logger.info("[POI] SKIP_POI_FETCH set — skipping OSM crawl.")

    init_ways_costs()
    init_weather_zones()
    backfill_routing_zone_ids()
    logger.info(
        "Dynamic weather refresh is on-demand from /api/route with a "
        f"{WEATHER_CACHE_MINUTES}-minute cache window."
    )

    logger.info("Startup complete.")
    yield

    close_db_pool()
    logger.info("Shutdown complete.")


app = FastAPI(title="TizuHCMC Smart Router", lifespan=lifespan)
os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")
app.include_router(router)


@app.get("/")
async def index():
    return FileResponse("static/index.html")

