"""Turning raw cellular readings into Excellent / Good / Fair / Poor.

Each metric has three thresholds, best first, and higher is always better. A
reading at or above the first is Excellent, at or above the second Good, at or
above the third Fair, and anything lower Poor. The defaults are the bands
commonly used for LTE and are set in config.yaml (``thresholds.*_bands``).

The overall rating follows what matters for an LTE link: the worse of RSRP
(how strong the signal is) and SINR (how clean it is). RSRQ is shown but not
counted, because it drops whenever the cell is busy. On 3G there is no RSRP or
SINR, so RSSI stands in.
"""

from __future__ import annotations

WORDS = ("Excellent", "Good", "Fair", "Poor")
LEVELS = ("ok", "ok", "warn", "crit")       # the dashboard's status levels
METRICS = ("rssi", "rsrp", "rsrq", "sinr")


def rate(value: float | None, bands) -> int | None:
    """Index into WORDS for one reading, or ``None`` if there is no reading."""
    if value is None:
        return None
    for i, threshold in enumerate(bands):
        if value >= threshold:
            return i
    return len(WORDS) - 1


def assess(cell: dict, th) -> dict:
    """Ratings for each metric, plus the overall rating, as WORDS indexes."""
    out = {m: rate(cell.get(m), getattr(th, f"{m}_bands")) for m in METRICS}
    lte = [out[m] for m in ("rsrp", "sinr") if out[m] is not None]
    out["overall"] = max(lte) if lte else out["rssi"]
    return out


def word(index: int | None) -> str:
    return "--" if index is None else WORDS[index]


def level(index: int | None) -> str:
    return "none" if index is None else LEVELS[index]
