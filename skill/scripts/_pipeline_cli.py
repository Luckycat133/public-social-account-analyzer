"""CLI argument parsing, validation, and dispatch helpers for run_pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Callable


def build_pipeline_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for run_pipeline.py."""
    parser = argparse.ArgumentParser(
        description="从已提交采集工作区创建独立、不可变的分析工作区"
    )
    parser.add_argument("--input", required=True, help="已提交的采集工作区")
    parser.add_argument("--output", help="不存在的分析输出目录")
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="只验证模型结果，不渲染或创建分析工作区",
    )
    parser.add_argument(
        "--require-delivery-ready",
        action="store_true",
        help="拒绝缺失 taxonomy/business/comment 结果或严格分析合同未完成的 final",
    )
    parser.add_argument(
        "--evidence-only",
        action="store_true",
        help="从密封 collection 生成固定事实交付；允许 0 条作品且不运行策略分析",
    )
    parser.add_argument("--template", default=None, help="可选 HTML 模板")
    parser.add_argument(
        "--with-llm-tax",
        action="store_true",
        help="生成 taxonomy-prompt.md（不调用模型）",
    )
    parser.add_argument(
        "--classification-results",
        default=None,
        help="可选的完整语义分类 JSON；验证后原字节纳入分析工作区",
    )
    parser.add_argument(
        "--with-business-insights",
        action="store_true",
        help="要求第二阶段业务洞察；无结果时生成 business-insights-prompt.md",
    )
    parser.add_argument(
        "--business-insight-results",
        default=None,
        help="严格业务洞察 JSON；验证后原字节纳入分析工作区",
    )
    parser.add_argument(
        "--with-comment-insights",
        action="store_true",
        help="要求评论语义洞察；无结果时生成 comment-insights-prompt.md",
    )
    parser.add_argument(
        "--comment-insight-results",
        default=None,
        help="严格评论语义洞察 JSON；验证后原字节纳入分析工作区",
    )
    return parser


def dispatch_pipeline_cli(
    argv: list[str] | None,
    *,
    parser: argparse.ArgumentParser,
    run_evidence_delivery_fn: Callable[[str, str], Any],
    validate_pipeline_inputs_fn: Callable[..., Any],
    run_pipeline_fn: Callable[..., Any],
) -> tuple[int, str | None]:
    """Parse CLI arguments and dispatch to the requested pipeline entry point."""
    args = parser.parse_args(argv)
    if args.evidence_only:
        if args.validate_only:
            parser.error("--evidence-only cannot be combined with --validate-only")
        if args.output is None:
            parser.error("--output is required with --evidence-only")
        if any((
            args.with_llm_tax,
            args.classification_results,
            args.with_business_insights,
            args.business_insight_results,
            args.with_comment_insights,
            args.comment_insight_results,
            args.require_delivery_ready,
        )):
            parser.error("--evidence-only cannot be combined with model stages")
        result = run_evidence_delivery_fn(args.input, args.output)
        return (
            0,
            f"evidence delivery committed: {result.workspace} "
            f"task_status={result.task_status}",
        )
    if args.validate_only:
        if args.output is not None:
            parser.error("--validate-only cannot be combined with --output")
        validate_pipeline_inputs_fn(
            args.input,
            classification_results_path=args.classification_results,
            with_taxonomy_prompt=args.with_llm_tax,
            business_insight_results_path=args.business_insight_results,
            comment_insight_results_path=args.comment_insight_results,
            require_business_insights=args.with_business_insights,
            require_comment_insights=args.with_comment_insights,
            require_taxonomy=args.require_delivery_ready,
        )
        return (
            0,
            "model results valid; no analysis workspace created; "
            "delivery readiness checked only with --require-delivery-ready",
        )
    if args.output is None:
        parser.error("--output is required unless --validate-only is used")
    template = (
        Path(args.template).read_text(encoding="utf-8")
        if args.template
        else None
    )
    result = run_pipeline_fn(
        args.input,
        args.output,
        template_text=template,
        with_taxonomy_prompt=args.with_llm_tax,
        classification_results_path=args.classification_results,
        with_business_insights=args.with_business_insights,
        business_insight_results_path=args.business_insight_results,
        with_comment_insights=args.with_comment_insights,
        comment_insight_results_path=args.comment_insight_results,
        require_delivery_ready=args.require_delivery_ready,
    )
    return (
        0,
        f"analysis workspace committed: {result.workspace} "
        f"task_status={result.task_status}",
    )
