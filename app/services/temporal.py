from __future__ import annotations

from datetime import datetime

from app.core.config import HCMC_TZ


def compute_temporal_multipliers() -> dict[str, float]:
    now = datetime.now(HCMC_TZ)
    h = now.hour
    wd = now.weekday()
    is_weekend = wd >= 5

    if is_weekend:
        edu = 0.2
    elif h in (7, 8, 16, 17):
        edu = 3.0
    else:
        edu = 1.0

    if is_weekend:
        off = 0.1
    elif h in (7, 8, 17, 18):
        off = 3.0
    else:
        off = 1.0

    if is_weekend and 17 <= h <= 21:
        mal = 4.0
    elif not is_weekend and 18 <= h <= 21:
        mal = 2.0
    else:
        mal = 1.0

    hsp = 2.5 if 6 <= h <= 9 else 1.0

    if 6 <= h <= 8:
        mkt = 2.5
    elif 16 <= h <= 18:
        mkt = 2.0
    else:
        mkt = 1.0

    ind = 3.0 if h in (6, 7, 16, 17) else 1.0
    res = 2.0 if 18 <= h <= 22 else 1.0

    return {
        "edu": edu,
        "off": off,
        "mal": mal,
        "hsp": hsp,
        "mkt": mkt,
        "ind": ind,
        "res": res,
    }

