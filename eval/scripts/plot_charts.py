"""零外部依赖 SVG 基准图表生成脚本：从评测 JSON 自动绘制 3 张高清晰对比图。

生成图表（默认输出至 `eval/results/charts/`）：
1. `token-scaling.svg`：文档嵌套基线 vs ExpHub MCP 上下文 Token 随规模变化（100 → 5,000 篇）；
2. `latency-speedup.svg`：v0.5.0 基线 vs v0.6.0 检索 P95 延迟与 FTS5 建库耗时加速对比；
3. `chunk-ablation-by-style.svg`：四形态 Markdown 文档与长尾题上的整篇单向量 vs 自适应分块消融对比。
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
from typing import Any

_FONT_STACK = "'PingFang SC', 'Microsoft YaHei', 'Noto Sans CJK SC', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _svg_header(width: int, height: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{_esc(title)}">',
        "  <defs>",
        "    <style>",
        f"      .title {{ font: 700 18px {_FONT_STACK}; fill: #0f172a; }}",
        f"      .subtitle {{ font: 400 12.5px {_FONT_STACK}; fill: #475569; }}",
        f"      .panel-title {{ font: 600 14px {_FONT_STACK}; fill: #1e293b; }}",
        f"      .axis-label {{ font: 500 12px {_FONT_STACK}; fill: #334155; }}",
        f"      .tick {{ font: 400 11px {_FONT_STACK}; fill: #64748b; }}",
        f"      .val {{ font: 600 11px {_FONT_STACK}; fill: #0f172a; }}",
        f"      .badge {{ font: 700 11px {_FONT_STACK}; fill: #047857; }}",
        f"      .legend {{ font: 500 11.5px {_FONT_STACK}; fill: #334155; }}",
        f"      .footnote {{ font: 400 10.5px {_FONT_STACK}; fill: #64748b; }}",
        "    </style>",
        "  </defs>",
        f'  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="12" fill="#ffffff" stroke="#e2e8f0" stroke-width="1"/>',
    ]


def render_token_scaling_svg(v060: dict[str, Any]) -> str:
    """绘制图表 1：文档嵌套基线 vs ExpHub MCP 上下文 Token 随规模变化。"""
    w, h = 860, 440
    title = "文档嵌套基线 vs ExpHub MCP 上下文 Token 开销（100 → 5,000 篇）"
    subtitle = "传统逐层读 README.md 开销随文档数线性爆炸 O(N)；ExpHub MCP 渐进展开保持近常量 O(1)"
    out = _svg_header(w, h, title)
    out.append(f'  <text x="32" y="38" class="title">{_esc(title)}</text>')
    out.append(f'  <text x="32" y="59" class="subtitle">{_esc(subtitle)}</text>')

    # 图例
    legend_items = [
        ("#ef4444", "文档嵌套基线·误判1次 (5轮 IO)"),
        ("#f59e0b", "文档嵌套基线·最优路径 (3轮 IO)"),
        ("#10b981", "ExpHub MCP 渐进展开 (2轮调用)"),
    ]
    lx = 32
    for color, label in legend_items:
        out.append(f'  <rect x="{lx}" y="74" width="12" height="12" rx="3" fill="{color}"/>')
        out.append(f'  <text x="{lx + 18}" y="84" class="legend">{_esc(label)}</text>')
        lx += 245

    plot_x, plot_y, plot_w, plot_h = 78, 108, 744, 265
    scales = [v060["scales"][k] for k in v060["scale_order"]]
    max_val = max(
        max(
            s["context_overhead"]["baseline_one_miss_avg_tokens"],
            s["context_overhead"]["baseline_best_avg_tokens"],
            s["context_overhead"]["exphub_avg_tokens"],
        )
        for s in scales
    )
    y_max = max(5000.0, ((int(max_val) // 5000) + 1) * 5000.0)

    # 水平网格线
    for i in range(6):
        frac = i / 5.0
        yv = y_max * frac
        py = plot_y + plot_h - frac * plot_h
        out.append(f'  <line x1="{plot_x}" y1="{py:.1f}" x2="{plot_x + plot_w}" y2="{py:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
        out.append(f'  <text x="{plot_x - 10}" y="{py + 4:.1f}" text-anchor="end" class="tick">{int(yv):,}</text>')

    out.append(f'  <line x1="{plot_x}" y1="{plot_y + plot_h}" x2="{plot_x + plot_w}" y2="{plot_y + plot_h}" stroke="#94a3b8" stroke-width="1.2"/>')

    group_w = plot_w / len(scales)
    bar_w = 54
    gap = 12
    colors = ["#ef4444", "#f59e0b", "#10b981"]

    exphub_points: list[tuple[float, float]] = []
    for idx, s in enumerate(scales):
        ctx = s["context_overhead"]
        vals = [
            float(ctx["baseline_one_miss_avg_tokens"]),
            float(ctx["baseline_best_avg_tokens"]),
            float(ctx["exphub_avg_tokens"]),
        ]
        cx = plot_x + group_w * (idx + 0.5)
        start_x = cx - (3 * bar_w + 2 * gap) / 2.0

        for j, (val, color) in enumerate(zip(vals, colors)):
            bh = max(3.0, (val / y_max) * plot_h)
            bx = start_x + j * (bar_w + gap)
            by = plot_y + plot_h - bh
            out.append(f'  <rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" rx="5" fill="{color}" opacity="0.92"/>')
            out.append(f'  <text x="{bx + bar_w / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle" class="val">{int(round(val)):,}</text>')
            if j == 2:
                exphub_points.append((bx + bar_w / 2.0, by))

        # 节省比例徽标（1,000 / 5,000 篇置于绿柱正上方留足间距，避免与相邻柱数值重叠）
        save_best = ctx["token_saving_vs_best_pct"]
        save_miss = ctx["token_saving_vs_one_miss_pct"]
        if save_best > 0:
            badge_text = f"省 {save_best:.1f}%~{save_miss:.1f}%"
            bx_badge = start_x + 2 * (bar_w + gap) + bar_w / 2.0
            by_badge = exphub_points[-1][1] - 42
            out.append(f'  <rect x="{bx_badge - 56:.1f}" y="{by_badge - 14:.1f}" width="112" height="20" rx="10" fill="#ecfdf5" stroke="#6ee7b7"/>')
            out.append(f'  <text x="{bx_badge:.1f}" y="{by_badge:.1f}" text-anchor="middle" class="badge">{_esc(badge_text)}</text>')

        out.append(f'  <text x="{cx:.1f}" y="{plot_y + plot_h + 24}" text-anchor="middle" class="axis-label">{s["total_docs"]:,} 篇文档</text>')

    # 绘制 ExpHub MCP 近常量 O(1) 连线
    if len(exphub_points) >= 2:
        pts_str = " ".join(f"{x:.1f},{y:.1f}" for x, y in exphub_points)
        out.append(f'  <polyline points="{pts_str}" fill="none" stroke="#047857" stroke-width="2" stroke-dasharray="5,4"/>')
        for x, y in exphub_points:
            out.append(f'  <circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#047857" stroke="#ffffff" stroke-width="1.5"/>')

    out.append(
        '  <text x="32" y="422" class="footnote">数据来源：eval/results/scale-ablation-v060.json（含 matched_heading / matched_snippet 完整 MCP 响应载荷）</text>'
    )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def render_latency_speedup_svg(v050: dict[str, Any], v060: dict[str, Any]) -> str:
    """绘制图表 2：v0.5.0 基线 vs v0.6.0 检索 P95 延迟与建库耗时双栏对比。"""
    w, h = 920, 440
    title = "检索引擎性能演进：v0.5.0 基线 vs v0.6.0 架构升级（100 → 5,000 篇）"
    subtitle = "批量事务 + FTS5 覆盖索引 + Windows 路径归约 + 进程内 L2 归一化矩阵缓存（含多块 Max-Sim 聚合）"
    out = _svg_header(w, h, title)
    out.append(f'  <text x="32" y="38" class="title">{_esc(title)}</text>')
    out.append(f'  <text x="32" y="59" class="subtitle">{_esc(subtitle)}</text>')

    # 图例
    out.append('  <rect x="32" y="74" width="12" height="12" rx="3" fill="#ef4444"/>')
    out.append('  <text x="50" y="84" class="legend">v0.5.0 基线（纯 Python 余弦扫描 + 逐篇提交）</text>')
    out.append('  <rect x="360" y="74" width="12" height="12" rx="3" fill="#10b981"/>')
    out.append('  <text x="378" y="84" class="legend">v0.6.0 升级后（numpy 零拷贝矩阵缓存 + 分块 Max-Sim + 覆盖索引）</text>')

    common_scales = [k for k in v060["scale_order"] if k in v050["scales"]]

    def _draw_panel(
        px: float,
        py: float,
        pw: float,
        ph: float,
        panel_title: str,
        unit: str,
        pairs: list[tuple[str, float, float]],
        y_ceiling: float,
        fmt_fn: Any,
    ) -> None:
        out.append(f'  <text x="{px}" y="{py - 12}" class="panel-title">{_esc(panel_title)}</text>')
        for i in range(5):
            frac = i / 4.0
            yv = y_ceiling * frac
            gy = py + ph - frac * ph
            out.append(f'  <line x1="{px}" y1="{gy:.1f}" x2="{px + pw}" y2="{gy:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
            out.append(f'  <text x="{px - 8}" y="{gy + 4:.1f}" text-anchor="end" class="tick">{fmt_fn(yv)}</text>')
        out.append(f'  <line x1="{px}" y1="{py + ph}" x2="{px + pw}" y2="{py + ph}" stroke="#94a3b8" stroke-width="1.2"/>')

        gw = pw / len(pairs)
        bw = 42
        gap = 10
        for idx, (label, old_v, new_v) in enumerate(pairs):
            cx = px + gw * (idx + 0.5)
            x1 = cx - bw - gap / 2.0
            x2 = cx + gap / 2.0

            h1 = max(4.0, (old_v / y_ceiling) * ph)
            h2 = max(4.0, (new_v / y_ceiling) * ph)
            y1 = py + ph - h1
            y2 = py + ph - h2

            out.append(f'  <rect x="{x1:.1f}" y="{y1:.1f}" width="{bw}" height="{h1:.1f}" rx="4" fill="#ef4444" opacity="0.88"/>')
            out.append(f'  <text x="{x1 + bw / 2:.1f}" y="{y1 - 6:.1f}" text-anchor="middle" class="val">{_esc(fmt_fn(old_v))}</text>')

            out.append(f'  <rect x="{x2:.1f}" y="{y2:.1f}" width="{bw}" height="{h2:.1f}" rx="4" fill="#10b981" opacity="0.95"/>')
            out.append(f'  <text x="{x2 + bw / 2:.1f}" y="{y2 - 6:.1f}" text-anchor="middle" class="val">{_esc(fmt_fn(new_v))}</text>')

            if new_v > 0 and old_v / new_v >= 1.5:
                speedup = old_v / new_v
                bx = x2 + bw / 2.0
                by = y2 - 28
                out.append(f'  <rect x="{bx - 28:.1f}" y="{by - 13:.1f}" width="56" height="19" rx="9" fill="#ecfdf5" stroke="#6ee7b7"/>')
                out.append(f'  <text x="{bx:.1f}" y="{by:.1f}" text-anchor="middle" class="badge">{speedup:.1f}×</text>')

            out.append(f'  <text x="{cx:.1f}" y="{py + ph + 22}" text-anchor="middle" class="axis-label">{_esc(label)}</text>')

        out.append(f'  <text x="{px + pw}" y="{py - 12}" text-anchor="end" class="tick">单位：{unit}（越低越好）</text>')

    p95_pairs = [
        (
            f"{int(k):,} 篇",
            float(v050["scales"][k]["modes"]["hybrid_local"]["p95_latency_ms"]),
            float(v060["scales"][k]["modes"]["hybrid_chunk"]["p95_latency_ms"]),
        )
        for k in common_scales
    ]
    idx_pairs = [
        (
            f"{int(k):,} 篇",
            float(v050["scales"][k]["fts_index_ms"]) / 1000.0,
            float(v060["scales"][k]["fts_index_ms"]) / 1000.0,
        )
        for k in common_scales
    ]

    p95_max = max(max(a, b) for _, a, b in p95_pairs)
    p95_ceil = max(400.0, ((int(p95_max) // 400) + 1) * 400.0)
    idx_max = max(max(a, b) for _, a, b in idx_pairs)
    idx_ceil = max(40.0, ((int(idx_max) // 50) + 1) * 50.0)

    _draw_panel(
        68,
        130,
        370,
        245,
        "A. 本地混合检索 P95 延迟",
        "ms",
        p95_pairs,
        p95_ceil,
        lambda v: f"{v:.0f}" if v >= 100 else f"{v:.1f}",
    )
    _draw_panel(
        516,
        130,
        370,
        245,
        "B. FTS5 + 元数据全量建库耗时",
        "秒 (s)",
        idx_pairs,
        idx_ceil,
        lambda v: f"{v:.1f}s" if v < 100 else f"{v:.0f}s",
    )

    out.append(
        '  <text x="32" y="422" class="footnote">数据来源：eval/results/scale-baseline-v050.json vs eval/results/scale-ablation-v060.json（本地 ONNX CPU 实测）</text>'
    )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def render_chunk_ablation_svg(v060: dict[str, Any]) -> str:
    """绘制图表 3：四形态 Markdown 文档与长尾题上的整篇单向量 vs 自适应分块 Top-1 召回消融。"""
    w, h = 900, 450
    first_key = v060["scale_order"][0]
    modes = v060["scales"][first_key]["modes"]
    total_q = modes["hybrid_chunk"]["total_queries"]

    title = f"多形态 Markdown 检索消融（真实 ONNX，全量 {total_q} 题 Top-1 准确率）"
    subtitle = "对比整篇单向量截断基线、四级自适应分块 Max-Sim 纯向量，以及分值加权混合 RRF（全形态零硬编码 ##）"
    out = _svg_header(w, h, title)
    out.append(f'  <text x="32" y="38" class="title">{_esc(title)}</text>')
    out.append(f'  <text x="32" y="59" class="subtitle">{_esc(subtitle)}</text>')

    legend_items = [
        ("#f59e0b", "纯整篇单向量 (whole_doc 基线)"),
        ("#4f46e5", "纯自适应分块 Max-Sim (markdown_hybrid)"),
        ("#10b981", "FTS5 + 自适应分块分值加权 RRF (v0.6.0 默认)"),
    ]
    lx = 32
    for color, label in legend_items:
        out.append(f'  <rect x="{lx}" y="74" width="12" height="12" rx="3" fill="{color}"/>')
        out.append(f'  <text x="{lx + 18}" y="84" class="legend">{_esc(label)}</text>')
        lx += 276

    categories = [
        ("短标准条目\n(~400字)", "by_doc_style", "short_structured"),
        ("长 ## 多章节\n(~2200字)", "by_doc_style", "long_h2_sections"),
        ("长 ###+代码块\n(~2200字)", "by_doc_style", "long_h3_nested"),
        ("无标题长文\n(~2000字)", "by_doc_style", "long_headingless"),
        ("长文档尾部题\n(15 题汇总)", "by_query_type", "long_tail_detail"),
    ]

    plot_x, plot_y, plot_w, plot_h = 66, 134, 798, 235
    for i in range(6):
        frac = i / 5.0
        gy = plot_y + plot_h - frac * plot_h
        out.append(f'  <line x1="{plot_x}" y1="{gy:.1f}" x2="{plot_x + plot_w}" y2="{gy:.1f}" stroke="#e2e8f0" stroke-dasharray="3,3"/>')
        out.append(f'  <text x="{plot_x - 10}" y="{gy + 4:.1f}" text-anchor="end" class="tick">{int(frac * 100)}%</text>')
    out.append(f'  <line x1="{plot_x}" y1="{plot_y + plot_h}" x2="{plot_x + plot_w}" y2="{plot_y + plot_h}" stroke="#94a3b8" stroke-width="1.2"/>')

    gw = plot_w / len(categories)
    bw = 34
    gap = 8
    colors = ["#f59e0b", "#4f46e5", "#10b981"]

    for idx, (label, bucket_key, sub_key) in enumerate(categories):
        vw = float(modes["vector_whole_doc"][bucket_key][sub_key]["top1_acc"]) * 100.0
        vc = float(modes["vector_chunk_hybrid"][bucket_key][sub_key]["top1_acc"]) * 100.0
        hc = float(modes["hybrid_chunk"][bucket_key][sub_key]["top1_acc"]) * 100.0
        vals = [vw, vc, hc]

        cx = plot_x + gw * (idx + 0.5)
        start_x = cx - (3 * bw + 2 * gap) / 2.0

        for j, (val, color) in enumerate(zip(vals, colors)):
            bh = max(3.0, (val / 100.0) * plot_h)
            bx = start_x + j * (bw + gap)
            by = plot_y + plot_h - bh
            out.append(f'  <rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="4" fill="{color}" opacity="0.93"/>')
            out.append(f'  <text x="{bx + bw / 2:.1f}" y="{by - 6:.1f}" text-anchor="middle" class="val">{val:.1f}%</text>')

        # 在 100% 刻度线上方预留的统一徽标带居中标注纯向量分块增益，确保绝不与柱顶数值重叠
        delta = vc - vw
        if delta >= 8.0:
            by_badge = 109.0
            out.append(f'  <rect x="{cx - 46:.1f}" y="{by_badge - 13:.1f}" width="92" height="19" rx="9" fill="#eef2ff" stroke="#a5b4fc"/>')
            out.append(f'  <text x="{cx:.1f}" y="{by_badge:.1f}" text-anchor="middle" style="font: 700 10.5px {_FONT_STACK}; fill: #4338ca;">分块 +{delta:.1f}pp</text>')

        label_lines = label.split("\n")
        for li, ltext in enumerate(label_lines):
            out.append(f'  <text x="{cx:.1f}" y="{plot_y + plot_h + 20 + li * 16}" text-anchor="middle" class="axis-label">{_esc(ltext)}</text>')

    out.append(
        '  <text x="32" y="432" class="footnote">数据来源：eval/results/scale-ablation-v060.json（100 篇全量真实 BAAI/bge-small-zh-v1.5 ONNX 编码；短文档免切分直通保持 1 块）</text>'
    )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def generate_all_charts(
    *,
    baseline_json: Path,
    v060_json: Path,
    out_dir: Path,
) -> list[Path]:
    """读取前后两版基准 JSON 并在 `out_dir` 生成 3 张 SVG 图表。"""
    v050 = json.loads(baseline_json.read_text(encoding="utf-8"))
    v060 = json.loads(v060_json.read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)

    outputs = [
        (out_dir / "token-scaling.svg", render_token_scaling_svg(v060)),
        (out_dir / "latency-speedup.svg", render_latency_speedup_svg(v050, v060)),
        (out_dir / "chunk-ablation-by-style.svg", render_chunk_ablation_svg(v060)),
    ]
    written: list[Path] = []
    for path, content in outputs:
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate zero-dependency SVG benchmark charts for ExpHub.")
    parser.add_argument("--baseline-json", type=Path, default=Path("eval/results/scale-baseline-v050.json"))
    parser.add_argument("--v060-json", type=Path, default=Path("eval/results/scale-ablation-v060.json"))
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results/charts"))
    args = parser.parse_args()

    paths = generate_all_charts(
        baseline_json=args.baseline_json,
        v060_json=args.v060_json,
        out_dir=args.out_dir,
    )
    for p in paths:
        print(f"Generated: {p}")


if __name__ == "__main__":
    main()
