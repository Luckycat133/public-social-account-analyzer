"""Deterministic numeric primitives shared by analysis domains."""

from __future__ import annotations

import math
from typing import Any, List, Optional


def percentile(sorted_vals: List[float], p: float) -> Optional[float]:
    """线性插值分位数(numpy 默认行为),确定性强,兼容 Python 3.9+。"""
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    rank = p * (n - 1)
    lo = math.floor(rank)
    hi = min(lo + 1, n - 1)
    frac = rank - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def rnd(x: Any, nd: int = 6) -> Any:
    if x is None:
        return None
    if isinstance(x, float):
        if math.isnan(x) or math.isinf(x):
            return None
        return round(x, nd)
    return x
