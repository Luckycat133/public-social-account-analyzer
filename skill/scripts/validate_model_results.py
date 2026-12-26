#!/usr/bin/env python3
"""Batch-lint external model result files and report every detectable error."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from analysis import analyze
from csv_contract import normalize_hashtags
from immutable_workspace import (
    ANALYSIS_ARTIFACTS, COMPLETE_NAME, FORMAT, MANIFEST_NAME,
    VerifiedWorkspaceReader, WorkspaceError,
)
from run_pipeline import COLLECTION_ARTIFACTS
from task_contract import TAX_FORMAT, TAX_FUNNEL, TAX_HOOK


def _load(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def collect_taxonomy_errors(posts: list[dict], results: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(results, list):
        return ["root: expected JSON array"]
    expected = {str(post.get("post_id")) for post in posts}
    seen: set[str] = set()
    required = {
        "post_id", "topic", "format", "funnel_stage", "hook_type",
        "series_name", "is_original", "has_product_placement",
        "analysis_labels", "classification_confidence",
    }
    for index, item in enumerate(results, start=1):
        label = f"item[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: expected object")
            continue
        missing = sorted(required - set(item))
        extra = sorted(set(item) - required - {"classification_version"})
        if missing:
            errors.append(f"{label}: missing fields {', '.join(missing)}")
        if extra:
            errors.append(f"{label}: extra fields {', '.join(extra)}")
        post_id = item.get("post_id")
        if not isinstance(post_id, str) or post_id not in expected:
            errors.append(f"{label}.post_id: unknown parent")
        elif post_id in seen:
            errors.append(f"{label}.post_id: duplicate {post_id}")
        else:
            seen.add(post_id)
        if item.get("format") not in TAX_FORMAT:
            errors.append(f"{label}.format: invalid enum")
        if item.get("funnel_stage") not in TAX_FUNNEL:
            errors.append(f"{label}.funnel_stage: invalid enum")
        if item.get("hook_type") not in TAX_HOOK:
            errors.append(f"{label}.hook_type: invalid enum")
        topic = item.get("topic")
        if not isinstance(topic, str) or not topic.strip() or (
            topic != "unknown"
            and not (
                2 <= len(topic) <= 10
                and re.search(r"[\u3400-\u4dbf\u4e00-\u9fff]", topic)
            )
        ):
            errors.append(f"{label}.topic: invalid topic")
        series_name = item.get("series_name")
        if series_name is not None and not isinstance(series_name, str):
            errors.append(f"{label}.series_name: expected string or null")
        for field in ("is_original", "has_product_placement"):
            value = item.get(field)
            if value is not None and not isinstance(value, bool):
                errors.append(f"{label}.{field}: expected boolean or null")
        labels = item.get("analysis_labels")
        if not isinstance(labels, list) or not all(
            isinstance(value, str) for value in labels
        ):
            errors.append(f"{label}.analysis_labels: expected string array")
        version = item.get("classification_version")
        if version is not None and version != "llm-1":
            errors.append(f"{label}.classification_version: expected llm-1")
        confidence = item.get("classification_confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            errors.append(f"{label}.classification_confidence: expected 0..1")
        if isinstance(post_id, str) and post_id in expected:
            parent = next(
                post for post in posts if str(post.get("post_id")) == post_id
            )
            if parent.get("platform") == "bilibili":
                if (
                    analyze._public_opening_evidence(parent) is None
                    and item.get("hook_type") != "unknown"
                ):
                    errors.append(f"{label}.hook_type lacks public evidence")
                if item.get("is_original") is not analyze._public_originality(parent):
                    errors.append(f"{label}.is_original conflicts with public evidence")
                metrics = parent.get("platform_metrics")
                metrics = metrics if isinstance(metrics, dict) else {}
                expected_series = metrics.get("series_name")
                if not isinstance(expected_series, str) or not expected_series.strip():
                    expected_series = None
                if item.get("series_name") != expected_series:
                    errors.append(f"{label}.series_name conflicts with public evidence")
    missing_ids = sorted(expected - seen)
    if missing_ids:
        errors.append(f"coverage: missing parent IDs {', '.join(missing_ids)}")
    topics = [item.get("topic") for item in results if isinstance(item, dict) and item.get("topic") != "unknown"]
    counts = {topic: topics.count(topic) for topic in set(topics)}
    singleton_rate = sum(value == 1 for value in counts.values()) / len(counts) if counts else 0
    if len(results) >= 15 and (len(counts) > 10 or singleton_rate > 0.6):
        errors.append("taxonomy quality: topics are too fragmented")
    return errors


def _business_evidence_entries(results: dict[str, Any]):
    positioning = results.get("account_positioning")
    if isinstance(positioning, dict):
        for name, claim in positioning.items():
            if isinstance(claim, dict):
                yield f"account_positioning.{name}", claim.get("evidence")
    patterns = results.get("performance_patterns")
    if isinstance(patterns, list):
        for index, pattern in enumerate(patterns, start=1):
            if isinstance(pattern, dict):
                yield f"performance_patterns[{index}]", pattern.get("evidence")
    for field in ("topic_ideas", "content_modes", "experiments"):
        values = results.get(field)
        if isinstance(values, list):
            for index, item in enumerate(values, start=1):
                if isinstance(item, dict):
                    yield f"{field}[{index}]", item.get("evidence")


def collect_business_errors(
    results: Any,
    *,
    posts: list[dict] | None = None,
    high_ids: set[str] | None = None,
    low_ids: set[str] | None = None,
    expected_collection_digest: str | None = None,
    expected_classification_digest: str | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(results, dict):
        return ["root: expected JSON object"]
    ranges = {"topic_ideas": (3, 8, "topic"), "content_modes": (2, 5, "mode"), "experiments": (2, 4, "experiment")}
    for field, (minimum, maximum, prefix) in ranges.items():
        values = results.get(field)
        if not isinstance(values, list):
            errors.append(f"{field}: expected array")
            continue
        if not minimum <= len(values) <= maximum:
            errors.append(f"{field}: expected {minimum}..{maximum} items")
        for index, item in enumerate(values, start=1):
            if not isinstance(item, dict):
                errors.append(f"{field}[{index}]: expected object")
            elif item.get("id") != f"{prefix}-{index:02d}":
                errors.append(f"{field}[{index}].id: expected {prefix}-{index:02d}")
            evidence = item.get("evidence") if isinstance(item, dict) else None
            if not isinstance(evidence, list) or not evidence:
                errors.append(f"{field}[{index}].evidence: required")
    if results.get("schema_version") != 1:
        errors.append("schema_version: expected 1")
    if posts is None:
        return errors

    by_id = {str(post.get("post_id")): post for post in posts}
    high_ids = high_ids or set()
    low_ids = low_ids or set()
    for label, evidence_list in _business_evidence_entries(results):
        if not isinstance(evidence_list, list):
            continue
        for index, raw in enumerate(evidence_list, start=1):
            evidence_label = f"{label}.evidence[{index}]"
            if isinstance(raw, dict):
                excerpt = raw.get("excerpt")
                if isinstance(excerpt, str) and any(ord(char) < 32 for char in excerpt):
                    errors.append(f"{evidence_label}: excerpt contains control character")
                post_id = raw.get("post_id")
                source_field = raw.get("source_field")
                parent = by_id.get(post_id) if isinstance(post_id, str) else None
                if (
                    parent is not None
                    and source_field in analyze._BUSINESS_SOURCE_FIELDS
                    and isinstance(excerpt, str)
                ):
                    source_value = parent.get(source_field)
                    source_bound = (
                        excerpt in source_value
                        if isinstance(source_value, str)
                        else isinstance(source_value, list) and excerpt in source_value
                    )
                    if not source_bound:
                        errors.append(f"{evidence_label}: excerpt is not source-bound")
            try:
                analyze._validate_business_evidence(raw, by_id, evidence_label)
            except ValueError as exc:
                errors.append(f"{evidence_label}: {exc}")

    patterns = results.get("performance_patterns")
    if isinstance(patterns, list):
        for index, pattern in enumerate(patterns, start=1):
            if not isinstance(pattern, dict):
                continue
            label = f"performance_patterns[{index}]"
            pattern_id = pattern.get("id")
            group, _, dimension = (
                pattern_id.partition("-") if isinstance(pattern_id, str) else ("", "", "")
            )
            if (
                pattern.get("observability") == "supported"
                and pattern.get("limitation") is not None
            ):
                errors.append(f"{label}.limitation must be null when supported")
            allowed_ids = high_ids if group == "high" else low_ids
            evidence_list = pattern.get("evidence")
            if not isinstance(evidence_list, list):
                continue
            for evidence_index, raw in enumerate(evidence_list, start=1):
                raw_post_id = raw.get("post_id") if isinstance(raw, dict) else None
                if (
                    group in {"high", "low"}
                    and isinstance(raw_post_id, str)
                    and raw_post_id not in allowed_ids
                ):
                    errors.append(
                        f"{label}.evidence[{evidence_index}]: wrong performance group"
                    )
                try:
                    resolved = analyze._validate_business_evidence(
                        raw, by_id, f"{label}.evidence[{evidence_index}]"
                    )
                except ValueError:
                    continue
                if (
                    group in {"high", "low"}
                    and raw_post_id is None
                    and resolved["post_id"] not in allowed_ids
                ):
                    errors.append(
                        f"{label}.evidence[{evidence_index}]: wrong performance group"
                    )
                expected_field = "title" if dimension == "title" else "text"
                if dimension in {"title", "opening", "structure"} and (
                    resolved["source_field"] != expected_field
                ):
                    errors.append(
                        f"{label}.evidence[{evidence_index}]: wrong source field"
                    )
                if dimension == "opening" and resolved["source_field"] == "text":
                    text = by_id[resolved["post_id"]].get("text")
                    if not isinstance(text, str) or text.find(resolved["excerpt"]) not in range(120):
                        errors.append(
                            f"{label}.evidence[{evidence_index}]: excerpt is not in caption lead"
                        )
    if (
        isinstance(expected_collection_digest, str)
        and isinstance(expected_classification_digest, str)
    ):
        try:
            analyze.validate_business_insight_results(
                posts,
                [{"post_id": post_id} for post_id in high_ids],
                [{"post_id": post_id} for post_id in low_ids],
                {"classification_status": "completed"},
                results,
                collection_commit_sha256=expected_collection_digest,
                classification_results_sha256=expected_classification_digest,
            )
        except ValueError as exc:
            errors.append(f"authoritative contract: {exc}")
    return errors


def _parse_jsonl(text: str, label: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{label}:{number} must be a JSON object")
        records.append(value)
    return records


class _CollectionBindingError(ValueError):
    """A selected collection cannot be matched to the sealed draft."""


_PROVENANCE_PATH = "source/collection-provenance.json"
_COLLECTION_TASK_PATH = "source/collection-task.json"
_DIGEST_KEY = "collection_commit_sha256"
_BUSINESS_CONTEXT_PATH = "business-context.json"
_CLASSIFICATION_PATH = "source/classification-results.json"
_CLASSIFICATION_DIGEST_KEY = "classification_results_sha256"


def _has_artifact(directory: Path, *names: str) -> bool:
    for name in names:
        try:
            (directory / name).lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def _draft_requires_verification(draft: Path, *, business: bool) -> bool:
    # A copy interrupted after any of these landed is not a legacy export.
    traces = (COMPLETE_NAME, MANIFEST_NAME, _PROVENANCE_PATH, _COLLECTION_TASK_PATH)
    if _has_artifact(draft, *traces):
        return True
    source_claims = ("task.json", _BUSINESS_CONTEXT_PATH) if business else ("task.json",)
    for name in source_claims:
        if not _has_artifact(draft, name):
            continue
        try:
            metadata = _load(str(draft / name))
        except ValueError:
            continue
        if isinstance(metadata, dict) and _DIGEST_KEY in metadata:
            return True
    return False


def _read_draft_object(reader: VerifiedWorkspaceReader, name: str) -> dict[str, Any]:
    try:
        value = json.loads(reader.read(name).payload)
    except ValueError as exc:
        raise _CollectionBindingError("collection: sealed draft metadata is invalid") from exc
    if not isinstance(value, dict):
        raise _CollectionBindingError("collection: sealed draft metadata is invalid")
    return value


def _draft_collection_digest(
    provenance: dict[str, Any], task: dict[str, Any],
) -> str | None:
    bindings: set[str] = set()
    for source in (provenance, task):
        if _DIGEST_KEY not in source:
            continue
        digest = source[_DIGEST_KEY]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise _CollectionBindingError("collection: sealed draft has an invalid source binding")
        bindings.add(digest)
    if len(bindings) > 1:
        raise _CollectionBindingError("collection: sealed draft source bindings disagree")
    if not bindings and (
        provenance.get("source_format") == FORMAT and "source_manifest_artifacts" in provenance
    ):
        raise _CollectionBindingError("collection: sealed draft is missing its source binding")
    # A complete old draft may carry only one binding, or neither.
    return next(iter(bindings), None)


def _load_business_context(analysis_path: Path) -> dict[str, Any]:
    context_path = analysis_path.with_name(_BUSINESS_CONTEXT_PATH)
    if context_path.is_file():
        value = _load(str(context_path))
        if isinstance(value, dict):
            return value
    return {}


def _verified_business_context(
    reader: VerifiedWorkspaceReader,
    paths: set[str],
    analysis: dict[str, Any],
    context: dict[str, Any],
    collection_digest: str | None,
) -> dict[str, Any]:
    if _DIGEST_KEY in context and (
        collection_digest is None or context[_DIGEST_KEY] != collection_digest
    ):
        raise _CollectionBindingError(
            "collection: business-context.json collection_commit_sha256 disagrees with sealed source"
        )
    if collection_digest is None:
        return context
    if (
        _CLASSIFICATION_PATH not in paths
        or analysis.get("classification_status") != "completed"
    ):
        raise _CollectionBindingError(
            "collection: business results require completed classification and its sealed input"
        )

    # Like the delivery pipeline, use the exact taxonomy source bytes, not a
    # digest repeated by the prompt context or the supplied model result.
    classification = reader.read(_CLASSIFICATION_PATH).payload
    classification_digest = hashlib.sha256(classification).hexdigest()
    if (
        _CLASSIFICATION_DIGEST_KEY in context
        and context[_CLASSIFICATION_DIGEST_KEY] != classification_digest
    ):
        raise _CollectionBindingError(
            "collection: business-context.json classification_results_sha256 disagrees with sealed input"
        )
    return {
        **context,
        _DIGEST_KEY: collection_digest,
        _CLASSIFICATION_DIGEST_KEY: classification_digest,
    }


def _load_collection_draft(
    analysis_path: Path, *, business: bool,
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    draft = analysis_path.parent
    if not _draft_requires_verification(draft, business=business):
        return _load(str(analysis_path)), _load_business_context(analysis_path), None
    if analysis_path.name != "analysis.json":
        raise _CollectionBindingError("collection: use the sealed draft's analysis.json")
    with VerifiedWorkspaceReader.open(str(draft), allowed_artifacts=ANALYSIS_ARTIFACTS) as reader:
        paths = {item["path"] for item in reader.manifest["artifacts"]}

        def optional(name: str) -> dict[str, Any]:
            return _read_draft_object(reader, name) if name in paths else {}

        analysis = _read_draft_object(reader, "analysis.json")
        context = optional(_BUSINESS_CONTEXT_PATH)
        digest = _draft_collection_digest(optional(_PROVENANCE_PATH), optional("task.json"))
        if business:
            context = _verified_business_context(reader, paths, analysis, context, digest)
        return analysis, context, digest


def _collection_aware_posts(
    collection: str, analysis_posts: list[dict], expected_digest: str | None,
) -> list[dict]:
    source_path = "source/posts.jsonl"
    if expected_digest is None and not _has_artifact(
        Path(collection), COMPLETE_NAME, MANIFEST_NAME,
    ):
        legacy_path = Path(collection) / source_path
        source_posts = _parse_jsonl(legacy_path.read_text(encoding="utf-8"), str(legacy_path))
    else:
        with VerifiedWorkspaceReader.open(collection, allowed_artifacts=COLLECTION_ARTIFACTS) as reader:
            if expected_digest is not None and reader.source_digest != expected_digest:
                raise _CollectionBindingError("collection: selected workspace does not match the draft source")
            source_posts = _parse_jsonl(reader.read(source_path).payload.decode("utf-8"), source_path)
    source_by_id = {str(post.get("post_id")): post for post in source_posts}
    merged: list[dict] = []
    for analyzed in analysis_posts:
        post_id = str(analyzed.get("post_id"))
        value = dict(analyzed)
        source = source_by_id.get(post_id)
        if source is not None:
            for field in (
                "platform", "title", "text", "hashtags", "is_repost",
                "platform_metrics", "collected_at",
            ):
                if field in source:
                    raw = source[field]
                    # Match the pipeline's legacy tag parsing before exact evidence lookup.
                    if field == "hashtags" and isinstance(raw, str):
                        raw = normalize_hashtags(raw)
                    value[field] = raw
        merged.append(value)
    return merged


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis", required=True, help="draft analysis.json")
    parser.add_argument(
        "--collection",
        help="可选采集工作区；启用原文、表现分组与 caption lead 校验",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--taxonomy", help="taxonomy result JSON")
    group.add_argument("--business", help="business result JSON")
    args = parser.parse_args()
    analysis_path = Path(args.analysis)
    expected_digest = None
    if args.collection or args.business:
        try:
            analysis, context, expected_digest = _load_collection_draft(
                analysis_path, business=bool(args.business),
            )
            posts = analysis.get("posts", [])
            if args.collection:
                posts = _collection_aware_posts(args.collection, posts, expected_digest)
        except (WorkspaceError, OSError):
            print(json.dumps({"valid": False, "error_count": 1,
                              "errors": ["collection: could not verify the draft or selected workspace"]}))
            return 2
        except _CollectionBindingError as exc:
            print(json.dumps({"valid": False, "error_count": 1, "errors": [str(exc)]}))
            return 2
    else:
        analysis = _load(args.analysis)
        context = _load_business_context(analysis_path)
        posts = analysis.get("posts", [])
    results = _load(args.taxonomy or args.business)
    high_ids = {
        str(item.get("post_id"))
        for item in analysis.get("high_performance", [])
        if isinstance(item, dict)
    }
    low_ids = {
        str(item.get("post_id"))
        for item in analysis.get("low_performance", [])
        if isinstance(item, dict)
    }
    errors = (
        collect_taxonomy_errors(posts, results)
        if args.taxonomy
        else collect_business_errors(
            results,
            posts=posts if args.collection or expected_digest is not None else None,
            high_ids=high_ids,
            low_ids=low_ids,
            expected_collection_digest=context.get(_DIGEST_KEY),
            expected_classification_digest=context.get(_CLASSIFICATION_DIGEST_KEY),
        )
    )
    print(json.dumps({"valid": not errors, "error_count": len(errors), "errors": errors}, ensure_ascii=False, indent=2))
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
