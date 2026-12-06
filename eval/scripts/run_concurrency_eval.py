"""SQLite WAL、进程内向量矩阵缓存与 streamable-http MCP 多并发稳定性与吞吐压测脚本。

覆盖三大真实并发场景（默认 8 / 16 / 32 并发档位，基于 1,000 篇混合形态经验库）：
1. **同进程多线程混合读写**（Shared Store + `VectorIndexCache` + 遥测写入 + 并发后台增量重建）；
2. **多独立连接 WAL 争用与跨连接缓存失效**（模拟桌面端 + 多 MCP 进程共享同一 `index.db`，验证 0 `database is locked` 与 `PRAGMA data_version` 自动感知外部写入）；
3. **真实 `streamable-http` MCP Server 端到端并发压测**（真实 `uvicorn` + `httpx.AsyncClient` 并发调用 `search_experiences` / `get_experience_detail` / `get_index_status`）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import httpx
import uvicorn

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from eval.scripts.run_scale_and_ablation_eval import (
    _populate_strategy_embeddings_for_scale,
    build_synthetic_repository,
)
from exphub.core.config import ExpHubConfig, LocalEmbedderConfig, RetrievalConfig, save_config
from exphub.core.embedder import Embedder, LocalOnnxEmbedder, NoneEmbedder
from exphub.core.indexer import reindex_repository
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.mcp.server import build_mcp_server


def _percentile(values: Sequence[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(ratio * len(ordered)) - 1))
    return round(float(ordered[idx]), 2)


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class FastDeterministic512Embedder(Embedder):
    """512 维零推理锁轻量确定性向量器，用于无 CPU 推理瓶颈下压测 SQLite WAL 与矩阵缓存真实并发上限。"""

    def __init__(self, dim: int = 512) -> None:
        self._dim = dim

    @property
    def provider(self) -> str:
        return "local"

    @property
    def model_name(self) -> str:
        return "bench-fast-512d"

    @property
    def is_loaded(self) -> bool:
        return True

    def _encode_one(self, text: str) -> list[float]:
        vec = [0.0] * self._dim
        for idx, ch in enumerate(text[:256]):
            slot = (ord(ch) * 31 + idx) % self._dim
            vec[slot] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._encode_one(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        return self._encode_one(query)


def _run_shared_engine_concurrency(
    cfg: ExpHubConfig,
    repo_root: Path,
    db_path: Path,
    embedder: Embedder,
    query_texts: Sequence[str],
    *,
    concurrency: int,
    ops_per_worker: int,
) -> dict[str, Any]:
    """场景 1：单进程共享 ExpHubStore + HybridSearchEngine + 后台并发增量写入。"""
    latencies: list[float] = []
    lat_lock = threading.Lock()
    db_locked_errors = 0
    other_errors: list[str] = []
    writer_commits = 0
    stop_writer = threading.Event()
    probe_token = f"CONCUR_SHARED_{concurrency}"
    probe_rel = f"experiences/系统与环境/并发探针_shared_{concurrency}.md"

    with ExpHubStore(db_path) as store:
        engine = HybridSearchEngine(cfg, store, embedder=embedder)
        try:
            # 预热一次矩阵缓存，排除首次冷加载
            engine.search(query_texts[0], top_k=5, doc_kinds=("experience",), record_telemetry=False)

            def _writer_loop() -> None:
                nonlocal writer_commits, db_locked_errors
                step = 0
                while not stop_writer.is_set():
                    step += 1
                    try:
                        target = repo_root / probe_rel
                        target.write_text(
                            f"# 并发共享引擎写入探针 {probe_token}\n\n"
                            f"第 {step} 次写入验证 WAL 与 VectorIndexCache 在并发检索下的线程安全性（{probe_token}）。\n\n"
                            "## 适用条件\n\n已验证。\n\n来源：并发压测 | 更新：2026-12-06\n",
                            encoding="utf-8",
                        )
                        reindex_repository(cfg, store, embedder=embedder)
                        writer_commits += 1
                    except sqlite3.OperationalError as exc:
                        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                            db_locked_errors += 1
                        else:
                            other_errors.append(str(exc))
                    except Exception as exc:  # pragma: no cover
                        other_errors.append(str(exc))
                    time.sleep(0.25)

            def _reader_worker(worker_id: int) -> None:
                nonlocal db_locked_errors
                local_lats: list[float] = []
                for op in range(ops_per_worker):
                    q = query_texts[(worker_id * ops_per_worker + op) % len(query_texts)]
                    t0 = time.perf_counter()
                    try:
                        resp = engine.search(
                            q,
                            top_k=5,
                            doc_kinds=("experience",),
                            harness="concurrency-bench",
                            record_telemetry=True,
                        )
                        if resp.hits:
                            _ = store.get_document(resp.hits[0].doc_id)
                        local_lats.append((time.perf_counter() - t0) * 1000.0)
                    except sqlite3.OperationalError as exc:
                        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                            db_locked_errors += 1
                        else:
                            other_errors.append(str(exc))
                    except Exception as exc:  # pragma: no cover
                        other_errors.append(str(exc))
                with lat_lock:
                    latencies.extend(local_lats)

            writer_thread = threading.Thread(target=_writer_loop, daemon=True)
            t_start = time.perf_counter()
            writer_thread.start()
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = [pool.submit(_reader_worker, wid) for wid in range(concurrency)]
                for f in futures:
                    f.result()
            stop_writer.set()
            writer_thread.join(timeout=5.0)
            elapsed_s = max(1e-6, time.perf_counter() - t_start)

            # 写入后立即可见性校验
            probe_resp = engine.search(probe_token, top_k=5, doc_kinds=("experience",), record_telemetry=False)
            probe_visible = any(h.doc_id == probe_rel for h in probe_resp.hits)
        finally:
            engine.close()

    total_ops = len(latencies)
    return {
        "concurrency": concurrency,
        "total_read_ops": total_ops,
        "writer_commits": writer_commits,
        "elapsed_s": round(elapsed_s, 3),
        "qps": round(total_ops / elapsed_s, 1),
        "avg_ms": _mean(latencies),
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
        "p99_ms": _percentile(latencies, 0.99),
        "database_locked_errors": db_locked_errors,
        "other_errors": len(other_errors),
        "probe_visible_after_write": probe_visible,
    }


def _run_multi_connection_wal_concurrency(
    cfg: ExpHubConfig,
    repo_root: Path,
    db_path: Path,
    embedder: Embedder,
    query_texts: Sequence[str],
    *,
    concurrency: int,
    ops_per_worker: int,
) -> dict[str, Any]:
    """场景 2：N 个独立 ExpHubStore 连接并发读写同一 SQLite WAL 库，验证 0 锁冲突与跨连接缓存失效。"""
    latencies: list[float] = []
    lat_lock = threading.Lock()
    err_lock = threading.Lock()
    db_locked_errors = 0
    other_errors: list[str] = []
    writer_commits = 0
    stop_writer = threading.Event()

    # 预先构建独立读者连接与各自的进程内 VectorIndexCache（模拟桌面端 + 多个 MCP 独立进程）
    reader_pairs: list[tuple[ExpHubStore, HybridSearchEngine]] = []
    for _ in range(concurrency):
        st = ExpHubStore(db_path)
        eng = HybridSearchEngine(cfg, st, embedder=embedder)
        eng.search(query_texts[0], top_k=3, doc_kinds=("experience",), record_telemetry=False)
        reader_pairs.append((st, eng))

    probe_token = f"CROSS_CONN_WAL_{concurrency}"
    probe_rel = f"experiences/后端与存储/跨连接探针_{concurrency}.md"

    def _external_writer() -> None:
        nonlocal writer_commits, db_locked_errors
        with ExpHubStore(db_path) as w_store:
            step = 0
            while not stop_writer.is_set():
                step += 1
                try:
                    target = repo_root / probe_rel
                    target.write_text(
                        f"# 跨连接 WAL 一致性探针 {probe_token}\n\n"
                        f"外部连接第 {step} 次提交，用于验证 index_meta.vector_version 驱动所有独立连接缓存精准失效（{probe_token}）。\n\n"
                        "## 适用条件\n\n已验证。\n\n来源：并发压测 | 更新：2026-12-06\n",
                        encoding="utf-8",
                    )
                    reindex_repository(cfg, w_store, embedder=embedder)
                    writer_commits += 1
                except sqlite3.OperationalError as exc:
                    with err_lock:
                        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                            db_locked_errors += 1
                        else:
                            other_errors.append(str(exc))
                except Exception as exc:  # pragma: no cover
                    with err_lock:
                        other_errors.append(str(exc))
                time.sleep(0.25)

    def _reader_worker(wid: int) -> None:
        nonlocal db_locked_errors
        st, eng = reader_pairs[wid]
        local_lats: list[float] = []
        for op in range(ops_per_worker):
            q = query_texts[(wid * ops_per_worker + op) % len(query_texts)]
            t0 = time.perf_counter()
            try:
                # 每次检索同时写入遥测记录，形成真实的「多连接并发读 + 高频并发小事务写」争用
                eng.search(
                    q,
                    top_k=5,
                    doc_kinds=("experience",),
                    harness=f"mcp-conn-{wid}",
                    record_telemetry=True,
                )
                local_lats.append((time.perf_counter() - t0) * 1000.0)
            except sqlite3.OperationalError as exc:
                with err_lock:
                    if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                        db_locked_errors += 1
                    else:
                        other_errors.append(str(exc))
            except Exception as exc:  # pragma: no cover
                with err_lock:
                    other_errors.append(str(exc))
        with lat_lock:
            latencies.extend(local_lats)

    try:
        w_thread = threading.Thread(target=_external_writer, daemon=True)
        t_start = time.perf_counter()
        w_thread.start()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(_reader_worker, wid) for wid in range(concurrency)]
            for f in futures:
                f.result()
        stop_writer.set()
        w_thread.join(timeout=5.0)
        elapsed_s = max(1e-6, time.perf_counter() - t_start)

        # 验证所有独立读者连接均通过 PRAGMA data_version 自动失效旧缓存并命中外部新写入文档
        invalidated_ok = 0
        for _, eng in reader_pairs:
            resp = eng.search(probe_token, top_k=5, doc_kinds=("experience",), record_telemetry=False)
            if any(h.doc_id == probe_rel for h in resp.hits):
                invalidated_ok += 1
    finally:
        for st, eng in reader_pairs:
            eng.close()
            st.close()

    total_ops = len(latencies)
    return {
        "concurrency": concurrency,
        "independent_connections": concurrency,
        "total_read_write_ops": total_ops,
        "external_writer_commits": writer_commits,
        "elapsed_s": round(elapsed_s, 3),
        "qps": round(total_ops / elapsed_s, 1),
        "avg_ms": _mean(latencies),
        "p50_ms": _percentile(latencies, 0.50),
        "p95_ms": _percentile(latencies, 0.95),
        "p99_ms": _percentile(latencies, 0.99),
        "database_locked_errors": db_locked_errors,
        "other_errors": len(other_errors),
        "cross_conn_cache_consistent_ratio": round(invalidated_ok / max(1, concurrency), 4),
    }


def _run_streamable_http_mcp_concurrency(
    cfg: ExpHubConfig,
    embedder: Embedder,
    query_texts: Sequence[str],
    sample_doc_id: str,
    *,
    concurrency_levels: Sequence[int],
    requests_per_client: int,
) -> list[dict[str, Any]]:
    """场景 3：启动真实 streamable-http MCP Server，测试多并发 HTTP 客户端端到端吞吐与延迟。"""
    mcp, runtime = build_mcp_server(config=cfg, embedder=embedder, default_harness="http-bench")
    app = mcp.streamable_http_app(json_response=True, stateless_http=True)
    port = _pick_free_port()
    uv_config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(uv_config)
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    # 等待服务就绪
    deadline = time.perf_counter() + 10.0
    while not server.started and time.perf_counter() < deadline:
        time.sleep(0.05)
    if not server.started:  # pragma: no cover
        runtime.close()
        raise RuntimeError("streamable-http MCP server failed to start within timeout.")

    endpoint = f"http://127.0.0.1:{port}/mcp"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    async def _run_level(level: int) -> dict[str, Any]:
        latencies: list[float] = []
        ok_count = 0
        err_count = 0

        async with httpx.AsyncClient(timeout=30.0, limits=httpx.Limits(max_connections=level + 8)) as client:
            # 先预热 1 次查询
            await client.post(
                endpoint,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 0,
                    "method": "tools/call",
                    "params": {"name": "search_experiences", "arguments": {"query": query_texts[0], "top_k": 3}},
                },
            )

            async def _worker(wid: int) -> None:
                nonlocal ok_count, err_count
                for i in range(requests_per_client):
                    req_id = wid * 1000 + i + 1
                    # 混合 70% search_experiences + 20% get_experience_detail + 10% get_index_status
                    mod = i % 10
                    if mod < 7:
                        params = {
                            "name": "search_experiences",
                            "arguments": {"query": query_texts[(wid + i) % len(query_texts)], "top_k": 5},
                        }
                    elif mod < 9:
                        params = {
                            "name": "get_experience_detail",
                            "arguments": {"entry_id": sample_doc_id},
                        }
                    else:
                        params = {"name": "get_index_status", "arguments": {}}

                    t0 = time.perf_counter()
                    try:
                        resp = await client.post(
                            endpoint,
                            headers=headers,
                            json={"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params},
                        )
                        dt = (time.perf_counter() - t0) * 1000.0
                        if resp.status_code == 200:
                            body = resp.json()
                            if "result" in body and not body["result"].get("isError"):
                                ok_count += 1
                                latencies.append(dt)
                            else:
                                err_count += 1
                        else:
                            err_count += 1
                    except Exception:  # pragma: no cover
                        err_count += 1

            t_start = time.perf_counter()
            await asyncio.gather(*(_worker(w) for w in range(level)))
            elapsed_s = max(1e-6, time.perf_counter() - t_start)

        total = ok_count + err_count
        return {
            "concurrency": level,
            "total_requests": total,
            "ok_requests": ok_count,
            "error_requests": err_count,
            "success_rate": round(ok_count / max(1, total), 4),
            "elapsed_s": round(elapsed_s, 3),
            "qps": round(ok_count / elapsed_s, 1),
            "avg_ms": _mean(latencies),
            "p50_ms": _percentile(latencies, 0.50),
            "p95_ms": _percentile(latencies, 0.95),
            "p99_ms": _percentile(latencies, 0.99),
        }

    results: list[dict[str, Any]] = []
    try:
        for lvl in concurrency_levels:
            res = asyncio.run(_run_level(lvl))
            results.append(res)
            print(
                f"[streamable-http c={lvl:>2}] qps={res['qps']:>6.1f} p50={res['p50_ms']:>6.2f}ms "
                f"p95={res['p95_ms']:>6.2f}ms p99={res['p99_ms']:>6.2f}ms ok={res['ok_requests']}/{res['total_requests']}",
                flush=True,
            )
    finally:
        server.should_exit = True
        srv_thread.join(timeout=5.0)
        runtime.close()
    return results


def render_concurrency_markdown(payload: dict[str, Any]) -> str:
    """将并发稳定性与吞吐基准结果渲染为 Markdown 报告。"""
    lines = [
        f"# ExpHub SQLite WAL 与 MCP 多并发稳定性压测报告（`{payload['tag']}`）",
        "",
        f"- **评测时间 (UTC)**：`{payload['timestamp_utc']}`",
        f"- **测试库规模**：`{payload['total_docs']}` 篇混合形态文档（`{payload['total_chunks']}` 分块，512 维向量）",
        f"- **SQLite 并发防护**：`PRAGMA busy_timeout = 5000` + `PRAGMA journal_mode = WAL` + `PRAGMA synchronous = NORMAL` + 进程内 `RLock` + `index_meta.vector_version` 精细跨连接缓存版本（屏蔽遥测写引发的伪失效风暴）",
        f"- **MCP HTTP 模式**：`streamable-http`（`{payload['http_embedder_label']}`，混合 70% 检索 / 20% 详情 / 10% 状态）",
        f"- **原始数据**：[{payload['json_filename']}]({payload['json_filename']})",
        "",
        "## 1. 同进程多线程混合读写（共享引擎 + 遥测写 + 并发后台增量重索引）",
        "",
        "| 并发线程数 | 完成读+遥测次数 | 后台写入提交 | 吞吐 (QPS) | P50 延迟 | P95 延迟 | P99 延迟 | `database locked` | 写后可见 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|:---:|",
    ]
    for r in payload["shared_engine"]:
        lines.append(
            f"| {r['concurrency']} | {r['total_read_ops']} | {r['writer_commits']} | **{r['qps']}** | "
            f"{r['p50_ms']} ms | **{r['p95_ms']} ms** | {r['p99_ms']} ms | **{r['database_locked_errors']}** | "
            f"{'✅' if r['probe_visible_after_write'] else '❌'} |"
        )

    lines.extend(
        [
            "",
            "## 2. 多独立连接 WAL 争用与跨进程缓存失效（模拟桌面端 + 多 MCP 进程）",
            "",
            "| 独立连接数 | 混合读写总次数 | 外部写连接提交 | 吞吐 (QPS) | P50 延迟 | P95 延迟 | P99 延迟 | `database locked` | 跨连接缓存一致率 |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for r in payload["multi_connection_wal"]:
        lines.append(
            f"| {r['concurrency']} | {r['total_read_write_ops']} | {r['external_writer_commits']} | **{r['qps']}** | "
            f"{r['p50_ms']} ms | **{r['p95_ms']} ms** | {r['p99_ms']} ms | **{r['database_locked_errors']}** | "
            f"**{r['cross_conn_cache_consistent_ratio'] * 100:.1f}%** |"
        )

    lines.extend(
        [
            "",
            f"## 3. 真实 `streamable-http` MCP Server 端到端并发压测（{payload['http_embedder_label']}）",
            "",
            "| 并发客户端数 | 总请求数 | 成功率 | 吞吐 (QPS) | P50 延迟 | P95 延迟 | P99 延迟 | 错误数 |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for r in payload["streamable_http_mcp"]:
        lines.append(
            f"| {r['concurrency']} | {r['total_requests']} | **{r['success_rate'] * 100:.1f}%** | **{r['qps']}** | "
            f"{r['p50_ms']} ms | **{r['p95_ms']} ms** | {r['p99_ms']} ms | **{r['error_requests']}** |"
        )
    lines.append("")
    return "\n".join(lines)


def run_concurrency_benchmark(
    *,
    total_docs: int = 1000,
    concurrency_levels: Sequence[int] = (8, 16, 32),
    ops_per_worker: int = 15,
    http_requests_per_client: int = 10,
    http_embedder_mode: str = "local",
    model_name: str = "BAAI/bge-small-zh-v1.5",
    tag: str = "v0.6.0-wal-concurrency",
) -> dict[str, Any]:
    """执行三大并发场景基准压测并返回完整结构化数据。"""
    with tempfile.TemporaryDirectory(prefix="exphub-concur-eval-") as td:
        tmp_root = Path(td)
        repo_root = tmp_root / "repo"
        db_fast = tmp_root / "wal_fast.db"
        cfg_fast_path = tmp_root / "cfg_fast.toml"

        golden, queries, _ = build_synthetic_repository(repo_root, total_docs=total_docs, seed=2026)
        golden_ids = {g.rel_path for g in golden}
        query_texts = [q.query for q in queries[:20]]
        sample_doc_id = golden[0].rel_path

        # 场景 1 & 2：使用 512 维零推理锁向量器聚焦压测 SQLite WAL + VectorIndexCache 真实并发极限
        cfg_fast = ExpHubConfig(
            repo_path=str(repo_root),
            db_path=str(db_fast),
            experience_root="experiences",
            experience_dirs=[],
            template_dirs=[],
            retrieval=RetrievalConfig(chunk_strategy="markdown_hybrid"),
        )
        cfg_fast.embedder.mode = "local"
        fast_emb = FastDeterministic512Embedder(dim=512)
        cfg_fast.embedder.local.model_name = fast_emb.model_name
        save_config(cfg_fast, cfg_fast_path)

        with ExpHubStore(db_fast) as store:
            reindex_repository(cfg_fast, store, embedder=NoneEmbedder())
            emb_info = _populate_strategy_embeddings_for_scale(
                cfg_fast,
                store,
                fast_emb,
                golden_ids,
                chunk_strategy="markdown_hybrid",
                real_embed_limit=min(100, total_docs),
                real_chunk_cache={},
                seed=2026,
                write_doc_embeddings=True,
            )
            total_chunks = int(emb_info["total_experience_chunks"])

        shared_results: list[dict[str, Any]] = []
        wal_results: list[dict[str, Any]] = []
        for lvl in concurrency_levels:
            s_res = _run_shared_engine_concurrency(
                cfg_fast,
                repo_root,
                db_fast,
                fast_emb,
                query_texts,
                concurrency=lvl,
                ops_per_worker=ops_per_worker,
            )
            shared_results.append(s_res)
            print(
                f"[shared-engine c={lvl:>2}] qps={s_res['qps']:>6.1f} p95={s_res['p95_ms']:>6.2f}ms "
                f"locked={s_res['database_locked_errors']} visible={s_res['probe_visible_after_write']}",
                flush=True,
            )

            w_res = _run_multi_connection_wal_concurrency(
                cfg_fast,
                repo_root,
                db_fast,
                fast_emb,
                query_texts,
                concurrency=lvl,
                ops_per_worker=ops_per_worker,
            )
            wal_results.append(w_res)
            print(
                f"[multi-conn WAL c={lvl:>2}] qps={w_res['qps']:>6.1f} p95={w_res['p95_ms']:>6.2f}ms "
                f"locked={w_res['database_locked_errors']} cache_ok={w_res['cross_conn_cache_consistent_ratio']*100:.0f}%",
                flush=True,
            )

        # 场景 3：真实 streamable-http MCP Server 并发压测
        db_http = tmp_root / "wal_http.db"
        cfg_http = ExpHubConfig(
            repo_path=str(repo_root),
            db_path=str(db_http),
            experience_root="experiences",
            experience_dirs=[],
            template_dirs=[],
            retrieval=RetrievalConfig(chunk_strategy="markdown_hybrid"),
        )
        owned_http_emb = False
        if http_embedder_mode == "local":
            cfg_http.embedder.mode = "local"
            cfg_http.embedder.local.model_name = model_name
            http_emb: Embedder = LocalOnnxEmbedder(LocalEmbedderConfig(model_name=model_name, idle_ttl_seconds=600))
            owned_http_emb = True
            http_label = f"真实本地 ONNX ({model_name})"
        else:
            cfg_http.embedder.mode = "local"
            http_emb = fast_emb
            cfg_http.embedder.local.model_name = fast_emb.model_name
            http_label = "512 维轻量向量器 (fast)"

        try:
            with ExpHubStore(db_http) as store:
                reindex_repository(cfg_http, store, embedder=NoneEmbedder())
                _populate_strategy_embeddings_for_scale(
                    cfg_http,
                    store,
                    http_emb,
                    golden_ids,
                    chunk_strategy="markdown_hybrid",
                    real_embed_limit=min(100, total_docs),
                    real_chunk_cache={},
                    seed=2026,
                    write_doc_embeddings=True,
                )
            http_results = _run_streamable_http_mcp_concurrency(
                cfg_http,
                http_emb,
                query_texts,
                sample_doc_id,
                concurrency_levels=concurrency_levels,
                requests_per_client=http_requests_per_client,
            )
        finally:
            if owned_http_emb:
                http_emb.close()

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tag": tag,
        "total_docs": total_docs,
        "total_chunks": total_chunks,
        "concurrency_levels": list(concurrency_levels),
        "http_embedder_label": http_label,
        "shared_engine": shared_results,
        "multi_connection_wal": wal_results,
        "streamable_http_mcp": http_results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="SQLite WAL, VectorIndexCache, and streamable-http MCP concurrency benchmark.")
    parser.add_argument("--docs", type=int, default=1000)
    parser.add_argument("--levels", type=str, default="8,16,32")
    parser.add_argument("--ops", type=int, default=15)
    parser.add_argument("--http-ops", type=int, default=10)
    parser.add_argument("--http-embedder", choices=("local", "fast"), default="local")
    parser.add_argument("--model", type=str, default="BAAI/bge-small-zh-v1.5")
    parser.add_argument("--tag", type=str, default="v0.6.0-wal-concurrency")
    parser.add_argument("--out-prefix", type=str, default="concurrency-wal-v060")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()

    levels = [int(x.strip()) for x in args.levels.split(",") if x.strip()]
    payload = run_concurrency_benchmark(
        total_docs=args.docs,
        concurrency_levels=levels,
        ops_per_worker=args.ops,
        http_requests_per_client=args.http_ops,
        http_embedder_mode=args.http_embedder,
        model_name=args.model,
        tag=args.tag,
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_name = f"{args.out_prefix}.json"
    md_name = f"{args.out_prefix}.md"
    payload["json_filename"] = json_name

    (args.out_dir / json_name).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    (args.out_dir / md_name).write_text(render_concurrency_markdown(payload), encoding="utf-8", newline="\n")
    print(f"Saved: {args.out_dir / json_name}")
    print(f"Saved: {args.out_dir / md_name}")


if __name__ == "__main__":
    main()
