"""
hcmc_real_crawler.py — Production HCMC Real-Time Traffic Crawler
================================================================
Pulls REAL weather (OpenWeatherMap) and REAL news (VNExpress RSS),
feeds them into Gemini 2.0 Flash to produce per-district traffic
penalty scores, and persists results to SQLite every 15 minutes.

Usage:
    python hcmc_real_crawler.py          # run once + start 15-min loop
    python hcmc_real_crawler.py --once   # single run, no scheduler

Env vars:
    GOOGLE_API_KEY  or  GEMINI_API_KEY   — Gemini access
    OWM_API_KEY                          — OpenWeatherMap free-tier key
"""

import os
import sys
import json
import time
import sqlite3
import logging
import textwrap
from datetime import datetime

import requests
import feedparser
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import PromptTemplate

from apscheduler.schedulers.blocking import BlockingScheduler

# ─── Bootstrap ────────────────────────────────────────────────────────────────
load_dotenv()

OWM_API_KEY = os.environ.get("OWM_API_KEY", "YOUR_OWM_API_KEY_HERE")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("hcmc_crawler")

# ─── Constants ────────────────────────────────────────────────────────────────
DB_PATH = "hcmc_traffic.db"
HCMC_LAT, HCMC_LON = 10.8231, 106.6297  # city centre

OWM_URL = (
    "https://api.openweathermap.org/data/2.5/weather"
    f"?lat={HCMC_LAT}&lon={HCMC_LON}"
    f"&appid={OWM_API_KEY}&units=metric&lang=vi"
)

RSS_FEEDS = [
    "https://vnexpress.net/rss/giao-thong.rss",       # transport section
    "https://vnexpress.net/rss/thoi-su.rss",           # general news
]
TRAFFIC_KEYWORDS = [
    "kẹt xe", "tai nạn", "ngập", "giao thông", "ùn tắc",
    "TP.HCM", "Hồ Chí Minh", "sạt lở", "cấm đường", "triều cường",
]
MAX_HEADLINES = 10


# ═══════════════════════════════════════════════════════════════════════════════
# 1) REAL WEATHER
# ═══════════════════════════════════════════════════════════════════════════════
def get_hcmc_weather() -> dict:
    """Call OpenWeatherMap Current Weather API for Ho Chi Minh City.

    Returns dict with keys: condition, description, temp_c, humidity, wind_mps.
    Falls back to a safe default on any failure so the pipeline never crashes.
    """
    try:
        resp = requests.get(OWM_URL, timeout=10)
        resp.raise_for_status()
        data = resp.json()

        weather_block = data.get("weather", [{}])[0]
        main_block = data.get("main", {})
        wind_block = data.get("wind", {})

        return {
            "condition": weather_block.get("main", "Unknown"),
            "description": weather_block.get("description", "không rõ"),
            "temp_c": main_block.get("temp", 0),
            "humidity": main_block.get("humidity", 0),
            "wind_mps": wind_block.get("speed", 0),
        }
    except requests.RequestException as exc:
        log.warning(f"[Weather] API call failed: {exc}")
        return {
            "condition": "Unavailable",
            "description": "không lấy được dữ liệu thời tiết",
            "temp_c": 0, "humidity": 0, "wind_mps": 0,
        }


# ═══════════════════════════════════════════════════════════════════════════════
# 2) REAL TRAFFIC NEWS  (RSS)
# ═══════════════════════════════════════════════════════════════════════════════
def _matches_traffic(text: str) -> bool:
    """Check if a headline/summary contains any traffic-related keyword."""
    text_lower = text.lower()
    return any(kw.lower() in text_lower for kw in TRAFFIC_KEYWORDS)


def get_traffic_news() -> list[dict]:
    """Parse VNExpress RSS feeds and return traffic-relevant headlines.

    Each item: {title, link, published, summary}.
    Returns up to MAX_HEADLINES items, traffic-keyword matches first.
    """
    all_entries: list[dict] = []

    for feed_url in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_url)
            if feed.bozo and not feed.entries:
                log.warning(f"[RSS] Failed to parse {feed_url}")
                continue

            for entry in feed.entries:
                title = entry.get("title", "")
                summary = entry.get("summary", "")
                all_entries.append({
                    "title": title,
                    "link": entry.get("link", ""),
                    "published": entry.get("published", ""),
                    "summary": summary[:200],
                    "_relevant": _matches_traffic(title + " " + summary),
                })
        except Exception as exc:
            log.warning(f"[RSS] Error fetching {feed_url}: {exc}")

    # Sort: traffic-relevant first, then by original feed order
    all_entries.sort(key=lambda e: (not e["_relevant"],))

    results = []
    for entry in all_entries[:MAX_HEADLINES]:
        results.append({
            "title": entry["title"],
            "link": entry["link"],
            "published": entry["published"],
            "summary": entry["summary"],
        })
    return results


# ═══════════════════════════════════════════════════════════════════════════════
# 3) GEMINI CITY-WIDE ANALYZER
# ═══════════════════════════════════════════════════════════════════════════════

# ── Pydantic output schema ──
class HCMCDistrictsPenalty(BaseModel):
    """Per-district traffic penalty scores for HCMC (0 = clear, 10000 = gridlock)."""
    quan_1: int      = Field(description="Penalty 0-10000 for District 1 (central business)")
    quan_3: int      = Field(description="Penalty 0-10000 for District 3")
    quan_4: int      = Field(description="Penalty 0-10000 for District 4")
    quan_5: int      = Field(description="Penalty 0-10000 for District 5 (Cholon)")
    quan_7: int      = Field(description="Penalty 0-10000 for District 7 (Phu My Hung)")
    quan_8: int      = Field(description="Penalty 0-10000 for District 8")
    quan_10: int     = Field(description="Penalty 0-10000 for District 10")
    quan_12: int     = Field(description="Penalty 0-10000 for District 12")
    thu_duc: int     = Field(description="Penalty 0-10000 for Thu Duc City")
    binh_thanh: int  = Field(description="Penalty 0-10000 for Binh Thanh")
    tan_binh: int    = Field(description="Penalty 0-10000 for Tan Binh (airport area)")
    tan_phu: int     = Field(description="Penalty 0-10000 for Tan Phu")
    phu_nhuan: int   = Field(description="Penalty 0-10000 for Phu Nhuan")
    go_vap: int      = Field(description="Penalty 0-10000 for Go Vap")
    binh_tan: int    = Field(description="Penalty 0-10000 for Binh Tan")
    avoid_roads: list[str] = Field(
        default_factory=list,
        description="Specific road names to completely avoid due to incidents, "
                    "flooding, or closures mentioned in the news. "
                    "Use exact Vietnamese road names (e.g. 'Nguyen Huu Canh').",
    )


# ── LLM prompt ──
HCMC_PROMPT = PromptTemplate.from_template(textwrap.dedent("""\
    You are the HCMC City Traffic Controller AI.

    Your job: read the REAL weather data and REAL news headlines below,
    then assign a congestion penalty score from 0 (empty roads) to 10000
    (total gridlock) for every major district in Ho Chi Minh City.

    Scoring guidelines:
      0-1000    — free-flowing traffic, no issues
      1000-3000 — light congestion, minor delays
      3000-5000 — moderate congestion, expect slowdowns
      5000-7000 — heavy congestion, significant delays
      7000-9000 — severe congestion, near standstill
      9000-10000 — gridlock, roads effectively blocked

    Think step by step:
    1. What time of day is it?  (rush hour = higher base penalties)
    2. What is the weather?     (rain/storm = +2000-4000 across the board)
    3. Which districts are mentioned in the news with incidents?
    4. Are there any specific roads to avoid entirely?

    ── CURRENT TIME ──
    {current_time}

    ── REAL WEATHER (OpenWeatherMap) ──
    {weather_block}

    ── REAL NEWS HEADLINES (VNExpress) ──
    {news_block}
"""))


def analyze_with_gemini(weather: dict, headlines: list[dict]) -> HCMCDistrictsPenalty | None:
    """Send real context to Gemini and get structured district penalties."""
    api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not api_key:
        log.warning("[Gemini] No API key set — returning None")
        return None

    now = datetime.now()
    current_time = now.strftime("%H:%M %A, %d/%m/%Y")

    weather_block = (
        f"Condition : {weather['condition']} — {weather['description']}\n"
        f"Temperature: {weather['temp_c']}°C | Humidity: {weather['humidity']}% | "
        f"Wind: {weather['wind_mps']} m/s"
    )

    if headlines:
        news_lines = []
        for i, h in enumerate(headlines, 1):
            news_lines.append(f"  {i}. [{h['published']}] {h['title']}")
            if h["summary"]:
                news_lines.append(f"     {h['summary']}")
        news_block = "\n".join(news_lines)
    else:
        news_block = "  (no relevant headlines available)"

    llm = ChatGoogleGenerativeAI(model="gemini-2.0-flash", temperature=0)
    structured_llm = llm.with_structured_output(HCMCDistrictsPenalty)
    chain = HCMC_PROMPT | structured_llm

    # Retry up to 3 times with exponential backoff for rate-limit (429) errors
    for attempt in range(3):
        try:
            result = chain.invoke({
                "current_time": current_time,
                "weather_block": weather_block,
                "news_block": news_block,
            })
            return result
        except Exception as exc:
            if "429" in str(exc) and attempt < 2:
                wait = (attempt + 1) * 15
                log.warning(f"[Gemini] Rate limited, retrying in {wait}s ...")
                time.sleep(wait)
                continue
            raise


# ═══════════════════════════════════════════════════════════════════════════════
# 4) SQLITE PERSISTENCE
# ═══════════════════════════════════════════════════════════════════════════════
def init_hcmc_db():
    """Create the HCMC district penalties table."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS district_penalties (
            id INTEGER PRIMARY KEY,
            timestamp TEXT,
            weather_json TEXT,
            headlines_json TEXT,
            penalties_json TEXT,
            avoid_roads TEXT DEFAULT '[]'
        )
    """)
    conn.execute("""
        INSERT OR IGNORE INTO district_penalties (id, timestamp, penalties_json)
        VALUES (1, '', '{}')
    """)
    conn.commit()
    conn.close()


def save_to_db(timestamp: str, weather: dict, headlines: list[dict],
               penalties: dict, avoid_roads: list[str]):
    """Upsert the single state row in SQLite."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        UPDATE district_penalties
        SET timestamp = ?, weather_json = ?, headlines_json = ?,
            penalties_json = ?, avoid_roads = ?
        WHERE id = 1
    """, (
        timestamp,
        json.dumps(weather, ensure_ascii=False),
        json.dumps(headlines, ensure_ascii=False),
        json.dumps(penalties, ensure_ascii=False),
        json.dumps(avoid_roads, ensure_ascii=False),
    ))
    conn.commit()
    conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
# 5) ORCHESTRATOR  +  PRETTY LOGGING
# ═══════════════════════════════════════════════════════════════════════════════
SEPARATOR = "═" * 72


def pretty_print_cycle(timestamp: str, weather: dict,
                       headlines: list[dict], penalties: dict | None,
                       avoid_roads: list[str]):
    """Print a formatted console report for this crawl cycle."""
    print(f"\n{SEPARATOR}")
    print(f"  HCMC REAL-TIME TRAFFIC CRAWLER")
    print(f"  {timestamp}")
    print(SEPARATOR)

    # Weather
    print(f"\n  {'WEATHER':>12}  {weather['condition']} — {weather['description']}")
    print(f"  {'':>12}  {weather['temp_c']}°C | "
          f"Humidity {weather['humidity']}% | "
          f"Wind {weather['wind_mps']} m/s")

    # Headlines
    print(f"\n  {'HEADLINES':>12}  ({len(headlines)} articles)")
    for i, h in enumerate(headlines[:7], 1):
        title = h["title"][:70] + ("..." if len(h["title"]) > 70 else "")
        print(f"  {'':>12}  {i}. {title}")

    # Penalties
    if penalties:
        print(f"\n  {'PENALTIES':>12}  (Gemini output)")
        for district, score in sorted(penalties.items()):
            bar_len = int(score / 10000 * 30)
            bar = "#" * bar_len + "·" * (30 - bar_len)
            print(f"  {'':>12}  {district:<14} {score:>5}  [{bar}]")
    else:
        print(f"\n  {'PENALTIES':>12}  (no Gemini key — skipped)")

    # Avoided roads
    if avoid_roads:
        print(f"\n  {'AVOID':>12}  {', '.join(avoid_roads)}")

    print(f"\n{SEPARATOR}\n")


def run_crawl_cycle():
    """Single crawl iteration: weather → news → Gemini → DB → log."""
    now = datetime.now()
    timestamp = now.strftime("%Y-%m-%d %H:%M:%S")
    log.info("[Cycle] Starting crawl ...")

    # Step 1: Real weather
    weather = get_hcmc_weather()
    log.info(f"[Weather] {weather['condition']} — {weather['description']}")

    # Step 2: Real news
    headlines = get_traffic_news()
    log.info(f"[RSS] {len(headlines)} headlines collected")

    # Step 3: Gemini analysis
    penalties_dict: dict = {}
    avoid_roads: list[str] = []

    try:
        result = analyze_with_gemini(weather, headlines)
        if result is not None:
            full = result.model_dump()
            avoid_roads = full.pop("avoid_roads", [])
            penalties_dict = full
            log.info(f"[Gemini] {len(penalties_dict)} district scores received")
        else:
            log.warning("[Gemini] Skipped (no API key)")
    except Exception as exc:
        log.error(f"[Gemini] LLM call failed: {exc}")

    # Step 4: Persist
    save_to_db(timestamp, weather, headlines, penalties_dict, avoid_roads)
    log.info(f"[DB] Saved to {DB_PATH}")

    # Step 5: Pretty print
    pretty_print_cycle(timestamp, weather, headlines, penalties_dict, avoid_roads)


# ═══════════════════════════════════════════════════════════════════════════════
# 6) ENTRY POINT
# ═══════════════════════════════════════════════════════════════════════════════
def main():
    init_hcmc_db()

    # Always run once immediately
    run_crawl_cycle()

    if "--once" in sys.argv:
        log.info("Single-run mode (--once). Exiting.")
        return

    # Schedule recurring runs every 15 minutes
    scheduler = BlockingScheduler()
    scheduler.add_job(run_crawl_cycle, "interval", minutes=15)
    log.info("Scheduler started — next cycle in 15 minutes. Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
