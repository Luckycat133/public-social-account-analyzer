#!/usr/bin/env python3
"""Prepare and verify external human truth for PRD AC-03 and AC-06.

This tool deliberately separates three claims:

* immutable-workspace/provenance integrity;
* source-to-normalized pipeline consistency;
* accuracy against values independently observed by a human on public pages.

Only the last claim can pass AC-03.  ``prepare`` creates an empty, deterministic
review form outside both sealed workspaces; ``verify`` scores a completed form.
The tool never opens a network connection and never modifies either workspace.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterator


_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _REPO_ROOT / "skill" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from csv_contract import deserialize_csv_row  # noqa: E402
from collectors.url_policy import canonical_item_url  # noqa: E402
from immutable_workspace import (  # noqa: E402
    ANALYSIS_ARTIFACTS,
    FORMAT,
    VerifiedWorkspaceReader,
    WorkspaceError,
    reject_workspace_overlap,
)
from analysis.normalize import CSV_COLUMNS, normalize_in_memory  # noqa: E402


TRUTH_SCHEMA = "public-social-account-analyzer/external-truth-v1"
SELECTION_METHOD = "commit-sha256-v1"
AC03_TARGET = 0.95
MIN_POST_SAMPLE = 10
MIN_MANUAL_INSIGHTS = 3
MAX_TRUTH_BYTES = 4 * 1024 * 1024

COLLECTION_ARTIFACTS = frozenset(
    {
        "source/profile.json",
        "source/posts.jsonl",
        "source/comments.jsonl",
        "source/index-evidence.json",
        "normalized-posts.csv",
        "task.json",
        "collection-report.md",
    }
)
COLLECTION_REQUIRED = frozenset(
    {"source/profile.json", "source/posts.jsonl", "task.json"}
)
ANALYSIS_REQUIRED = frozenset(
    {
        "source/profile.json",
        "source/posts.jsonl",
        "source/collection-task.json",
        "source/collection-provenance.json",
        "normalized-posts.csv",
        "normalized-coverage.json",
        "analysis.json",
        "account-analysis-report.md",
        "dashboard.html",
        "task.json",
        "pipeline-report.md",
    }
)
PROFILE_FIELDS = (
    "account_id",
    "account_name",
    "bio",
    "verified",
    "followers",
    "post_count",
)
DOUYIN_PROFILE_FIELDS = PROFILE_FIELDS + ("platform_metrics.total_likes",)
POST_CORE_FIELDS = (
    "post_id",
    "post_url",
    "title",
    "text",
    "published_at",
    "content_type",
)
POST_SHARED_METRIC_FIELDS = (
    "views",
    "likes",
    "comments",
)
PLATFORM_POST_FIELDS = {
    "bilibili": POST_CORE_FIELDS
    + (
        "duration_seconds",
        "hashtags",
    )
    + POST_SHARED_METRIC_FIELDS
    + (
        "favorites",
        "shares",
        "coins",
        "danmaku",
    ),
    "douyin": POST_CORE_FIELDS
    + ("duration_seconds", "hashtags")
    + POST_SHARED_METRIC_FIELDS
    + ("favorites", "shares"),
    "weibo": POST_CORE_FIELDS
    + ("hashtags",)
    + POST_SHARED_METRIC_FIELDS
    + ("shares",),
}
OBSERVATION_FIELDS = frozenset({"state", "page_text", "value"})
OBSERVATION_STATES = frozenset({"visible", "not_visible"})
_MARKDOWN_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_MARKDOWN_FENCED_CODE = re.compile(
    r"(?:^|\n)(?:```|~~~).*?(?:\n(?:```|~~~)(?:\n|$)|\Z)",
    re.DOTALL,
)
_MARKDOWN_INLINE_LINK = re.compile(
    r"(?<!!)\[[^\]\r\n]*\]\(\s*(https?://[^\s)]+)\s*\)"
)

try:
    from tests._manual_accuracy_helpers import (
        _reject_constant,
        _strict_json,
        _json_object,
        _jsonl,
        _csv_rows,
        _payload,
        _manifested,
        _bound_snapshot,
        _profile_fields,
        _post_fields,
        _blank_observation,
        _eligible_posts,
        _selection_key,
        _core_insights,
        prepare_truth,
        _timezone_timestamp,
        _safe_reviewer,
        _nested_value,
        _visibility,
        _validate_observation,
        _validate_typed_value,
        _value_matches,
        _score_observation,
        _markdown_link_targets,
        _AnchorTargetParser,
        _html_link_targets,
        _pipeline_integrity,
        _bind_host_globals,
    )
except ModuleNotFoundError:
    from _manual_accuracy_helpers import (
        _reject_constant,
        _strict_json,
        _json_object,
        _jsonl,
        _csv_rows,
        _payload,
        _manifested,
        _bound_snapshot,
        _profile_fields,
        _post_fields,
        _blank_observation,
        _eligible_posts,
        _selection_key,
        _core_insights,
        prepare_truth,
        _timezone_timestamp,
        _safe_reviewer,
        _nested_value,
        _visibility,
        _validate_observation,
        _validate_typed_value,
        _value_matches,
        _score_observation,
        _markdown_link_targets,
        _AnchorTargetParser,
        _html_link_targets,
        _pipeline_integrity,
        _bind_host_globals,
    )
class AcceptanceError(ValueError):
    """The workspaces or truth artifact cannot support an acceptance score."""

_bind_host_globals(globals())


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

def _expected_selection(snapshot: BoundSnapshot, sample_size: int) -> list[str]:
    eligible = sorted(
        _eligible_posts(snapshot),
        key=lambda row: _selection_key(snapshot, row["post_id"]),
    )
    if len(eligible) < sample_size:
        raise AcceptanceError("workspace no longer has the required sample")
    return [row["post_id"] for row in eligible[:sample_size]]


def _validate_truth_header(snapshot: BoundSnapshot, truth: Any) -> int:
    root_fields = {
        "schema",
        "platform",
        "collection_commit_sha256",
        "analysis_commit_sha256",
        "reviewer",
        "selection",
        "profile",
        "posts",
        "insights",
    }
    if not isinstance(truth, dict) or set(truth) != root_fields:
        raise AcceptanceError("truth root inventory is invalid")
    if not (
        truth.get("schema") == TRUTH_SCHEMA
        and truth.get("platform") == snapshot.platform
        and truth.get("collection_commit_sha256")
        == snapshot.collection_digest
        and truth.get("analysis_commit_sha256") == snapshot.analysis_digest
    ):
        raise AcceptanceError("truth is not bound to these workspaces")
    reviewer = truth.get("reviewer")
    if not (
        isinstance(reviewer, dict)
        and set(reviewer) == {"id", "reviewed_at"}
        and _safe_reviewer(reviewer.get("id"))
        and _timezone_timestamp(reviewer.get("reviewed_at"))
    ):
        raise AcceptanceError("truth reviewer metadata is incomplete")
    selection = truth.get("selection")
    if not isinstance(selection, dict) or set(selection) != {
        "method",
        "sample_size",
        "post_ids",
    }:
        raise AcceptanceError("truth selection inventory is invalid")
    sample_size = selection.get("sample_size")
    if (
        isinstance(sample_size, bool)
        or not isinstance(sample_size, int)
        or sample_size < MIN_POST_SAMPLE
        or selection.get("method") != SELECTION_METHOD
        or selection.get("post_ids")
        != _expected_selection(snapshot, sample_size)
    ):
        raise AcceptanceError("truth selection was not deterministically prepared")
    return sample_size


def _score_ac03(
    snapshot: BoundSnapshot, truth: dict[str, Any], sample_size: int
) -> dict[str, Any]:
    profile_truth = truth.get("profile")
    expected_profile_fields = set(_profile_fields(snapshot.platform))
    if not (
        isinstance(profile_truth, dict)
        and set(profile_truth) == {"page_url", "observed_at", "fields"}
        and profile_truth.get("page_url") == snapshot.profile.get("profile_url")
        and _timezone_timestamp(profile_truth.get("observed_at"))
        and isinstance(profile_truth.get("fields"), dict)
        and set(profile_truth["fields"]) == expected_profile_fields
    ):
        raise AcceptanceError("truth profile observation is invalid")

    checks: list[dict[str, Any]] = []
    for field in _profile_fields(snapshot.platform):
        observation = _validate_observation(
            profile_truth["fields"][field], f"profile.{field}"
        )
        if observation["state"] == "visible":
            _validate_typed_value(
                scope="profile",
                platform=snapshot.platform,
                field=field,
                value=observation["value"],
            )
        actual = _nested_value(snapshot.profile, field)
        correct = _score_observation(
            actual=actual,
            visibility=_visibility(snapshot.profile, field),
            observation=observation,
        )
        checks.append(
            {
                "scope": "profile",
                "post_id": None,
                "field": field,
                "actual": actual,
                "expected": observation["value"],
                "correct": correct,
            }
        )

    truth_posts = truth.get("posts")
    if not isinstance(truth_posts, list) or len(truth_posts) != sample_size:
        raise AcceptanceError("truth post observation count is invalid")
    normalized_by_id = {
        row.get("post_id"): row for row in snapshot.normalized_posts
    }
    expected_ids = truth["selection"]["post_ids"]
    if [row.get("post_id") for row in truth_posts if isinstance(row, dict)] != expected_ids:
        raise AcceptanceError("truth post observations do not match selection order")
    for index, truth_post in enumerate(truth_posts, start=1):
        post_id = truth_post.get("post_id")
        actual_post = normalized_by_id.get(post_id)
        canonical_url = (
            canonical_item_url(
                snapshot.platform, actual_post.get("post_url"), post_id
            )
            if isinstance(actual_post, dict)
            else None
        )
        if not (
            set(truth_post)
            == {"post_id", "page_url", "observed_at", "fields"}
            and canonical_url is not None
            and truth_post.get("page_url") == canonical_url
            and _timezone_timestamp(truth_post.get("observed_at"))
            and isinstance(truth_post.get("fields"), dict)
            and set(truth_post["fields"]) == set(_post_fields(snapshot.platform))
        ):
            raise AcceptanceError(f"truth post {index} observation is invalid")
        for field in _post_fields(snapshot.platform):
            observation = _validate_observation(
                truth_post["fields"][field], f"post {post_id}.{field}"
            )
            if observation["state"] == "visible":
                _validate_typed_value(
                    scope="post",
                    platform=snapshot.platform,
                    field=field,
                    value=observation["value"],
                )
            actual = actual_post.get(field)
            correct = _score_observation(
                actual=actual,
                visibility=_visibility(actual_post, field),
                observation=observation,
            )
            checks.append(
                {
                    "scope": "post",
                    "post_id": post_id,
                    "field": field,
                    "actual": actual,
                    "expected": observation["value"],
                    "correct": correct,
                }
            )

    correct_count = sum(item["correct"] for item in checks)
    denominator = len(checks)
    accuracy = round(correct_count / denominator, 6) if denominator else 0.0
    mismatches = [item for item in checks if not item["correct"]]
    field_accuracy = {}
    for field in sorted({item["field"] for item in checks}):
        field_checks = [item for item in checks if item["field"] == field]
        field_correct = sum(item["correct"] for item in field_checks)
        field_accuracy[field] = {
            "required": len(field_checks),
            "correct": field_correct,
            "accuracy": round(field_correct / len(field_checks), 6),
        }
    scope_accuracy = {}
    for scope, output_name in (("profile", "profile"), ("post", "posts")):
        scope_checks = [item for item in checks if item["scope"] == scope]
        scope_correct = sum(item["correct"] for item in scope_checks)
        scope_accuracy[output_name] = {
            "required": len(scope_checks),
            "correct": scope_correct,
            "accuracy": (
                round(scope_correct / len(scope_checks), 6)
                if scope_checks
                else 0.0
            ),
        }
    return {
        "verdict": "PASS" if accuracy >= AC03_TARGET else "FAIL",
        "target": AC03_TARGET,
        "sample_size": sample_size,
        "required_observations": denominator,
        "correct_observations": correct_count,
        "accuracy": accuracy,
        "scope_accuracy": scope_accuracy,
        "field_accuracy": field_accuracy,
        "mismatches": mismatches,
    }


def _score_ac06(snapshot: BoundSnapshot, truth: dict[str, Any]) -> dict[str, Any]:
    emitted = _core_insights(snapshot)
    truth_insights = truth.get("insights")
    if not isinstance(truth_insights, list):
        raise AcceptanceError("truth insights must be a list")
    emitted_ids = [
        item.get("id") if isinstance(item, dict) else None for item in emitted
    ]
    truth_ids = [
        item.get("insight_id") if isinstance(item, dict) else None
        for item in truth_insights
    ]
    if truth_ids != emitted_ids:
        raise AcceptanceError("truth insights do not match emitted insights")

    normalized_urls = {}
    for row in snapshot.normalized_posts:
        post_id = row.get("post_id")
        if not isinstance(post_id, str) or not post_id:
            continue
        if post_id in normalized_urls:
            raise AcceptanceError("normalized post IDs must be unique")
        normalized_urls[post_id] = canonical_item_url(
            snapshot.platform, row.get("post_url"), post_id
        )
    markdown_links = _markdown_link_targets(snapshot.markdown)
    html_links = _html_link_targets(snapshot.html)
    covered_insights = 0
    valid_evidence = 0
    total_evidence = 0
    failures: list[dict[str, Any]] = []
    for emitted_insight, truth_insight in zip(emitted, truth_insights):
        if not (
            isinstance(emitted_insight, dict)
            and isinstance(truth_insight, dict)
            and set(truth_insight)
            == {
                "insight_id",
                "statement",
                "statement_verdict",
                "evidence",
                "note",
            }
            and truth_insight.get("statement")
            == emitted_insight.get("statement")
            and truth_insight.get("statement_verdict")
            in {"supported", "unsupported"}
            and isinstance(truth_insight.get("note"), str)
            and isinstance(truth_insight.get("evidence"), list)
        ):
            raise AcceptanceError("truth insight observation is invalid")
        emitted_evidence = emitted_insight.get("evidence")
        if not isinstance(emitted_evidence, list):
            emitted_evidence = []
        truth_evidence = truth_insight["evidence"]
        if len(truth_evidence) != len(emitted_evidence):
            raise AcceptanceError("truth evidence count does not match insight")

        insight_valid = bool(emitted_evidence)
        for emitted_row, truth_row in zip(emitted_evidence, truth_evidence):
            if not isinstance(emitted_row, dict) or not isinstance(truth_row, dict):
                raise AcceptanceError("truth evidence row is invalid")
            if set(truth_row) != {
                "post_id",
                "url",
                "opened",
                "owner_matches_profile",
                "content_matches_post",
            }:
                raise AcceptanceError("truth evidence inventory is invalid")
            post_id = emitted_row.get("post_id")
            emitted_url = emitted_row.get("url")
            canonical_url = canonical_item_url(
                snapshot.platform, emitted_url, post_id
            )
            row_valid = bool(
                isinstance(post_id, str)
                and bool(post_id)
                and canonical_url is not None
                and emitted_url == canonical_url
                and truth_row.get("post_id") == post_id
                and truth_row.get("url") == canonical_url
                and normalized_urls.get(post_id) == canonical_url
                and truth_row.get("opened") is True
                and truth_row.get("owner_matches_profile") is True
                and truth_row.get("content_matches_post") is True
                and truth_insight.get("statement_verdict") == "supported"
                and canonical_url in markdown_links
                and canonical_url in html_links
            )
            total_evidence += 1
            if row_valid:
                valid_evidence += 1
            else:
                insight_valid = False
                failures.append(
                    {
                        "insight_id": truth_insight.get("insight_id"),
                        "post_id": post_id,
                        "url": truth_row.get("url"),
                    }
                )
        if insight_valid:
            covered_insights += 1

    emitted_count = len(emitted)
    insight_coverage = (
        round(covered_insights / emitted_count, 6) if emitted_count else 0.0
    )
    evidence_validity = (
        round(valid_evidence / total_evidence, 6) if total_evidence else 0.0
    )
    enough_emitted_insights = emitted_count >= MIN_MANUAL_INSIGHTS
    complete = bool(
        enough_emitted_insights
        and covered_insights == emitted_count
        and valid_evidence == total_evidence
        and total_evidence > 0
    )
    verdict = (
        "INCONCLUSIVE"
        if not enough_emitted_insights
        else ("PASS" if complete else "FAIL")
    )
    return {
        "verdict": verdict,
        "emitted_insight_count": emitted_count,
        "minimum_manual_insights": MIN_MANUAL_INSIGHTS,
        "covered_insight_count": covered_insights,
        "insight_coverage": insight_coverage,
        "evidence_row_count": total_evidence,
        "valid_evidence_row_count": valid_evidence,
        "evidence_validity": evidence_validity,
        "failures": failures,
    }


def _acceptance_scope(snapshot: BoundSnapshot) -> dict[str, Any]:
    """Disclose whether scores cover a complete or explicitly partial run."""
    collection_status = snapshot.collection_task.get("task_status")
    analysis_status = snapshot.analysis_task.get("task_status")
    coverage = snapshot.collection_task.get("collection_coverage")
    is_exhaustive = (
        coverage.get("is_exhaustive")
        if isinstance(coverage, dict)
        and type(coverage.get("is_exhaustive")) is bool
        else None
    )
    end_to_end_complete = bool(
        collection_status == "COMPLETED"
        and analysis_status == "COMPLETED"
    )
    if not end_to_end_complete:
        status = "PARTIAL_SOURCE_SAMPLE"
    elif is_exhaustive is False:
        status = "NON_EXHAUSTIVE_SOURCE_SAMPLE"
    else:
        status = "COMPLETE_PIPELINE_SAMPLE"
    return {
        "status": status,
        "collection_task_status": collection_status,
        "collection_stop_reason": snapshot.collection_task.get("stop_reason"),
        "collection_diagnostic_code": snapshot.collection_task.get(
            "diagnostic_code"
        ),
        "collection_is_exhaustive": is_exhaustive,
        "analysis_task_status": analysis_status,
        "analysis_partial_reasons": list(
            snapshot.analysis_task.get("partial_reasons") or []
        ),
        "end_to_end_complete": end_to_end_complete,
    }


def verify_truth(
    collection_dir: Path | str,
    analysis_dir: Path | str,
    truth: dict[str, Any],
) -> dict[str, Any]:
    """Verify one completed, externally observed truth artifact."""
    with _bound_snapshot(collection_dir, analysis_dir) as snapshot:
        sample_size = _validate_truth_header(snapshot, truth)
        integrity = _pipeline_integrity(snapshot)
        ac03 = _score_ac03(snapshot, truth, sample_size)
        ac06 = _score_ac06(snapshot, truth)
        acceptance_scope = _acceptance_scope(snapshot)
        verdicts = {
            integrity["verdict"],
            ac03["verdict"],
            ac06["verdict"],
        }
        if verdicts == {"PASS"} and acceptance_scope["end_to_end_complete"]:
            overall_verdict = "PASS"
        elif "FAIL" in verdicts:
            overall_verdict = "FAIL"
        else:
            overall_verdict = "INCONCLUSIVE"
        return {
            "schema": "public-social-account-analyzer/acceptance-result-v1",
            "platform": snapshot.platform,
            "collection_commit_sha256": snapshot.collection_digest,
            "analysis_commit_sha256": snapshot.analysis_digest,
            "pipeline_integrity": integrity,
            "ac03": ac03,
            "ac06": ac06,
            "acceptance_scope": acceptance_scope,
            "overall_verdict": overall_verdict,
        }


def load_truth(path: Path) -> dict[str, Any]:
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise AcceptanceError("truth file cannot be read") from exc
    if len(payload) > MAX_TRUTH_BYTES:
        raise AcceptanceError("truth file is too large")
    return _json_object(payload, "truth file")


def _write_new_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=False, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def _outside_workspaces(
    collection: Path, analysis: Path, output: Path
) -> None:
    try:
        reject_workspace_overlap(str(collection), str(output))
        reject_workspace_overlap(str(analysis), str(output))
    except WorkspaceError as exc:
        raise AcceptanceError(
            "truth output must be outside both sealed workspaces"
        ) from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PRD AC-03 / AC-06 external human-truth acceptance"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="create an empty review form")
    prepare.add_argument("--collection", required=True, type=Path)
    prepare.add_argument("--analysis", required=True, type=Path)
    prepare.add_argument("--out", required=True, type=Path)
    prepare.add_argument("--sample", type=int, default=MIN_POST_SAMPLE)
    verify = commands.add_parser("verify", help="score a completed review form")
    verify.add_argument("--collection", required=True, type=Path)
    verify.add_argument("--analysis", required=True, type=Path)
    verify.add_argument("--truth", required=True, type=Path)
    verify.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "prepare":
            _outside_workspaces(args.collection, args.analysis, args.out)
            prepared = prepare_truth(
                args.collection, args.analysis, sample_size=args.sample
            )
            _write_new_json(args.out, prepared)
            print(f"external truth form created: {args.out}")
            print("AC-03/AC-06 remain NOT_ASSESSED until a human completes it")
            return 0

        truth = load_truth(args.truth)
        result = verify_truth(args.collection, args.analysis, truth)
    except (AcceptanceError, OSError, WorkspaceError) as exc:
        print(f"INVALID_INPUT: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(
            "pipeline_integrity / AC-03 / AC-06: "
            f"{result['pipeline_integrity']['verdict']} / "
            f"{result['ac03']['verdict']} / {result['ac06']['verdict']}"
        )
        print(
            f"AC-03 accuracy: {result['ac03']['accuracy']:.2%} "
            f"({result['ac03']['correct_observations']}/"
            f"{result['ac03']['required_observations']})"
        )
        print(
            f"AC-06 insight/evidence coverage: "
            f"{result['ac06']['insight_coverage']:.2%} / "
            f"{result['ac06']['evidence_validity']:.2%}"
        )
        print(
            "scope: "
            f"{result['acceptance_scope']['status']} "
            f"(collection={result['acceptance_scope']['collection_task_status']}, "
            f"analysis={result['acceptance_scope']['analysis_task_status']}, "
            "exhaustive="
            f"{result['acceptance_scope']['collection_is_exhaustive']})"
        )
        print(f"overall: {result['overall_verdict']}")
    return 0 if result["overall_verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
