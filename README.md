# ExpHub

面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎（**v0.5.0**）。

以现有 **Git + Markdown 经验库**为单一真相源（零侵入、零数据锁死），围绕三大对称 SPI 扩展架构、跨机即用两层配置与原生桌面工作台构建：
- **固定两层配置（跨机拉取即用）**：严格解耦**机器级配置**（`~/.exphub/config.toml`：本机仓库路径、索引路径、检索模式、监听开关）与**项目级配置**（`<repo>/.exphub/repo.toml`、`guidance.toml`、`classification.toml`、可选 `entry-template.md`）；平铺未配置仓库按需延迟创建零侵入，换机拉取含 `.exphub/repo.toml` 的仓库时自动识别并跳过目录步直接继承全部目录与质检规则；
- **`Embedder` SPI**：SQLite 中英混合 FTS5 + 可插拔 `none / local`（底层保留 `api` 扩展口）语义向量 + RRF 融合（`local` 模式内置按需懒加载、增量脏向量按需补算、闲置 TTL 自动释放内存、缺失索引自动冷启动重建与自动降级 FTS5）；
- **`LintRule` SPI + 统一检查方式规则引擎**：精简为 8 条核心检测项（默认全关、全中文说明、去除冗余规则编码与「内置/自定义」标签，旧规则静默兼容）；所有检测项统一由「检查方式（`kind`）」驱动同一新建/编辑表单（单文档正则/章节/字段规则与跨文档断链/目录/查重规则平等增删改），改动直写 `.exphub/repo.toml` 并自动热同步至 MCP；
- **中英兼容统一模板**：退役 `schema_profile`，提供无 Frontmatter 的中英兼容自然 Markdown 条目模板，并支持仓库级 `<repo>/.exphub/entry-template.md` 自定义覆盖；
- **`HarnessAdapter` SPI + 个人指令中心**：以 `<repo>/.exphub/guidance.toml` 为单一指令真相源，首期内置 `CodexAdapter`（幂等 `AGENTS.md` + TOML MCP 配置）与 `AntigravityAdapter`（对齐官方 `~/.gemini/config/rules/` 行为准则 + `skills/exphub/SKILL.md` 执行技能 + JSON MCP 配置），支持低成本扩展更多客户端；
- **通用双轨分类与无侵入清单**：清晰区分**唯一集中目录**（`experience_root` / `template_root`，可选开启 1 层子目录 `category`、直属文件为 `root`）与**多路径辅助打标目录**（`experience_dirs` / `template_dirs`，不限制外部存放、不开启分类）；未匹配文档显式进入 `unclassified`，通过 `<repo>/.exphub/classification.toml` 与 MCP 原子刷入 SQLite（零污染原 Markdown）；
- **双轨自动同步（Auto-Sync）**：零外部依赖标准库 `os.scandir` 轻量指纹检测（覆盖 `.md`、`classification.toml`、`guidance.toml` 与 `repo.toml`），桌面端常驻防抖后台监听与 MCP 端按需毫秒级冷路径同步，全程 **0 MB** ONNX 内存占用；
- **渐进展开 MCP Server（MCP SDK v2）**：8 个高内聚工具（带标准 `ToolAnnotations`、双配置文件 `config.toml` + `repo.toml` `mtime` 自动热重载与 `server_version` 版本可观测），握手阶段动态注入受控长度的领域地图、`[Templates]` 复用模板与条件 `[Unclassified]` 提示：`search_experiences`、`get_experience_detail`、`list_documents`、`classify_documents`、`get_entry_template`、`lint_experience_base`、`record_feedback`、`get_index_status`；
- **零命令行原生桌面客户端**：基于 Starlette + `pywebview`（自动降级 Edge `--app`）+ 纯 Win32 启动卡与原生系统托盘常驻（点击关闭默认隐藏至任务栏托盘后台，托盘右键可彻底退出），提供 7 标签专业工作台（单列默认折叠运行总览与调用记录手动清理 / 经验检索 / 知识图谱 / 文档分类 / 质量体检 / Agent 指令 / MCP 接入）、扁平两块式「⚙ 设置」抽屉（展示机器级/项目级配置路径与一键打开目录）以及智能探测接入向导。

## 快速开始（v0.5.0）

```powershell
# 1. 安装核心依赖、开发依赖与可选桌面端/本地语义依赖
uv sync --extra dev
uv sync --extra desktop --extra local   # 可选：原生桌面窗口 (pywebview) + 本地 ONNX 语义检索

# 2. 方式 A：零命令行直接启动桌面端（首启自动探测目录，若存在 .exphub/repo.toml 则自动跳过目录步直接继承）
uv run exphub desktop
uv run exphub shortcut                  # 生成桌面与开始菜单快捷方式（可右键固定到任务栏）

# 2. 方式 B：CLI 初始化（若仓库已有 .exphub/repo.toml 将自动继承全部目录与质检规则）
uv run exphub init --repo E:\workspace\project-experience-library --mode local
# 自定义结构示例：
# uv run exphub init --repo E:\workspace\my-notes --experience-root lessons --template-dir snippets

# 3. 增量构建索引 & 渐进检索（默认覆盖经验正文、复用模板与待分类文档）
uv run exphub reindex
uv run exphub search "PowerShell 注册表"
uv run exphub show "experiences/系统与环境/PowerShell修改注册表时怎样保留已有配置.md"

# 4. 动态规则 Linter、模板引导与状态查看
uv run exphub rules
uv run exphub template
uv run exphub lint
uv run exphub status

# 5. 个人指令中心与多 Harness 幂等同步（Codex / Antigravity）
uv run exphub guidance init
uv run exphub sync --harness all --scope user --apply

# 6. 遥测统计与本地 MCP Server（支持 --default-harness 固化遥测归属）
uv run exphub stats
uv run exphub ui
uv run exphub serve-mcp --default-harness codex
```

## 文档导航

- 工程架构与路线图：[docs/architecture.md](docs/architecture.md)
- 待做事项与扩展方向清单：[docs/roadmap-backlog.md](docs/roadmap-backlog.md)
- 工程评测数据与脚本：[eval/README.md](eval/README.md)
- SRTP 汇报、对比基线与实测日志：[report/README.md](report/README.md)
