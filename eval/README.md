# ExpHub 工程评测数据与复现脚本（`eval/`）

本目录专门沉淀 ExpHub 的工程评测数据集、可复现基准脚本与原始/摘要实测数据；汇报材料目录 [`report/`](../report/) 仅引用本目录产出，不在汇报文档中堆砌原始明细。

## 目录结构

| 路径 | 职责 |
|---|---|
| [queries/zh-experience-queries.json](queries/zh-experience-queries.json) | 面向真实中文+英文混合经验库的基准查询集（分为 `exact_lexical`、`paraphrase_semantic`、`cross_lingual` 三类） |
| [scripts/run_retrieval_eval.py](scripts/run_retrieval_eval.py) | 召回率与延迟评测脚本（已适配 v0.5.0 两层配置）：隔离临时数据库对比 `none (纯 FTS5)` vs `local (ONNX 混合检索)` |
| [scripts/run_memory_lifecycle_eval.py](scripts/run_memory_lifecycle_eval.py) | `local` 模式内存生命周期采集脚本（已适配 v0.5.0 与跨平台 RSS 采集）：记录冷路径、热加载峰值、温查询与闲置 TTL 自动卸载后的进程 RSS |
| [scripts/run_scale_and_ablation_eval.py](scripts/run_scale_and_ablation_eval.py) | 规模扩容（100 / 1,000 / 5,000 篇）、4 类混合长度文档召回消融、文档嵌套基线 vs MCP Token 开销及 Linter 检出率基准脚本 |
| [results/retrieval-none-vs-local.md](results/retrieval-none-vs-local.md) | 召回率、MRR@5 与延迟对比分析摘要（原始明细见同名 `.json`） |
| [results/memory-lifecycle-local.md](results/memory-lifecycle-local.md) | `local` 模式按需加载与闲置内存释放实测摘要（原始采样点见同名 `.json`） |
| [results/scale-baseline-v050.md](results/scale-baseline-v050.md) | v0.5.0 规模扩容与混合结构基准评测报告（原始明细见同名 `.json`） |

## 一键复现命令

```powershell
# 1. 运行召回率与延迟对比评测（默认使用 BAAI/bge-small-zh-v1.5，可通过 --model 切换）
.venv\Scripts\python.exe eval\scripts\run_retrieval_eval.py --repo /path/to/your-experience-repo

# 2. 运行 local 模式内存生命周期与闲置 TTL 自动释放实测
.venv\Scripts\python.exe eval\scripts\run_memory_lifecycle_eval.py --repo /path/to/your-experience-repo --ttl 3

# 3. 运行 100 / 1,000 / 5,000 篇规模扩容、混合结构召回消融与 Linter 检出率基准评测（自包含零隐私语料）
.venv\Scripts\python.exe eval\scripts\run_scale_and_ablation_eval.py --scales 100,1000,5000 --real-embed-limit 100 --tag v0.5.0-baseline --out-prefix scale-baseline-v050
```
