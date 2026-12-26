"""采集器共享纯工具函数。"""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime
from typing import Any, Iterable

from ._constants import BEIJING_TZ


def now_iso() -> str:
    """当前 UTC+8 时间的 ISO 8601 字符串。"""
    return datetime.now(BEIJING_TZ).isoformat()


def parse_int(v: Any) -> int | None:
    """宽松数字解析：支持 '1.2万' / '3.4亿' / 纯数字 / '+' 后缀；失败返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if math.isfinite(v) else None
    s = str(v).strip()
    if not s:
        return None
    mult = 1
    if "亿" in s:
        mult = 100_000_000
    if "万" in s:
        mult = 10_000
    s = (
        s.replace("亿", "")
        .replace("万", "")
        .replace(",", "")
        .replace("+", "")
        .strip()
    )
    try:
        return int(float(s) * mult)
    except (OverflowError, ValueError):
        return None


def ts_to_iso(ts: Any) -> str | None:
    """Unix 时间戳 → 北京时间 ISO 8601；失败返回 None（毫秒自动降级为秒）。"""
    if not ts or isinstance(ts, bool):
        return None
    try:
        val = int(ts)
        if val > 10000000000:
            val //= 1000
        return datetime.fromtimestamp(val, tz=BEIJING_TZ).isoformat()
    except (ValueError, OverflowError, OSError, TypeError):
        return None


def extract_hashtags(*texts: Any) -> list[str]:
    """从文本中按 #标签# 形式提取话题标签（去重保序）。"""
    tags: list[str] = []
    for t in texts:
        if not t or not isinstance(t, str):
            continue
        for m in re.findall(r"#([^#\s]+)#?", t):
            if m and m not in tags:
                tags.append(m)
    return tags


def optional_public_bool(value: Any) -> bool | None:
    """解析公开布尔字段（兼容 bool / 0|1 / 'true'|'false'），未知保持 None。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true"}:
            return True
        if normalized in {"0", "false"}:
            return False
    return None


def _parse_iso_instant(value: str) -> datetime | None:
    s = value.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=BEIJING_TZ)


def post_in_requested_window(
    row: dict[str, Any], date_range: tuple[str | None, str | None] | None,
) -> bool | None:
    """True/False for a known window relation, None for unprovable dates."""
    if not date_range or not any(date_range):
        return True
    metadata = row.get("platform_metrics")
    precision = row.get("published_at_precision")
    if isinstance(metadata, dict):
        precision = metadata.get("published_at_precision", precision)
    stamp = row.get("published_at")
    if precision == "unknown" or not isinstance(stamp, str):
        return None
    instant = _parse_iso_instant(stamp)
    if instant is None:
        return None
    start, end = date_range
    lo = _parse_iso_instant(start) if start else None
    hi = _parse_iso_instant(end) if end else None
    return ((not start or lo is not None and lo <= instant)
            and (not end or hi is not None and instant <= hi))


def in_date_range(
    published_at: Any,
    date_range: tuple[str | None, str | None] | None,
    *,
    allow_unknown: bool = False,
) -> bool:
    """判断 ISO 时间字符串是否落在 ``(date_from, date_to)`` 区间内。"""
    if not date_range:
        return True
    if not isinstance(published_at, str) or not published_at.strip():
        return allow_unknown
    start, end = date_range
    pub_dt = _parse_iso_instant(published_at)
    if start:
        start_dt = _parse_iso_instant(start)
        if pub_dt is not None and start_dt is not None:
            if pub_dt < start_dt:
                return False
        elif published_at < start:
            return False
    if end:
        end_dt = _parse_iso_instant(end)
        if pub_dt is not None and end_dt is not None:
            if pub_dt > end_dt:
                return False
        elif published_at > end:
            return False
    return True


def visibility_map(
    source: dict[str, Any], fields: Iterable[str]
) -> dict[str, str]:
    """按非 None 证据构造 visible/hidden 字段可见性映射（保留真实 0）。"""
    return {
        field: "visible" if source.get(field) is not None else "hidden"
        for field in fields
    }


def dig(data: Any, *path: str) -> Any:
    """安全按路径从嵌套字典取值；任一层缺失或非 dict 返回 None。"""
    cur = data
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _is_missing_field_value(value: Any, *, treat_empty_dict_missing: bool) -> bool:
    if value is None or value == "" or value == []:
        return True
    return bool(treat_empty_dict_missing and value == {})


def merge_missing_dict(
    target: dict[str, Any],
    incoming: dict[str, Any],
    *,
    treat_empty_dict_missing: bool = False,
) -> None:
    """递归用 incoming 补齐 target 中的缺失字段，绝不覆盖已有可靠证据。"""
    for key, value in incoming.items():
        current = target.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            if treat_empty_dict_missing and not current and value:
                target[key] = copy.deepcopy(value)
            else:
                merge_missing_dict(
                    current,
                    value,
                    treat_empty_dict_missing=treat_empty_dict_missing,
                )
        elif key not in target:
            if not _is_missing_field_value(
                value, treat_empty_dict_missing=treat_empty_dict_missing
            ) or not treat_empty_dict_missing:
                target[key] = copy.deepcopy(value)
        elif _is_missing_field_value(
            current, treat_empty_dict_missing=treat_empty_dict_missing
        ) and not _is_missing_field_value(
            value, treat_empty_dict_missing=treat_empty_dict_missing
        ):
            target[key] = copy.deepcopy(value)
