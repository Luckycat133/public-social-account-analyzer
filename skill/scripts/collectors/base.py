from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any


class CollectorError(Exception):
    """Base structured failure carrying a safe ``stop_reason``."""

    stop_reason: str


class StopReasonRuntimeError(CollectorError, RuntimeError):
    """RuntimeError-compatible collector failure formatted as ``[STOP_REASON] msg``."""

    def __init__(self, stop_reason: str, message: str):
        RuntimeError.__init__(self, f"[{stop_reason}] {message}")
        self.stop_reason = stop_reason


class BaseCollector(ABC):
    platform: str

    @abstractmethod
    def supports(self, url: str) -> bool:
        """Return whether the URL is a supported account profile URL."""

    @abstractmethod
    def check_access(self, url: str) -> dict[str, Any]:
        """Return access status without bypassing protection."""

    @abstractmethod
    def collect_profile(self, url: str) -> dict[str, Any]:
        """Collect publicly visible account information."""

    @abstractmethod
    def collect_post_list(
        self,
        url: str,
        limit: int,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Collect post summaries and mark pinned posts."""

    @abstractmethod
    def collect_post_detail(self, post_url: str) -> dict[str, Any]:
        """Collect publicly visible post details and metrics."""

    def collect_comments(
        self,
        post_url: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Optional public comment sampling."""
        return []

    def get_collection_coverage(self) -> dict[str, Any]:
        """Return sanitized task-level coverage metadata, when available."""
        return {}

    def _canon_status(self, cs: Any) -> str:
        """Canonicalize a raw collection_status string to the unified enum."""
        return self._canon_status_with_source(cs)[0]

    @staticmethod
    def _canon_status_with_source(cs: Any) -> tuple[str, str]:
        if cs is None or (isinstance(cs, str) and not cs.strip()):
            return "PARTIAL", "inferred_missing"
        s = str(cs).strip().lower()
        if s in ("ok", "success"):
            return "SUCCESS", "declared"
        if s == "partial":
            return "PARTIAL", "declared"
        if s in ("failed", "fail"):
            return "FAILED", "declared"
        if s == "deleted":
            return "DELETED", "declared"
        if s == "restricted":
            return "RESTRICTED", "declared"
        return "PARTIAL", "inferred_invalid"

    @classmethod
    def resolve_status_contract(
        cls, raw_status: Any, supplied_source: Any = None
    ) -> tuple[str, str]:
        """Resolve canonical ``(collection_status, collection_status_source)``."""
        status, derived_source = cls._canon_status_with_source(raw_status)
        if (
            derived_source == "declared"
            and (
                supplied_source == "declared"
                or (
                    status == "PARTIAL"
                    and supplied_source in {"inferred_missing", "inferred_invalid"}
                )
            )
        ):
            return status, supplied_source
        return status, derived_source

    def normalize_profile(self, raw: dict) -> dict:
        """Map a platform-specific raw profile dict to the unified Profile schema."""
        now = datetime.now(timezone.utc).isoformat()
        has_followers = raw.get("followers") is not None
        has_post_count = raw.get("post_count") is not None

        field_visibility = raw.get("field_visibility") or {
            "followers": "visible" if has_followers else "hidden",
            "post_count": "visible" if has_post_count else "hidden",
        }

        known_keys = {
            "platform",
            "account_id",
            "account_name",
            "profile_url",
            "bio",
            "verified",
            "followers",
            "post_count",
            "level",
            "platform_metrics",
            "collected_at",
            "field_visibility",
        }
        platform_metrics = dict(raw.get("platform_metrics") or {})
        for key, value in raw.items():
            if key.startswith("_") or key == "collection_status":
                continue
            if key not in known_keys and key not in platform_metrics:
                platform_metrics[key] = value

        return {
            "platform": raw.get("platform"),
            "account_id": raw.get("account_id"),
            "account_name": raw.get("account_name"),
            "profile_url": raw.get("profile_url"),
            "bio": raw.get("bio"),
            "verified": raw.get("verified"),
            "followers": raw.get("followers"),
            "post_count": raw.get("post_count"),
            "level": raw.get("level"),
            "platform_metrics": platform_metrics,
            "collected_at": raw.get("collected_at") or now,
            "field_visibility": field_visibility,
        }

    def normalize_post(self, raw: dict) -> dict:
        """Map a platform-specific raw post dict to the unified Post schema."""
        now = datetime.now(timezone.utc).isoformat()

        hashtags = raw.get("hashtags")
        if hashtags is None:
            hashtags = []
        elif isinstance(hashtags, str):
            hashtags = [hashtags]

        content_type = raw.get("content_type") or "other"
        metric_fields = (
            "views",
            "likes",
            "comments",
            "favorites",
            "shares",
            "coins",
            "danmaku",
        )

        platform_metrics = dict(raw.get("platform_metrics") or {})
        field_visibility = dict(raw.get("field_visibility") or {})
        collection_status, collection_status_source = self.resolve_status_contract(
            raw.get("collection_status"), raw.get("collection_status_source")
        )

        def public_boolean(field: str) -> bool | None:
            value = raw.get(field)
            return value if isinstance(value, bool) else None

        result = {
            "platform": raw.get("platform"),
            "post_id": raw.get("post_id"),
            "post_url": raw.get("post_url"),
            "published_at": raw.get("published_at"),
            "content_type": content_type,
            "title": raw.get("title"),
            "text": raw.get("text"),
            "duration_seconds": raw.get("duration_seconds"),
            "hashtags": hashtags,
            "is_pinned": public_boolean("is_pinned"),
            "is_repost": public_boolean("is_repost"),
            "is_promoted": public_boolean("is_promoted"),
            "collection_status": collection_status,
            "collection_status_source": collection_status_source,
            "collected_at": raw.get("collected_at") or now,
            "source_url": raw.get("source_url") or raw.get("post_url"),
            "platform_metrics": platform_metrics,
            "field_visibility": field_visibility,
        }
        for field in metric_fields:
            result[field] = raw.get(field)
        return result
