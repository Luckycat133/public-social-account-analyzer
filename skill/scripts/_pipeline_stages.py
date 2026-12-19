"""Stage status, validation, and response formatting helpers for run_pipeline."""

from __future__ import annotations

import csv
import io
from typing import Any, Callable

from analysis.analyze import AnalysisResult
from analysis.normalize import NormalizationResult
from field_coverage import compute_field_coverage
from immutable_workspace import (
    ANALYSIS_ARTIFACTS,
    ANALYSIS_OPTIONAL_ARTIFACT_REQUIREMENTS,
    ANALYSIS_REQUIRED_ARTIFACTS,
)
from task_contract import STOP_REASONS, safe_stop_reason_label


def run_phase(name: str, function: Callable, *args, error_cls: type[RuntimeError], **kwargs):
    try:
        return function(*args, **kwargs)
    except error_cls:
        raise
    except Exception as exc:  # noqa: BLE001
        raise error_cls(f"{name} failed: {exc}") from exc


def normalization_status(result: NormalizationResult) -> str:
    coverage = result.coverage
    lossless = (
        coverage.get("parse_errors") == 0
        and coverage.get("duplicate_count") == 0
        and coverage.get("input_line_count") == coverage.get("raw_count")
        and coverage.get("raw_count") == coverage.get("post_count")
        and coverage.get("post_count") == coverage.get("valid_count")
        and not coverage.get("errors")
        and not coverage.get("warnings")
    )
    return "COMPLETED" if lossless else "PARTIAL"


def analysis_status(result: AnalysisResult) -> str:
    classification_status = result.analysis.get("classification_status")
    evidence_status = (result.analysis.get("evidence_coverage") or {}).get("status")
    business_required = result.analysis.get("business_insight_required") is True
    business_complete = not business_required or result.analysis.get("business_insight_status") == "completed"
    comment_required = result.analysis.get("comment_insight_required") is True
    comment_complete = not comment_required or result.analysis.get("comment_insight_status") == "completed"
    comment_sampling = (result.analysis.get("comment_analysis") or {}).get("sampling_state")
    complete = (
        comment_sampling not in {"partial", "unavailable"}
        and classification_status == "completed"
        and evidence_status == "COMPLETE"
        and business_complete
        and comment_complete
    )
    return "COMPLETED" if complete else "PARTIAL"


def analysis_partial_reasons(analysis: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    needs_generic_reason = False
    classification_status = analysis.get("classification_status")
    if classification_status == "pending-model":
        reasons.append("PENDING_CLASSIFICATION")
    elif classification_status == "partial-model":
        reasons.append("PARTIAL_CLASSIFICATION")
    elif classification_status != "completed":
        needs_generic_reason = True
    if analysis.get("business_insight_required") is True:
        business_status = analysis.get("business_insight_status")
        if business_status == "pending-model":
            reasons.append("PENDING_BUSINESS_INSIGHTS")
        elif business_status == "partial-model":
            reasons.append("PARTIAL_BUSINESS_INSIGHTS")
        elif business_status != "completed":
            needs_generic_reason = True
    if analysis.get("comment_insight_required") is True:
        comment_status = analysis.get("comment_insight_status")
        if comment_status == "pending-model":
            reasons.append("PENDING_COMMENT_INSIGHTS")
        elif comment_status == "partial-model":
            reasons.append("PARTIAL_COMMENT_INSIGHTS")
        elif comment_status != "completed":
            needs_generic_reason = True
    sampling = (analysis.get("comment_analysis") or {}).get("sampling_state")
    if sampling == "partial":
        reasons.append("COMMENT_SAMPLE_PARTIAL")
    elif sampling == "unavailable":
        reasons.append("COMMENT_SAMPLE_UNAVAILABLE")
    evidence_status = (analysis.get("evidence_coverage") or {}).get("status")
    if evidence_status == "PARTIAL_EVIDENCE":
        reasons.append("EVIDENCE_INCOMPLETE")
    elif evidence_status != "COMPLETE":
        needs_generic_reason = True
    if needs_generic_reason:
        reasons.append("ANALYSIS_PARTIAL")
    return reasons


def validate_delivery_summary(
    summary: dict[str, Any],
    task: dict[str, Any],
    *,
    expected_valid: int,
    expected_collected: int,
    expected_requested: Any,
    evidence_only: bool = False,
    error_cls: type[RuntimeError],
) -> None:
    kind = summary.get("delivery_kind")
    ready = summary.get("delivery_ready")
    strategy = summary.get("strategy_ready")
    sample = summary.get("sample")
    valid_kinds = {"evidence_only"} if evidence_only else {"light", "strategy"}
    if (
        type(summary.get("schema_version")) is not int
        or summary["schema_version"] != 1
        or not isinstance(kind, str)
        or kind not in valid_kinds
        or type(ready) is not bool
        or type(strategy) is not bool
        or strategy != (kind == "strategy")
        or (kind in {"strategy", "evidence_only"} and not ready)
        or summary.get("task_status") != task.get("task_status")
        or summary.get("task_status") not in ("COMPLETED", "PARTIAL", "FAILED")
        or not isinstance(sample, dict)
    ):
        raise error_cls("delivery-summary.json envelope is invalid")
    for key, expected in (("valid", expected_valid), ("collected", expected_collected), ("requested", expected_requested)):
        value = sample.get(key)
        if key not in sample or type(value) is not type(expected) or value != expected:
            raise error_cls(f"delivery-summary.json sample.{key} is invalid")
        if value is None and key == "requested":
            continue
        if type(value) is not int or value < 0:
            raise error_cls(f"delivery-summary.json sample.{key} is invalid")
    if expected_valid > expected_collected:
        raise error_cls("delivery-summary.json valid count exceeds collected count")
    if evidence_only and summary.get("collection_commit_sha256") != task.get("collection_commit_sha256"):
        raise error_cls("delivery-summary.json collection provenance is invalid")


def validate_output_payloads(
    artifacts: dict[str, bytes],
    *,
    expected_artifacts: frozenset[str],
    error_cls: type[RuntimeError],
    json_object_fn: Callable[[bytes, str], dict[str, Any]],
    jsonl_record_count_fn: Callable[[bytes, str], int],
    classification_json_fn: Callable[[bytes], list[dict[str, Any]]],
    business_insight_json_fn: Callable[[bytes], dict[str, Any]],
    insight_json_fn: Callable[[bytes, str], dict[str, Any]],
    json_bytes_fn: Callable[[Any], bytes],
    delivery_summary_fn: Callable[..., dict[str, Any]],
) -> None:
    actual = frozenset(artifacts)
    if actual != expected_artifacts:
        raise error_cls("analysis artifact inventory is invalid")
    if not ANALYSIS_REQUIRED_ARTIFACTS.issubset(actual):
        raise error_cls("analysis artifact inventory is incomplete")
    if not actual.issubset(ANALYSIS_ARTIFACTS):
        raise error_cls("analysis artifact inventory is not allowlisted")
    for relative, requirements in ANALYSIS_OPTIONAL_ARTIFACT_REQUIREMENTS.items():
        missing_requirements = requirements - actual
        if relative in actual and missing_requirements:
            raise error_cls(f"{relative} requires " + ", ".join(sorted(missing_requirements)))
    for relative in (
        "source/profile.json",
        "source/collection-task.json",
        "source/collection-provenance.json",
        "normalized-coverage.json",
        "analysis.json",
        "task.json",
        "delivery-summary.json",
    ):
        json_object_fn(artifacts[relative], relative)
    jsonl_record_count_fn(artifacts["source/posts.jsonl"], "source/posts.jsonl")
    if "source/comments.jsonl" in artifacts:
        jsonl_record_count_fn(artifacts["source/comments.jsonl"], "source/comments.jsonl")
    if "source/index-evidence.json" in artifacts:
        json_object_fn(artifacts["source/index-evidence.json"], "source/index-evidence.json")
    if "source/classification-results.json" in artifacts:
        classification_json_fn(artifacts["source/classification-results.json"])
    if "source/business-insight-results.json" in artifacts:
        business_insight_json_fn(artifacts["source/business-insight-results.json"])
    if "source/comment-insight-results.json" in artifacts:
        insight_json_fn(artifacts["source/comment-insight-results.json"], "comment insight")
    try:
        csv_rows = list(csv.DictReader(io.StringIO(artifacts["normalized-posts.csv"].decode("utf-8"))))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise error_cls("normalized-posts.csv is invalid") from exc
    analysis = json_object_fn(artifacts["analysis.json"], "analysis.json")
    valid = (analysis.get("sample_boundary") or {}).get("valid")
    if not csv_rows or type(valid) is not int or valid < 1:
        raise error_cls("analysis has no analyzable rows")
    summary = json_object_fn(artifacts["delivery-summary.json"], "delivery-summary.json")
    task = json_object_fn(artifacts["task.json"], "task.json")
    sample = analysis["sample_boundary"]
    validate_delivery_summary(
        summary,
        task,
        expected_valid=valid,
        expected_collected=len(csv_rows),
        expected_requested=sample.get("requested"),
        error_cls=error_cls,
    )
    expected_summary = delivery_summary_fn(analysis, task_status=task["task_status"])
    if artifacts["delivery-summary.json"] != json_bytes_fn(expected_summary):
        raise error_cls("delivery-summary.json disagrees with analysis")
    for relative in ("account-analysis-report.md", "dashboard.html", "pipeline-report.md", "final-response.md"):
        try:
            text = artifacts[relative].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise error_cls(f"{relative} is not UTF-8") from exc
        if not text.strip():
            raise error_cls(f"{relative} is empty")


def pipeline_report(
    *, task_status: str, partial_reasons: list[str], phase_results: dict[str, str],
    source_digest: str, normalization: NormalizationResult, duration_ms: int,
) -> str:
    lines = [
        "# Derived analysis pipeline report", "",
        f"- task_status: {task_status}",
        "- partial_reasons: " + (", ".join(partial_reasons) if partial_reasons else "none"),
        f"- collection_commit_sha256: {source_digest}",
        f"- normalized_rows: {normalization.coverage['post_count']}",
        f"- analyzable_rows: {normalization.coverage['valid_count']}",
        f"- duration_ms: {duration_ms}", "", "## Phase results", "",
    ]
    lines.extend(f"- {name}: {status}" for name, status in phase_results.items())
    return "\n".join(lines) + "\n"


def delivery_summary(analysis: dict[str, Any], *, task_status: str) -> dict[str, Any]:
    meta = analysis.get("meta") or {}
    sample = analysis.get("sample_boundary") or {}
    comments = analysis.get("comment_analysis") or {}
    status_counts = sample.get("status_counts") or {}
    posts = analysis.get("posts")
    field_coverage = compute_field_coverage(posts) if isinstance(posts, list) else sample.get("field_coverage") or {}
    stop_reason = safe_stop_reason_label(meta.get("stop_reason"))
    restriction_scope = None
    if stop_reason in STOP_REASONS:
        diagnostic = meta.get("diagnostic_code") or "task_level"
        platform_code = meta.get("platform_response_code")
        platform_suffix = f"; platform_response_code={platform_code}" if isinstance(platform_code, int) and not isinstance(platform_code, bool) else ""
        restriction_scope = f"{diagnostic}; item_level_restricted={status_counts.get('RESTRICTED', 0)}{platform_suffix}"
    main_metric = (analysis.get("performance_meta") or {}).get("main_metric")
    small_denominator_warning = (
        "比率排序受播放分母影响；低播放高比率只能称为互动效率样本，不能直接称为高触达或爆款。"
        if main_metric in {"view_based_engagement_rate", "deep_approval_rate", "community_discussion_rate"}
        else None
    )
    strategy_ready = bool(
        analysis.get("classification_status") == "completed"
        and (analysis.get("evidence_coverage") or {}).get("status") == "COMPLETE"
        and (analysis.get("business_insight_required") is not True or analysis.get("business_insight_status") == "completed")
        and (analysis.get("comment_insight_required") is not True or analysis.get("comment_insight_status") == "completed")
    )
    valid_count = sample.get("valid")
    light_ready = bool(
        type(valid_count) is int and valid_count > 0
        and analysis.get("classification_status") == "pending-model"
        and analysis.get("business_insight_required") is not True
        and analysis.get("comment_insight_required") is not True
    )
    delivery_kind = "strategy" if strategy_ready else "light"
    return {
        "schema_version": 1, "delivery_kind": delivery_kind, "delivery_ready": strategy_ready or light_ready,
        "strategy_ready": strategy_ready, "task_status": task_status, "stop_reason": stop_reason,
        "restriction_scope": restriction_scope,
        "sample": {
            "requested": sample.get("requested"), "collected": sample.get("collected"),
            "valid": sample.get("valid"), "excluded_flagged": sample.get("excluded_flagged"),
            "status_counts": {k: status_counts.get(k, 0) for k in ("SUCCESS", "PARTIAL", "FAILED", "DELETED", "RESTRICTED")},
        },
        "field_coverage": field_coverage,
        "classification": {"status": analysis.get("classification_status"), "coverage_rate": (analysis.get("classification_coverage") or {}).get("rate")},
        "business_insights": {"status": analysis.get("business_insight_status")},
        "comments": {
            "collection_status": comments.get("status"), "sampled_count": comments.get("sampled_comment_count", 0),
            "insight_required": analysis.get("comment_insight_required"), "insight_status": analysis.get("comment_insight_status"),
        },
        "performance": {
            "main_metric": main_metric, "label": f"按 {main_metric} 排序的样本内相对表现",
            "small_denominator_warning": small_denominator_warning,
            "axes": {
                "reach": {"status": ((analysis.get("performance_axes") or {}).get("reach") or {}).get("status"), "measured_count": ((analysis.get("performance_axes") or {}).get("reach") or {}).get("measured_count")},
                "engagement_efficiency": {
                    "status": ((analysis.get("performance_axes") or {}).get("engagement_efficiency") or {}).get("status"),
                    "measured_count": ((analysis.get("performance_axes") or {}).get("engagement_efficiency") or {}).get("measured_count"),
                    "denominator_floor": ((analysis.get("performance_axes") or {}).get("engagement_efficiency") or {}).get("denominator_floor"),
                    "excluded_small_denominator_count": ((analysis.get("performance_axes") or {}).get("engagement_efficiency") or {}).get("excluded_small_denominator_count"),
                },
            },
        },
    }


def final_response(summary: dict[str, Any]) -> str:
    sample = summary["sample"]
    counts = sample["status_counts"]
    coverage = summary["field_coverage"]
    coverage_text = " / ".join(
        f"{name} {value * 100:.1f}%" if isinstance(value, (int, float)) else f"{name} —"
        for name, value in coverage.items()
    )
    lines = [
        "## 数据质量摘要", "",
        f"- delivery_ready: {str(summary.get('delivery_ready') is True).lower()}",
        f"- task_status: {summary['task_status']}", f"- stop_reason: {summary['stop_reason'] or 'none'}",
        f"- requested / collected / valid: {sample['requested']} / {sample['collected']} / {sample['valid']}",
        "- " + " / ".join(f"{key} {counts[key]}" for key in counts),
        f"- excluded_flagged: {sample['excluded_flagged']}", f"- field_coverage: {coverage_text or 'none'}",
        f"- restriction_scope: {summary['restriction_scope'] or 'none'}", "", "## 分析结论交付规则", "",
        "以上数字由 final analysis.json 确定性生成；不得重新计算或凭记忆改写上述数字。",
        "结论必须沿用报告的主指标名称，并把比率高组称为互动效率样本，而非自动称为高触达或爆款。",
        "自然语言结论只引用 final 报告和已封存 evidence；单个作品只能称为个案，不能冒充共同点。",
    ]
    if summary.get("delivery_ready") is not True:
        lines.extend(["", "> 当前工作区不是可交付 final；不得作为最终策略报告交付。请完成缺失的模型阶段并创建新的 final 工作区。"])
    warning = (summary.get("performance") or {}).get("small_denominator_warning")
    if warning:
        lines.extend(["", f"> {warning}"])
    return "\n".join(lines) + "\n"


def evidence_only_response(summary: dict[str, Any]) -> str:
    sample = summary["sample"]
    lines = [
        "## 数据质量摘要", "", "- delivery_kind: evidence_only", "- delivery_ready: true",
        f"- task_status: {summary['task_status']}", f"- stop_reason: {summary['stop_reason'] or 'none'}",
        f"- collected: {sample['collected']}", f"- profile_visible_fields: {summary['profile_visible_fields']}",
        "", "## 本次可交付结果", "", "已保留并核验本次公开采集事实、账号资料和停止原因。",
    ]
    if sample["collected"] < 1:
        lines.append("由于没有可分析的公开作品，本次未生成账号内容策略结论，也未推测栏目、发布节奏或互动表现。")
    else:
        lines.append("本交付仅说明采集范围与状态；如需内容分析，可基于同一密封 collection 继续运行轻量或深度分析。")
    lines.extend(["", "> 公开页面快照，不代表账号后台真实曝光和转化。", ""])
    return "\n".join(lines) + "\n"
