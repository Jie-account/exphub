# ExpHub 演示经验库（`examples/demo-repo`）

这是一个零隐私、开箱即用的示例 Git + Markdown 经验库，内置 `.exphub/repo.toml` 与 `.exphub/guidance.toml`，便于 1 分钟体验 ExpHub 的核心能力：

- **四形态 Markdown 自适应分块检索**：涵盖短标准条目、长 `##` 多章节手册、仅用 `###` 含代码块 `#` 注释文档、以及无标题纯自然段复盘笔记；
- **动态规则质量体检（Linter）**：[质量体检演示样例.md](experiences/系统与环境/质量体检演示样例.md) 故意保留了内部断链与缺失适用条件，运行 `exphub lint` 即可立即观察诊断结果；
- **复用模板与待分类文档闭环**：包含 [排障复盘模板.md](templates/排障复盘模板.md) 与根目录 [待归类草稿.md](待归类草稿.md)，完整覆盖分类清单与渐进展开 MCP 流程。

## 推荐体验顺序

```bash
uv run exphub init --repo examples/demo-repo --mode none
uv run exphub reindex
uv run exphub search "Redis 拓扑刷新"
uv run exphub lint
uv run exphub guidance list
uv run exphub status
```
