# ExpHub 工程评测数据与复现脚本（`eval/`）

本目录专门沉淀 ExpHub 的工程评测数据集、可复现基准脚本与原始/摘要实测数据；汇报材料目录 [`report/`](../report/) 仅引用本目录产出，不在汇报文档中堆砌原始明细。

## 目录结构

| 路径 | 职责 |
|---|---|
| [queries/zh-experience-queries.json](queries/zh-experience-queries.json) | 面向真实中文+英文混合经验库的基准查询集（分为 `exact_lexical`、`paraphrase_semantic`、`cross_lingual` 三类） |
| [scripts/run_retrieval_eval.py](scripts/run_retrieval_eval.py) | 召回率与延迟评测脚本（已适配 v0.5.0 两层配置）：隔离临时数据库对比 `none (纯 FTS5)` vs `local (ONNX 混合检索)` |
| [scripts/run_memory_lifecycle_eval.py](scripts/run_memory_lifecycle_eval.py) | `local` 模式内存生命周期采集脚本（已适配 v0.5.0 与跨平台 RSS 采集）：记录冷路径、热加载峰值、温查询与闲置 TTL 自动卸载后的进程 RSS |
| [scripts/run_scale_and_ablation_eval.py](scripts/run_scale_and_ablation_eval.py) | 规模扩容（100 / 1,000 / 5,000 篇）、4 类混合长度文档五路消融（含 12 道零词面语义难题与门控敏感性）、文档嵌套基线 vs MCP Token 开销及 Linter 检出率基准脚本 |
| [scripts/run_concurrency_eval.py](scripts/run_concurrency_eval.py) | SQLite WAL、进程内矩阵缓存与真实 `streamable-http` MCP（8 / 16 / 32 并发）多连接并发压测脚本 |
| [scripts/plot_charts.py](scripts/plot_charts.py) | 零外部依赖 SVG 可视化脚本：从基线与升级版 JSON 自动绘制 3 张高清晰矢量对比图 |
| [results/retrieval-none-vs-local.md](results/retrieval-none-vs-local.md) | 召回率、MRR@5 与延迟对比分析摘要（原始明细见同名 `.json`） |
| [results/memory-lifecycle-local.md](results/memory-lifecycle-local.md) | `local` 模式按需加载与闲置内存释放实测摘要（原始采样点见同名 `.json`） |
| [results/scale-baseline-v050.md](results/scale-baseline-v050.md) | v0.5.0 规模扩容与混合结构基线评测报告（原始明细见同名 `.json`） |
| [results/scale-ablation-v060.md](results/scale-ablation-v060.md) | **v0.6.0 四级自适应分块 + 矩阵缓存 + 分值加权 RRF 五路消融完整报告**（原始明细见同名 `.json`） |
| [results/concurrency-wal-v060.md](results/concurrency-wal-v060.md) | **v0.6.0 SQLite WAL、跨连接缓存失效与 `streamable-http` MCP 并发压测报告**（原始明细见同名 `.json`） |
| [results/charts/](results/charts/) | 自动生成的 3 张矢量 SVG 对比图（Token 扩展曲线、延迟/建库加速比、四形态分块消融） |

## 一键复现命令

```powershell
# 1. 运行召回率与延迟对比评测（默认使用 BAAI/bge-small-zh-v1.5，可通过 --model 切换）
.venv\Scripts\python.exe eval\scripts\run_retrieval_eval.py --repo /path/to/your-experience-repo

# 2. 运行 local 模式内存生命周期与闲置 TTL 自动释放实测
.venv\Scripts\python.exe eval\scripts\run_memory_lifecycle_eval.py --repo /path/to/your-experience-repo --ttl 3

# 3. 运行 100 / 1,000 / 5,000 篇规模扩容、五路混合分块消融与 Linter 检出率基准评测（自包含零隐私语料）
.venv\Scripts\python.exe eval\scripts\run_scale_and_ablation_eval.py --scales 100,1000,5000 --real-embed-limit 100 --tag v0.6.0-chunk-ablation --out-prefix scale-ablation-v060

# 4. 运行 SQLite WAL 与 streamable-http MCP 多并发稳定性压测（8 / 16 / 32 并发）
.venv\Scripts\python.exe eval\scripts\run_concurrency_eval.py --docs 1000 --levels 8,16,32 --ops 15 --http-ops 10 --http-embedder local

# 5. 自动生成 3 张 SVG 基准对比图（零 matplotlib 依赖）
.venv\Scripts\python.exe eval\scripts\plot_charts.py
```

## 可视化实测图表

![文档嵌套基线 vs ExpHub MCP 上下文 Token 开销](results/charts/token-scaling.svg)

![检索引擎性能演进：v0.5.0 基线 vs v0.6.0 架构升级](results/charts/latency-speedup.svg)

![多形态 Markdown 检索消融（四形态 + 长文档尾部）](results/charts/chunk-ablation-by-style.svg)
