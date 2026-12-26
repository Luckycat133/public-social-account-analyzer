#!/usr/bin/env python3
"""Immutable, zero-dependency derived-analysis pipeline."""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from _pipeline_cli import build_pipeline_parser, dispatch_pipeline_cli
from _pipeline_helpers import (
    PipelinePayloadError,
    business_insight_json as _helper_business_insight_json,
    classification_json as _helper_classification_json,
    collection_artifact_paths as _helper_collection_artifact_paths,
    insight_json as _helper_insight_json,
    json_bytes as _helper_json_bytes,
    json_object as _helper_json_object,
    jsonl_bytes as _helper_jsonl_bytes,
    jsonl_record_count as _helper_jsonl_record_count,
    load_default_template as _helper_load_default_template,
    profile_visible_count as _helper_profile_visible_count,
    read_classification_results as _helper_read_classification_results,
    read_insight_results as _helper_read_insight_results,
    read_results_bytes as _helper_read_results_bytes,
    strict_results_json as _helper_strict_results_json,
)
from _pipeline_stages import (
    analysis_partial_reasons as _stage_analysis_partial_reasons,
    analysis_status as _stage_analysis_status,
    delivery_summary as _stage_delivery_summary,
    evidence_only_response as _stage_evidence_only_response,
    final_response as _stage_final_response,
    normalization_status as _stage_normalization_status,
    pipeline_report as _stage_pipeline_report,
    run_phase as _stage_run_phase,
    validate_delivery_summary as _stage_validate_delivery_summary,
    validate_output_payloads as _stage_validate_output_payloads,
)
from analysis.analyze import (
    AnalysisResult,
    analyze_in_memory,
    build_business_context,
    build_business_evidence_catalog,
    build_business_result_template,
    build_taxonomy_input,
    build_taxonomy_result_template,
)
from analysis.normalize import NormalizationResult, normalize_in_memory
from analysis.render_report import RenderResult, render_in_memory
from execution_timing import ExecutionTimer
from immutable_workspace import (
    ANALYSIS_ARTIFACTS,
    ANALYSIS_OPTIONAL_ARTIFACTS,
    ANALYSIS_REQUIRED_ARTIFACTS,
    DEFAULT_MAX_ARTIFACT_BYTES,
    FORMAT,
    ImmutableWorkspace,
    VerifiedWorkspaceReader,
    WorkspaceCommitIndeterminate,
    WorkspaceError,
    preflight_workspace_target,
    reject_workspace_overlap,
)
from task_contract import (
    ANALYZABLE_TASK_STATUSES,
    TASK_STATUSES,
    TaskContractError,
    new_task_id,
    safe_stop_reason_label,
    safe_task_status_label,
    validate_analysis_goal,
)

COLLECTION_ARTIFACTS = frozenset({
    "source/profile.json",
    "source/posts.jsonl",
    "source/comments.jsonl",
    "source/index-evidence.json",
    "normalized-posts.csv",
    "task.json",
    "collection-report.md",
})
COLLECTION_REQUIRED_ARTIFACTS = frozenset({
    "source/profile.json",
    "source/posts.jsonl",
    "task.json",
})
COLLECTION_OPTIONAL_EVIDENCE = {
    "source/comments.jsonl": "source/comments.jsonl",
    "source/index-evidence.json": "source/index-evidence.json",
}
EVIDENCE_DELIVERY_ARTIFACTS = frozenset({
    "source/profile.json",
    "source/posts.jsonl",
    "source/collection-task.json",
    "source/collection-provenance.json",
    "task.json",
    "delivery-summary.json",
    "final-response.md",
})


class PipelineError(RuntimeError):
    """A pre-commit phase failed; no analysis workspace was published."""


@dataclass(frozen=True)
class PipelineResult:
    workspace: str
    commit_sha256: str
    task_status: str
    phase_results: dict[str, str]


def _wrap_payload_error(exc: PipelinePayloadError) -> PipelineError:
    return PipelineError(str(exc))


def _json_object(payload: bytes, label: str) -> dict[str, Any]:
    try:
        return _helper_json_object(payload, label)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _jsonl_bytes(records: list[dict[str, Any]]) -> bytes:
    return _helper_jsonl_bytes(records)


def _strict_results_json(payload: bytes, label: str) -> Any:
    try:
        return _helper_strict_results_json(payload, label)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _classification_json(payload: bytes) -> list[dict[str, Any]]:
    try:
        return _helper_classification_json(payload)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _insight_json(payload: bytes, label: str) -> dict[str, Any]:
    try:
        return _helper_insight_json(payload, label)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _business_insight_json(payload: bytes) -> dict[str, Any]:
    try:
        return _helper_business_insight_json(payload)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _read_results_bytes(path: str, label: str) -> bytes:
    try:
        return _helper_read_results_bytes(path, label)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _read_classification_results(path: str) -> tuple[bytes, list[dict[str, Any]]]:
    try:
        return _helper_read_classification_results(path)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _read_insight_results(path: str, label: str) -> tuple[bytes, dict[str, Any]]:
    try:
        return _helper_read_insight_results(path, label)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _jsonl_record_count(payload: bytes, label: str) -> int:
    try:
        return _helper_jsonl_record_count(payload, label)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _json_bytes(value: Any) -> bytes:
    try:
        return _helper_json_bytes(value)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _profile_visible_count(profile: dict[str, Any]) -> int:
    return _helper_profile_visible_count(profile)


def _evidence_only_response(summary: dict[str, Any]) -> str:
    return _stage_evidence_only_response(summary)


def _collection_artifact_paths(reader: VerifiedWorkspaceReader) -> set[str]:
    try:
        return _helper_collection_artifact_paths(reader, COLLECTION_REQUIRED_ARTIFACTS)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def _phase(name: str, function: Callable, *args, **kwargs):
    return _stage_run_phase(name, function, *args, error_cls=PipelineError, **kwargs)


def _normalization_status(result: NormalizationResult) -> str:
    return _stage_normalization_status(result)


def _analysis_status(result: AnalysisResult) -> str:
    return _stage_analysis_status(result)


def _analysis_partial_reasons(analysis: dict[str, Any]) -> list[str]:
    return _stage_analysis_partial_reasons(analysis)


def _validate_delivery_summary(
    summary: dict[str, Any],
    task: dict[str, Any],
    *,
    expected_valid: int,
    expected_collected: int,
    expected_requested: Any,
    evidence_only: bool = False,
) -> None:
    _stage_validate_delivery_summary(
        summary,
        task,
        expected_valid=expected_valid,
        expected_collected=expected_collected,
        expected_requested=expected_requested,
        evidence_only=evidence_only,
        error_cls=PipelineError,
    )


def _delivery_summary(analysis: dict[str, Any], *, task_status: str) -> dict[str, Any]:
    return _stage_delivery_summary(analysis, task_status=task_status)


def _validate_output_payloads(
    artifacts: dict[str, bytes], *, expected_artifacts: frozenset[str]
) -> None:
    _stage_validate_output_payloads(
        artifacts,
        expected_artifacts=expected_artifacts,
        error_cls=PipelineError,
        json_object_fn=_json_object,
        jsonl_record_count_fn=_jsonl_record_count,
        classification_json_fn=_classification_json,
        business_insight_json_fn=_business_insight_json,
        insight_json_fn=_insight_json,
        json_bytes_fn=_json_bytes,
        delivery_summary_fn=_delivery_summary,
    )


def _pipeline_report(
    *,
    task_status: str,
    partial_reasons: list[str],
    phase_results: dict[str, str],
    source_digest: str,
    normalization: NormalizationResult,
    duration_ms: int,
) -> str:
    return _stage_pipeline_report(
        task_status=task_status,
        partial_reasons=partial_reasons,
        phase_results=phase_results,
        source_digest=source_digest,
        normalization=normalization,
        duration_ms=duration_ms,
    )


def _final_response(summary: dict[str, Any]) -> str:
    return _stage_final_response(summary)


def _load_default_template() -> str:
    try:
        return _helper_load_default_template(__file__)
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc


def run_evidence_delivery(collection_dir: str, output_dir: str) -> PipelineResult:
    """Commit a fixed evidence-only delivery, including zero-post outcomes."""
    output = preflight_workspace_target(output_dir)
    reject_workspace_overlap(collection_dir, output)
    try:
        reader_context = VerifiedWorkspaceReader.open(
            collection_dir, allowed_artifacts=COLLECTION_ARTIFACTS
        )
    except WorkspaceError as exc:
        raise PipelineError(f"collection verification failed: {exc}") from exc

    with reader_context as reader:
        _collection_artifact_paths(reader)
        profile_artifact = reader.read("source/profile.json")
        posts_artifact = reader.read("source/posts.jsonl")
        task_artifact = reader.read("task.json")
        profile = _json_object(profile_artifact.payload, "source/profile.json")
        source_task = _json_object(task_artifact.payload, "task.json")
        source_task_id = source_task.get("task_id")
        if not isinstance(source_task_id, str) or not source_task_id:
            raise PipelineError("collection task_id is missing")
        platform = profile.get("platform") or source_task.get("platform")
        if not isinstance(platform, str) or not platform:
            raise PipelineError("collection platform is missing")
        source_status = source_task.get("task_status")
        if source_status not in {"COMPLETED", "PARTIAL", "FAILED"}:
            raise PipelineError("collection task status cannot be delivered")
        collected = source_task.get("collected_count")
        if type(collected) is not int or collected < 0:
            raise PipelineError("collection collected_count is invalid")
        record_count = _jsonl_record_count(posts_artifact.payload, "source/posts.jsonl")
        if record_count != collected:
            raise PipelineError("collection post count does not match task metadata")
        task_status = safe_task_status_label(source_status)
        stop_reason = safe_stop_reason_label(source_task.get("stop_reason"))
        summary = {
            "schema_version": 1,
            "delivery_kind": "evidence_only",
            "delivery_ready": True,
            "strategy_ready": False,
            "task_status": task_status,
            "stop_reason": stop_reason,
            "sample": {
                "requested": source_task.get("requested_limit"),
                "collected": collected,
                "valid": 0,
            },
            "profile_visible_fields": _profile_visible_count(profile),
            "collection_commit_sha256": reader.source_digest,
        }
        derived_task = {
            "task_id": new_task_id(platform),
            "platform": platform,
            "task_status": task_status,
            "delivery_kind": "evidence_only",
            "source_task_id": source_task_id,
            "collection_commit_sha256": reader.source_digest,
            "phase_results": {
                "collection_input": "VERIFIED",
                "evidence_delivery": "COMPLETED",
            },
        }
        provenance = {
            "source_format": reader.source_format,
            "source_task_id": source_task_id,
            "collection_commit_sha256": reader.source_digest,
        }
        artifacts = {
            "source/profile.json": profile_artifact.payload,
            "source/posts.jsonl": posts_artifact.payload,
            "source/collection-task.json": task_artifact.payload,
            "source/collection-provenance.json": _json_bytes(provenance),
            "task.json": _json_bytes(derived_task),
            "delivery-summary.json": _json_bytes(summary),
            "final-response.md": _evidence_only_response(summary).encode("utf-8"),
        }
        _validate_delivery_summary(
            _json_object(artifacts["delivery-summary.json"], "delivery-summary.json"),
            derived_task,
            expected_valid=0,
            expected_collected=record_count,
            expected_requested=source_task.get("requested_limit"),
            evidence_only=True,
        )
        reader.verify_unchanged()
        reservation = ImmutableWorkspace.reserve(
            output, allowed_artifacts=EVIDENCE_DELIVERY_ARTIFACTS
        )
        try:
            for relative in sorted(artifacts):
                with reservation.open_binary(relative) as handle:
                    handle.write(artifacts[relative])
            reader.verify_unchanged()
            commit_sha256 = reservation.commit()
        finally:
            reservation.close()

    return PipelineResult(
        workspace=os.path.abspath(output),
        commit_sha256=commit_sha256,
        task_status=task_status,
        phase_results=derived_task["phase_results"],
    )


def validate_pipeline_inputs(
    collection_dir: str,
    *,
    classification_results_path: str | None = None,
    with_taxonomy_prompt: bool = False,
    business_insight_results_path: str | None = None,
    comment_insight_results_path: str | None = None,
    require_taxonomy: bool = False,
    require_business_insights: bool = False,
    require_comment_insights: bool = False,
) -> AnalysisResult:
    """Run authoritative normalization and model-result validation without output."""
    if classification_results_path is not None and not with_taxonomy_prompt:
        raise PipelineError(
            "EXTERNAL_TAXONOMY: classification-results requires --with-llm-tax"
        )
    if require_taxonomy and classification_results_path is None:
        raise PipelineError("classification results are required for delivery validation")
    if require_business_insights and business_insight_results_path is None:
        raise PipelineError("business insight results are required for delivery validation")
    if require_comment_insights and comment_insight_results_path is None:
        raise PipelineError("comment insight results are required for delivery validation")
    classification_payload: bytes | None = None
    classification_results: list[dict[str, Any]] | None = None
    if classification_results_path is not None:
        classification_payload, classification_results = _read_classification_results(
            classification_results_path
        )
    classification_digest = (
        hashlib.sha256(classification_payload).hexdigest()
        if classification_payload is not None
        else None
    )
    business_results = (
        _read_insight_results(business_insight_results_path, "business insight")[1]
        if business_insight_results_path is not None
        else None
    )
    comment_payload: bytes | None = None
    comment_results: dict[str, Any] | None = None
    if comment_insight_results_path is not None:
        comment_payload, comment_results = _read_insight_results(
            comment_insight_results_path, "comment insight"
        )
    comment_digest = (
        hashlib.sha256(comment_payload).hexdigest()
        if comment_payload is not None
        else None
    )
    try:
        reader_context = VerifiedWorkspaceReader.open(
            collection_dir, allowed_artifacts=COLLECTION_ARTIFACTS
        )
    except WorkspaceError as exc:
        raise PipelineError(f"collection verification failed: {exc}") from exc

    with reader_context as reader:
        manifested = _collection_artifact_paths(reader)
        profile_artifact = reader.read("source/profile.json")
        posts_artifact = reader.read("source/posts.jsonl")
        task_artifact = reader.read("task.json")
        assert profile_artifact.payload is not None
        assert posts_artifact.payload is not None
        assert task_artifact.payload is not None
        profile = _json_object(profile_artifact.payload, "source/profile.json")
        task = _json_object(task_artifact.payload, "task.json")
        normalization = _phase(
            "NORMALIZE", normalize_in_memory, profile, posts_artifact.payload
        )
        if normalization.coverage.get("valid_count", 0) < 1:
            raise PipelineError("NORMALIZE failed: no analyzable rows")
        comments_payload = None
        if "source/comments.jsonl" in manifested:
            comments_payload = reader.read("source/comments.jsonl").payload
        result = _phase(
            "VALIDATE_MODEL_RESULTS",
            analyze_in_memory,
            profile,
            normalization.rows,
            task,
            classification_results=classification_results,
            business_insight_results=business_results,
            with_business_insights=business_results is not None,
            collection_commit_sha256=reader.source_digest,
            classification_results_sha256=classification_digest,
            comment_insight_results=comment_results,
            with_comment_insights=comment_results is not None,
            comment_insight_results_sha256=comment_digest,
            comments_payload=comments_payload,
        )
        reader.verify_unchanged()
        return result


def run_pipeline(
    collection_dir: str,
    output_dir: str,
    *,
    template_text: str | None = None,
    with_taxonomy_prompt: bool = False,
    classification_results_path: str | None = None,
    with_business_insights: bool = False,
    business_insight_results_path: str | None = None,
    with_comment_insights: bool = False,
    comment_insight_results_path: str | None = None,
    require_delivery_ready: bool = False,
) -> PipelineResult:
    """Verify a sealed collection and commit a separate derived workspace."""
    if classification_results_path is not None and not with_taxonomy_prompt:
        raise PipelineError(
            "EXTERNAL_TAXONOMY: classification-results requires --with-llm-tax"
        )
    if require_delivery_ready:
        if classification_results_path is None:
            raise PipelineError("classification results are required for final delivery")
        if with_business_insights and business_insight_results_path is None:
            raise PipelineError("business insight results are required for final delivery")
        if with_comment_insights and comment_insight_results_path is None:
            raise PipelineError("comment insight results are required for final delivery")
    execution_timer = ExecutionTimer()
    with execution_timer.phase("collection_input"):
        output = preflight_workspace_target(output_dir)
        reject_workspace_overlap(collection_dir, output)
        if template_text is None:
            template_text = _load_default_template()
        if not isinstance(template_text, str) or not template_text:
            raise PipelineError("report template is missing or empty")
        classification_payload: bytes | None = None
        classification_results: list[dict[str, Any]] | None = None
        if classification_results_path is not None:
            classification_payload, classification_results = _read_classification_results(
                classification_results_path
            )
        classification_results_sha256 = (
            hashlib.sha256(classification_payload).hexdigest()
            if classification_payload is not None
            else None
        )
        business_insight_payload: bytes | None = None
        business_insight_results: dict[str, Any] | None = None
        if business_insight_results_path is not None:
            business_insight_payload, business_insight_results = _read_insight_results(
                business_insight_results_path, "business insight"
            )
        comment_insight_payload: bytes | None = None
        comment_insight_results: dict[str, Any] | None = None
        if comment_insight_results_path is not None:
            comment_insight_payload, comment_insight_results = _read_insight_results(
                comment_insight_results_path, "comment insight"
            )
        comment_insight_results_sha256 = (
            hashlib.sha256(comment_insight_payload).hexdigest()
            if comment_insight_payload is not None
            else None
        )

        try:
            reader_context = VerifiedWorkspaceReader.open(
                collection_dir, allowed_artifacts=COLLECTION_ARTIFACTS
            )
        except WorkspaceError as exc:
            raise PipelineError(f"collection verification failed: {exc}") from exc

    with reader_context as reader:
        manifested = _collection_artifact_paths(reader)
        reads = {
            relative: reader.read(relative)
            for relative in sorted(COLLECTION_REQUIRED_ARTIFACTS)
        }
        for relative in COLLECTION_OPTIONAL_EVIDENCE:
            if relative in manifested:
                reads[relative] = reader.read(relative)
        if any(
            artifact.source_digest != reader.source_digest
            or artifact.source_format != FORMAT
            for artifact in reads.values()
        ):
            raise PipelineError("collection reads do not share one commit digest")

        profile_payload = reads["source/profile.json"].payload
        posts_payload = reads["source/posts.jsonl"].payload
        task_payload = reads["task.json"].payload
        assert profile_payload is not None
        assert posts_payload is not None
        assert task_payload is not None
        profile = _json_object(profile_payload, "source/profile.json")
        source_task = _json_object(task_payload, "task.json")
        source_task_id = source_task.get("task_id")
        if not isinstance(source_task_id, str) or not source_task_id:
            raise PipelineError("collection task_id is missing")
        upstream_status = source_task.get("task_status")
        if upstream_status not in ANALYZABLE_TASK_STATUSES:
            safe_status = safe_task_status_label(upstream_status)
            safe_stop_reason = safe_stop_reason_label(source_task.get("stop_reason"))
            raise PipelineError(
                f"collection task_status={safe_status} is not analyzable; "
                f"stop_reason={safe_stop_reason}; no analysis workspace created"
            )
        platform = profile.get("platform") or source_task.get("platform")
        if not isinstance(platform, str) or not platform:
            raise PipelineError("collection platform is missing")
        try:
            analysis_goal = validate_analysis_goal(source_task.get("analysis_goal"))
            derived_task_id = new_task_id(platform)
        except TaskContractError as exc:
            raise PipelineError(f"collection task contract is invalid: {exc}") from exc

        for relative in COLLECTION_OPTIONAL_EVIDENCE:
            artifact = reads.get(relative)
            if artifact is None or artifact.payload is None:
                continue
            if relative.endswith(".jsonl"):
                _jsonl_record_count(artifact.payload, relative)
            else:
                _json_object(artifact.payload, relative)

        with execution_timer.phase("normalization"):
            normalization = _phase(
                "NORMALIZE", normalize_in_memory, profile, posts_payload
            )
        if normalization.coverage.get("valid_count", 0) < 1:
            raise PipelineError("NORMALIZE failed: no analyzable rows")
        normalization_status = _normalization_status(normalization)

        analysis_params = dict(source_task)
        analysis_params["task_id"] = derived_task_id
        analysis_params["analysis_goal"] = analysis_goal
        with execution_timer.phase("analysis"):
            analysis = _phase(
                "ANALYZE",
                analyze_in_memory,
                profile,
                normalization.rows,
                analysis_params,
                classification_results=classification_results,
                with_taxonomy_prompt=with_taxonomy_prompt,
                business_insight_results=business_insight_results,
                with_business_insights=with_business_insights,
                collection_commit_sha256=reader.source_digest,
                classification_results_sha256=classification_results_sha256,
                comment_insight_results=comment_insight_results,
                with_comment_insights=with_comment_insights,
                comment_insight_results_sha256=comment_insight_results_sha256,
                comments_payload=(
                    reads["source/comments.jsonl"].payload
                    if "source/comments.jsonl" in reads
                    else None
                ),
            )
        if (analysis.analysis.get("sample_boundary") or {}).get("valid", 0) < 1:
            raise PipelineError("ANALYZE failed: no analyzable rows")
        analysis_status = _analysis_status(analysis)
        if require_delivery_ready and analysis_status != "COMPLETED":
            raise PipelineError(
                "analysis model stages are incomplete; final delivery refused"
            )

        partial_reasons: list[str] = []
        if upstream_status != "COMPLETED":
            partial_reasons.append("UPSTREAM_COLLECTION_PARTIAL")
        if normalization_status != "COMPLETED":
            partial_reasons.append("NORMALIZATION_PARTIAL")
        if analysis_status != "COMPLETED":
            partial_reasons.extend(
                reason
                for reason in _analysis_partial_reasons(analysis.analysis)
                if reason not in partial_reasons
            )
        task_status = "PARTIAL" if partial_reasons else "COMPLETED"
        analysis_payload = dict(analysis.analysis)
        analysis_payload["meta"] = {
            **(analysis.analysis.get("meta") or {}),
            "task_status": task_status,
            "partial_reasons": list(partial_reasons),
        }
        analysis = AnalysisResult(
            analysis=analysis_payload,
            taxonomy_prompt=analysis.taxonomy_prompt,
            business_insights_prompt=analysis.business_insights_prompt,
            comment_insights_prompt=analysis.comment_insights_prompt,
        )

        with execution_timer.phase("render"):
            rendered = _phase(
                "RENDER",
                render_in_memory,
                profile=profile,
                posts_csv=normalization.rows,
                analysis=analysis.analysis,
                template=template_text,
            )
        assert isinstance(rendered, RenderResult)

        phase_results = {
            "collection_input": "VERIFIED",
            "normalization": normalization_status,
            "analysis": analysis_status,
            "render": "COMPLETED",
            "validation": "COMPLETED",
        }
        provenance = {
            "source_format": reader.source_format,
            "source_task_id": source_task_id,
            "collection_commit_sha256": reader.source_digest,
            "source_manifest_artifacts": [
                {
                    "path": item["path"],
                    "size": item["size"],
                    "sha256": item["sha256"],
                }
                for item in reader.manifest["artifacts"]
            ],
        }
        task = {
            "task_id": derived_task_id,
            "platform": platform,
            "analysis_goal": analysis_goal,
            "date_from": source_task.get("date_from"),
            "date_to": source_task.get("date_to"),
            "task_status": task_status,
            "partial_reasons": partial_reasons,
            "source_task_id": source_task_id,
            "collection_commit_sha256": reader.source_digest,
            "phase_results": phase_results,
        }
        provisional_timing = execution_timer.snapshot()
        task.update(provisional_timing)

        artifacts: dict[str, bytes] = {
            "source/profile.json": profile_payload,
            "source/posts.jsonl": posts_payload,
            "source/collection-task.json": task_payload,
            "source/collection-provenance.json": _json_bytes(provenance),
            "normalized-posts.csv": normalization.csv_text.encode("utf-8"),
            "normalized-coverage.json": _json_bytes(normalization.coverage),
            "analysis.json": _json_bytes(analysis.analysis),
            "account-analysis-report.md": rendered.markdown.encode("utf-8"),
            "dashboard.html": rendered.html.encode("utf-8"),
            "task.json": _json_bytes(task),
            "pipeline-report.md": _pipeline_report(
                task_status=task_status,
                partial_reasons=partial_reasons,
                phase_results=phase_results,
                source_digest=reader.source_digest,
                normalization=normalization,
                duration_ms=provisional_timing["duration_ms"],
            ).encode("utf-8"),
        }
        for source_relative, output_relative in COLLECTION_OPTIONAL_EVIDENCE.items():
            artifact = reads.get(source_relative)
            if artifact is not None and artifact.payload is not None:
                artifacts[output_relative] = artifact.payload
        if analysis.taxonomy_prompt is not None:
            artifacts["taxonomy-prompt.md"] = analysis.taxonomy_prompt.encode("utf-8")
            artifacts["taxonomy-input.jsonl"] = _jsonl_bytes(
                build_taxonomy_input(analysis.analysis["posts"])
            )
            artifacts["taxonomy-result-template.json"] = _json_bytes(
                build_taxonomy_result_template(analysis.analysis["posts"])
            )
        if classification_payload is not None:
            artifacts["source/classification-results.json"] = classification_payload
        if analysis.business_insights_prompt is not None:
            artifacts["business-insights-prompt.md"] = (
                analysis.business_insights_prompt.encode("utf-8")
            )
            artifacts["business-evidence-catalog.jsonl"] = _jsonl_bytes(
                build_business_evidence_catalog(
                    analysis.analysis["posts"],
                    analysis.analysis["high_performance"],
                    analysis.analysis["low_performance"],
                )
            )
            artifacts["business-result-template.json"] = _json_bytes(
                build_business_result_template(
                    analysis.analysis["posts"],
                    analysis.analysis["high_performance"],
                    analysis.analysis["low_performance"],
                    reader.source_digest,
                    classification_results_sha256,
                )
            )
            business_context = build_business_context(
                analysis.analysis["posts"],
                analysis.analysis["high_performance"],
                analysis.analysis["low_performance"],
            )
            business_context.update({
                "account_name": profile.get("account_name"),
                "collection_commit_sha256": reader.source_digest,
                "classification_results_sha256": classification_results_sha256,
                "performance_meta": analysis.analysis["performance_meta"],
                "high_post_ids": [
                    item["post_id"]
                    for item in analysis.analysis["high_performance"]
                ] if isinstance(analysis.analysis["high_performance"], list) else [],
                "low_post_ids": [
                    item["post_id"]
                    for item in analysis.analysis["low_performance"]
                ] if isinstance(analysis.analysis["low_performance"], list) else [],
            })
            artifacts["business-context.json"] = _json_bytes(business_context)
        if business_insight_payload is not None:
            artifacts["source/business-insight-results.json"] = business_insight_payload
        if analysis.comment_insights_prompt is not None:
            artifacts["comment-insights-prompt.md"] = (
                analysis.comment_insights_prompt.encode("utf-8")
            )
        if comment_insight_payload is not None:
            artifacts["source/comment-insight-results.json"] = comment_insight_payload
        delivery_summary = _delivery_summary(analysis.analysis, task_status=task_status)
        artifacts["delivery-summary.json"] = _json_bytes(delivery_summary)
        artifacts["final-response.md"] = _final_response(delivery_summary).encode("utf-8")

        expected_artifacts = ANALYSIS_REQUIRED_ARTIFACTS | frozenset(
            relative
            for relative in ANALYSIS_OPTIONAL_ARTIFACTS
            if relative in artifacts
        )
        with execution_timer.phase("validation"):
            _phase(
                "VALIDATE",
                _validate_output_payloads,
                artifacts,
                expected_artifacts=expected_artifacts,
            )
        final_timing = execution_timer.snapshot()
        task.update(final_timing)
        artifacts["task.json"] = _json_bytes(task)
        artifacts["pipeline-report.md"] = _pipeline_report(
            task_status=task_status,
            partial_reasons=partial_reasons,
            phase_results=phase_results,
            source_digest=reader.source_digest,
            normalization=normalization,
            duration_ms=final_timing["duration_ms"],
        ).encode("utf-8")
        _phase(
            "VALIDATE_FINAL",
            _validate_output_payloads,
            artifacts,
            expected_artifacts=expected_artifacts,
        )
        reader.verify_unchanged()

        reservation = ImmutableWorkspace.reserve(
            output, allowed_artifacts=ANALYSIS_ARTIFACTS
        )
        try:
            for relative in sorted(artifacts):
                with reservation.open_binary(relative) as handle:
                    handle.write(artifacts[relative])
            reader.verify_unchanged()
            commit_sha256 = reservation.commit()
        finally:
            reservation.close()

    return PipelineResult(
        workspace=os.path.abspath(output),
        commit_sha256=commit_sha256,
        task_status=task_status,
        phase_results=phase_results,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_pipeline_parser()
    try:
        code, message = dispatch_pipeline_cli(
            argv,
            parser=parser,
            run_evidence_delivery_fn=run_evidence_delivery,
            validate_pipeline_inputs_fn=validate_pipeline_inputs,
            run_pipeline_fn=run_pipeline,
        )
    except WorkspaceCommitIndeterminate:
        print("[INDETERMINATE] analysis commit could not be confirmed", file=sys.stderr)
        return 4
    except (PipelineError, WorkspaceError, OSError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    if message is not None:
        print(message)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
