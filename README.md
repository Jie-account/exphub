# ExpHub

面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎。

以现有 **Git + Markdown 经验库**为单一真相源（零侵入、零数据锁死），围绕三大对称 SPI 扩展架构构建：
- **`Embedder` SPI**：SQLite 中英混合 FTS5 + 可插拔 `none / local / api` 语义向量 + RRF 融合（`local` 模式内置按需懒加载、闲置 TTL 自动释放内存与自动降级 FTS5）；
- **`LintRule` SPI + 声明式规则引擎**：内置原子规则（断链、孤儿条目、字段完整、零依赖词法查重、语义查重）支持动态开关/调参，可通过 `config.toml` 动态增删自定义规则，并提供 `generic` / `zh-k-rules` / `none` 预设集；
- **`HarnessAdapter` SPI**：首期内置 `CodexAdapter`（幂等 `AGENTS.md` + TOML MCP 配置）与 `AntigravityAdapter`（`.agent/skills/exphub/SKILL.md` + JSON MCP 配置），可低成本接入更多角色/Harness；
- **渐进展开 MCP Server（MCP SDK v2）**：握手阶段动态注入受控长度的经验库元数据地图，提供 `search_experiences`、`get_experience_detail`、`get_entry_template`、`lint_experience_base`、`record_feedback`、`get_index_status`。

## 快速开始（v0.2）

```powershell
# 1. 安装核心依赖与测试依赖
uv sync --extra dev

# 2. 初始化指向你的 Markdown 经验库（自动探测目录布局与规则预设）
uv run exphub init --repo E:\workspace\项目经验库 --mode none

# 3. 增量构建索引 & 检索经验（渐进摘要卡片）
uv run exphub reindex
uv run exphub search "Gradle 缓存 移动失败"
uv run exphub show "经验/工程与环境/Windows下Gradle缓存目录无法移动时怎样处理.md"

# 4. 动态规则 Linter 与模板引导
uv run exphub rules
uv run exphub template
uv run exphub lint

# 5. 生成/同步 Codex 与 Antigravity 规则及 MCP 配置（默认 dry-run 预览，加 --apply 落盘）
uv run exphub sync --harness all --project .

# 6. 遥测统计洞察、桌面客户端与快捷方式安装（零黑框原生窗口，支持固定到任务栏）
uv run exphub stats
uv run exphub ui
uv sync --extra desktop         # 安装可选原生桌面窗口依赖 pywebview
uv run exphub desktop           # 启动单实例桌面客户端（关闭窗口自动停服）
uv run exphub shortcut          # 生成桌面与开始菜单快捷方式（可右键固定到任务栏）

# 7. 启动本地 MCP Server（支持 --default-harness 固化遥测归属）
uv run exphub serve-mcp --default-harness codex
```

## 文档导航

- 工程架构与路线图：[docs/architecture.md](docs/architecture.md)
- 待做事项与扩展方向清单：[docs/roadmap-backlog.md](docs/roadmap-backlog.md)
- 工程评测数据与脚本：[eval/README.md](eval/README.md)
- SRTP 汇报、对比基线与实测日志：[report/README.md](report/README.md)
