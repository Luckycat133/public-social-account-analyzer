"""Pure helper wrappers extracted from run_pipeline.py."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from _pipeline_stages import AnalysisResult, NormalizationResult
    from immutable_workspace import VerifiedWorkspaceReader

COLLECTION_REQUIRED_ARTIFACTS = frozenset({
    "source/profile.json",
    "source/posts.jsonl",
    "task.json",
})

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


class PipelineError(RuntimeError):
    """A pre-commit phase failed; no analysis workspace was published."""


def _pipeline_error() -> type[RuntimeError]:
    mod = sys.modules.get("run_pipeline")
    err = getattr(mod, "PipelineError", None) if mod is not None else None
    return err if isinstance(err, type) and issubclass(err, BaseException) else PipelineError


def _wrap_payload_error(exc: PipelinePayloadError) -> PipelineError:
    return _pipeline_error()(str(exc))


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
    return _stage_run_phase(name, function, *args, error_cls=_pipeline_error(), **kwargs)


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
        error_cls=_pipeline_error(),
    )


def _delivery_summary(analysis: dict[str, Any], *, task_status: str) -> dict[str, Any]:
    return _stage_delivery_summary(analysis, task_status=task_status)


def _validate_output_payloads(
    artifacts: dict[str, bytes], *, expected_artifacts: frozenset[str]
) -> None:
    _stage_validate_output_payloads(
        artifacts,
        expected_artifacts=expected_artifacts,
        error_cls=_pipeline_error(),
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
        return _helper_load_default_template(str(Path(__file__).resolve()))
    except PipelinePayloadError as exc:
        raise _wrap_payload_error(exc) from exc
