"""Shared task identity and user-supplied analysis-goal contracts."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import unicodedata
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit


MAX_ANALYSIS_GOAL_BYTES = 500
PUBLIC_PAGE_DISCLAIMER = (
    "本报告基于公开页面快照，不代表账号后台真实曝光、触达、完播或转化数据。"
)
AUTHORIZED_DISCLAIMER = (
    "本报告基于账号本人授权 OpenAPI 返回的公开来源证据，"
    "不代表账号后台真实曝光、触达、完播或转化数据。"
)
TAX_FORMAT: frozenset[str] = frozenset({
    "talking_head",
    "tutorial",
    "commentary",
    "interview",
    "vlog",
    "news",
    "review",
    "compilation",
    "animation",
    "gameplay",
    "image_text",
    "live_clip",
    "other",
})
TAX_FUNNEL: frozenset[str] = frozenset({
    "awareness",
    "education",
    "engagement",
    "conversion",
    "retention",
    "unknown",
})
TAX_HOOK: frozenset[str] = frozenset({
    "question",
    "contradiction",
    "result_first",
    "pain_point",
    "controversy",
    "list",
    "curiosity",
    "authority",
    "story",
    "none",
    "unknown",
})
_BILIBILI_PROFILE_RE = re.compile(
    r"https://space\.bilibili\.com/([1-9][0-9]*)(?:[/?#].*)?\Z"
)
_BILIBILI_SHORT_RE = re.compile(
    r"https://b23\.tv/[A-Za-z0-9_-]+(?:[/?#].*)?\Z"
)
_DIAGNOSTIC_CODE_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


# Task status 枚举的单一来源。run_pipeline / collect / analyze 等模块必须从这里导入，
# 不要在本模块外独立定义以免 drift。
TASK_STATUSES: frozenset[str] = frozenset({
    "CREATED",
    "COLLECTING",
    "NORMALIZING",
    "ANALYZING",
    "COMPLETED",
    "PARTIAL",
    "FAILED",
})

# Stop reason 枚举的单一来源。collect.py / run_pipeline.py 都从 collectors._constants
# 引入 STOP_* 单常量；但下游 pipeline / 分析层需要做白名单校验时使用本枚举，
# 避免对未知 stop_reason 拼接到错误消息或下游 panic。
STOP_REASONS: frozenset[str] = frozenset({
    "LOGIN_REQUIRED",
    "VERIFICATION_REQUIRED",
    "RATE_LIMITED",
    "ACCOUNT_UNAVAILABLE",
    "ACCESS_RESTRICTED",
    "PARSER_FAILED",
    "NO_PUBLIC_CONTENT",
    "OPENAPI_ERROR",
    "UNSUPPORTED_PLATFORM",
    "ADAPTER_UNAVAILABLE",
    "INTERNAL_ERROR",
})

# 分析层能继续往下走的 task_status（与 STOP_REASONS 配合用于安全错误消息）。
ANALYZABLE_TASK_STATUSES: frozenset[str] = frozenset({"COMPLETED", "PARTIAL"})

# 清洗后消息中的三种固定取值：MISSING（输入为 None）/ UNKNOWN（不在白名单）/ 原值。
LABEL_MISSING: str = "null"
LABEL_UNKNOWN: str = "INVALID"

# 类型契约：safe_*_label 只返回这三类字面量，调用方无需再校验。
LabelLiteral = str  # 实际取值为 LABEL_MISSING | LABEL_UNKNOWN | STOP_REASONS/TASK_STATUSES 成员


def safe_stop_reason_label(value: object) -> LabelLiteral:
    """Render a stop_reason for diagnostic messages without leaking unknowns."""
    if value is None:
        return LABEL_MISSING
    if isinstance(value, str) and value in STOP_REASONS:
        return value
    return LABEL_UNKNOWN


def safe_task_status_label(value: object) -> LabelLiteral:
    """Render a task_status for diagnostic messages."""
    if value is None:
        return LABEL_MISSING
    if isinstance(value, str) and value in TASK_STATUSES:
        return value
    return LABEL_UNKNOWN


def is_valid_diagnostic_code(value: object) -> bool:
    """Return whether ``value`` matches the safe uppercase diagnostic grammar."""
    return isinstance(value, str) and _DIAGNOSTIC_CODE_RE.fullmatch(value) is not None


def safe_diagnostic_code(value: object) -> str | None:
    """Return ``value`` if it is a valid diagnostic code, otherwise None."""
    return value if is_valid_diagnostic_code(value) else None  # type: ignore[return-value]


def is_valid_platform_response_code(value: object) -> bool:
    """Return whether ``value`` is a bounded non-boolean integer status code."""
    return type(value) is int and -999_999 <= value <= 999_999


def safe_platform_response_code(value: object) -> int | None:
    """Keep a bounded numeric platform code without response text or headers."""
    return value if is_valid_platform_response_code(value) else None  # type: ignore[return-value]


class TaskContractError(ValueError):
    """A task field is malformed and must be rejected before side effects."""


def resolve_profile_url(
    value: str, *, redirect_resolver: Callable[[str], str]
) -> str:
    """Resolve an allowlisted Bilibili short link to one canonical profile."""
    if not isinstance(value, str):
        raise ValueError("URL is not a supported public profile")
    candidate = value.strip()
    direct = _BILIBILI_PROFILE_RE.fullmatch(candidate)
    if direct is not None:
        return f"https://space.bilibili.com/{direct.group(1)}"
    if _BILIBILI_SHORT_RE.fullmatch(candidate) is None:
        raise ValueError("URL is not a supported public profile")
    resolved = redirect_resolver(candidate)
    if not isinstance(resolved, str):
        raise ValueError("URL is not a supported public profile")
    target = _BILIBILI_PROFILE_RE.fullmatch(resolved.strip())
    if target is None:
        raise ValueError("URL is not a supported public profile")
    parsed = urlsplit(resolved.strip())
    if parsed.scheme != "https" or parsed.netloc != "space.bilibili.com":
        raise ValueError("URL is not a supported public profile")
    return f"https://space.bilibili.com/{target.group(1)}"


def validate_analysis_goal(value: object) -> str | None:
    """Return a normalized optional goal, rejecting unsafe or ambiguous text."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TaskContractError("analysis_goal 必须是字符串")
    normalized = unicodedata.normalize("NFKC", value).strip()
    if not normalized:
        raise TaskContractError("analysis_goal 不能为空")
    if len(normalized.encode("utf-8")) > MAX_ANALYSIS_GOAL_BYTES:
        raise TaskContractError("analysis_goal 过长")
    if any(unicodedata.category(char).startswith("C") for char in normalized):
        raise TaskContractError("analysis_goal 不允许控制字符")
    return normalized


def validate_task_id_platform(platform: object) -> str:
    """Validate the platform namespace without allocating a task identifier."""
    if not isinstance(platform, str) or re.fullmatch(
        r"[a-z][a-z0-9_-]{0,31}", platform
    ) is None:
        raise TaskContractError("platform 无法用于 task_id")
    return platform


def new_task_id(platform: str) -> str:
    """Create a nonempty, collision-resistant task identifier."""
    platform = validate_task_id_platform(platform)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{platform}-{timestamp}-{secrets.token_hex(8)}"


def account_output_key(platform: str, canonical_url: str) -> str:
    """Return a non-sensitive stable key for the default task directory."""
    path = urlsplit(canonical_url).path.rstrip("/")
    identity = path.rsplit("/", 1)[-1]
    material = (identity or canonical_url).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:12]


class DuplicateJSONKeyError(ValueError):
    """Raised when a JSON object repeats a key."""


class NonFiniteJSONConstantError(ValueError):
    """Raised when JSON contains NaN, Infinity, or -Infinity."""


def _reject_nonfinite_json_constant(value: str) -> object:
    raise NonFiniteJSONConstantError(f"non-standard numeric constant {value}")


def _reject_duplicate_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJSONKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _has_lone_surrogate_str(value: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _contains_lone_surrogate(root: object) -> bool:
    stack: list[object] = [root]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if _has_lone_surrogate_str(current):
                return True
        elif isinstance(current, list):
            stack.extend(current)
        elif isinstance(current, dict):
            for key, item in current.items():
                if isinstance(key, str) and _has_lone_surrogate_str(key):
                    return True
                stack.append(item)
    return False


def strict_json_loads(text: str) -> object:
    """Parse JSON while rejecting NaN/Infinity, duplicate keys, and lone surrogates."""
    if not isinstance(text, str):
        raise TypeError("JSON input must be str")
    parsed = json.loads(
        text,
        parse_constant=_reject_nonfinite_json_constant,
        object_pairs_hook=_reject_duplicate_json_pairs,
    )
    if _contains_lone_surrogate(parsed):
        raise ValueError("lone UTF-16 surrogate in JSON")
    return parsed
