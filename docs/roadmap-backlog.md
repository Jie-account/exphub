# ExpHub 路线图与待办

截至 2026-12-29，最新发布标签为 `v0.6.1`。这里集中维护待办和发布状态。已发布功能见[版本演进](architecture.md#versions)，各阶段证据见[实测日志](../report/evaluation-log.md)。

## 开发版已实现，待发布

| 功能 | 实现与验证 |
|---|---|
| 经验维护统一入口 | [通用流程与仓库规则组合](architecture.md#maintenance-workflow)，兼容旧版完整覆盖。模板和指引独立编辑，支持按仓库暂存草稿和处理外部修改 |
| MCP 工具扩展 | [目录版本同步](architecture.md#catalog-sync)、[反向引用、经验查重和草稿预检](architecture.md#mcp-tools) |
| 桌面端管理 | [忽略规则](../README.md#忽略规则)支持按目录名、目录路径和文件路径预览影响，移除规则后恢复扫描与分类。近期调用按北京时间显示 |
| 回归检查 | [本机验证记录](../report/evaluation-log.md#maintenance-regression)覆盖 Python 与模板编辑器。[CI 工作流](../.github/workflows/ci.yml)已加入编辑器测试 |

## 已规划

### 工程与发布

- [ ] **发布验证**。发布前核对 Windows、Ubuntu 与 Python 3.11、3.13 的 CI 结果。现有[发布工作流](../.github/workflows/release.yml)在推送版本标签后构建 wheel 和源码包并发布。
- [ ] **本机桌面入口**。项目已声明 `exphub-app`，开发机仍需同步桌面依赖并验证 `.venv/Scripts/exphub-app.exe`。可使用 `uv sync --extra dev --extra web --extra desktop`。
- [ ] **调用信号采集**。为 `HarnessAdapter.collect_signals()` 实现可选的本地会话日志解析，补充 MCP 调用之外的规则遵循情况。
- [ ] **存量 Markdown 迁移辅助**。为 `lint --fix` 设计差异预览，覆盖 Frontmatter 骨架补全与相对路径修复。语义提炼由 Agent 与用户完成。

### 评测与答辩

- [ ] **跨客户端长期统计**。记录新增项目和切换客户端时同步配置的耗时与出错率，汇总真实使用周期的召回次数、采纳率和修订次数。
- [ ] **答辩大纲与现场演示**。编写 `report/slides-outline.md`，素材见[汇报索引](../report/README.md)。

## 可选扩展

### 桌面端与 CLI

- [ ] 保留通过本机配置启用的 `api` 模式。当前桌面端保存设置时可能切回 `none`，见[向量检索配置](architecture.md#embedding-modes)。
- [ ] 近期调用支持跟随本机时区、按客户端或事件筛选、调整条数及从 `doc_id` 打开原文。
- [ ] 支持 Windows 开机自启开关和托盘菜单手动触发增量同步。
- [ ] 提供 `exphub telemetry export / prune`，支持导出与按条数或日期清理。桌面端已能按保留条数清理。

### 忽略规则与 MCP

- [ ] 支持文件名或路径通配符。
- [ ] 支持正则表达式匹配。
- [ ] 自动识别工具生成的 Markdown。
- [ ] 通过 MCP 查看和维护忽略规则。
- [ ] **暂缓** 文档列表和反向引用分页。现有返回上限与截断判定见[工具说明](architecture.md#mcp-tools)。

### 向量检索评测

- [ ] 在同一查询集对比 `none`、`local` 和已实现的 `api` 模式的召回率、延迟与并发表现。
- [ ] 对比多语言 ONNX 模型与 `BAAI/bge-small-zh-v1.5`，重点检查中英混排报错和长语义题。复现方法见[评测指南](../eval/README.md)。
