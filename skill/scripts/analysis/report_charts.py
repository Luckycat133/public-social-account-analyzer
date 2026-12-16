"""Offline SVG charts and display formatting shared with the report renderer."""

from __future__ import annotations

import math
from datetime import datetime


METRIC_LABELS = {
    "views": "播放 / 浏览",
    "likes": "点赞",
    "comments": "评论",
    "favorites": "收藏",
    "shares": "分享 / 转发",
    "coins": "投币",
    "danmaku": "弹幕",
}


def h_esc(s) -> str:
    """HTML 转义（仅用标准库，不引入 html 模块）。"""
    s = "" if s is None else str(s)
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def fmt_pct(v, nd: int = 1) -> str:
    if v is None or v == "":
        return "—"
    try:
        return f"{float(v) * 100:.{nd}f}%"
    except (ValueError, TypeError):
        return str(v)


def svg_timeline_scatter(posts: list, width: int = 600, height: int = 240) -> str:
    """时间轴散点图：published_at(x) × views(y)。仅含可见两项的数据点。"""
    pts: list = []
    for p in posts:
        if not isinstance(p, dict):
            continue
        # A stored timestamp can be a date-only or unknown compatibility value.
        if p.get("published_at_precision") in ("date", "unknown"):
            continue
        pa = p.get("published_at")
        v = (p.get("metrics") or {}).get("views")
        if not pa or v is None:
            continue
        try:
            s_pa = str(pa)
            if s_pa.endswith("Z"):
                s_pa = s_pa[:-1] + "+00:00"
            dt = datetime.fromisoformat(s_pa)
        except (ValueError, TypeError):
            continue
        pts.append((dt, float(v), p.get("post_id") or "?"))
    if len(pts) < 2:
        return ""
    ts = [t for t, _, _ in pts]
    tmin, tmax = min(ts), max(ts)
    vs = [v for _, v, _ in pts]
    vmax = max(vs) or 1
    pad = 38
    plot_w = width - 2 * pad
    plot_h = height - 2 * pad
    spans = (tmax - tmin).total_seconds() or 1

    def x_of(t):
        return pad + ((t - tmin).total_seconds() / spans) * plot_w

    def y_of(v):
        return height - pad - (v / vmax) * plot_h

    circles = []
    for t, v, pid in pts:
        cx, cy = x_of(t), y_of(v)
        circles.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3" fill="#3b82f6" fill-opacity="0.7">'
            f'<title>{h_esc(pid)}: views={int(v):,}</title></circle>'
        )
    axes = (
        f'<line x1="{pad}" y1="{height - pad}" x2="{width - pad}" y2="{height - pad}" stroke="#cbd5e1"/>'
        f'<line x1="{pad}" y1="{pad}" x2="{pad}" y2="{height - pad}" stroke="#cbd5e1"/>'
    )
    labels = (
        f'<text x="{pad}" y="{height - 12}" font-size="10" fill="#64748b">{tmin.date()}</text>'
        f'<text x="{width - pad - 70}" y="{height - 12}" font-size="10" fill="#64748b">{tmax.date()}</text>'
        f'<text x="6" y="{pad + 4}" font-size="10" fill="#64748b">views≤{int(vmax):,}</text>'
    )
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" preserveAspectRatio="xMidYMid meet" '
        f'role="img" aria-label="发布时间-播放量散点图">'
        f'{axes}{"".join(circles)}{labels}</svg>'
    )


def svg_post_hour_distribution(hour_distribution: dict, width: int = 600, height: int = 200) -> str:
    """发布时段分布（24 小时柱状图）。hour_distribution: {str(hour): count}。

    仅含任意计数的小时；零依赖内联 SVG。
    """
    hours = []
    for h in range(24):
        try:
            hours.append(int(hour_distribution.get(str(h), 0)))
        except (TypeError, ValueError):
            hours.append(0)
    total = sum(hours)
    if total == 0:
        return ""
    maxv = max(hours) or 1
    pad_l, pad_r, pad_top, pad_bottom = 28, 10, 10, 22
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_top - pad_bottom
    slot = plot_w / 24
    bar_gap = 2
    bar_w = slot - bar_gap
    bars = []
    for h in range(24):
        c = hours[h]
        bh = (c / maxv) * plot_h if maxv else 0
        x = pad_l + h * slot + bar_gap / 2
        y = pad_top + (plot_h - bh)
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
            f'rx="1" fill="#3b82f6" fill-opacity="0.85">'
            f'<title>{h:02d}:00 — {c} 条</title></rect>'
        )
    axis = (f'<line x1="{pad_l}" y1="{pad_top + plot_h}" x2="{width - pad_r}" '
            f'y2="{pad_top + plot_h}" stroke="#cbd5e1"/>')
    ticks = []
    for h in range(0, 25, 3):
        x = pad_l + h * slot
        ticks.append(f'<text x="{x:.1f}" y="{height - 8}" font-size="9" fill="#64748b" '
                     f'text-anchor="middle">{h}</text>')
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" preserveAspectRatio="xMidYMid meet" '
        f'role="img" aria-label="发布时段分布（24 小时柱状图，共 {total} 条）">'
        f'{axis}{"".join(bars)}{"".join(ticks)}</svg>'
    )


def svg_high_low_radar(high, low, metrics: list, width: int = 340, height: int = 300) -> str:
    """高低表现雷达图：高/低组在各指标上的均值对比（按列最大值归一化）。"""
    def _metric_values(group, metric):
        if not isinstance(group, list):
            return []
        values = []
        for post in group:
            if not isinstance(post, dict):
                continue
            value = (post.get("metrics") or {}).get(metric)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and not (isinstance(value, float) and (math.isnan(value) or math.isinf(value)))
            ):
                values.append(float(value))
        return values

    # Use the mean of each visible column. A missing axis is omitted for both groups.
    visible_metrics = []
    high_means, low_means = [], []
    for metric in metrics:
        high_values = _metric_values(high, metric)
        if not high_values:
            continue
        low_values = _metric_values(low, metric)
        if not low_values:
            continue
        visible_metrics.append(metric)
        high_means.append(sum(high_values) / len(high_values))
        low_means.append(sum(low_values) / len(low_values))
    if len(visible_metrics) < 3:
        return ""

    metrics = visible_metrics
    series = [("高表现", high_means, "#3b82f6"), ("低表现", low_means, "#f59e0b")]
    maxima = [max(h, l) or 1 for h, l in zip(high_means, low_means)]
    cx, cy = width / 2, height / 2 + 8
    R = min(width, height) / 2 - 40
    n = len(metrics)

    def _coord(i, val):
        ang = -math.pi / 2 + 2 * math.pi * i / n
        r = (val / maxima[i]) * R if maxima[i] else 0
        return cx + r * math.cos(ang), cy + r * math.sin(ang)

    grid = []
    for ri in (0.25, 0.5, 0.75, 1.0):
        gp = " ".join(
            f"{cx + R * ri * math.cos(-math.pi / 2 + 2 * math.pi * i / n):.1f},"
            f"{cy + R * ri * math.sin(-math.pi / 2 + 2 * math.pi * i / n):.1f}"
            for i in range(n)
        )
        grid.append(f'<polygon points="{gp}" fill="none" stroke="#e2e8f0"/>')
    spokes = []
    for i in range(n):
        ang = -math.pi / 2 + 2 * math.pi * i / n
        ex, ey = cx + R * math.cos(ang), cy + R * math.sin(ang)
        spokes.append(f'<line x1="{cx}" y1="{cy}" x2="{ex:.1f}" y2="{ey:.1f}" stroke="#e2e8f0"/>')
        lx, ly = cx + (R + 14) * math.cos(ang), cy + (R + 14) * math.sin(ang)
        spokes.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="9" fill="#64748b" text-anchor="middle">'
            f'{h_esc(METRIC_LABELS.get(metrics[i], metrics[i]))}</text>'
        )
    polys = []
    for label, vals, color in series:
        pp = " ".join(f"{_coord(i, vals[i])[0]:.1f},{_coord(i, vals[i])[1]:.1f}" for i in range(n))
        polys.append(
            f'<polygon points="{pp}" fill="{color}" fill-opacity="0.22" stroke="{color}" '
            f'stroke-width="1.5"><title>{h_esc(label)}</title></polygon>'
        )
    legend = " ".join(
        f'<span style="display:inline-block;margin-right:12px;font-size:11px;color:#475569;">'
        f'<span style="display:inline-block;width:10px;height:10px;border-radius:2px;'
        f'background:{color};margin-right:4px;"></span>{h_esc(label)}</span>'
        for _, _, color in series
    )
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" preserveAspectRatio="xMidYMid meet" '
        f'role="img" aria-label="高低表现雷达图">{"" .join(grid)}{"".join(spokes)}{"".join(polys)}</svg>'
        f'<div style="margin-top:4px;">{legend}</div>'
    )


def svg_coverage_badges(coverage: dict) -> str:
    """字段覆盖率徽章（内联 HTML，按阈值变色）。"""
    if not coverage:
        return ""
    badges = []
    for k, v in coverage.items():
        pctv = v if isinstance(v, (int, float)) else 0
        color = "#16a34a" if pctv >= 0.8 else ("#d97706" if pctv >= 0.5 else "#dc2626")
        badges.append(
            f'<span style="display:inline-block;padding:2px 8px;margin:2px;border-radius:10px;'
            f'background:{color}1a;color:{color};border:1px solid {color}55;font-size:12px;">'
            f'{h_esc(METRIC_LABELS.get(k, k))} {fmt_pct(v)}</span>'
        )
    return '<p class="note">字段覆盖率徽章</p>' + "".join(badges)
