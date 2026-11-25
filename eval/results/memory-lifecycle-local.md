# `local` 模式资源生命周期与内存释放实测摘要

- **评测时间 (UTC)**：`2026-11-25T10:05:50+00:00`
- **模型**：`BAAI/bge-small-zh-v1.5`（ONNX Runtime CPU）
- **配置参数**：`idle_ttl_seconds = 3`
- **实测结论摘要**：
  - 冷路径（实例化 Embedder + 运行静态 `lint` + 读取 `status`）模型加载状态始终为 `False`，内存增量 **`+3.14 MiB`**；
  - 首次热加载与查询耗时 **`4360.56 ms`**，峰值 RSS 达到 **`204.46 MiB`**（较基线 `+159.58 MiB`）；
  - 热态复用连续 5 次单条向量查询平均耗时 **`7.77 ms`**；
  - 超过闲置阈值 `idle_ttl_seconds` 后定时器自动卸载模型（`is_loaded=False`, `unload_count=1`），RSS 回落至 **`97.23 MiB`**（主动释放 **`107.23 MiB`**，占比 **`67.2%`**）；
  - 卸载后再次发起查询可透明重新加载（`load_count=2`）。
- **原始采样数据**：[memory-lifecycle-local.json](memory-lifecycle-local.json)

## 阶段采样明细

| 阶段 | `is_loaded` | WorkingSet RSS (MiB) | Private Commit (MiB) | 阶段耗时 (ms) | 说明 |
|---|:---:|---:|---:|---:|---|
| `01_process_baseline` | `False` | 41.74 | 30.64 | - | Python + ExpHub modules imported, before embedder init |
| `02_after_cold_paths` | `False` | 44.88 | 31.92 | 658.86 | Embedder instantiated + lint/status executed; model must remain unloaded |
| `03_after_lazy_load` | `True` | 204.28 | 915.63 | 4360.56 | First embed_query() triggered lazy ONNX model load |
| `04_after_warm_queries` | `True` | 204.46 | 915.64 | 7.77 | 5 warm queries completed (avg=7.77 ms/query) |
| `05_after_idle_ttl_unload` | `False` | 97.23 | 818.96 | 3709.19 | Auto-unloaded after idle_ttl_seconds=3 (unload_count=1) |
| `06_after_transparent_reload` | `True` | 195.13 | 918.21 | 493.71 | Transparently reloaded on subsequent query (load_count=2) |
