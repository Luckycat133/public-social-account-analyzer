"""Public Douyin DOM-card, profile, and aweme payload extractors."""

from __future__ import annotations

import copy
import math
import re
import urllib.parse
from typing import Any, Callable, Iterable, Optional

from ._utils import dig, merge_missing_dict
from .url_policy import canonical_profile_url


_ITEM_LIST_KEYS = ("aweme_list", "awemeList", "post_list")
_ITEM_DETAIL_KEYS = {"aweme_detail", "awemeDetail"}
_ACCOUNT_BINDING_KEYS = ("sec_uid", "sec_user_id")
_ACCOUNT_POST_LIST_PATHS = frozenset({"/aweme/v1/web/aweme/post/"})
_ACCOUNT_POST_LIST_OWNER_PATHS = ((), ("data",))
_BINDING_ABSENT = "absent"
_BINDING_MATCH = "match"
_BINDING_CONFLICT = "conflict"
_BINDING_INVALID = "invalid"
_ACCOUNT_ID = re.compile(r"[A-Za-z0-9_-]+")
_POST_PATH = re.compile(r"/(?P<kind>video|note)/(?P<post_id>\d+)/?")
_POST_ID = re.compile(r"\d+")
_HEX_PAIR = re.compile(r"[0-9A-Fa-f]{2}")
_VISIBLE_METRIC_NUMBER = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?\s*[万亿]?")
_KNOWN_STATISTICS = {
    "play_count",
    "digg_count",
    "comment_count",
    "collect_count",
    "share_count",
}
_KNOWN_VIDEO_FIELDS = {"duration", "play_addr", "cover", "origin_cover"}
_PROFILE_CONFLICT_FIELDS = ("followers", "post_count", "total_likes")

_ALLOWED_RESPONSE_HOSTS = ("douyin.com", "iesdouyin.com")
_DOM_PROFILE_HELPERS = r"""
const isVisible = node => Boolean(node && node.getClientRects().length > 0);
const visibleText = (root, selectors) => {
  const list = Array.isArray(selectors) ? selectors : [selectors];
  for (const sel of list) {
    const node = root.querySelector(sel);
    if (isVisible(node)) {
      return (node.getAttribute('aria-label') || node.innerText || '').trim() || null;
    }
  }
  return null;
};
const boundedText = value => {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  return text && text.length <= 120 ? text : null;
};
const readProfile = () => {
  const pathMatch = location.pathname.match(/^\/(?:user|share\/user)\/([A-Za-z0-9_-]+)\/?$/);
  // Multiple fallback selectors for title
  const titleSelectors = [
    '[data-e2e="user-title"]',
    'h1',
    '[data-e2e="user-info-title"]',
    '.user-title',
    '.profile-title'
  ];
  const titleNode = titleSelectors.map(s => document.querySelector(s)).find(isVisible);
  if (!pathMatch || !titleNode) return null;
  const profileRoot = titleNode.closest(
    '[data-e2e="user-info"],[data-e2e="user-detail"],header,[data-e2e="user-profile"],.user-profile,.profile-header'
  ) || (titleNode.parentElement && titleNode.parentElement.parentElement) ||
    titleNode.parentElement;
  if (!profileRoot || !isVisible(profileRoot)) return null;
  const badgeSelector = [
    '[data-e2e="user-info-verify"]',
    '[data-e2e="user-info-authentication"]',
    '[aria-label*="认证"]',
    'img[alt*="认证"]',
    '[title*="认证"]',
    '[data-e2e="user-verified"]',
    '.verified-badge'
  ].join(',');
  const verifiedNode = Array.from(profileRoot.querySelectorAll(badgeSelector)).find(isVisible) || null;
  const authContainer = verifiedNode && verifiedNode.closest(
    '[data-e2e="user-info-verify"],[data-e2e="user-info-authentication"],[data-e2e="user-verified"]'
  );
  const label = boundedText(
    (authContainer && authContainer.innerText) ||
    (verifiedNode && (
      verifiedNode.getAttribute('aria-label') ||
      verifiedNode.getAttribute('alt') ||
      verifiedNode.getAttribute('title') ||
      verifiedNode.innerText
    ))
  );
  const genericLabels = new Set(['认证', '已认证', '认证徽章']);
  const negativeLabels = new Set(['false', '未认证', '无认证', 'not verified']);
  return {
    profile_url: location.href,
    sec_uid: pathMatch[1],
    nickname: visibleText(profileRoot, ['[data-e2e="user-title"]', 'h1', '[data-e2e="user-info-title"]', '.user-title']),
    signature: visibleText(profileRoot, ['[data-e2e="user-signature"]', '[data-e2e="user-desc"]', '.signature', '.user-desc']),
    follower_count: visibleText(profileRoot, ['[data-e2e="user-info-follower"]', '[data-e2e="user-follower"]', '.follower-count', '[title*="粉丝"]']),
    aweme_count: visibleText(profileRoot, ['[data-e2e="user-info-post-count"]', '[data-e2e="user-post-count"]', '.post-count', '[title*="作品"]']),
    total_favorited: visibleText(profileRoot, ['[data-e2e="user-info-like"]', '[data-e2e="user-like"]', '.like-count', '[title*="获赞"]']),
    dom_verified_badge: verifiedNode
      ? (label && negativeLabels.has(label.toLowerCase())
        ? null
        : (label && !genericLabels.has(label) ? label : true))
      : null
  };
};
"""

_DOM_PROFILE_EXPRESSION = (
    "(() => {\n" + _DOM_PROFILE_HELPERS + "\nreturn readProfile();\n})()"
)

_DOM_CARDS_EXPRESSION = "(() => {\n" + _DOM_PROFILE_HELPERS + r"""
const cards = Array.from(
  document.querySelectorAll(
    '[data-e2e="user-post-item"],' +
    '[data-e2e="user-post"],' +
    '[data-e2e="aweme-item"],' +
    '.user-post-item,' +
    '.aweme-item,' +
    '[class*="user-post-item"],' +
    '[class*="aweme-item"],' +
    'li[data-aid],' +
    'div[data-aid]'
  )
).filter(isVisible).map(root => {
  const a = Array.from(
    root.querySelectorAll('a[href*="/video/"],a[href*="/note/"],a[href*="/aweme/"]')
  ).find(isVisible) || null;
  if (!a) return null;
  const pinSelectors = [
    '[data-e2e="video-card-top"]',
    '[aria-label="置顶"]',
    '[data-e2e="pinned-badge"]',
    '.pinned-badge',
    '[title*="置顶"]'
  ];
  const pinNode = pinSelectors.map(s => root.querySelector(s)).find(isVisible);
  const isPinned = pinNode && pinNode.getClientRects().length > 0 ? true : null;
  return {
    href: a.href,
    text: (a.getAttribute('aria-label') || a.getAttribute('title') || a.innerText || '').trim(),
    is_pinned: isPinned,
    statistics: {
      digg_count: visibleText(root, ['[data-e2e="video-like-count"]', '[aria-label^="点赞"]', '[data-e2e="like-count"]', '.like-count']),
      comment_count: visibleText(root, ['[data-e2e="video-comment-count"]', '[aria-label^="评论"]', '[data-e2e="comment-count"]', '.comment-count']),
      collect_count: visibleText(root, ['[data-e2e="video-collect-count"]', '[aria-label^="收藏"]', '[data-e2e="collect-count"]', '.collect-count']),
      share_count: visibleText(root, ['[data-e2e="video-share-count"]', '[aria-label^="分享"]', '[data-e2e="share-count"]', '.share-count'])
    }
  };
}).filter(Boolean);
return {
  cards,
  profile: readProfile()
};
})()"""

_DOM_DETAIL_EXPRESSION = r"""(() => {
const isVisible = node => Boolean(node && node.getClientRects().length > 0);
const pathMatch = location.pathname.match(/^\/(video|note)\/(\d+)\/?$/);
if (!pathMatch) return null;
const detailRootSelectors = [
  '[data-e2e="video-detail"]',
  '[data-e2e="note-detail"]',
  'main',
  '[data-e2e="aweme-detail"]',
  '.video-detail',
  '.note-detail',
  '#detail'
];
const detailRoot = detailRootSelectors.map(s => document.querySelector(s)).find(isVisible) || null;
if (!detailRoot) return null;
const visibleText = selectors => {
  const list = Array.isArray(selectors) ? selectors : [selectors];
  for (const sel of list) {
    const node = Array.from(detailRoot.querySelectorAll(sel)).find(isVisible);
    if (node) {
      return (node.getAttribute('aria-label') || node.getAttribute('title') || node.innerText || '').trim() || null;
    }
  }
  return null;
};
const tagNodes = Array.from(detailRoot.querySelectorAll(
  '[data-e2e="video-tag"],[data-e2e="note-tag"],a[href*="/hashtag/"],[data-e2e="tag-link"],.tag-link'
)).filter(isVisible);
const textExtra = tagNodes.map(node => ({
  hashtag_name: (node.innerText || node.getAttribute('aria-label') || '')
    .replace(/^#|#$/g, '').trim()
})).filter(item => item.hashtag_name);
return {
  aweme_id: pathMatch[2],
  share_url: location.href,
  desc: visibleText(['[data-e2e="video-desc"]','[data-e2e="note-desc"]','h1','[data-e2e="aweme-desc"]','.desc']),
  text_extra: textExtra,
  statistics: {
    digg_count: visibleText(['[data-e2e="video-digg"]','[aria-label^="点赞"]','[data-e2e="like-count"]','.digg-count']),
    comment_count: visibleText(['[data-e2e="video-comment"]','[aria-label^="评论"]','[data-e2e="comment-count"]','.comment-count']),
    collect_count: visibleText(['[data-e2e="video-collect"]','[aria-label^="收藏"]','[data-e2e="collect-count"]','.collect-count']),
    share_count: visibleText(['[data-e2e="video-share"]','[aria-label^="分享"]','[data-e2e="share-count"]','.share-count'])
  }
};
})()"""

_PROFILE_HINT_KEYS = {
    "account_id",
    "account_name",
    "profile_url",
    "sec_uid",
    "unique_id",
    "uid",
    "nickname",
    "signature",
    "followers",
    "follower_count",
    "post_count",
    "aweme_count",
    "total_favorited",
    "verified",
    "custom_verify",
    "enterprise_verify_reason",
}


def canonical_post_url(post_id: Any, kind: str = "video") -> str:
    """Build a query-free public evidence URL from a validated Douyin post ID."""
    value = str(post_id or "")
    if not _POST_ID.fullmatch(value) or kind not in {"video", "note"}:
        return ""
    return f"https://www.douyin.com/{kind}/{value}"


def _item_id(item: dict[str, Any]) -> Optional[str]:
    value = item.get("aweme_id") or item.get("aweme_id_str")
    text = str(value) if value is not None else ""
    return text if _POST_ID.fullmatch(text) else None


def _account_post_item_id(item: dict[str, Any]) -> Optional[str]:
    """Bind every supplied public identity alias to one numeric post ID."""
    identifiers: list[str] = []
    for key in ("aweme_id", "aweme_id_str"):
        value = item.get(key)
        if value is None or value == "":
            continue
        text = str(value)
        if _POST_ID.fullmatch(text) is None:
            return None
        identifiers.append(text)
    if not identifiers or len(set(identifiers)) != 1:
        return None
    item_id = identifiers[0]
    reference = _post_reference_from_public_url(str(item.get("share_url") or ""))
    if reference is not None and reference[1] != item_id:
        return None
    return item_id


def _is_trustworthy_aweme(item: dict[str, Any]) -> bool:
    """Require an ID plus at least one credible public post field group."""
    if _item_id(item) is None:
        return False
    if isinstance(item.get("desc"), str):
        return True
    if item.get("create_time") is not None:
        try:
            float(item["create_time"])
        except (TypeError, ValueError):
            pass
        else:
            return True
    statistics = item.get("statistics")
    if isinstance(statistics, dict) and any(key in statistics for key in _KNOWN_STATISTICS):
        return True
    video = item.get("video")
    if isinstance(video, dict) and any(key in video for key in _KNOWN_VIDEO_FIELDS):
        return True
    images = item.get("images")
    return isinstance(images, list) and bool(images)


def _is_missing(value: Any) -> bool:
    return value is None or value == "" or value == []


def _merge_missing(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Recursively fill only absent values, preserving earlier reliable data."""
    merge_missing_dict(existing, incoming, treat_empty_dict_missing=False)


def _dedup_merge_aweme_items(
    items: Iterable[dict[str, Any]],
    id_fn: Callable[[dict[str, Any]], Optional[str]] = _item_id,
) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for item in items:
        item_id = id_fn(item)
        if item_id is None:
            continue
        if item_id not in unique:
            unique[item_id] = copy.deepcopy(item)
        else:
            _merge_missing(unique[item_id], item)
    return list(unique.values())


def _verification_strength(value: Any) -> int:
    if isinstance(value, str) and value.strip():
        return 3
    if value is True:
        return 2
    if value is False:
        return 1
    return 0


def _account_id_strength(profile: dict[str, Any]) -> int:
    if _is_missing(profile.get("account_id")):
        return 0
    visibility = profile.get("field_visibility")
    if isinstance(visibility, dict) and visibility.get("account_id") == "visible":
        return 2
    return 1


def _normalize_profile_conflicts(
    raw_conflicts: Any,
    selected_values: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Bound and deduplicate conflicting counter observations to at most 16 ints."""
    if not isinstance(raw_conflicts, dict):
        return {}
    clean: dict[str, dict[str, Any]] = {}
    for field_name in _PROFILE_CONFLICT_FIELDS:
        entry = raw_conflicts.get(field_name)
        values = entry.get("observed_values") if isinstance(entry, dict) else None
        selected = selected_values.get(field_name)
        if not isinstance(values, list) or type(selected) is not int or selected < 0:
            continue
        unique: list[int] = []
        for observed in values:
            if (
                type(observed) is int
                and observed >= 0
                and observed not in unique
                and len(unique) < 16
            ):
                unique.append(observed)
        if selected not in unique:
            unique.insert(0, selected)
        if len(unique) >= 2:
            clean[field_name] = {
                "selected": selected,
                "observed_values": unique[:16],
            }
    return clean


def _merge_profile_evidence(
    existing: dict[str, Any], incoming: dict[str, Any]
) -> None:
    """Fill gaps, upgrade strong identity evidence, and disclose counters."""
    existing_verified = existing.get("verified")
    incoming_verified = incoming.get("verified")
    existing_account_strength = _account_id_strength(existing)
    incoming_account_strength = _account_id_strength(incoming)
    incoming_account_id = incoming.get("account_id")
    counter_pairs = {
        "followers": (existing.get("followers"), incoming.get("followers")),
        "post_count": (existing.get("post_count"), incoming.get("post_count")),
        "total_likes": (
            dig(existing, "platform_metrics", "total_likes"),
            dig(incoming, "platform_metrics", "total_likes"),
        ),
    }
    _merge_missing(existing, incoming)
    if incoming_account_strength > existing_account_strength:
        existing["account_id"] = copy.deepcopy(incoming_account_id)
    if _verification_strength(incoming_verified) > _verification_strength(existing_verified):
        existing["verified"] = copy.deepcopy(incoming_verified)

    metrics = existing.get("platform_metrics")
    if not isinstance(metrics, dict):
        metrics = {}
        existing["platform_metrics"] = metrics
    conflicts = metrics.get("profile_conflicts")
    conflicts = copy.deepcopy(conflicts) if isinstance(conflicts, dict) else {}
    incoming_conflicts = dig(incoming, "platform_metrics", "profile_conflicts")
    if isinstance(incoming_conflicts, dict):
        for field_name in _PROFILE_CONFLICT_FIELDS:
            entry = incoming_conflicts.get(field_name)
            values = entry.get("observed_values") if isinstance(entry, dict) else None
            if not isinstance(values, list):
                continue
            current = conflicts.setdefault(field_name, {"observed_values": []})
            for value in values:
                if (
                    type(value) is int
                    and value >= 0
                    and value not in current["observed_values"]
                    and len(current["observed_values"]) < 16
                ):
                    current["observed_values"].append(value)
    for field_name, (selected, observed) in counter_pairs.items():
        if (
            type(selected) is int
            and type(observed) is int
            and selected >= 0
            and observed >= 0
            and selected != observed
        ):
            current = conflicts.setdefault(field_name, {"observed_values": []})
            for value in (selected, observed):
                if value not in current["observed_values"]:
                    current["observed_values"].append(value)

    selected_values = {
        "followers": existing.get("followers"),
        "post_count": existing.get("post_count"),
        "total_likes": metrics.get("total_likes"),
    }
    clean_conflicts = _normalize_profile_conflicts(conflicts, selected_values)
    visibility = existing.get("field_visibility")
    if not isinstance(visibility, dict):
        visibility = {}
        existing["field_visibility"] = visibility
    for field_name in clean_conflicts:
        visibility[field_name] = "partial"
    if clean_conflicts:
        metrics["profile_conflicts"] = clean_conflicts
    else:
        metrics.pop("profile_conflicts", None)


def _first_present(source: dict[str, Any], *keys: str) -> Any:
    """Return the first present value without discarding explicit zero/false."""
    for key in keys:
        if key in source and source[key] is not None:
            return source[key]
    return None


def _public_text(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    return text or None


def _public_count(value: Any) -> Optional[int]:
    """Parse a displayed public count while rejecting booleans and structures."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value) if math.isfinite(value) and value >= 0 else None
    match = _VISIBLE_METRIC_NUMBER.search(str(value))
    if match is None:
        return None
    text = match.group(0).replace(" ", "").replace(",", "")
    multiplier = 100_000_000 if "亿" in text else 10_000 if "万" in text else 1
    try:
        parsed = float(text.replace("亿", "").replace("万", ""))
    except ValueError:
        return None
    return int(parsed * multiplier) if math.isfinite(parsed) and parsed >= 0 else None


_NEGATIVE_CERTIFICATION_LABELS = frozenset(
    {"false", "未认证", "无认证", "not verified"}
)
_GENERIC_CERTIFICATION_LABELS = frozenset({"认证", "已认证", "认证徽章"})


def _certification_text(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    if (
        not text
        or len(text) > 120
        or any(ord(char) < 32 or ord(char) == 127 for char in text)
        or text.casefold() in _NEGATIVE_CERTIFICATION_LABELS
    ):
        return None
    return text


def _verification_type_status(value: Any) -> Optional[bool]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value in (0, -1):
        return False
    return True if value > 0 else None


def _verification_evidence(
    value: dict[str, Any], *, allow_dom_badge: bool = False
) -> tuple[bool | str | None, Optional[str], Any]:
    supplied_metrics = value.get("platform_metrics")
    metrics = supplied_metrics if isinstance(supplied_metrics, dict) else {}
    for key in ("enterprise_verify_reason", "custom_verify"):
        raw_text = value.get(key) if key in value else metrics.get(key)
        text = _certification_text(raw_text)
        if text is not None:
            return text, key, text

    if allow_dom_badge:
        badge = (
            value.get("dom_verified_badge")
            if "dom_verified_badge" in value
            else metrics.get("dom_verified_badge")
        )
        if badge is True:
            return True, "dom_verified_badge", True
        label = _certification_text(badge)
        if label is not None:
            verified = True if label in _GENERIC_CERTIFICATION_LABELS else label
            return verified, "dom_verified_badge", badge

    verified = value.get("verified")
    if isinstance(verified, bool):
        return verified, None, None

    if "verification_type" in value:
        status = _verification_type_status(value.get("verification_type"))
        if status is not None:
            return status, None, None
    nested = value.get("verification") or value.get("verify_info")
    if isinstance(nested, dict):
        status = _verification_type_status(nested.get("type"))
        if status is not None:
            return status, None, None
    return None, None, None


def _public_verified(
    value: dict[str, Any], *, allow_dom_badge: bool = False
) -> bool | str | None:
    return _verification_evidence(value, allow_dom_badge=allow_dom_badge)[0]


def sanitize_profile_raw(
    value: Any,
    requested_url: str,
    *,
    allow_dom_badge: bool = False,
) -> Optional[dict[str, Any]]:
    """Bind one profile candidate to the requested account and allowlist fields."""
    canonical_url = canonical_profile_url("douyin", requested_url)
    if canonical_url is None or not isinstance(value, dict):
        return None
    requested_sec_uid = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    supplied_metrics = value.get("platform_metrics")
    metrics = supplied_metrics if isinstance(supplied_metrics, dict) else {}
    supplied_sec_uid = _public_text(
        _first_present(value, "sec_uid")
        if "sec_uid" in value
        else metrics.get("sec_uid")
    )
    supplied_url = _first_present(value, "profile_url", "share_url")
    supplied_canonical = (
        canonical_profile_url("douyin", supplied_url)
        if isinstance(supplied_url, str)
        else None
    )

    if supplied_sec_uid is not None and supplied_sec_uid != requested_sec_uid:
        return None
    if supplied_url is not None and supplied_canonical != canonical_url:
        return None
    if supplied_sec_uid is None and supplied_canonical is None:
        return None

    unique_id = _public_text(
        _first_present(value, "unique_id")
        if "unique_id" in value
        else metrics.get("unique_id")
    )
    uid = _public_text(
        _first_present(value, "uid") if "uid" in value else metrics.get("uid")
    )
    explicit_account_id = _public_text(value.get("account_id"))
    account_id = explicit_account_id or unique_id or supplied_sec_uid
    account_name = _public_text(_first_present(value, "account_name", "nickname"))
    bio = _public_text(_first_present(value, "bio", "signature"))
    followers = _public_count(_first_present(value, "followers", "follower_count"))
    post_count = _public_count(_first_present(value, "post_count", "aweme_count"))
    total_likes = _public_count(
        value.get("total_favorited")
        if "total_favorited" in value
        else metrics.get("total_likes")
    )
    verified, verification_source, verification_source_value = (
        _verification_evidence(value, allow_dom_badge=allow_dom_badge)
    )

    public_metrics: dict[str, Any] = {
        key: metric_value
        for key, metric_value in (
            ("total_likes", total_likes),
            ("sec_uid", supplied_sec_uid),
            ("unique_id", unique_id),
            ("uid", uid),
        )
        if metric_value is not None
    }
    clean_conflicts = _normalize_profile_conflicts(
        metrics.get("profile_conflicts"),
        {
            "followers": followers,
            "post_count": post_count,
            "total_likes": total_likes,
        },
    )
    if clean_conflicts:
        public_metrics["profile_conflicts"] = clean_conflicts
    if verification_source is not None:
        public_metrics[verification_source] = verification_source_value

    def counter_visibility(name: str, count_val: Optional[int]) -> str:
        if name in clean_conflicts:
            return "partial"
        return "visible" if count_val is not None else "hidden"

    return {
        "platform": "douyin",
        "account_id": account_id,
        "account_name": account_name,
        "profile_url": canonical_url,
        "bio": bio,
        "verified": verified,
        "followers": followers,
        "post_count": post_count,
        "platform_metrics": public_metrics,
        "field_visibility": {
            "account_id": (
                "visible"
                if unique_id is not None
                or (
                    explicit_account_id is not None
                    and explicit_account_id != supplied_sec_uid
                )
                else "partial"
                if account_id is not None
                else "hidden"
            ),
            "account_name": "visible" if account_name is not None else "hidden",
            "bio": "visible" if bio is not None else "hidden",
            "verified": "visible" if verified is not None else "hidden",
            "followers": counter_visibility("followers", followers),
            "post_count": counter_visibility("post_count", post_count),
            "total_likes": counter_visibility("total_likes", total_likes),
        },
    }


def extract_profile_raw(data: Any, requested_url: str) -> Optional[dict[str, Any]]:
    """Extract and merge only account-bound, allowlisted public profile facts."""
    merged: Optional[dict[str, Any]] = None

    def walk(node: Any, depth: int = 0) -> None:
        nonlocal merged
        if depth > 10:
            return
        if isinstance(node, dict):
            if _PROFILE_HINT_KEYS.intersection(node):
                candidate = sanitize_profile_raw(node, requested_url)
                if candidate is not None:
                    if merged is None:
                        merged = candidate
                    else:
                        _merge_profile_evidence(merged, candidate)
            for child in node.values():
                walk(child, depth + 1)
        elif isinstance(node, list):
            for child in node:
                walk(child, depth + 1)

    walk(data)
    return sanitize_profile_raw(merged, requested_url) if merged is not None else None


def extract_aweme_items(data: Any) -> list[dict[str, Any]]:
    """Find, validate, merge, and de-duplicate known list/detail response shapes."""
    found: list[dict[str, Any]] = []

    def walk(value: Any, depth: int = 0) -> None:
        if depth > 10:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if key in _ITEM_LIST_KEYS and isinstance(child, list):
                    found.extend(
                        item
                        for item in child
                        if isinstance(item, dict) and _is_trustworthy_aweme(item)
                    )
                elif key in _ITEM_DETAIL_KEYS and isinstance(child, dict):
                    if _is_trustworthy_aweme(child):
                        found.append(child)
                else:
                    walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth + 1)

    walk(data)
    return _dedup_merge_aweme_items(found)


def _is_allowed_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(
        host == suffix or host.endswith("." + suffix)
        for suffix in _ALLOWED_RESPONSE_HOSTS
    )


def _post_reference_from_public_url(url: str) -> Optional[tuple[str, str]]:
    """Return a validated public post kind and ID without retaining URL secrets."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if (
        parsed.scheme.lower() != "https"
        or parsed.username is not None
        or parsed.password is not None
        or not _is_allowed_host(parsed.hostname or "")
    ):
        return None
    match = _POST_PATH.fullmatch(parsed.path)
    if match is None:
        return None
    return match.group("kind"), match.group("post_id")


def canonical_post_url_for_item(item: dict[str, Any], post_id: Any) -> str:
    """Prefer an ID-matching safe share path, then infer image notes."""
    value = str(post_id or "")
    if not _POST_ID.fullmatch(value):
        return ""
    reference = _post_reference_from_public_url(str(item.get("share_url") or ""))
    if reference is not None and reference[1] == value:
        return canonical_post_url(value, reference[0])
    note_media = item.get("images") or item.get("image_post_info")
    kind = "note" if isinstance(note_media, (dict, list)) and bool(note_media) else "video"
    return canonical_post_url(value, kind)


def _visible_metric_value(value: Any) -> Any:
    """Keep an explicit displayed number while removing its accessible label."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    match = _VISIBLE_METRIC_NUMBER.search(str(value))
    return match.group(0).replace(" ", "") if match else None


def extract_dom_items(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert allowlisted visible cards into minimal, non-inferred post data."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for card in cards:
        reference = _post_reference_from_public_url(str(card.get("href") or ""))
        if reference is None:
            continue
        kind, post_id = reference
        if post_id in seen:
            continue
        seen.add(post_id)
        visible_stats: dict[str, Any] = {}
        supplied_stats = card.get("statistics")
        if isinstance(supplied_stats, dict):
            for key in _KNOWN_STATISTICS:
                value = _visible_metric_value(supplied_stats.get(key))
                if value is not None:
                    visible_stats[key] = value
        out.append(
            {
                "aweme_id": post_id,
                "desc": str(card.get("text") or "").strip(),
                "share_url": canonical_post_url(post_id, kind),
                "statistics": visible_stats,
                "is_top": True if card.get("is_pinned") is True else None,
                "_collection_source": "dom",
            }
        )
    return out
