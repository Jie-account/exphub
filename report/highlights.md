# SRTP 汇报亮点与答辩素材索引

[基线分析](baseline-vs-target.md)记录原有 Markdown 经验库在查找、维护和多客户端协作中的问题。演示可使用[独立样例副本](../examples/demo-repo/README.md)。当前开发版的功能与历史性能数据分开展示。

## 推荐演示　从检索到修订

1. **找经验**。搜索“Redis 拓扑刷新”，从摘要进入手册。查看手册的反向引用找到演示库 `README.md`，再从该文件的 `linked_documents` 展开排障复盘模板。出链随 v0.6.1 发布，反向查询和[目录版本同步](../docs/architecture.md#catalog-sync)属于开发版。
2. **调整维护偏好**。在「经验模板 → 经验维护指引」选择组合模式，给演示仓库增加一条提案格式要求。再次调用 `get_entry_template`，核对通用流程和新增规则。修改位置与同步范围见[维护分工表](../docs/architecture.md#maintenance-workflow)。
3. **检查草稿**。用现有经验的标题和摘要查重，再预检一份完整修订稿。展示预测分类、引用检查、相似证据和跳过项。由用户判断是否合并及写入。保存后运行正式体检。见[工具示例](../docs/architecture.md#draft-checks)。
4. **处理编辑冲突**。保留一份未保存的维护指引，在外部编辑同一文件并刷新工作台。对照磁盘内容与草稿，选择保留草稿后再次保存。验证依据见[实验 8](evaluation-log.md#maintenance-regression)。

## 按主题选取材料

| 主题 | 展示重点 | 依据 |
|---|---|---|
| 多客户端协作 | `HarnessAdapter` 将个人指令编译至 Codex 和 Antigravity。通过预览区分受管指令写入和 MCP 配置片段 | [适配器](../docs/architecture.md#adapters) · [实验 1](evaluation-log.md#proactive-recall) · [实验 5](evaluation-log.md#harness-comparison) |
| 配置与分类 | 展示 `Chunker`、`Embedder`、`LintRule`、`HarnessAdapter` 四个扩展接口的分工。用演示库展示分类清单与忽略预览如何保留原文 | [两层配置](../docs/architecture.md#storage) · [质检规则](../docs/architecture.md#lint-rules) · [实验 6](evaluation-log.md#classification-results) |
| 本地模型 | 对比纯词法检索和本地混合检索。展示语义检索、补算向量及草稿比对的加载时机，说明空闲卸载与可配置回退 | [资源管理](../docs/architecture.md#embedding-modes) · [实验 3](evaluation-log.md#embedding-results) |
| Windows 桌面 | 从启动卡与单实例唤醒讲到托盘常驻。历史测得的 59.5 ms 指启动卡首帧 | [桌面架构](../docs/architecture.md#desktop) · [实验 4](evaluation-log.md#desktop-startup) |
| 分块与检索 | v0.6.0 合成语料中，长文尾部 15 题纯向量 Top-1 从 46.7% 提升至 86.7%。5,000 篇规模下混合检索 P95 为 53.2 ms | [五路消融](../eval/results/scale-ablation-v060.md) · [图表](../eval/README.md) |
| 并发与缓存 | 按向量版本失效缓存后，v0.6.0 的 16 连接吞吐由 2.4 提至 41.7 QPS。开发版另用 `catalog_revision` 控制目录快照刷新 | [并发报告](../eval/results/concurrency-wal-v060.md) · [实验 7](evaluation-log.md#scale-wal) |

[待补充的实测与答辩计划](../docs/roadmap-backlog.md)集中在路线图中。
