# SRTP 汇报与答辩材料

截至 2026-12-29，最近发布版本为 `v0.6.1`。介绍当前开发版时，可从[维护流程和编辑冲突回归](evaluation-log.md#maintenance-regression)开始。性能数据使用各次实验记录的版本和样本范围。

| 文档 | 适用场景 |
|---|---|
| [基线与目标对比](baseline-vs-target.md) | 说明最初的文档嵌套方案、现有能力与历次交付 |
| [亮点与演示素材](highlights.md) | 选择演示场景，定位实现和实验证据 |
| [实测与迭代日志](evaluation-log.md) | 查阅实验 1–8 的环境、过程与结果 |

## 按问题查证

- Agent 能否主动检索并反馈？见[实验 1](evaluation-log.md#proactive-recall)和[实验 5 双端盲测](evaluation-log.md#harness-comparison)。
- 如何检查经验质量并兼容不同目录？见[实验 2](evaluation-log.md#lint-demo)和[实验 6](evaluation-log.md#classification-results)。
- 本机模型、桌面启动和大规模检索的成本如何？见[实验 3](evaluation-log.md#embedding-results)、[实验 4](evaluation-log.md#desktop-startup)和[实验 7](evaluation-log.md#scale-wal)。
- 修改仓库维护偏好后，如何核对客户端行为？见[实验 8](evaluation-log.md#maintenance-regression)和[维护指引来源](../docs/architecture.md#maintenance-workflow)。

工程细节见[系统架构](../docs/architecture.md)，数据与脚本见[评测指南](../eval/README.md)。答辩大纲及未完成的评测统一登记在[路线图](../docs/roadmap-backlog.md)。
