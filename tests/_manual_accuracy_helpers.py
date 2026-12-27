from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sys
from contextlib import ExitStack, contextmanager
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from dataclasses import dataclass

    from analysis.normalize import CSV_COLUMNS as CSV_COLUMNS
    from analysis.normalize import normalize_in_memory as normalize_in_memory
    from collectors.url_policy import canonical_item_url as canonical_item_url
    from csv_contract import deserialize_csv_row as deserialize_csv_row
    from immutable_workspace import (
        ANALYSIS_ARTIFACTS as ANALYSIS_ARTIFACTS,
    )
    from immutable_workspace import (
        FORMAT as FORMAT,
    )
    from immutable_workspace import (
        VerifiedWorkspaceReader as VerifiedWorkspaceReader,
    )
    from immutable_workspace import (
        WorkspaceError as WorkspaceError,
    )

    @dataclass(frozen=True)
    class BoundSnapshot:
        collection_digest: str
        analysis_digest: str
        platform: str
        profile: dict[str, Any]
        source_posts: list[dict[str, Any]]
        normalized_posts: list[dict[str, Any]]
        analysis: dict[str, Any]
        collection_task: dict[str, Any]
        analysis_task: dict[str, Any]
        markdown: str
        html: str

    class AcceptanceError(ValueError):
        """The workspaces or truth artifact cannot support an acceptance score."""

    COLLECTION_ARTIFACTS: frozenset[str] = frozenset()
    COLLECTION_REQUIRED: frozenset[str] = frozenset()
    ANALYSIS_REQUIRED: frozenset[str] = frozenset()
    PROFILE_FIELDS: tuple[str, ...] = ()
    DOUYIN_PROFILE_FIELDS: tuple[str, ...] = ()
    PLATFORM_POST_FIELDS: dict[str, tuple[str, ...]] = {}
    OBSERVATION_FIELDS: frozenset[str] = frozenset()
    OBSERVATION_STATES: frozenset[str] = frozenset()
    MIN_POST_SAMPLE: int = 10
    SELECTION_METHOD: str = ""
    TRUTH_SCHEMA: str = ""
    _MARKDOWN_HTML_COMMENT: re.Pattern[str] = re.compile("")
    _MARKDOWN_FENCED_CODE: re.Pattern[str] = re.compile("")
    _MARKDOWN_INLINE_LINK: re.Pattern[str] = re.compile("")

def _bind_host_globals(host_globals: dict[str, Any]) -> None:
    g = globals()
    for k, v in host_globals.items():
        g[k] = v
    host_mod = sys.modules.get("tests.manual_accuracy_check")
    if host_mod is not None:
        sys.modules["manual_accuracy_check"] = host_mod
        if hasattr(host_mod, "AcceptanceError"):
            g["AcceptanceError"] = host_mod.AcceptanceError
    if "BoundSnapshot" not in g:
        try:
            import tests.manual_accuracy_check as _mac
            if hasattr(_mac, "BoundSnapshot"):
                g["BoundSnapshot"] = _mac.BoundSnapshot
        except ImportError:
            _repo_root = str(Path(__file__).resolve().parent.parent)
            if _repo_root not in sys.path:
                sys.path.insert(0, _repo_root)
            try:
                import tests.manual_accuracy_check as _mac
                if hasattr(_mac, "BoundSnapshot"):
                    g["BoundSnapshot"] = _mac.BoundSnapshot
            except ImportError:
                pass
    if "prepare_truth" in g and g["prepare_truth"].__defaults__:
        g["prepare_truth"].__defaults__ = (g.get("MIN_POST_SAMPLE", 20),)

def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard numeric constant {value}")
def _strict_json(payload: bytes, label: str) -> Any:
    try:
        return json.loads(
            payload.decode("utf-8"), parse_constant=_reject_constant
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise AcceptanceError(f"{label} is not strict UTF-8 JSON") from exc
def _json_object(payload: bytes, label: str) -> dict[str, Any]:
    value = _strict_json(payload, label)
    if not isinstance(value, dict):
        raise AcceptanceError(f"{label} must be a JSON object")
    return value
def _jsonl(payload: bytes, label: str) -> list[dict[str, Any]]:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AcceptanceError(f"{label} is not UTF-8") from exc
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        value = _strict_json(line.encode("utf-8"), f"{label}:{line_number}")
        if not isinstance(value, dict):
            raise AcceptanceError(f"{label}:{line_number} must be an object")
        rows.append(value)
    return rows
def _csv_rows(payload: bytes, label: str) -> list[dict[str, Any]]:
    try:
        text = payload.decode("utf-8")
        raw_rows = list(csv.DictReader(io.StringIO(text)))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise AcceptanceError(f"{label} is not valid UTF-8 CSV") from exc
    try:
        return [deserialize_csv_row(row) for row in raw_rows]
    except (TypeError, ValueError) as exc:
        raise AcceptanceError(f"{label} contains an invalid row") from exc
def _payload(reader: VerifiedWorkspaceReader, relative: str) -> bytes:
    artifact = reader.read(relative)
    if artifact.payload is None:
        raise AcceptanceError(f"{relative} is missing")
    return artifact.payload
def _manifested(reader: VerifiedWorkspaceReader) -> set[str]:
    return {item["path"] for item in reader.manifest.get("artifacts", [])}
@contextmanager
def _bound_snapshot(
    collection_dir: Path | str, analysis_dir: Path | str
) -> Iterator[BoundSnapshot]:
    stack = ExitStack()
    try:
        collection = stack.enter_context(
            VerifiedWorkspaceReader.open(
                str(collection_dir), allowed_artifacts=COLLECTION_ARTIFACTS
            )
        )
        analysis_reader = stack.enter_context(
            VerifiedWorkspaceReader.open(
                str(analysis_dir), allowed_artifacts=ANALYSIS_ARTIFACTS
            )
        )
    except WorkspaceError as exc:
        stack.close()
        raise AcceptanceError(f"workspace verification failed: {exc}") from exc

    with stack:
        if not COLLECTION_REQUIRED.issubset(_manifested(collection)):
            raise AcceptanceError("collection workspace is incomplete")
        if not ANALYSIS_REQUIRED.issubset(_manifested(analysis_reader)):
            raise AcceptanceError("analysis workspace is incomplete")

        collection_profile = _payload(collection, "source/profile.json")
        collection_posts = _payload(collection, "source/posts.jsonl")
        collection_task = _payload(collection, "task.json")
        if _payload(analysis_reader, "source/profile.json") != collection_profile:
            raise AcceptanceError("analysis profile is not bound to collection")
        if _payload(analysis_reader, "source/posts.jsonl") != collection_posts:
            raise AcceptanceError("analysis posts are not bound to collection")
        if (
            _payload(analysis_reader, "source/collection-task.json")
            != collection_task
        ):
            raise AcceptanceError("analysis task source is not bound to collection")

        provenance = _json_object(
            _payload(analysis_reader, "source/collection-provenance.json"),
            "source/collection-provenance.json",
        )
        source_task = _json_object(collection_task, "collection task.json")
        derived_task = _json_object(
            _payload(analysis_reader, "task.json"), "analysis task.json"
        )
        if not (
            provenance.get("source_format") == FORMAT
            and provenance.get("collection_commit_sha256")
            == collection.source_digest
            and provenance.get("source_task_id") == source_task.get("task_id")
            and derived_task.get("collection_commit_sha256")
            == collection.source_digest
            and derived_task.get("source_task_id") == source_task.get("task_id")
        ):
            raise AcceptanceError("analysis provenance does not bind collection")
        expected_source_inventory = [
            {
                "path": item["path"],
                "size": item["size"],
                "sha256": item["sha256"],
            }
            for item in collection.manifest["artifacts"]
        ]
        if provenance.get("source_manifest_artifacts") != expected_source_inventory:
            raise AcceptanceError(
                "analysis provenance manifest inventory does not bind collection"
            )

        profile = _json_object(collection_profile, "source/profile.json")
        platform = profile.get("platform") or source_task.get("platform")
        if not isinstance(platform, str) or platform not in {
            "bilibili",
            "douyin",
            "weibo",
        }:
            raise AcceptanceError("workspace platform is invalid")
        if derived_task.get("platform") != platform:
            raise AcceptanceError("analysis platform does not bind collection")
        source_status = source_task.get("task_status")
        source_is_partial = source_status == "PARTIAL"
        source_stop_reason = source_task.get("stop_reason")
        if not (
            isinstance(source_task.get("task_id"), str)
            and bool(source_task["task_id"])
            and source_status in {"COMPLETED", "PARTIAL"}
            and (
                not source_is_partial
                or (
                    isinstance(source_stop_reason, str)
                    and bool(source_stop_reason)
                )
            )
            and source_task.get("platform") == platform
            and source_task.get("profile_url") == profile.get("profile_url")
        ):
            raise AcceptanceError("collection task is not assessable or coherent")
        phase_results = derived_task.get("phase_results")
        derived_status = derived_task.get("task_status")
        partial_reasons = derived_task.get("partial_reasons")
        phases_are_assessable = (
            isinstance(phase_results, dict)
            and set(phase_results)
            == {
                "collection_input",
                "normalization",
                "analysis",
                "render",
                "validation",
            }
            and phase_results.get("collection_input") == "VERIFIED"
            and phase_results.get("normalization")
            in {"COMPLETED", "PARTIAL"}
            and phase_results.get("analysis") in {"COMPLETED", "PARTIAL"}
            and phase_results.get("render") == "COMPLETED"
            and phase_results.get("validation") == "COMPLETED"
        )
        derived_is_partial = derived_status == "PARTIAL"
        partial_reasons_are_valid = (
            isinstance(partial_reasons, list)
            and all(
                isinstance(reason, str) and bool(reason)
                for reason in partial_reasons
            )
            and len(partial_reasons) == len(set(partial_reasons))
            and (
                (derived_is_partial and bool(partial_reasons))
                or (derived_status == "COMPLETED" and not partial_reasons)
            )
        )
        upstream_status_is_bound = (
            not source_is_partial
            or (
                derived_is_partial
                and isinstance(partial_reasons, list)
                and "UPSTREAM_COLLECTION_PARTIAL" in partial_reasons
            )
        )
        completed_status_is_coherent = (
            derived_status != "COMPLETED"
            or (
                isinstance(phase_results, dict)
                and source_status == "COMPLETED"
                and phase_results.get("normalization") == "COMPLETED"
                and phase_results.get("analysis") == "COMPLETED"
            )
        )
        if not (
            isinstance(derived_task.get("task_id"), str)
            and bool(derived_task["task_id"])
            and derived_status in {"COMPLETED", "PARTIAL"}
            and phases_are_assessable
            and partial_reasons_are_valid
            and upstream_status_is_bound
            and completed_status_is_coherent
        ):
            raise AcceptanceError("analysis task is not completed or coherent")

        analysis_payload = _json_object(
            _payload(analysis_reader, "analysis.json"), "analysis.json"
        )
        coverage = analysis_payload.get("evidence_coverage")
        if not isinstance(coverage, dict):
            raise AcceptanceError("analysis evidence coverage is missing")
        selected_count = coverage.get("selected_count")
        complete_count = coverage.get("complete_count")
        missing_count = coverage.get("missing_count")
        missing_ids = coverage.get("missing_post_ids")
        rate = coverage.get("rate")
        coverage_is_complete = (
            type(selected_count) is int
            and type(complete_count) is int
            and type(missing_count) is int
            and selected_count >= 0
            and complete_count == selected_count
            and missing_count == 0
            and isinstance(missing_ids, list)
            and missing_ids == []
            and coverage.get("status") == "COMPLETE"
            and (
                (selected_count == 0 and rate is None)
                or (selected_count > 0 and rate == 1.0)
            )
        )
        raw_core_insights = analysis_payload.get("core_insights")
        core_evidence_count = (
            sum(
                len(item.get("evidence", []))
                for item in raw_core_insights
                if isinstance(item, dict)
                and isinstance(item.get("evidence"), list)
            )
            if isinstance(raw_core_insights, list)
            else -1
        )
        if not coverage_is_complete or selected_count != core_evidence_count:
            raise AcceptanceError("analysis evidence coverage is incoherent")

        try:
            markdown = _payload(
                analysis_reader, "account-analysis-report.md"
            ).decode("utf-8")
            html = _payload(analysis_reader, "dashboard.html").decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AcceptanceError("rendered report is not UTF-8") from exc

        snapshot = BoundSnapshot(
            collection_digest=collection.source_digest,
            analysis_digest=analysis_reader.source_digest,
            platform=platform,
            profile=profile,
            source_posts=_jsonl(collection_posts, "source/posts.jsonl"),
            normalized_posts=_csv_rows(
                _payload(analysis_reader, "normalized-posts.csv"),
                "normalized-posts.csv",
            ),
            analysis=analysis_payload,
            collection_task=source_task,
            analysis_task=derived_task,
            markdown=markdown,
            html=html,
        )
        yield snapshot
        try:
            collection.verify_unchanged()
            analysis_reader.verify_unchanged()
        except WorkspaceError as exc:
            raise AcceptanceError("workspace changed during acceptance") from exc
def _profile_fields(platform: str) -> tuple[str, ...]:
    return DOUYIN_PROFILE_FIELDS if platform == "douyin" else PROFILE_FIELDS
def _post_fields(platform: str) -> tuple[str, ...]:
    try:
        return PLATFORM_POST_FIELDS[platform]
    except KeyError as exc:
        raise AcceptanceError("workspace platform is unsupported") from exc
def _blank_observation() -> dict[str, Any]:
    return {"state": None, "page_text": None, "value": None}
def _eligible_posts(snapshot: BoundSnapshot) -> list[dict[str, Any]]:
    eligible: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in snapshot.normalized_posts:
        post_id = row.get("post_id")
        if (
            not isinstance(post_id, str)
            or not post_id
            or post_id in seen
            or row.get("collection_status") != "SUCCESS"
        ):
            continue
        canonical_url = canonical_item_url(
            snapshot.platform, row.get("post_url"), post_id
        )
        if canonical_url is None:
            continue
        seen.add(post_id)
        eligible.append({**row, "post_url": canonical_url})
    return eligible
def _selection_key(snapshot: BoundSnapshot, post_id: str) -> str:
    material = (
        snapshot.collection_digest
        + "\0"
        + snapshot.platform
        + "\0"
        + post_id
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
def _core_insights(snapshot: BoundSnapshot) -> list[dict[str, Any]]:
    value = snapshot.analysis.get("core_insights")
    if value is None:
        value = []
    if not isinstance(value, list):
        raise AcceptanceError("core insights must be a list")
    insights = list(value)
    business = snapshot.analysis.get("business_insights")
    if (
        snapshot.analysis.get("business_insight_status") == "completed"
        and isinstance(business, dict)
    ):
        positioning = business.get("account_positioning")
        if not isinstance(positioning, dict):
            raise AcceptanceError("completed business positioning is missing")
        for field in (
            "target_audience",
            "content_domain",
            "value_proposition",
            "persona_expression",
            "follow_reason",
        ):
            claim = positioning.get(field)
            if not (
                isinstance(claim, dict)
                and isinstance(claim.get("statement"), str)
                and bool(claim["statement"])
                and isinstance(claim.get("evidence"), list)
            ):
                raise AcceptanceError(
                    f"completed business positioning {field} is invalid"
                )
            insights.append(
                {
                    "id": f"positioning-{field}",
                    "statement": claim["statement"],
                    "evidence": [
                        {
                            "post_id": evidence.get("post_id"),
                            "url": evidence.get("url"),
                        }
                        for evidence in claim["evidence"]
                        if isinstance(evidence, dict)
                    ],
                }
            )
    seen: set[str] = set()
    for index, insight in enumerate(insights, start=1):
        if not (
            isinstance(insight, dict)
            and isinstance(insight.get("id"), str)
            and bool(insight["id"])
            and isinstance(insight.get("statement"), str)
            and bool(insight["statement"])
            and isinstance(insight.get("evidence"), list)
        ):
            raise AcceptanceError(f"core insight {index} is invalid")
        if insight["id"] in seen:
            raise AcceptanceError("core insight IDs must be unique")
        seen.add(insight["id"])
    return insights
def prepare_truth(
    collection_dir: Path | str,
    analysis_dir: Path | str,
    *,
    sample_size: int = 20,
) -> dict[str, Any]:
    """Create an empty deterministic review form; never copy expected values."""
    if (
        isinstance(sample_size, bool)
        or not isinstance(sample_size, int)
        or sample_size < MIN_POST_SAMPLE
        or sample_size > 100
    ):
        raise AcceptanceError("sample size must be an integer from 10 to 100")

    with _bound_snapshot(collection_dir, analysis_dir) as snapshot:
        eligible = sorted(
            _eligible_posts(snapshot),
            key=lambda row: _selection_key(snapshot, row["post_id"]),
        )
        if len(eligible) < sample_size:
            raise AcceptanceError(
                f"fewer than {sample_size} eligible SUCCESS posts"
            )
        selected = eligible[:sample_size]
        insights: list[dict[str, Any]] = []
        for raw_insight in _core_insights(snapshot):
            if not isinstance(raw_insight, dict):
                continue
            insight_id = raw_insight.get("id")
            statement = raw_insight.get("statement")
            evidence = raw_insight.get("evidence")
            if not (
                isinstance(insight_id, str)
                and insight_id
                and isinstance(statement, str)
                and statement
                and isinstance(evidence, list)
            ):
                continue
            prepared_evidence = []
            for raw_evidence in evidence:
                if not isinstance(raw_evidence, dict):
                    continue
                prepared_evidence.append(
                    {
                        "post_id": raw_evidence.get("post_id"),
                        "url": raw_evidence.get("url"),
                        "opened": None,
                        "owner_matches_profile": None,
                        "content_matches_post": None,
                    }
                )
            insights.append(
                {
                    "insight_id": insight_id,
                    "statement": statement,
                    "statement_verdict": None,
                    "evidence": prepared_evidence,
                    "note": "",
                }
            )

        return {
            "schema": TRUTH_SCHEMA,
            "platform": snapshot.platform,
            "collection_commit_sha256": snapshot.collection_digest,
            "analysis_commit_sha256": snapshot.analysis_digest,
            "reviewer": {"id": None, "reviewed_at": None},
            "selection": {
                "method": SELECTION_METHOD,
                "sample_size": sample_size,
                "post_ids": [row["post_id"] for row in selected],
            },
            "profile": {
                "page_url": snapshot.profile.get("profile_url"),
                "observed_at": None,
                "fields": {
                    field: _blank_observation()
                    for field in _profile_fields(snapshot.platform)
                },
            },
            "posts": [
                {
                    "post_id": row["post_id"],
                    "page_url": row["post_url"],
                    "observed_at": None,
                    "fields": {
                        field: _blank_observation()
                        for field in _post_fields(snapshot.platform)
                    },
                }
                for row in selected
            ],
            "insights": insights,
        }
def _timezone_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value or len(value) > 64:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None
def _safe_reviewer(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 200
        and not any(ord(char) < 32 for char in value)
    )
def _nested_value(value: dict[str, Any], dotted_field: str) -> Any:
    current: Any = value
    for part in dotted_field.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current
def _visibility(value: dict[str, Any], dotted_field: str) -> Any:
    visibility = value.get("field_visibility")
    if not isinstance(visibility, dict):
        return None
    return visibility.get(dotted_field.split(".")[-1])
def _validate_observation(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != OBSERVATION_FIELDS:
        raise AcceptanceError(f"{label} observation inventory is invalid")
    state = value.get("state")
    if state not in OBSERVATION_STATES:
        raise AcceptanceError(f"{label} observation is incomplete")
    if state == "visible":
        page_text = value.get("page_text")
        if not isinstance(page_text, str) or not page_text.strip():
            raise AcceptanceError(f"{label} visible page_text is missing")
        if value.get("value") is None:
            raise AcceptanceError(f"{label} visible value must not be null")
    elif value.get("page_text") is not None or value.get("value") is not None:
        raise AcceptanceError(f"{label} not-visible value must be null")
    try:
        json.dumps(value.get("value"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AcceptanceError(f"{label} value is not strict JSON") from exc
    return value
def _validate_typed_value(
    *, scope: str, platform: str, field: str, value: Any
) -> None:
    def nonnegative_integer(candidate: Any) -> bool:
        return (
            type(candidate) is int
            and candidate >= 0
        )

    string_fields = {
        "account_id",
        "account_name",
        "bio",
        "post_id",
        "post_url",
        "title",
        "text",
        "published_at",
        "content_type",
    }
    integer_fields = {
        "followers",
        "post_count",
        "platform_metrics.total_likes",
        "views",
        "likes",
        "comments",
        "favorites",
        "shares",
        "coins",
        "danmaku",
    }
    valid = False
    if field in string_fields:
        valid = isinstance(value, str)
    elif field in integer_fields:
        valid = nonnegative_integer(value)
    elif field == "verified":
        valid = type(value) is bool
    elif field == "duration_seconds":
        valid = (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
            and value >= 0
        )
    elif field == "hashtags":
        valid = isinstance(value, list) and all(
            isinstance(item, str) for item in value
        )
    if not valid:
        raise AcceptanceError(
            f"{scope}.{field} has an invalid visible value type for {platform}"
        )
def _value_matches(actual: Any, expected: Any) -> bool:
    if isinstance(actual, float) and not math.isfinite(actual):
        return False
    return type(actual) is type(expected) and actual == expected
def _score_observation(
    *,
    actual: Any,
    visibility: Any,
    observation: dict[str, Any],
) -> bool:
    if observation["state"] == "visible":
        return visibility == "visible" and _value_matches(
            actual, observation["value"]
        )
    return actual is None and visibility == "hidden"
def _markdown_link_targets(markdown: str) -> set[str]:
    without_comments = _MARKDOWN_HTML_COMMENT.sub("", markdown)
    without_fences = _MARKDOWN_FENCED_CODE.sub("\n", without_comments)
    without_inline_code = re.sub(r"`[^`\r\n]*`", "", without_fences)
    return set(_MARKDOWN_INLINE_LINK.findall(without_inline_code))
class _AnchorTargetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.targets: set[str] = set()

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() != "a":
            return
        for name, value in attrs:
            if name.lower() == "href" and isinstance(value, str):
                self.targets.add(value)
def _html_link_targets(markup: str) -> set[str]:
    parser = _AnchorTargetParser()
    parser.feed(markup)
    parser.close()
    return parser.targets
def _pipeline_integrity(snapshot: BoundSnapshot) -> dict[str, Any]:
    source_payload = b"".join(
        (
            json.dumps(
                row, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            + "\n"
        ).encode("utf-8")
        for row in snapshot.source_posts
    )
    try:
        expected_rows = normalize_in_memory(
            snapshot.profile, source_payload
        ).rows
    except (TypeError, ValueError) as exc:
        raise AcceptanceError("source posts cannot be normalized") from exc
    mismatches: list[dict[str, Any]] = []
    expected_by_id: dict[str, dict[str, Any]] = {}
    for row in expected_rows:
        post_id = row.get("post_id")
        if not isinstance(post_id, str) or not post_id:
            mismatches.append(
                {"post_id": post_id, "field": "invalid_source_post_id"}
            )
        elif post_id in expected_by_id:
            mismatches.append(
                {"post_id": post_id, "field": "duplicate_source_post_id"}
            )
        else:
            expected_by_id[post_id] = row
    normalized_by_id: dict[str, dict[str, Any]] = {}
    for row in snapshot.normalized_posts:
        post_id = row.get("post_id")
        if not isinstance(post_id, str) or not post_id:
            mismatches.append(
                {"post_id": post_id, "field": "invalid_normalized_post_id"}
            )
        elif post_id in normalized_by_id:
            mismatches.append(
                {
                    "post_id": post_id,
                    "field": "duplicate_normalized_post_id",
                }
            )
        else:
            normalized_by_id[post_id] = row
    for post_id in sorted(set(expected_by_id) | set(normalized_by_id)):
        expected = expected_by_id.get(post_id)
        normalized = normalized_by_id.get(post_id)
        if expected is None or normalized is None:
            mismatches.append({"post_id": post_id, "field": "row_presence"})
            continue
        extra_fields = set(normalized) - set(CSV_COLUMNS) - {"_visibility"}
        for field in sorted(extra_fields):
            mismatches.append(
                {"post_id": post_id, "field": f"unexpected:{field}"}
            )
        for field in CSV_COLUMNS:
            if field not in normalized or not _value_matches(
                normalized.get(field), expected.get(field)
            ):
                mismatches.append({"post_id": post_id, "field": field})
    return {
        "verdict": "PASS" if not mismatches else "FAIL",
        "source_count": len(expected_rows),
        "normalized_count": len(snapshot.normalized_posts),
        "mismatches": mismatches,
    }
