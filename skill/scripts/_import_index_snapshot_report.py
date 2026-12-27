"""Overlay merging, report rendering, and CLI entrypoints for import_index_snapshot."""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from immutable_workspace import (
    ImmutableWorkspace,
    WorkspaceCapabilityError,
    WorkspaceCommitIndeterminate,
    WorkspaceError,
    WorkspaceExistsError,
    WorkspaceIdentityError,
    WorkspaceVerificationError,
    VerifiedWorkspaceReader,
)
from task_contract import (
    TaskContractError,
    new_task_id,
    validate_analysis_goal,
)
from collectors._douyin_browser_transport import sanitize_profile_raw
from collectors.url_policy import canonical_profile_url
from execution_timing import ExecutionTimer
from skill_metadata import skill_contract_sha256, skill_release

from _import_index_snapshot_validation import (
    BEIJING,
    DIAGNOSTIC_CODE,
    EmptyEvidenceError,
    EvidenceError,
    SOURCE_KINDS,
    STOP_REASONS,
    _INDEX_ARTIFACTS,
    _PROFILE_FIELDS,
    _PROFILE_METRIC_FIELDS,
    _PUBLIC_COLLECTION_ARTIFACTS,
    _canonical_url,
    _date_bound,
    _date_window,
    _ensure_not_after,
    _local_record_key,
    _nonnegative_int,
    _object,
    _post_identity,
    _profile_freshness_baseline,
    _profile_identity,
    _text,
    _timestamp,
    _validate_account,
    validate_evidence,
)

def _json_object_bytes(payload: bytes | None, label: str) -> dict[str, Any]:
    if payload is None:
        raise EvidenceError(f"{label} 缺失")
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} 不是合法 JSON object") from exc
    return _object(value, label)


def _profile_overlay(
    collection_dir: str,
    *,
    expected_profile_url: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        context = VerifiedWorkspaceReader.open(
            collection_dir, allowed_artifacts=_PUBLIC_COLLECTION_ARTIFACTS
        )
    except WorkspaceError as exc:
        raise EvidenceError("profile 来源不是有效的已提交采集工作区") from exc
    with context as reader:
        manifested = {
            item["path"] for item in reader.manifest.get("artifacts", [])
        }
        if not {"source/profile.json", "task.json"}.issubset(manifested):
            raise EvidenceError("profile 来源缺少账号资料或任务证据")
        profile_artifact = reader.read("source/profile.json")
        task_artifact = reader.read("task.json")
        profile = _json_object_bytes(
            profile_artifact.payload, "profile 来源 source/profile.json"
        )
        task = _json_object_bytes(task_artifact.payload, "profile 来源 task.json")
        if task.get("platform") != "douyin" or profile.get("platform") != "douyin":
            raise EvidenceError("profile 来源平台必须为 douyin")
        if task.get("collection_source") == "douyin_openapi_token_owner":
            raise EvidenceError("profile 来源必须是匿名公开采集，不得混用本人授权数据")
        source_task_id = task.get("task_id")
        if not isinstance(source_task_id, str) or not source_task_id:
            raise EvidenceError("profile 来源 task_id 无效")
        if (
            canonical_profile_url("douyin", task.get("profile_url"))
            != expected_profile_url
            or canonical_profile_url("douyin", profile.get("profile_url"))
            != expected_profile_url
        ):
            raise EvidenceError("profile 来源账号与索引账号不一致")
        collected_at, _ = _timestamp(
            profile.get("collected_at"),
            "profile 来源 collected_at",
            allow_date=False,
        )
        clean = sanitize_profile_raw(profile, expected_profile_url)
        if clean is None:
            raise EvidenceError("profile 来源账号绑定证据无效")
        reader.verify_unchanged()
        return clean, {
            "source_format": reader.source_format,
            "source_commit_sha256": reader.source_digest,
            "source_task_id": source_task_id,
            "collected_at": collected_at,
        }


def _merge_profile_overlay(
    profile: dict[str, Any],
    overlay: dict[str, Any],
    provenance: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (merged_profile, overlay_provenance) without mutating input.

    纯函数：传入的 `profile` 不会被就地修改；返回一个 deep-copied profile
    与 overlay 元数据，调用方需显式赋值，避免下游读到半改写状态。
    """
    merged = copy.deepcopy(profile)
    field_sources: dict[str, str] = {}
    overlay_visibility = overlay.get("field_visibility") or {}
    visibility = dict(merged.get("field_visibility") or {})
    for field in _PROFILE_FIELDS:
        if overlay.get(field) is not None:
            merged[field] = overlay[field]
            field_sources[field] = "direct_public_collection"
            if field in overlay_visibility:
                visibility[field] = overlay_visibility[field]
        else:
            field_sources[field] = "index_evidence"
    merged["field_visibility"] = visibility

    metrics = dict(merged.get("platform_metrics") or {})
    overlay_metrics = overlay.get("platform_metrics") or {}
    for field in _PROFILE_METRIC_FIELDS:
        key = f"platform_metrics.{field}"
        if overlay_metrics.get(field) is not None:
            metrics[field] = overlay_metrics[field]
            field_sources[key] = "direct_public_collection"
        else:
            field_sources[key] = "index_evidence"
    merged["platform_metrics"] = metrics
    merged["collected_at"] = provenance["collected_at"]
    overlay_info = {**provenance, "field_sources": field_sources}
    return merged, overlay_info


def _json_text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _markdown_text(value: Any) -> str:
    """Render evidence-derived values as inert Markdown text."""
    text = "" if value is None else str(value)
    text = " ".join(text.replace("\r\n", "\n").replace("\r", "\n").splitlines())
    text = text.replace("\\", "\\\\")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for char in ("|", "!", "[", "]", "`", "*", "_"):
        text = text.replace(char, "\\" + char)
    return text


def _report_text(result: dict[str, Any]) -> str:
    task = result["task"]
    posts = result["posts"]
    source_kind = task["collection_source"]
    unknown_counts = {
        field: sum(1 for post in posts if post.get(field) is None)
        for field in ("published_at", "views", "likes", "comments", "favorites", "shares")
    }
    lines = [
        "# 抖音索引快照采集质量报告",
        "",
        "> 本任务导入的是公开 Web 索引快照，不是抖音实时完整作品列表。",
        "> 结果仅用于受限环境下的部分分析，不能代表账号后台数据或完整历史。",
        "",
        f"- 账号主页: {task['profile_url']}",
        f"- 证据来源: {source_kind}",
        f"- 证据 URL: {task['source_url']}",
        f"- 观察时间: {task['collected_at']}",
        f"- 索引快照时间: {task['snapshot_crawled_at'] or '未知'}",
        f"- 索引年龄标注: {_markdown_text(task['snapshot_age_label'] or '未知')}",
        f"- 是否穷尽: 否",
        f"- 导入条数: {len(posts)}",
        f"- task_status: {task['task_status']}",
        f"- stop_reason: {task['stop_reason']}",
        f"- diagnostic_code: {task['diagnostic_code']}",
        "",
        "## 未知字段数量",
        "",
    ]
    lines.extend(f"- {field}: {count}/{len(posts)}" for field, count in unknown_counts.items())
    if source_kind == "douyin_search_index":
        lines.extend([
            "",
            "> 搜索索引没有单条平台作品 ID 或详情 URL；`idx-*` 是已披露的本地记录键，",
            "> `post_url`/`source_url` 仅锚定精确账号主页，不能当作单条作品链接。",
        ])
    return "\n".join(lines).rstrip() + "\n"


def run(
    evidence_path: str,
    out_dir: str,
    *,
    limit: int = 30,
    analysis_goal: str | None = None,
    date_from: Any = None,
    date_to: Any = None,
    profile_collection_dir: str | None = None,
) -> dict[str, Any]:
    """Validate an evidence JSON file and write a partial task workspace."""
    execution_timer = ExecutionTimer(wall_timezone=BEIJING)
    try:
        analysis_goal = validate_analysis_goal(analysis_goal)
    except TaskContractError as exc:
        raise EvidenceError("analysis_goal 参数无效") from exc

    date_from, date_to = _date_window(date_from, date_to)
    path = Path(evidence_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"无法读取 evidence JSON: {exc}") from exc

    with execution_timer.phase("validate"):
        result = validate_evidence(
            payload,
            limit=limit,
            date_from=date_from,
            date_to=date_to,
        )
    if profile_collection_dir is not None:
        overlay, overlay_provenance = _profile_overlay(
            profile_collection_dir,
            expected_profile_url=result["task"]["profile_url"],
        )
        if datetime.fromisoformat(
            overlay_provenance["collected_at"]
        ) <= _profile_freshness_baseline(result["evidence"]):
            raise EvidenceError("profile 来源时间必须可证明晚于索引证据时间")
        result["profile"], overlay_info = _merge_profile_overlay(
            result["profile"], overlay, overlay_provenance
        )
        result["task"]["profile_overlay"] = overlay_info
    result["task"]["task_id"] = new_task_id("douyin")
    result["task"]["analysis_goal"] = analysis_goal
    result["task"]["skill_release"] = skill_release()
    result["task"]["skill_contract_sha256"] = skill_contract_sha256()
    out = os.path.abspath(out_dir)
    reservation: ImmutableWorkspace | None = None
    try:
        with execution_timer.phase("persist"):
            reservation = ImmutableWorkspace.reserve(
                out, allowed_artifacts=_INDEX_ARTIFACTS
            )
            with reservation.open_text("source/index-evidence.json") as handle:
                handle.write(_json_text(result["evidence"]))
            with reservation.open_text("source/profile.json") as handle:
                handle.write(_json_text(result["profile"]))
            posts_text = "".join(
                json.dumps(post, ensure_ascii=False) + "\n"
                for post in result["posts"]
            )
            with reservation.open_text("source/posts.jsonl") as handle:
                handle.write(posts_text)
            with reservation.open_text("collection-report.md") as handle:
                handle.write(_report_text(result))
        result["task"].update(execution_timer.snapshot())
        with reservation.open_text("task.json") as handle:
            handle.write(_json_text(result["task"]))
        reservation.commit()
    except WorkspaceCommitIndeterminate:
        raise
    except (
        WorkspaceCapabilityError,
        WorkspaceExistsError,
        WorkspaceIdentityError,
        WorkspaceVerificationError,
    ) as exc:
        raise EvidenceError(
            "输出目录已存在、非空、占用或不安全"
        ) from exc
    except WorkspaceError as exc:
        raise EvidenceError("索引产物路径不安全或无法提交") from exc
    finally:
        if reservation is not None:
            reservation.close()

    return {
        "task_status": "PARTIAL",
        "stop_reason": result["task"]["stop_reason"],
        "collected_count": len(result["posts"]),
        "collection_source": result["task"]["collection_source"],
        "output_dir": out,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="校验并导入抖音公开 Web 索引证据（零第三方运行时依赖）"
    )
    parser.add_argument("--evidence", required=True, help="结构化 evidence JSON")
    parser.add_argument("--out", required=True, help="尚不存在的任务输出目录")
    parser.add_argument("--limit", type=int, default=30, help="导入上限（1-100，默认 30）")
    parser.add_argument("--analysis-goal", default=None, help="可选分析目标")
    parser.add_argument("--date-from", default=None, help="可选采集起始日期/时间")
    parser.add_argument("--date-to", default=None, help="可选采集结束日期/时间")
    parser.add_argument(
        "--profile-from-collection",
        default=None,
        help="可选的已提交同账号公开采集工作区，用其较新账号资料覆盖索引快照",
    )
    args = parser.parse_args(argv)
    try:
        run_fn = sys.modules.get("import_index_snapshot", None)
        runner = getattr(run_fn, "run", run) if run_fn is not None else run
        summary = runner(
            args.evidence,
            args.out,
            limit=args.limit,
            analysis_goal=args.analysis_goal,
            date_from=args.date_from,
            date_to=args.date_to,
            profile_collection_dir=args.profile_from_collection,
        )
    except WorkspaceCommitIndeterminate:
        print("[INDETERMINATE] 索引产物提交状态无法确认", file=sys.stderr)
        _INDETERMINATE_EXIT_CODE = 4
        return _INDETERMINATE_EXIT_CODE
    except EmptyEvidenceError as exc:
        print(f"[EMPTY] {exc}", file=sys.stderr)
        return 3
    except EvidenceError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=False))
    return 0
