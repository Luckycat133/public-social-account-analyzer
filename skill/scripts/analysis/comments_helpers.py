"""Deterministic parsing, ledger, and semantic validation helpers for comments."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Tuple

from analysis.evidence import _canonical_post_evidence_url
from analysis.numeric import rnd
from task_contract import DuplicateJSONKeyError, strict_json_loads

COMMENT_FIELDS = (
    "comment_id",
    "parent_post_id",
    "parent_post_url",
    "author",
    "text",
    "likes",
    "published_at",
    "collected_at",
)

COMMENT_COVERAGE_FIELDS = (
    "author",
    "text",
    "likes",
    "published_at",
    "collected_at",
)

COMMENT_LEDGER_FIELDS = (
    "attempted_posts",
    "comments_collected",
    "empty_results",
    "failures",
    "per_post_limit",
)

COMMENT_STOP_REASONS = frozenset(
    {
        "LOGIN_REQUIRED",
        "VERIFICATION_REQUIRED",
        "RATE_LIMITED",
        "ACCESS_RESTRICTED",
    }
)

COMMENT_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
COMMENT_PER_POST_LIMIT = 20
COMMENT_REPRESENTATIVE_PARENT_LIMIT = 3
COMMENT_INSIGHT_MODEL_VERSION = "llm-comment-1"
COMMENT_INSIGHT_CATEGORIES = (
    ("frequent_questions", "frequent-question", 2),
    ("controversies", "controversy", 1),
    ("needs", "need", 1),
    ("concerns", "concern", 1),
    ("follow_up_topics", "follow-up-topic", 1),
)

def _default_comment_ledger() -> Dict[str, Any]:
    return {
        "attempted_posts": 0,
        "comments_collected": 0,
        "empty_results": 0,
        "failures": 0,
        "per_post_limit": COMMENT_PER_POST_LIMIT,
        "stop_reason": None,
    }

def _comment_field_coverage(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(records)
    result: Dict[str, Any] = {}
    for field in COMMENT_COVERAGE_FIELDS:
        present = sum(1 for record in records if record.get(field) is not None)
        result[field] = {
            "present": present,
            "total": total,
            "rate": rnd(present / total, 4) if total else None,
        }
    return result

def _eligible_comment_parents(
    valid_posts: List[Dict[str, Any]], platform: Any
) -> Dict[str, str]:
    """Return distinct, unambiguous ID-bound item URLs from normalized rows."""
    if not isinstance(platform, str) or not platform:
        return {}
    candidates: Dict[str, str] = {}
    ambiguous: set[str] = set()
    for post in valid_posts:
        if post.get("platform") != platform:
            continue
        post_id = post.get("post_id")
        if not isinstance(post_id, str):
            post_id = str(post_id) if post_id is not None else ""
        post_id = post_id.strip()
        if not post_id:
            continue
        item_url = _canonical_post_evidence_url(post)
        if item_url is None:
            continue
        existing = candidates.get(post_id)
        if existing is not None and existing != item_url:
            ambiguous.add(post_id)
            continue
        candidates.setdefault(post_id, item_url)
    for post_id in ambiguous:
        candidates.pop(post_id, None)
    return candidates

_DuplicateCommentJSONKey = DuplicateJSONKeyError

def _is_nonnegative_int_or_none(value: Any) -> bool:
    return value is None or (
        not isinstance(value, bool) and isinstance(value, int) and value >= 0
    )

def _strict_comment_json(line: str, source_line: int) -> Dict[str, Any]:
    try:
        value = strict_json_loads(line)
    except DuplicateJSONKeyError as exc:
        raise ValueError(
            f"comments JSONL line {source_line} has duplicate JSON keys"
        ) from exc
    except (json.JSONDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError(
            f"comments JSONL line {source_line} is not strict UTF-8 JSON"
        ) from exc
    if not isinstance(value, dict):
        raise ValueError(f"comments JSONL line {source_line} must be an object")
    return value

def _validate_comment_timestamp(
    value: Any, *, field: str, source_line: int
) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"comments JSONL line {source_line} has invalid {field}"
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"comments JSONL line {source_line} has invalid {field}"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"comments JSONL line {source_line} has invalid {field} timezone"
        )

def _parse_comments_payload(
    payload: bytes | None,
    eligible_parents: Dict[str, str],
) -> List[Tuple[Dict[str, Any], int]]:
    if payload is None:
        return []
    if not isinstance(payload, bytes):
        raise ValueError("comments payload must be bytes")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("comments JSONL is not strict UTF-8 JSON") from exc

    records: List[Tuple[Dict[str, Any], int]] = []
    seen: set[Tuple[str, str]] = set()
    per_parent: Dict[str, int] = {}
    expected_fields = set(COMMENT_FIELDS)
    lines = [] if text == "" else text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for source_line, line in enumerate(lines, start=1):
        if not line.strip():
            raise ValueError(f"comments JSONL line {source_line} is blank")
        record = _strict_comment_json(line, source_line)
        if set(record) != expected_fields:
            raise ValueError(
                f"comments JSONL line {source_line} has invalid fields"
            )

        comment_id = record["comment_id"]
        if (
            not isinstance(comment_id, str)
            or COMMENT_ID_PATTERN.fullmatch(comment_id) is None
        ):
            raise ValueError(
                f"comments JSONL line {source_line} has invalid comment_id"
            )
        parent_post_id = record["parent_post_id"]
        parent_post_url = record["parent_post_url"]
        if (
            not isinstance(parent_post_id, str)
            or not parent_post_id
            or not isinstance(parent_post_url, str)
            or eligible_parents.get(parent_post_id) != parent_post_url
        ):
            raise ValueError(
                f"comments JSONL line {source_line} has invalid parent anchor"
            )

        for field in ("author", "text"):
            value = record[field]
            if value is not None and not isinstance(value, str):
                raise ValueError(
                    f"comments JSONL line {source_line} has invalid {field}"
                )
        likes = record["likes"]
        if not _is_nonnegative_int_or_none(likes):
            raise ValueError(
                f"comments JSONL line {source_line} has invalid likes"
            )
        for field in ("published_at", "collected_at"):
            _validate_comment_timestamp(
                record[field], field=field, source_line=source_line
            )

        key = (parent_post_id, comment_id)
        if key in seen:
            raise ValueError(
                f"comments JSONL line {source_line} is a duplicate comment"
            )
        seen.add(key)
        count = per_parent.get(parent_post_id, 0) + 1
        if count > COMMENT_PER_POST_LIMIT:
            raise ValueError(
                f"comments JSONL parent {parent_post_id} exceeds 20 records"
            )
        per_parent[parent_post_id] = count
        records.append((copy.deepcopy(record), source_line))
    return records

def _validated_comment_ledger(
    raw: Any,
    *,
    requested: bool,
    eligible_count: int,
    covered_count: int,
    comment_count: int,
    file_present: bool,
) -> Dict[str, Any]:
    missing_ledger = raw is None or raw == {}
    if missing_ledger:
        ledger = _default_comment_ledger()
    else:
        if not isinstance(raw, dict):
            raise ValueError("comment collection ledger must be an object")
        allowed = set(COMMENT_LEDGER_FIELDS) | {"stop_reason"}
        if set(raw) not in (set(COMMENT_LEDGER_FIELDS), allowed):
            raise ValueError("comment collection ledger fields are invalid")
        ledger = {key: raw[key] for key in COMMENT_LEDGER_FIELDS}
        ledger["stop_reason"] = raw.get("stop_reason")

    if not requested:
        if not missing_ledger:
            raise ValueError(
                "comment collection ledger exists although comments were not requested"
            )
        return ledger

    for field in COMMENT_LEDGER_FIELDS:
        value = ledger[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(
                f"comment collection ledger has invalid {field}"
            )
    if ledger["per_post_limit"] != COMMENT_PER_POST_LIMIT:
        raise ValueError("comment collection ledger per_post_limit must be 20")
    stop_reason = ledger["stop_reason"]
    if stop_reason is not None and stop_reason not in COMMENT_STOP_REASONS:
        raise ValueError("comment collection ledger stop_reason is invalid")

    attempted = ledger["attempted_posts"]
    empty = ledger["empty_results"]
    failures = ledger["failures"]
    if ledger["comments_collected"] != comment_count:
        raise ValueError(
            "comment collection ledger comments_collected does not match file"
        )
    if comment_count and not file_present:
        raise ValueError(
            "comment collection ledger reports comments without a file"
        )
    if attempted > eligible_count:
        raise ValueError(
            "comment collection ledger attempted_posts exceeds eligible parents"
        )
    if covered_count > attempted:
        raise ValueError(
            "comment collection ledger covered parents exceed attempted_posts"
        )
    if empty > attempted - covered_count:
        raise ValueError(
            "comment collection ledger empty_results contradict covered parents"
        )
    if stop_reason is not None and (attempted < 1 or failures < 1):
        raise ValueError(
            "comment collection ledger stop_reason lacks a failed attempt"
        )
    return ledger

def _comment_sort_key(item: Tuple[Dict[str, Any], int]):
    record, source_line = item
    likes = record.get("likes")
    return (
        likes is None,
        -likes if likes is not None else 0,
        source_line,
    )

def _representative_comments(
    records: List[Tuple[Dict[str, Any], int]]
) -> List[Dict[str, Any]]:
    winners_by_parent = {}
    best_keys = {}
    for item in records:
        record = item[0]
        text = record.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        parent = record["parent_post_id"]
        key = _comment_sort_key(item)
        if parent not in best_keys or key < best_keys[parent]:
            best_keys[parent] = key
            winners_by_parent[parent] = item
    winners = list(winners_by_parent.values())
    del best_keys
    selected = sorted(winners, key=_comment_sort_key)[
        :COMMENT_REPRESENTATIVE_PARENT_LIMIT
    ]
    result: List[Dict[str, Any]] = []
    for record, source_line in selected:
        result.append(
            {
                **copy.deepcopy(record),
                "source_artifact": "source/comments.jsonl",
                "source_line": source_line,
            }
        )
    return result

def _comment_insight_exact_fields(
    value: Any, expected: frozenset[str], label: str
) -> Dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"comment insight {label} has an invalid field inventory")
    return value

def _comment_insight_text(
    value: Any, label: str, *, maximum: int = 1000
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"comment insight {label} must be text")
    clean = value.strip()
    if not clean or len(clean) > maximum or any(ord(char) < 32 for char in clean):
        raise ValueError(f"comment insight {label} has invalid text")
    return clean

def _comment_semantic_input(
    parsed: List[Tuple[Dict[str, Any], int]],
) -> Dict[str, Any]:
    comments = []
    sampled_parent_ids = set()
    for record, source_line in parsed:
        text = record.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        parent_post_id = record["parent_post_id"]
        sampled_parent_ids.add(parent_post_id)
        comments.append(
            {
                "parent_post_id": parent_post_id,
                "parent_post_url": record["parent_post_url"],
                "comment_id": record["comment_id"],
                "source_line": source_line,
                "text": text,
            }
        )
    summary = {
        "sampled_comment_count": len(parsed),
        "usable_comment_count": len(comments),
        "parent_post_count": len(sampled_parent_ids),
    }
    digest_payload = json.dumps(
        {
            "schema_version": 1,
            "input_summary": summary,
            "comments": comments,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "input_summary": summary,
        "comments": comments,
        "semantic_input_sha256": hashlib.sha256(digest_payload).hexdigest(),
    }

def _validate_comment_insight_input_summary(
    raw: Any, expected: Dict[str, Any]
) -> Dict[str, int]:
    value = _comment_insight_exact_fields(
        raw,
        frozenset(
            {
                "sampled_comment_count",
                "usable_comment_count",
                "parent_post_count",
            }
        ),
        "input summary",
    )
    for field in value:
        if type(value[field]) is not int or value[field] < 0:
            raise ValueError(f"comment insight input summary has invalid {field}")
    if value != expected:
        raise ValueError("comment insight input summary binding is invalid")
    return copy.deepcopy(value)

def _validate_comment_insight_evidence(
    raw: Any,
    by_anchor: Dict[Tuple[str, str, int], Dict[str, Any]],
    label: str,
) -> Dict[str, Any]:
    evidence = _comment_insight_exact_fields(
        raw,
        frozenset({"parent_post_id", "comment_id", "source_line", "excerpt"}),
        f"{label} evidence",
    )
    parent_post_id = evidence.get("parent_post_id")
    comment_id = evidence.get("comment_id")
    source_line = evidence.get("source_line")
    if (
        not isinstance(parent_post_id, str)
        or not isinstance(comment_id, str)
        or type(source_line) is not int
        or source_line < 1
    ):
        raise ValueError(f"comment insight {label} has an invalid evidence anchor")
    record = by_anchor.get((parent_post_id, comment_id, source_line))
    if record is None:
        raise ValueError(f"comment insight {label} references an invalid comment")
    excerpt = _comment_insight_text(
        evidence.get("excerpt"), f"{label} evidence excerpt", maximum=200
    )
    text = record.get("text")
    if not isinstance(text, str) or excerpt not in text:
        raise ValueError(f"comment insight {label} excerpt is not source-bound")
    return {
        "parent_post_id": parent_post_id,
        "parent_post_url": record["parent_post_url"],
        "comment_id": comment_id,
        "source_line": source_line,
        "excerpt": excerpt,
        "source_artifact": "source/comments.jsonl",
    }

def _validate_comment_insight_category(
    raw: Any,
    *,
    category: str,
    prefix: str,
    minimum_evidence: int,
    by_anchor: Dict[Tuple[str, str, int], Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > 10:
        raise ValueError(f"comment insight {category} inventory is invalid")
    expected_ids = [f"{prefix}-{index:02d}" for index in range(1, len(raw) + 1)]
    actual_ids = [item.get("id") if isinstance(item, dict) else None for item in raw]
    if actual_ids != expected_ids:
        raise ValueError(f"comment insight {category} ids are invalid")
    result = []
    statements = set()
    for index, item in enumerate(raw, start=1):
        label = f"{category} item {index}"
        value = _comment_insight_exact_fields(
            item, frozenset({"id", "statement", "evidence"}), label
        )
        statement = _comment_insight_text(value.get("statement"), f"{label} statement")
        if statement in statements:
            raise ValueError(f"comment insight {category} has duplicate statements")
        statements.add(statement)
        raw_evidence = value.get("evidence")
        if (
            not isinstance(raw_evidence, list)
            or len(raw_evidence) < minimum_evidence
            or len(raw_evidence) > 20
        ):
            raise ValueError(f"comment insight {label} has invalid evidence")
        evidence = [
            _validate_comment_insight_evidence(entry, by_anchor, label)
            for entry in raw_evidence
        ]
        anchors = {
            (entry["parent_post_id"], entry["comment_id"], entry["source_line"])
            for entry in evidence
        }
        if len(anchors) != len(evidence):
            raise ValueError(f"comment insight {label} has duplicate evidence")
        result.append(
            {
                "id": expected_ids[index - 1],
                "statement": statement,
                "evidence": evidence,
            }
        )
    return result

def _pending_comment_semantic(
    parsed: List[Tuple[Dict[str, Any], int]], comments_payload: bytes | None
) -> Dict[str, Any]:
    semantic_input = _comment_semantic_input(parsed)
    return {
        "status": "pending-model",
        "model_version": None,
        "provenance": {
            "comments_source_sha256": (
                hashlib.sha256(comments_payload).hexdigest()
                if isinstance(comments_payload, bytes)
                else None
            ),
            "semantic_input_sha256": semantic_input["semantic_input_sha256"],
            "result_sha256": None,
        },
        "input_summary": semantic_input["input_summary"],
        "output_summary": None,
        "insights": None,
    }
