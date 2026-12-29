# ExpHub 工程评测数据与复现脚本（`eval/`）

本目录保存基准查询集、评测脚本、原始数据和图表。开发版的 Python、前端与 MCP 功能回归见[实验 8](../report/evaluation-log.md#maintenance-regression)。历史报告保留当时使用的版本、模型和样本范围。

## 目录结构

| 路径 | 职责 |
|---|---|
| [queries/zh-experience-queries.json](queries/zh-experience-queries.json) | 面向真实中文+英文混合经验库的基准查询集（分为 `exact_lexical`、`paraphrase_semantic`、`cross_lingual` 三类） |
| [scripts/run_retrieval_eval.py](scripts/run_retrieval_eval.py) | 在独立临时数据库中对比召回率和延迟，覆盖 `none (纯 FTS5)` vs `local (ONNX 混合检索)` |
| [scripts/run_memory_lifecycle_eval.py](scripts/run_memory_lifecycle_eval.py) | 采集 `local` 模式的进程内存，记录冷路径、热加载峰值、温查询与闲置 TTL 自动卸载后的进程 RSS |
| [scripts/run_scale_and_ablation_eval.py](scripts/run_scale_and_ablation_eval.py) | 规模扩容（100 / 1,000 / 5,000 篇）、4 类混合长度文档五路消融（含 12 道零词面语义难题与门控敏感性）、文档嵌套基线 vs MCP Token 开销及 Linter 检出率基准脚本 |
| [scripts/run_concurrency_eval.py](scripts/run_concurrency_eval.py) | SQLite WAL、进程内矩阵缓存与真实 `streamable-http` MCP（8 / 16 / 32 并发）多连接并发压测脚本 |
| [scripts/plot_charts.py](scripts/plot_charts.py) | 零外部依赖 SVG 可视化脚本：从基线与升级版 JSON 自动绘制 3 张高清晰矢量对比图 |
| [results/retrieval-none-vs-local.md](results/retrieval-none-vs-local.md) | 召回率、MRR@5 与延迟对比分析摘要（原始明细见同名 `.json`） |
| [results/memory-lifecycle-local.md](results/memory-lifecycle-local.md) | `local` 模式按需加载与闲置内存释放实测摘要（原始采样点见同名 `.json`） |
| [results/scale-baseline-v050.md](results/scale-baseline-v050.md) | v0.5.0 规模扩容与混合结构基线评测报告（原始明细见同名 `.json`） |
| [results/scale-ablation-v060.md](results/scale-ablation-v060.md) | **v0.6.0 四级自适应分块 + 矩阵缓存 + 分值加权 RRF 五路消融完整报告**（原始明细见同名 `.json`） |
| [results/concurrency-wal-v060.md](results/concurrency-wal-v060.md) | **v0.6.0 SQLite WAL、跨连接缓存失效与 `streamable-http` MCP 并发压测报告**（原始明细见同名 `.json`） |
| [results/charts/](results/charts/) | 自动生成的 3 张矢量 SVG 对比图（Token 扩展曲线、延迟/建库加速比、四形态分块消融） |

## 运行基准

在 ExpHub 项目根目录执行。示例将新结果写入 Git 忽略的 `.exphub/eval/`，保留 `eval/results/` 下的历史快照。首次运行本地语义测试需准备或下载模型，比较结果时请记录代码版本、模型和参数。

### 合成语料与并发

```bash
uv run --extra local python eval/scripts/run_scale_and_ablation_eval.py --scales 100,1000,5000 --real-embed-limit 100 --tag dev --out-prefix scale-dev --out-dir .exphub/eval
uv run --extra local --extra web python eval/scripts/run_concurrency_eval.py --docs 1000 --levels 8,16,32 --ops 15 --http-ops 10 --http-embedder local --tag dev --out-prefix concurrency-dev --out-dir .exphub/eval
```

与 [v0.6.0 规模基准](results/scale-ablation-v060.json)相同，`--real-embed-limit 100` 在 100 篇规模使用全量真实 ONNX 编码。更大规模的超额干扰文档仍按真实结构分块，向量由已编码样本加扰动生成。要对所有文档实际编码可设为 `0`，耗时和数据口径会变化。

### 自有仓库的召回与内存

将示例路径替换为自己的仓库与查询集。默认[查询集](queries/zh-experience-queries.json)对应早期仓库快照。使用其他仓库时，按其 JSON 结构准备题目，确保每个 `expected_doc_id` 与索引内的相对路径一致。演示库使用不同的正文和路径。

```bash
uv run --extra local python eval/scripts/run_retrieval_eval.py --repo /path/to/repo --queries /path/to/queries.json --repo-label sample --out-dir .exphub/eval
uv run --extra local python eval/scripts/run_memory_lifecycle_eval.py --repo /path/to/repo --ttl 3 --out-dir .exphub/eval
```

### 重绘历史图表

以下命令读取仓库内 v0.5.0 与 v0.6.0 的 JSON 快照。图表不会随本地功能回归或新基准自动更新。

```bash
uv run python eval/scripts/plot_charts.py --out-dir .exphub/eval/charts
```

## 可视化实测图表

![文档嵌套基线 vs ExpHub MCP 上下文 Token 开销](results/charts/token-scaling.svg)

![检索引擎性能演进：v0.5.0 基线 vs v0.6.0 架构升级](results/charts/latency-speedup.svg)

![多形态 Markdown 检索消融（四形态 + 长文档尾部）](results/charts/chunk-ablation-by-style.svg)
