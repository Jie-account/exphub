# 检索评测摘要：`none (纯 FTS5)` vs `local (ONNX 混合检索)`

- **评测时间 (UTC)**：`2026-11-25T10:06:30+00:00`
- **评测仓库**：`E:\workspace\项目经验库`（32 篇文档 / 19 条经验）
- **查询集**：[zh-experience-queries.json](../queries/zh-experience-queries.json)（共 18 题）
- **本地模型**：`BAAI/bge-small-zh-v1.5`（CPU ONNX `fastembed`，全库向量化耗时 `7897.72 ms`，首次温查询前冷加载已计入索引阶段）
- **原始数据**：[retrieval-none-vs-local.json](retrieval-none-vs-local.json)

## 1. 总体指标对比

| 模式 | Top-1 准确率 | Top-3 准确率 | MRR@5 | 平均检索耗时 | P95 耗时 |
|---|---:|---:|---:|---:|---:|
| `none`（纯 FTS5） | 72.2% | 77.8% | 0.789 | 0.94 ms | 2.01 ms |
| `local`（FTS5 + ONNX RRF） | **83.3%** | **94.4%** | **0.880** | 37.85 ms | 211.48 ms |

## 2. 按查询类型分组对比

| 查询类型 | 题数 | `none` Top-1 / Top-3 | `local` Top-1 / Top-3 | `none` MRR@5 | `local` MRR@5 |
|---|---:|---:|---:|---:|---:|
| `cross_lingual` | 3 | 66.7% / 66.7% | **66.7% / 100.0%** | 0.750 | **0.833** |
| `exact_lexical` | 6 | 100.0% / 100.0% | **100.0% / 100.0%** | 1.000 | **1.000** |
| `paraphrase_semantic` | 9 | 55.6% / 66.7% | **77.8% / 88.9%** | 0.661 | **0.815** |

## 3. 逐题排名变化（提升 4 题 / 回退 1 题）

### `local` 相比 `none` 排名提升的案例

| ID | 类型 | 查询 | `none` 排名 | `local` 排名 |
|---|---|---|---:|---:|
| Q08 | `paraphrase_semantic` | 改完系统配置项之后不小心把同目录下其他参数清空了怎么防范 | 未命中 | **#1** |
| Q13 | `paraphrase_semantic` | 租云卡跑完整训练大概需要花多少钱怎么提前做预算 | 2 | **#1** |
| Q15 | `paraphrase_semantic` | 项目目录里一堆临时备份和旧稿哪些该删哪些要留怎么判断 | 4 | **#3** |
| Q18 | `cross_lingual` | How to separate global AGENTS rules from reusable project experience notes | 4 | **#2** |

### `local` 相比 `none` 排名回退的案例

| ID | 类型 | 查询 | `none` 排名 | `local` 排名 |
|---|---|---|---:|---:|
| Q10 | `paraphrase_semantic` | 显存不够分多次前向反向再更新参数时怎样保证和原大批量训练一致 | #5 | 未命中 |
