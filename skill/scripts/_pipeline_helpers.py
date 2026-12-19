"""Payload, JSON, template, and workspace-manifest helpers for run_pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from immutable_workspace import DEFAULT_MAX_ARTIFACT_BYTES, VerifiedWorkspaceReader


class PipelinePayloadError(RuntimeError):
    """Raised when pipeline payload/JSON/template helpers fail validation."""


def json_object(payload: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PipelinePayloadError(f"{label} 不是有效的 UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise PipelinePayloadError(f"{label} 必须是 JSON 对象")
    return value


def jsonl_bytes(records: list[dict[str, Any]]) -> bytes:
    return "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        + "\n"
        for record in records
    ).encode("utf-8")


def strict_results_json(payload: bytes, label: str) -> Any:
    def reject_constant(value: str):
        raise ValueError(f"non-standard numeric constant {value}")

    def reject_duplicate_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate key {key}")
            result[key] = value
        return result

    try:
        return json.loads(
            payload.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicate_pairs,
        )
    except ValueError as exc:
        raise PipelinePayloadError(f"{label} results are not strict UTF-8 JSON") from exc


def classification_json(payload: bytes) -> list[dict[str, Any]]:
    value = strict_results_json(payload, "classification")
    if not isinstance(value, list):
        raise PipelinePayloadError("classification results must be a JSON array")
    return value


def insight_json(payload: bytes, label: str) -> dict[str, Any]:
    value = strict_results_json(payload, label)
    if not isinstance(value, dict):
        raise PipelinePayloadError(f"{label} results must be a JSON object")
    return value


def business_insight_json(payload: bytes) -> dict[str, Any]:
    return insight_json(payload, "business insight")


def read_results_bytes(path: str, label: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            payload = handle.read(DEFAULT_MAX_ARTIFACT_BYTES + 1)
    except (OSError, TypeError, ValueError) as exc:
        raise PipelinePayloadError(f"{label} results cannot be read") from exc
    if len(payload) > DEFAULT_MAX_ARTIFACT_BYTES:
        raise PipelinePayloadError(f"{label} results are too large")
    return payload


def read_classification_results(path: str) -> tuple[bytes, list[dict[str, Any]]]:
    payload = read_results_bytes(path, "classification")
    return payload, classification_json(payload)


def read_insight_results(path: str, label: str) -> tuple[bytes, dict[str, Any]]:
    payload = read_results_bytes(path, label)
    return payload, insight_json(payload, label)


def jsonl_record_count(payload: bytes, label: str) -> int:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PipelinePayloadError(f"{label} is not UTF-8") from exc
    count = 0
    for lineno, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise PipelinePayloadError(f"{label} line {lineno} is invalid JSON") from exc
        if not isinstance(value, dict):
            raise PipelinePayloadError(f"{label} line {lineno} must be an object")
        count += 1
    return count


def json_bytes(value: Any) -> bytes:
    try:
        return (
            json.dumps(
                value,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise PipelinePayloadError("pipeline JSON output is invalid") from exc


def profile_visible_count(profile: dict[str, Any]) -> int:
    visibility = profile.get("field_visibility")
    if not isinstance(visibility, dict):
        return 0
    return sum(value in {"visible", "partial"} for value in visibility.values())


def collection_artifact_paths(
    reader: VerifiedWorkspaceReader, required_artifacts: frozenset[str]
) -> set[str]:
    manifested = {item["path"] for item in reader.manifest.get("artifacts", [])}
    missing = required_artifacts - manifested
    if missing:
        raise PipelinePayloadError(
            "collection is missing required input: " + ", ".join(sorted(missing))
        )
    return manifested


def load_default_template(script_file: str) -> str:
    path = Path(script_file).resolve().parent.parent / "assets" / "report-template.html"
    try:
        template = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PipelinePayloadError("report template cannot be read") from exc
    if not template:
        raise PipelinePayloadError("report template is empty")
    return template
