"""Resolve frozen post evidence and measure its completeness without IO."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from analysis.numeric import rnd
from collectors.url_policy import (
    canonical_item_url,
    canonical_profile_url,
    sanitize_routing_url,
)


def _canonical_jingxuan_item_url(
    value: Any, expected_post_id: Any
) -> Optional[str]:
    """Validate the official Jingxuan item shape without widening Douyin URLs."""
    expected = str(expected_post_id or "").strip()
    if not expected.isdigit():
        return None
    safe_url = sanitize_routing_url(value)
    if safe_url is None:
        return None
    parsed = urlsplit(safe_url)
    if parsed.hostname != "jingxuan.douyin.com":
        return None
    segments = parsed.path.strip("/").split("/")
    if segments != ["m", "video", expected]:
        return None
    return f"https://jingxuan.douyin.com/m/video/{expected}"


def canonical_post_item_url(
    platform: Any,
    candidate: Any,
    post_id: Any,
    *,
    collection_source: Any = None,
    require_exact_path: bool = False,
) -> Optional[str]:
    """Validate one canonical item URL across standard and Jingxuan sources."""
    if not isinstance(platform, str) or not platform or not str(post_id or "").strip():
        return None
    if collection_source == "douyin_jingxuan":
        if platform != "douyin":
            return None
        resolved = _canonical_jingxuan_item_url(candidate, post_id)
        if resolved is None:
            return None
        if require_exact_path and (
            not isinstance(candidate, str)
            or any(token in candidate for token in ("?", "#"))
            or urlsplit(candidate).path != f"/m/video/{str(post_id).strip()}"
        ):
            return None
        return resolved
    return canonical_item_url(platform, candidate, post_id)


def _canonical_post_evidence_url(p: Dict[str, Any]) -> Optional[str]:
    if p.get("item_url_known", bool(p.get("post_url"))) is not True:
        return None
    return canonical_post_item_url(
        p.get("platform"),
        p.get("post_url"),
        p.get("post_id"),
        collection_source=p.get("collection_source"),
    )


def _is_coherent_search_index_record(p: Dict[str, Any]) -> bool:
    return (
        p.get("platform") == "douyin"
        and p.get("collection_source") == "douyin_search_index"
        and p.get("item_url_known") is False
        and p.get("platform_post_id_known") is False
        and p.get("local_record_key") is True
    )


def _resolve_post_evidence(p: Dict[str, Any]) -> Dict[str, Any]:
    """Return canonical item evidence or the frozen search-index exception."""
    source_url = p.get("source_url") or p.get("post_url")
    item_url = _canonical_post_evidence_url(p)
    if item_url is not None:
        return {
            "post_url": item_url,
            "evidence_url": item_url,
            "source_url": source_url,
            "item_url_known": True,
            "url_kind": "item",
        }
    if _is_coherent_search_index_record(p):
        profile_anchor = canonical_profile_url("douyin", source_url)
        if profile_anchor is not None:
            return {
                "post_url": None,
                "evidence_url": profile_anchor,
                "source_url": source_url,
                "item_url_known": False,
                "url_kind": "profile_index",
            }
    return {
        "post_url": None,
        "evidence_url": None,
        "source_url": source_url,
        "item_url_known": False,
        "url_kind": "missing",
    }


def _has_auditable_collection_time(value: Any) -> bool:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return False
    else:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _item_has_complete_evidence(item: Dict[str, Any]) -> bool:
    return (
        item.get("url_kind") == "item"
        and item.get("item_url_known") is True
        and isinstance(item.get("post_url"), str)
        and item.get("post_url") == item.get("evidence_url")
        and _has_auditable_collection_time(item.get("collected_at"))
        and isinstance(item.get("metrics"), dict)
        and item.get("value") is not None
        and isinstance(item.get("main_metric"), str)
    )


def _empty_evidence_coverage() -> Dict[str, Any]:
    return {
        "selected_count": 0,
        "complete_count": 0,
        "missing_count": 0,
        "missing_post_ids": [],
        "rate": None,
        "status": "COMPLETE",
    }


def _evidence_coverage(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not items:
        return _empty_evidence_coverage()
    missing = [item for item in items if not _item_has_complete_evidence(item)]
    complete_count = len(items) - len(missing)
    return {
        "selected_count": len(items),
        "complete_count": complete_count,
        "missing_count": len(missing),
        "missing_post_ids": [item.get("post_id") for item in missing],
        "rate": rnd(complete_count / len(items), 4),
        "status": "PARTIAL_EVIDENCE" if missing else "COMPLETE",
    }
