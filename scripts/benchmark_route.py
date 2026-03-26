#!/usr/bin/env python
from __future__ import annotations

import argparse
import asyncio
import statistics
import time

import httpx


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    values_sorted = sorted(values)
    idx = int(round((len(values_sorted) - 1) * p))
    return values_sorted[idx]


async def run_once(client: httpx.AsyncClient, base_url: str, payload: dict) -> tuple[float, bool]:
    started = time.perf_counter()
    try:
        resp = await client.post(f"{base_url}/api/route", json=payload)
        latency_ms = (time.perf_counter() - started) * 1000
        return latency_ms, resp.status_code == 200
    except Exception:
        latency_ms = (time.perf_counter() - started) * 1000
        return latency_ms, False


async def main():
    parser = argparse.ArgumentParser(description="Simple route API benchmark for p95 latency.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args()

    payload = {
        "origin": {"lat": 10.7769, "lon": 106.7009},
        "destination": {"lat": 10.8231, "lon": 106.6297},
    }

    latencies: list[float] = []
    success = 0
    total = args.requests
    sem = asyncio.Semaphore(args.concurrency)

    async with httpx.AsyncClient(timeout=30) as client:
        async def worker():
            nonlocal success
            async with sem:
                latency_ms, ok = await run_once(client, args.base_url, payload)
                latencies.append(latency_ms)
                if ok:
                    success += 1

        await asyncio.gather(*[worker() for _ in range(total)])

    error_rate = (total - success) / total if total else 0.0
    p50 = percentile(latencies, 0.50)
    p95 = percentile(latencies, 0.95)
    p99 = percentile(latencies, 0.99)
    avg = statistics.mean(latencies) if latencies else 0.0

    print(f"requests={total} concurrency={args.concurrency} success={success}")
    print(f"error_rate={error_rate:.2%}")
    print(f"latency_ms avg={avg:.2f} p50={p50:.2f} p95={p95:.2f} p99={p99:.2f}")


if __name__ == "__main__":
    asyncio.run(main())

