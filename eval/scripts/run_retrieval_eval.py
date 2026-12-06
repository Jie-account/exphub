"""Reproducible retrieval benchmark: none (FTS5 only) vs local (ONNX hybrid RRF)."""

from __future__ import annotations

import argparse
import json
import math
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from exphub.core.config import ExpHubConfig, detect_repository_layout, load_repo_config_raw
from exphub.core.embedder import LocalOnnxEmbedder, NoneEmbedder
from exphub.core.indexer import reindex_repository
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore


def build_eval_config(repo_path: Path, db_path: Path, *, model_name: str = "BAAI/bge-small-zh-v1.5") -> ExpHubConfig:
    """基于仓库布局与可选 `.exphub/repo.toml` 构建与 v0.5.0 对齐的隔离评测配置。"""
    resolved_repo = repo_path.expanduser().resolve()
    repo_raw = load_repo_config_raw(resolved_repo)
    if repo_raw is not None:
        base_fields = {
            "repo_path": str(resolved_repo),
            "db_path": str(db_path),
            **{k: v for k, v in repo_raw.items() if k not in ("repo_path", "db_path")},
        }
        cfg = ExpHubConfig.model_validate(base_fields)
    else:
        layout = detect_repository_layout(resolved_repo)
        cfg = ExpHubConfig(
            repo_path=str(resolved_repo),
            db_path=str(db_path),
            experience_root=layout.experience_root,
            template_root=layout.template_root,
            experience_categories_enabled=layout.experience_categories_enabled,
            template_categories_enabled=layout.template_categories_enabled,
            experience_dirs=layout.experience_dirs,
            template_dirs=layout.template_dirs,
            meta_files=layout.meta_files,
        )
    cfg.embedder.mode = "local"
    cfg.embedder.local.model_name = model_name
    return cfg


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def evaluate_mode(
    cfg: ExpHubConfig,
    store: ExpHubStore,
    embedder: Any,
    queries: list[dict[str, str]],
    *,
    top_k: int = 5,
) -> dict[str, Any]:
    engine = HybridSearchEngine(cfg, store, embedder=embedder)
    per_query: list[dict[str, Any]] = []
    latencies: list[float] = []

    top1_hits = 0
    top3_hits = 0
    mrr_sum = 0.0
    by_type: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"total": 0, "top1": 0, "top3": 0, "mrr_sum": 0.0, "latencies": []}
    )

    for item in queries:
        q = item["query"]
        expected = item["expected_doc_id"]
        qtype = item["query_type"]

        resp = engine.search(q, top_k=top_k, doc_kinds=("experience",), record_telemetry=False)
        hit_ids = [h.doc_id for h in resp.hits]
        rank = hit_ids.index(expected) + 1 if expected in hit_ids else None

        is_top1 = rank == 1
        is_top3 = rank is not None and rank <= 3
        rr = (1.0 / rank) if rank is not None else 0.0

        top1_hits += int(is_top1)
        top3_hits += int(is_top3)
        mrr_sum += rr
        latencies.append(resp.latency_ms)

        bucket = by_type[qtype]
        bucket["total"] += 1
        bucket["top1"] += int(is_top1)
        bucket["top3"] += int(is_top3)
        bucket["mrr_sum"] += rr
        bucket["latencies"].append(resp.latency_ms)

        per_query.append(
            {
                "id": item["id"],
                "query_type": qtype,
                "query": q,
                "expected_doc_id": expected,
                "rank": rank,
                "top1": is_top1,
                "top3": is_top3,
                "latency_ms": resp.latency_ms,
                "mode_used": resp.mode_used,
                "top3_returned": hit_ids[:3],
            }
        )

    total = len(queries)
    breakdown: dict[str, dict[str, Any]] = {}
    for qtype, b in sorted(by_type.items()):
        n = b["total"]
        breakdown[qtype] = {
            "count": n,
            "top1_acc": round(b["top1"] / n, 4) if n else 0.0,
            "top3_acc": round(b["top3"] / n, 4) if n else 0.0,
            "mrr_at_5": round(b["mrr_sum"] / n, 4) if n else 0.0,
            "avg_latency_ms": _mean(b["latencies"]),
        }

    return {
        "mode": embedder.provider,
        "model_name": embedder.model_name,
        "total_queries": total,
        "top1_acc": round(top1_hits / total, 4) if total else 0.0,
        "top3_acc": round(top3_hits / total, 4) if total else 0.0,
        "mrr_at_5": round(mrr_sum / total, 4) if total else 0.0,
        "avg_latency_ms": _mean(latencies),
        "p95_latency_ms": _p95(latencies),
        "by_query_type": breakdown,
        "per_query": per_query,
    }


def render_markdown_summary(payload: dict[str, Any]) -> str:
    none_res = payload["modes"]["none"]
    local_res = payload["modes"]["local"]

    lines = [
        "# 检索评测摘要：`none (纯 FTS5)` vs `local (ONNX 混合检索)`",
        "",
        f"- **评测时间 (UTC)**：`{payload['timestamp_utc']}`",
        f"- **评测仓库**：`{payload['repo_path']}`（{payload['indexed_documents']} 篇文档 / {payload['indexed_experiences']} 条经验）",
        f"- **查询集**：[{payload['queries_file']}](../queries/zh-experience-queries.json)（共 {payload['total_queries']} 题）",
        f"- **本地模型**：`{local_res['model_name']}`（CPU ONNX `fastembed`，全库向量化耗时 `{payload['local_index_ms']} ms`，首次温查询前冷加载已计入索引阶段）",
        f"- **原始数据**：[retrieval-none-vs-local.json](retrieval-none-vs-local.json)",
        "",
        "## 1. 总体指标对比",
        "",
        "| 模式 | Top-1 准确率 | Top-3 准确率 | MRR@5 | 平均检索耗时 | P95 耗时 |",
        "|---|---:|---:|---:|---:|---:|",
        f"| `none`（纯 FTS5） | {none_res['top1_acc']*100:.1f}% | {none_res['top3_acc']*100:.1f}% | {none_res['mrr_at_5']:.3f} | {none_res['avg_latency_ms']} ms | {none_res['p95_latency_ms']} ms |",
        f"| `local`（FTS5 + ONNX RRF） | **{local_res['top1_acc']*100:.1f}%** | **{local_res['top3_acc']*100:.1f}%** | **{local_res['mrr_at_5']:.3f}** | {local_res['avg_latency_ms']} ms | {local_res['p95_latency_ms']} ms |",
        "",
        "## 2. 按查询类型分组对比",
        "",
        "| 查询类型 | 题数 | `none` Top-1 / Top-3 | `local` Top-1 / Top-3 | `none` MRR@5 | `local` MRR@5 |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    for qtype in sorted(none_res["by_query_type"].keys()):
        nb = none_res["by_query_type"][qtype]
        lb = local_res["by_query_type"][qtype]
        lines.append(
            f"| `{qtype}` | {nb['count']} | "
            f"{nb['top1_acc']*100:.1f}% / {nb['top3_acc']*100:.1f}% | "
            f"**{lb['top1_acc']*100:.1f}% / {lb['top3_acc']*100:.1f}%** | "
            f"{nb['mrr_at_5']:.3f} | **{lb['mrr_at_5']:.3f}** |"
        )

    # Highlight queries where local rescued a miss or improved rank
    improvements = []
    regressions = []
    for nq, lq in zip(none_res["per_query"], local_res["per_query"], strict=True):
        n_rank = nq["rank"] or 999
        l_rank = lq["rank"] or 999
        if l_rank < n_rank:
            improvements.append((nq, lq))
        elif l_rank > n_rank:
            regressions.append((nq, lq))

    lines.extend(["", f"## 3. 逐题排名变化（提升 {len(improvements)} 题 / 回退 {len(regressions)} 题）", ""])
    if improvements:
        lines.append("### `local` 相比 `none` 排名提升的案例")
        lines.append("")
        lines.append("| ID | 类型 | 查询 | `none` 排名 | `local` 排名 |")
        lines.append("|---|---|---|---:|---:|")
        for nq, lq in improvements:
            lines.append(
                f"| {nq['id']} | `{nq['query_type']}` | {nq['query']} | {nq['rank'] or '未命中'} | **#{lq['rank']}** |"
            )
    if regressions:
        lines.append("")
        lines.append("### `local` 相比 `none` 排名回退的案例")
        lines.append("")
        lines.append("| ID | 类型 | 查询 | `none` 排名 | `local` 排名 |")
        lines.append("|---|---|---|---:|---:|")
        for nq, lq in regressions:
            lines.append(
                f"| {nq['id']} | `{nq['query_type']}` | {nq['query']} | #{nq['rank']} | {lq['rank'] or '未命中'} |"
            )

    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate none vs local retrieval accuracy & latency.")
    parser.add_argument("--repo", type=Path, required=True, help="Path to local Markdown experience repository.")
    parser.add_argument("--repo-label", type=str, default="", help="Optional sanitized repository label for output files.")
    parser.add_argument("--queries", type=Path, default=Path("eval/queries/zh-experience-queries.json"))
    parser.add_argument("--model", type=str, default="BAAI/bge-small-zh-v1.5")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()

    queries = json.loads(args.queries.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="exphub-eval-") as tmpdir:
        db_path = Path(tmpdir) / "eval.db"
        cfg = build_eval_config(args.repo, db_path, model_name=args.model)

        with ExpHubStore(db_path) as store:
            none_embedder = NoneEmbedder()
            t0 = time.perf_counter()
            idx_none = reindex_repository(cfg, store, embedder=none_embedder)
            none_index_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            none_result = evaluate_mode(cfg, store, none_embedder, queries)

            local_embedder = LocalOnnxEmbedder(cfg.embedder.local)
            try:
                t1 = time.perf_counter()
                idx_local = reindex_repository(cfg, store, embedder=local_embedder)
                local_index_ms = round((time.perf_counter() - t1) * 1000.0, 2)

                local_result = evaluate_mode(cfg, store, local_embedder, queries)
            finally:
                local_embedder.close()

            stats = store.get_stats()

    repo_label = args.repo_label.strip() or args.repo.expanduser().resolve().name
    payload = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repo_path": repo_label,
        "queries_file": args.queries.name,
        "total_queries": len(queries),
        "indexed_documents": idx_none.total_files,
        "indexed_experiences": stats["by_kind"].get("experience", 0),
        "none_index_ms": none_index_ms,
        "local_index_ms": local_index_ms,
        "local_embedded_docs": idx_local.embedded,
        "modes": {
            "none": none_result,
            "local": local_result,
        },
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "retrieval-none-vs-local.json"
    md_path = args.out_dir / "retrieval-none-vs-local.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_summary(payload), encoding="utf-8")

    print(f"Saved: {json_path}")
    print(f"Saved: {md_path}")
    print(
        f"none  -> Top-1={none_result['top1_acc']*100:.1f}%, Top-3={none_result['top3_acc']*100:.1f}%, "
        f"MRR@5={none_result['mrr_at_5']:.3f}, avg={none_result['avg_latency_ms']} ms"
    )
    print(
        f"local -> Top-1={local_result['top1_acc']*100:.1f}%, Top-3={local_result['top3_acc']*100:.1f}%, "
        f"MRR@5={local_result['mrr_at_5']:.3f}, avg={local_result['avg_latency_ms']} ms"
    )


if __name__ == "__main__":
    main()
