"""HTML/Markdown escaping, table/card primitives, business insight cards, and dashboard template assembly."""
from __future__ import annotations

import csv
import json
import math
import re
import sys
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from analysis.evidence import canonical_post_item_url
from analysis.report_charts import h_esc
from collectors.url_policy import canonical_profile_url
from task_contract import AUTHORIZED_DISCLAIMER, PUBLIC_PAGE_DISCLAIMER

# 指标字段顺序与中文标签（见 data-schema §6）
METRIC_FIELDS = ["views", "likes", "comments", "favorites", "shares", "coins", "danmaku"]
COLLECTION_STATUSES = ("SUCCESS", "PARTIAL", "FAILED", "DELETED", "RESTRICTED")
INDEX_COLLECTION_SOURCES = frozenset({
    "douyin_jingxuan",
    "douyin_search_index",
})
AUTHORIZED_DOUYIN_SOURCE = "douyin_openapi_token_owner"

# 12 个占位符 -> 报告节标题（顺序固定，对应模板 SECTION 标记）
SECTION_DEFS = [
    ("task_info", "报告标题与任务信息"),
    ("quality_summary", "数据质量摘要"),
    ("account_card", "账号定位卡"),
    ("content_structure", "内容结构"),
    ("publish_cadence", "发布节奏"),
    ("metrics_dashboard", "公开指标看板"),
    ("high_performance", "高表现内容"),
    ("low_performance", "低表现内容"),
    ("content_patterns", "内容模式"),
    ("strategy", "策略建议"),
    ("sample_limits", "样本与限制"),
    ("sources", "来源链接"),
]
PLACEHOLDERS = [name for name, _ in SECTION_DEFS]
_PLACEHOLDER_PATTERN = re.compile(
    r"\{\{(" + "|".join(re.escape(name) for name in PLACEHOLDERS) + r")\}\}"
)

WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
PUBLIC_PAGE_FOOTER = "本报告由公开页面快照自动生成 · 数据仅供参考，不构成后台真实指标"
AUTHORIZED_FOOTER = (
    "本报告由账号本人授权 OpenAPI 公开证据自动生成 · "
    "数据仅供参考，不构成后台真实指标"
)
# 保留公开页面默认常量名，兼容调用方与既有合同。
DISCLAIMER = PUBLIC_PAGE_DISCLAIMER
EMPTY_MD = "暂无数据"
EMPTY_HTML = '<p class="empty">暂无数据</p>'
REPORT_REPRESENTATIVE_LIMIT = 5
REPORT_INLINE_EVIDENCE_LIMIT = 3

# 全局告警与引用收集（供坏链/空图检查使用）
WARNINGS: list[str] = []
KNOWN_POST_URLS: set[str] = set()
REFERENCED_POST_URLS: set[str] = set()


@dataclass
class _RenderState:
    diagnostics: list[str] = field(default_factory=list)
    known_post_urls: set[str] = field(default_factory=set)
    referenced_post_urls: set[str] = field(default_factory=set)


_RENDER_STATE: ContextVar[_RenderState | None] = ContextVar(
    "render_state", default=None
)


class RenderError(RuntimeError):
    """Rendering failed validation and must not be published."""

    def __init__(self, message: str, diagnostics=()) -> None:
        super().__init__(message)
        self.diagnostics = tuple(diagnostics)


@dataclass(frozen=True)
class RenderResult:
    markdown: str
    html: str
    diagnostics: tuple[str, ...]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def warn(msg: str) -> None:
    state = _RENDER_STATE.get()
    if state is not None:
        state.diagnostics.append(msg)
        return
    WARNINGS.append(msg)
    print(f"[WARN] {msg}", file=sys.stderr)


class Raw:
    """包装已在调用处拼好的 HTML 片段，html_table 不再二次转义。"""

    def __init__(self, s: str):
        self.s = s

    def __str__(self) -> str:
        return self.s


class MdRaw:
    """包装由本渲染器生成的可信 Markdown，避免表格层再次转义。"""

    def __init__(self, s: str):
        self.s = s

    def __str__(self) -> str:
        return self.s


# 数值格式化 ----------------------------------------------------------------

def fmt_int(v) -> str:
    if v is None or v == "":
        return "—"
    try:
        return f"{int(v):,}"
    except (ValueError, TypeError):
        return str(v)


def fmt_float(v, nd: int = 2) -> str:
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v):.{nd}f}"
    except (ValueError, TypeError):
        return str(v)


def fmt_metric(v) -> str:
    """指标值：整数加千分位，小数保留 2 位。"""
    if v is None or v == "":
        return "—"
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return "—"
        if f == int(f):
            return f"{int(f):,}"
        return f"{f:,.2f}"
    except (ValueError, TypeError, OverflowError):
        return str(v)


# 链接 ---------------------------------------------------------------------

def md_escape_text(value) -> str:
    """把外部文本变成 Markdown 纯文本，阻断表格、链接、图片和 HTML 注入。"""
    s = "" if value is None else str(value)
    s = " ".join(s.replace("\r\n", "\n").replace("\r", "\n").splitlines())
    s = s.replace("\\", "\\\\")
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for char in ("|", "!", "[", "]", "`", "*"):
        s = s.replace(char, "\\" + char)
    return s


def _is_safe_public_url(url) -> bool:
    """Accept only canonical HTTPS report links without ambiguous authority."""
    if not isinstance(url, str) or not url or url != url.strip():
        return False
    if any(char.isspace() or ord(char) < 32 for char in url) or "\\" in url:
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except (TypeError, ValueError):
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and port is None
        and not parsed.query
        and not parsed.fragment
    )


def _md_link_destination(url: str) -> str:
    """转义可信 URL 中会提前结束 Markdown link destination 的字符。"""
    return (
        str(url)
        .replace("\\", "%5C")
        .replace(" ", "%20")
        .replace("(", "%28")
        .replace(")", "%29")
        .replace("<", "%3C")
        .replace(">", "%3E")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
    )


def link_md(url: str, text: str) -> MdRaw:
    if not _is_safe_public_url(url):
        return MdRaw(md_escape_text(text))
    return MdRaw(f"[{md_escape_text(text)}]({_md_link_destination(url)})")


def link_html(url: str, text: str) -> Raw:
    if not _is_safe_public_url(url):
        return Raw(h_esc(text))
    return Raw(f'<a href="{h_esc(url)}">{h_esc(text)}</a>')


def ref_post(url) -> None:
    """登记被报告引用的内容 URL，供坏链检查。"""
    if url:
        state = _RENDER_STATE.get()
        if state is not None:
            state.referenced_post_urls.add(str(url))
        else:
            REFERENCED_POST_URLS.add(str(url))


# 表格 ---------------------------------------------------------------------

def html_table(headers, rows) -> str:
    th = "".join(f"<th>{h_esc(h)}</th>" for h in headers)
    trs = []
    for r in rows:
        cells = []
        for c in r:
            if isinstance(c, Raw):
                cells.append(f"<td>{c.s}</td>")
            else:
                cells.append(f"<td>{h_esc(c)}</td>")
        trs.append(f"<tr>{''.join(cells)}</tr>")
    if not trs:
        return EMPTY_HTML
    return f'<table><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table>'


def md_table(headers, rows) -> str:
    if not rows:
        return EMPTY_MD
    def cell(value) -> str:
        if isinstance(value, MdRaw):
            return value.s
        if value is None or value == "":
            return "—"
        return md_escape_text(value)

    lines = ["| " + " | ".join(cell(h) for h in headers) + " |",
             "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        cells = [cell(c) for c in r]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 数据加载
# ---------------------------------------------------------------------------

def load_json(path: Path):
    if not path.exists():
        warn(f"缺少文件: {path}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        warn(f"解析 JSON 失败 {path}: {exc}")
        return None


def load_posts_csv(path: Path) -> list[dict]:
    if not path.exists():
        warn(f"缺少文件: {path}")
        return []
    rows = []
    try:
        with path.open(encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                rows.append(row)
                url = (row.get("post_url") or "").strip()
                if url:
                    state = _RENDER_STATE.get()
                    if state is not None:
                        state.known_post_urls.add(url)
                    else:
                        KNOWN_POST_URLS.add(url)
    except Exception as exc:  # noqa: BLE001
        warn(f"读取 CSV 失败 {path}: {exc}")
    return rows


# ---------------------------------------------------------------------------
# 各节渲染：每个函数返回 (md, html) 元组
# ---------------------------------------------------------------------------

def _safe_get(d, *keys, default=None):
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return default
        if k not in cur:
            return default
        cur = cur[k]
    return cur


def _lifecycle_value(analysis, key):
    """Prefer an explicit top-level value (including null) to legacy meta fields."""
    if isinstance(analysis, dict) and key in analysis:
        return analysis[key]
    return _safe_get(analysis, "meta", key)



def _cadence_inference_allowed(analysis, cadence) -> bool:
    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    if cadence.get("cadence_inference_allowed") is False:
        return False
    if meta.get("evidence_is_exhaustive") is False:
        return False
    return not (
        meta.get("collection_source") in INDEX_COLLECTION_SOURCES
        and meta.get("evidence_is_exhaustive") is False
    )


def _validate_lifecycle_consistency(analysis) -> None:
    if not isinstance(analysis, dict):
        return
    meta = analysis.get("meta")
    if not isinstance(meta, dict):
        return
    for key in (
        "classification_status",
        "classification_version",
        "classification_coverage",
        "business_insight_required",
        "business_insight_status",
        "business_insight_version",
    ):
        if key in analysis and key in meta and analysis.get(key) != meta.get(key):
            raise RenderError(f"analysis lifecycle conflict for {key}")


def _validate_statistical_consistency(analysis) -> None:
    """Reject summaries whose quartiles cannot describe one distribution."""
    metric_summary = analysis.get("metric_summary")
    if not isinstance(metric_summary, dict):
        return
    for metric, summary in metric_summary.items():
        if not isinstance(summary, dict):
            continue
        values = [summary.get(key) for key in ("p25", "median", "p75")]
        if any(value is None for value in values):
            continue
        if not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            for value in values
        ):
            raise RenderError(f"metric_summary.{metric} quantiles are invalid")
        p25, median, p75 = values
        if not p25 <= median <= p75:
            raise RenderError(
                f"metric_summary.{metric} quantiles are inconsistent"
            )


def _classification_is_completed(analysis) -> bool:
    if not isinstance(analysis, dict):
        return False
    meta = analysis.get("meta")
    root_has_status = "classification_status" in analysis
    meta_has_status = isinstance(meta, dict) and "classification_status" in meta
    if (
        root_has_status
        and meta_has_status
        and analysis.get("classification_status")
        != meta.get("classification_status")
    ):
        raise RenderError("analysis lifecycle conflict for classification_status")
    return _lifecycle_value(analysis, "classification_status") == "completed"



def _metrics_contract_text(metrics) -> str:
    values = metrics if isinstance(metrics, dict) else {}
    return "; ".join(
        f"{metric}={fmt_metric(values.get(metric))}"
        for metric in METRIC_FIELDS
    )


def _canonical_report_item_url(
    record, url, default_platform, default_collection_source
) -> str | None:
    platform = record.get("platform") or default_platform
    post_id = record.get("post_id")
    collection_source = record.get("collection_source") or default_collection_source
    if collection_source == "douyin_jingxuan" and not _is_safe_public_url(url):
        return None
    return canonical_post_item_url(
        platform, url, post_id,
        collection_source=collection_source,
        require_exact_path=True,
    )


def _report_reference(
    record,
    *,
    url_field: str,
    require_item_known: bool,
    default_platform=None,
    default_collection_source=None,
) -> tuple[MdRaw, Raw]:
    kind = record.get("url_kind") if isinstance(record, dict) else None
    if kind == "item":
        url = record.get(url_field)
        item_known = not require_item_known or record.get("item_url_known") is True
        canonical_url = _canonical_report_item_url(
            record, url, default_platform, default_collection_source
        )
        if item_known and canonical_url is not None and canonical_url == url:
            ref_post(canonical_url)
            label = "item（作品链接）"
            md_link = link_md(canonical_url, "作品链接")
            html_link = link_html(canonical_url, "作品链接")
            return (
                MdRaw(f"{md_escape_text(label)}：{md_link.s}"),
                Raw(f"{h_esc(label)}：{html_link.s}"),
            )
        label = "item（无安全作品链接）"
        return MdRaw(md_escape_text(label)), Raw(h_esc(label))

    if kind == "profile_index":
        url = record.get(url_field)
        label = "profile_index（主页证据锚点，不是作品链接）"
        platform = record.get("platform") or default_platform
        canonical_url = (
            canonical_profile_url("douyin", url)
            if platform == "douyin"
            else None
        )
        if canonical_url is not None and canonical_url == url:
            md_link = link_md(canonical_url, "主页证据锚点")
            html_link = link_html(canonical_url, "主页证据锚点")
            return (
                MdRaw(f"{md_escape_text(label)}：{md_link.s}"),
                Raw(f"{h_esc(label)}：{html_link.s}"),
            )
        return MdRaw(md_escape_text(label)), Raw(h_esc(label))

    kind_label = str(kind) if kind not in (None, "") else "missing"
    label = f"{kind_label}（无单条作品链接）"
    return MdRaw(md_escape_text(label)), Raw(h_esc(label))


def _performance_reference(
    record, default_platform=None, default_collection_source=None
) -> tuple[MdRaw, Raw]:
    if record.get("url_kind") == "profile_index":
        return _report_reference(
            record,
            url_field="evidence_url",
            require_item_known=True,
            default_platform=default_platform,
            default_collection_source=default_collection_source,
        )
    return _report_reference(
        record,
        url_field="post_url",
        require_item_known=True,
        default_platform=default_platform,
        default_collection_source=default_collection_source,
    )



def _append_report_block(
    md: str, html: str, extra_md: str, extra_html: str
) -> tuple[str, str]:
    if not extra_md and not extra_html:
        return md, html
    combined_md = extra_md if md == EMPTY_MD else md + "\n\n" + extra_md
    combined_html = extra_html if html == EMPTY_HTML else html + extra_html
    return combined_md, combined_html


_BUSINESS_POSITIONING_LABELS = (
    ("target_audience", "目标受众"),
    ("content_domain", "内容领域"),
    ("value_proposition", "价值主张"),
    ("persona_expression", "人设 / 品牌表达"),
    ("follow_reason", "关注理由"),
)
_BUSINESS_PATTERN_LABELS = {
    "high-title": "高表现公开文案特征（标题）",
    "high-opening": "高表现公开文案特征（公开文案开头）",
    "high-structure": "高表现公开文案特征（公开文案结构）",
    "low-title": "低表现公开文案特征（标题）",
    "low-opening": "低表现公开文案特征（公开文案开头）",
    "low-structure": "低表现公开文案特征（公开文案结构）",
}


def _business_contract(analysis):
    if not isinstance(analysis, dict):
        return None
    contract = analysis.get("business_insights")
    if not isinstance(contract, dict):
        return None
    if contract.get("status") not in {"completed", "partial-model"}:
        return None
    return contract


def _business_evidence_table(analysis, evidence_items) -> tuple[str, str]:
    if not isinstance(evidence_items, list) or not evidence_items:
        return "", ""
    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    default_platform = meta.get("platform") if isinstance(meta, dict) else None
    default_source = (
        meta.get("collection_source") if isinstance(meta, dict) else None
    )
    headers = ["post_id", "证据字段", "原文摘录", "URL 类型 / 证据", "collected_at"]
    unique_evidence = []
    seen_evidence: set[str] = set()
    for evidence in evidence_items:
        if not isinstance(evidence, dict):
            continue
        try:
            evidence_key = json.dumps(
                evidence,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except (TypeError, ValueError):
            evidence_key = None
        if evidence_key is not None:
            if evidence_key in seen_evidence:
                continue
            seen_evidence.add(evidence_key)
        unique_evidence.append(evidence)

    rows_md = []
    rows_html = []
    for evidence in unique_evidence[:REPORT_INLINE_EVIDENCE_LIMIT]:
        md_reference, html_reference = _report_reference(
            evidence,
            url_field="url",
            require_item_known=True,
            default_platform=default_platform,
            default_collection_source=default_source,
        )
        values = [
            evidence.get("post_id") or "—",
            evidence.get("source_field") or "—",
            evidence.get("excerpt") or "—",
        ]
        rows_md.append(
            values + [md_reference, evidence.get("collected_at") or "—"]
        )
        rows_html.append(
            values + [html_reference, evidence.get("collected_at") or "—"]
        )
    if not rows_md:
        return "", ""
    markdown = md_table(headers, rows_md)
    html = html_table(headers, rows_html)
    if len(unique_evidence) > REPORT_INLINE_EVIDENCE_LIMIT:
        note = (
            f"正文仅展示 {REPORT_INLINE_EVIDENCE_LIMIT} 条代表证据；"
            "完整证据保存在 source/business-insight-results.json。"
        )
        markdown += f"\n\n> {note}"
        html += f'<p class="note">{h_esc(note)}</p>'
    return markdown, html


def _render_business_card(
    analysis, title: str, body_md: str, body_html: str, evidence_items=None
) -> tuple[str, str]:
    ev_md, ev_html = (
        _business_evidence_table(analysis, evidence_items)
        if evidence_items is not None
        else ("", "")
    )
    md_block = f"**{md_escape_text(title)}**\n\n{body_md}" + (f"\n\n{ev_md}" if ev_md else "")
    html_block = (
        f'<div class="business-insight"><p><strong>{h_esc(title)}</strong></p>'
        f"{body_html}{ev_html}</div>"
    )
    return md_block, html_block


def _dual_limitations_block(title: str, limitations) -> tuple[str, str]:
    safe_items = [x for x in limitations if isinstance(x, str) and x] if isinstance(limitations, list) else []
    if not safe_items:
        return "", ""
    md = f"**{md_escape_text(title)}**\n\n" + "\n".join(f"- {md_escape_text(x)}" for x in safe_items)
    html = f'<p class="note">{h_esc(title)}</p><ul class="tight">' + "".join(f"<li>{h_esc(x)}</li>" for x in safe_items) + "</ul>"
    return md, html


def _dual_plain_table(headers: list[str], rows: list[list[str]]) -> tuple[str, str]:
    return (
        md_table(headers, rows),
        html_table(headers, [[Raw(h_esc(c)) for c in row] for row in rows]),
    )


def _business_positioning_block(analysis) -> tuple[str, str]:
    contract = _business_contract(analysis)
    positioning = contract.get("account_positioning") if contract else None
    if not isinstance(positioning, dict):
        return "", ""
    md_blocks, html_blocks = ["**模型业务洞察：账号定位**"], ['<p class="note">模型业务洞察：账号定位</p>']
    for field_key, label in _BUSINESS_POSITIONING_LABELS:
        claim = positioning.get(field_key)
        if isinstance(claim, dict):
            stmt = claim.get("statement") or "—"
            m, h = _render_business_card(analysis, label, md_escape_text(stmt), f"<p>{h_esc(stmt)}</p>", claim.get("evidence"))
            md_blocks.append(m)
            html_blocks.append(h)
    return ("\n\n".join(md_blocks), "".join(html_blocks)) if len(md_blocks) > 1 else ("", "")


def _business_patterns_block(analysis, group: str) -> tuple[str, str]:
    contract = _business_contract(analysis)
    patterns = contract.get("performance_patterns") if contract else None
    if not isinstance(patterns, list):
        return "", ""
    group_label = "高表现" if group == "high" else "低表现"
    md_blocks = [f"**模型业务洞察：{group_label}公开文案特征**"]
    html_blocks = [f'<p class="note">模型业务洞察：{h_esc(group_label)}公开文案特征</p>']
    for pattern in patterns:
        if not isinstance(pattern, dict):
            continue
        pid = pattern.get("id")
        if not isinstance(pid, str) or not pid.startswith(f"{group}-"):
            continue
        label = _BUSINESS_PATTERN_LABELS.get(pid, pid)
        if pattern.get("observability") == "not_observable":
            lim = pattern.get("limitation") or "该公开文案特征不可核验。"
            m, h = _render_business_card(analysis, label, f"> 可观测性限制：{md_escape_text(lim)}", f'<p class="note">可观测性限制：{h_esc(lim)}</p>')
        else:
            stmt = pattern.get("statement") or "—"
            m, h = _render_business_card(analysis, label, md_escape_text(stmt), f"<p>{h_esc(stmt)}</p>", pattern.get("evidence"))
        md_blocks.append(m)
        html_blocks.append(h)
    return ("\n\n".join(md_blocks), "".join(html_blocks)) if len(md_blocks) > 1 else ("", "")


def _business_modes_block(analysis) -> tuple[str, str]:
    contract = _business_contract(analysis)
    modes = contract.get("content_modes") if contract else None
    if not isinstance(modes, list) or not modes:
        return "", ""
    md_blocks, html_blocks = ["**模型业务洞察：内容模式（5 项）**"], ['<p class="note">模型业务洞察：内容模式（5 项）</p>']
    for mode in modes:
        if isinstance(mode, dict):
            title = f"{mode.get('id') or '—'} · {mode.get('name') or '—'}"
            recipe = mode.get("recipe") or "—"
            m, h = _render_business_card(analysis, title, f"- 模式配方：{md_escape_text(recipe)}", f"<p>模式配方：{h_esc(recipe)}</p>", mode.get("evidence"))
            md_blocks.append(m)
            html_blocks.append(h)
    return "\n\n".join(md_blocks), "".join(html_blocks)


def _business_strategy_block(analysis) -> tuple[str, str]:
    contract = _business_contract(analysis)
    if contract is None:
        return "", ""
    md_blocks, html_blocks = [], []
    topics = contract.get("topic_ideas")
    if isinstance(topics, list) and topics:
        t_md, t_html = ["**模型业务洞察：选题方向（10 项）**"], ['<p class="note">模型业务洞察：选题方向（10 项）</p>']
        for topic in topics:
            if isinstance(topic, dict):
                title = f"{topic.get('id') or '—'} · {topic.get('title') or '—'}"
                rat = topic.get("rationale") or "—"
                m, h = _render_business_card(analysis, title, f"- 依据：{md_escape_text(rat)}", f"<p>依据：{h_esc(rat)}</p>", topic.get("evidence"))
                t_md.append(m)
                t_html.append(h)
        md_blocks.append("\n\n".join(t_md))
        html_blocks.append("".join(t_html))

    experiments = contract.get("experiments")
    if isinstance(experiments, list) and experiments:
        e_md, e_html = ["**模型业务洞察：可验证实验（4 项）**"], ['<p class="note">模型业务洞察：可验证实验（4 项）</p>']
        for exp in experiments:
            if isinstance(exp, dict):
                title = f"{exp.get('id') or '—'} · {exp.get('hypothesis') or '—'}"
                fields = [
                    ("实验变量", exp.get("variable")), ("控制条件", exp.get("control")),
                    ("成功指标", exp.get("success_metric")), ("决策规则", exp.get("decision_rule")),
                    ("观察窗口", exp.get("window")),
                ]
                b_md = "\n".join(f"- {md_escape_text(k)}：{md_escape_text(v or '—')}" for k, v in fields)
                b_html = "<ul class='tight'>" + "".join(f"<li>{h_esc(k)}：{h_esc(v or '—')}</li>" for k, v in fields) + "</ul>"
                m, h = _render_business_card(analysis, title, b_md, b_html, exp.get("evidence"))
                e_md.append(m)
                e_html.append(h)
        md_blocks.append("\n\n".join(e_md))
        html_blocks.append("".join(e_html))

    lim_md, lim_html = _dual_limitations_block("业务洞察限制", contract.get("limitations"))
    if lim_md:
        md_blocks.append(lim_md)
        html_blocks.append(lim_html)
    return "\n\n".join(md_blocks), "".join(html_blocks)



def _contract_limitations(contract: dict) -> tuple[str, str]:
    values = contract.get("limitations")
    limitations = (
        [value for value in values if isinstance(value, str) and value]
        if isinstance(values, list)
        else []
    )
    if not limitations:
        return "", ""
    return (
        "\n".join(f"> {md_escape_text(value)}" for value in limitations),
        "".join(f'<p class="note">{h_esc(value)}</p>' for value in limitations),
    )


def _analysis_html_text(value) -> str:
    """Escape HTML plus Markdown-link delimiters in untrusted analysis labels."""
    escaped = h_esc(value)
    for char, entity in (
        ("!", "&#33;"),
        ("[", "&#91;"),
        ("]", "&#93;"),
        ("(", "&#40;"),
        (")", "&#41;"),
    ):
        escaped = escaped.replace(char, entity)
    return escaped


def _analysis_html_rows(rows: list[list[object]]) -> list[list[Raw]]:
    return [
        [Raw(_analysis_html_text(value)) for value in row]
        for row in rows
    ]



def render_dashboard(template: str, sections_html: dict[str, str]) -> str:
    return _PLACEHOLDER_PATTERN.sub(
        lambda match: sections_html.get(match.group(1)) or EMPTY_HTML,
        template,
    )


def post_render_checks(html: str) -> None:
    # 坏链检查：被引用的内容 URL 不在 known 集合中
    state = _RENDER_STATE.get()
    referenced = (
        state.referenced_post_urls
        if state is not None
        else REFERENCED_POST_URLS
    )
    known = state.known_post_urls if state is not None else KNOWN_POST_URLS
    for url in referenced:
        if url not in known:
            warn(f"bad_link: 报告引用了不在 normalized-posts.csv 中的 post_url: {url}")
    # 空图检查：残留外部图片
    for m in re.finditer(r'<img[^>]+src=["\']http', html, re.IGNORECASE):
        warn(f"empty_image: 发现未替换的外部图片标签: {m.group(0)[:80]}")
