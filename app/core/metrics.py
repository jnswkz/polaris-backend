from __future__ import annotations

from time import perf_counter

from app.core.config import logger


def now_s() -> float:
    return perf_counter()


def elapsed_ms(start_s: float) -> float:
    return round((perf_counter() - start_s) * 1000, 2)


class RequestMetrics:
    def __init__(self, name: str):
        self.name = name
        self._values: dict[str, float] = {}
        self._start = now_s()

    def set(self, key: str, value_ms: float):
        self._values[key] = round(value_ms, 2)

    def stop_and_log(self, **context):
        self._values["total_ms"] = elapsed_ms(self._start)
        context_str = " ".join(f"{k}={v}" for k, v in context.items() if v is not None)
        metrics_str = " ".join(f"{k}={v}" for k, v in sorted(self._values.items()))
        logger.info(f"[Metrics] {self.name} {context_str} {metrics_str}".strip())

