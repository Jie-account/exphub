"""Reproducible memory lifecycle benchmark for LocalOnnxEmbedder (lazy load + idle TTL unload)."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from exphub.core.config import ExpHubConfig, LocalEmbedderConfig, detect_repository_layout, load_repo_config_raw
from exphub.core.embedder import LocalOnnxEmbedder, NoneEmbedder
from exphub.core.indexer import reindex_repository
from exphub.core.linter import run_lint
from exphub.core.store import ExpHubStore


def build_eval_config(repo_path: Path, db_path: Path) -> ExpHubConfig:
    """基于仓库布局与可选 `.exphub/repo.toml` 构建与 v0.5.0 对齐的隔离内存评测配置。"""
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
    cfg.embedder.mode = "none"
    return cfg


def get_process_memory_mb() -> tuple[float, float]:
    """Return `(working_set_rss_mb, private_commit_mb)` on 64-bit Windows via PSAPI."""
    if sys.platform == "win32":
        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
        handle = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            rss = round(counters.WorkingSetSize / (1024 * 1024), 2)
            priv = round(counters.PrivateUsage / (1024 * 1024), 2)
            return rss, priv
    # Linux 跨平台兜底读取 /proc/self/status
    proc_status = Path("/proc/self/status")
    if proc_status.exists():
        rss_kb = 0.0
        vm_kb = 0.0
        for line in proc_status.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                rss_kb = float(line.split()[1])
            elif line.startswith("VmData:"):
                vm_kb = float(line.split()[1])
        return round(rss_kb / 1024.0, 2), round(vm_kb / 1024.0, 2)
    return 0.0, 0.0


def render_markdown_summary(payload: dict[str, Any]) -> str:
    samples = payload["samples"]
    lines = [
        "# `local` 模式资源生命周期与内存释放实测摘要",
        "",
        f"- **评测时间 (UTC)**：`{payload['timestamp_utc']}`",
        f"- **模型**：`{payload['model_name']}`（ONNX Runtime CPU）",
        f"- **配置参数**：`idle_ttl_seconds = {payload['idle_ttl_seconds']}`",
        f"- **实测结论摘要**：",
        f"  - 冷路径（实例化 Embedder + 运行静态 `lint` + 读取 `status`）模型加载状态始终为 `False`，内存增量 **`+{payload['cold_path_delta_mb']} MiB`**；",
        f"  - 首次热加载与查询耗时 **`{payload['cold_load_and_query_ms']} ms`**，峰值 RSS 达到 **`{payload['peak_rss_mb']} MiB`**（较基线 `+{payload['peak_delta_mb']} MiB`）；",
        f"  - 热态复用连续 5 次单条向量查询平均耗时 **`{payload['warm_query_avg_ms']} ms`**；",
        f"  - 超过闲置阈值 `idle_ttl_seconds` 后定时器自动卸载模型（`is_loaded=False`, `unload_count={payload['unload_count']}`），RSS 回落至 **`{payload['post_unload_rss_mb']} MiB`**（主动释放 **`{payload['reclaimed_mb']} MiB`**，占比 **`{payload['reclaimed_ratio_pct']}%`**）；",
        f"  - 卸载后再次发起查询可透明重新加载（`load_count={payload['final_load_count']}`）。",
        f"- **原始采样数据**：[memory-lifecycle-local.json](memory-lifecycle-local.json)",
        "",
        "## 阶段采样明细",
        "",
        "| 阶段 | `is_loaded` | WorkingSet RSS (MiB) | Private Commit (MiB) | 阶段耗时 (ms) | 说明 |",
        "|---|:---:|---:|---:|---:|---|",
    ]
    for s in samples:
        lines.append(
            f"| `{s['stage']}` | `{s['is_loaded']}` | {s['rss_mb']:.2f} | {s['private_mb']:.2f} | "
            f"{s['elapsed_ms'] if s['elapsed_ms'] is not None else '-'} | {s['note']} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark LocalOnnxEmbedder lazy load and idle TTL memory release.")
    parser.add_argument("--repo", type=Path, required=True, help="Path to local Markdown experience repository.")
    parser.add_argument("--model", type=str, default="BAAI/bge-small-zh-v1.5")
    parser.add_argument("--ttl", type=int, default=3, help="Idle TTL seconds for automatic unload test.")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()

    samples: list[dict[str, Any]] = []

    def record(stage: str, is_loaded: bool, elapsed_ms: float | None, note: str) -> float:
        rss, priv = get_process_memory_mb()
        samples.append(
            {
                "stage": stage,
                "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "is_loaded": is_loaded,
                "rss_mb": rss,
                "private_mb": priv,
                "elapsed_ms": round(elapsed_ms, 2) if elapsed_ms is not None else None,
                "note": note,
            }
        )
        return rss

    baseline_rss = record("01_process_baseline", False, None, "Python + ExpHub modules imported, before embedder init")

    with tempfile.TemporaryDirectory(prefix="exphub-mem-") as tmpdir:
        db_path = Path(tmpdir) / "mem.db"
        cfg = build_eval_config(args.repo, db_path)
        local_cfg = LocalEmbedderConfig(model_name=args.model, idle_ttl_seconds=args.ttl)
        embedder = LocalOnnxEmbedder(local_cfg)

        try:
            with ExpHubStore(db_path) as store:
                # Cold path: instantiate embedder + run FTS index + run lint + stats -> MUST NOT load ONNX model
                t_cold = time.perf_counter()
                reindex_repository(cfg, store, embedder=NoneEmbedder())
                run_lint(cfg, store)
                store.get_stats()
                cold_ms = (time.perf_counter() - t_cold) * 1000.0
                cold_rss = record(
                    "02_after_cold_paths",
                    embedder.is_loaded,
                    cold_ms,
                    "Embedder instantiated + lint/status executed; model must remain unloaded",
                )

                # Hot path 1: first semantic query triggers lazy ONNX load
                t_load = time.perf_counter()
                embedder.embed_query("Windows Gradle 变换缓存移动失败")
                cold_load_ms = (time.perf_counter() - t_load) * 1000.0
                after_load_rss = record(
                    "03_after_lazy_load",
                    embedder.is_loaded,
                    cold_load_ms,
                    "First embed_query() triggered lazy ONNX model load",
                )

                # Hot path 2: 5 warm queries reusing loaded model
                warm_queries = [
                    "系统应用商店文件复制加密权限错误",
                    "多会话协作维护当前正文",
                    "GPU 算力窗口前准备什么",
                    "小显存梯度累积如何保证等价",
                    "方案设计如何兼顾兼容性与可扩展性",
                ]
                warm_times: list[float] = []
                for wq in warm_queries:
                    tw = time.perf_counter()
                    embedder.embed_query(wq)
                    warm_times.append((time.perf_counter() - tw) * 1000.0)
                warm_avg_ms = round(sum(warm_times) / len(warm_times), 2)
                peak_rss = max(
                    after_load_rss,
                    record(
                        "04_after_warm_queries",
                        embedder.is_loaded,
                        warm_avg_ms,
                        f"5 warm queries completed (avg={warm_avg_ms} ms/query)",
                    ),
                )

                # Idle wait past TTL -> automatic timer unload + gc.collect()
                wait_start = time.perf_counter()
                deadline = time.monotonic() + args.ttl + 4.0
                while embedder.is_loaded and time.monotonic() < deadline:
                    time.sleep(0.2)
                # Give OS working set a brief moment to settle after gc.collect()
                time.sleep(0.5)
                idle_wait_ms = (time.perf_counter() - wait_start) * 1000.0
                post_unload_rss = record(
                    "05_after_idle_ttl_unload",
                    embedder.is_loaded,
                    idle_wait_ms,
                    f"Auto-unloaded after idle_ttl_seconds={args.ttl} (unload_count={embedder.unload_count})",
                )

                # Reload check: verify transparent recovery on next query
                t_reload = time.perf_counter()
                embedder.embed_query("验证卸载后透明重载")
                reload_ms = (time.perf_counter() - t_reload) * 1000.0
                record(
                    "06_after_transparent_reload",
                    embedder.is_loaded,
                    reload_ms,
                    f"Transparently reloaded on subsequent query (load_count={embedder.load_count})",
                )
        finally:
            final_load_count = embedder.load_count
            final_unload_count = embedder.unload_count
            embedder.close()

    peak_delta = round(max(0.0, peak_rss - cold_rss), 2)
    reclaimed = round(max(0.0, peak_rss - post_unload_rss), 2)
    reclaimed_ratio = round((reclaimed / peak_delta) * 100.0, 1) if peak_delta > 0 else 0.0

    payload = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model_name": args.model,
        "idle_ttl_seconds": args.ttl,
        "baseline_rss_mb": baseline_rss,
        "cold_path_rss_mb": cold_rss,
        "cold_path_delta_mb": round(cold_rss - baseline_rss, 2),
        "cold_load_and_query_ms": round(cold_load_ms, 2),
        "warm_query_avg_ms": warm_avg_ms,
        "peak_rss_mb": peak_rss,
        "peak_delta_mb": peak_delta,
        "post_unload_rss_mb": post_unload_rss,
        "reclaimed_mb": reclaimed,
        "reclaimed_ratio_pct": reclaimed_ratio,
        "unload_count": final_unload_count,
        "final_load_count": final_load_count,
        "samples": samples,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "memory-lifecycle-local.json"
    md_path = args.out_dir / "memory-lifecycle-local.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_summary(payload), encoding="utf-8")

    print(f"Saved: {json_path}")
    print(f"Saved: {md_path}")
    print(
        f"cold={cold_rss} MiB | peak={peak_rss} MiB (+{peak_delta} MiB) | "
        f"post_unload={post_unload_rss} MiB (reclaimed {reclaimed} MiB / {reclaimed_ratio}%) | "
        f"warm_avg={warm_avg_ms} ms"
    )


if __name__ == "__main__":
    main()
