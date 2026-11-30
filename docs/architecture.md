# ExpHub 系统架构设计与迭代路线图

> **项目名**：`ExpHub`（CLI 命令：`exphub`；桌面入口：`exphub-app` / `exphub desktop`）  
> **当前版本**：`v0.5.0`  
> **定位**：面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎  
> **技术栈**：Python 3.11+（`uv` 管理）+ MCP SDK v2 (`MCPServer`) + SQLite（内置 FTS5 + 向量 BLOB 缓存 + 遥测）+ `fastembed` (ONNX) + Typer（CLI）+ Starlette/Uvicorn + `pywebview` 原生桌面工作台  
> **首期适配**：Codex、Antigravity（通过插件化 Adapter SPI 保持高可扩展性）  
> **创建日期**：2026-11-24 ｜ **最近同步**：2026-11-30（同步至 v0.5.0 实际架构与桌面端常驻/总览优化）

---

## 1. 总体架构分层

系统采用**本地优先（Local-First）模块化单体架构 + 三大对称 SPI 插件层 + 固定两层配置模型**，严格遵循“**Git + Markdown 真相源（含随库 `.exphub/` 项目级配置）与本机运行配置/可重建 SQLite 缓存分离**”原则：

```mermaid
flowchart TD
    subgraph Harnesses["客户端 / Harness 生态"]
        Codex["Codex (AGENTS.md + MCP)"]
        AGY["Antigravity (rules/ + skills/ + MCP)"]
        Ext["未来新角色 / Harness (Claude Code / Cursor 等)"]
    end

    subgraph Entry["接入与交互层"]
        MCP["本地 MCP Server (MCP SDK v2, 8 Tools + 动态握手指令 + 双配置 mtime 热重载)"]
        CLI["CLI 命令行 (exphub init/reindex/search/lint/guidance/sync/stats/desktop)"]
        Desktop["原生桌面工作台 (pywebview/Edge + Win32 启动卡/系统托盘常驻 + Starlette 7-Tab UI)"]
    end

    subgraph Core["核心引擎层 (exphub.core)"]
        Parser["通用双轨解析器 (唯一目录 / Frontmatter / 清单 / 辅助目录 / BOM+GBK+LF 容错)"]
        Indexer["增量索引器与原子分类刷库 (缺失/空库冷启动自愈)"]
        Embedder["可插拔 Embedder SPI (none / local 懒加载+TTL卸载；预留 api 接口)"]
        Search["混合检索引擎 (SQLite FTS5 + 余弦相似度 + RRF 分类权重)"]
        Linter["统一检查方式 Linter (LintRule SPI + 8 默认全关规则 + 声明式单文档规则 + 4 兼容规则)"]
        Guidance["个人指令中心 (guidance.toml) & HarnessAdapter SPI"]
        Telemetry["召回遥测与有效性反馈分析"]
    end

    subgraph Data["双层本地存储"]
        MD["项目级随库真相源: Git + Markdown + .exphub/{repo,guidance,classification}.toml (按需创建、跨机继承)"]
        DB["机器级运行态: config.toml + 可重建 SQLite index.db (元数据 / FTS5 / 向量 BLOB / 链接 / 遥测)"]
    end

    Codex & AGY & Ext <--> MCP
    Codex & AGY & Ext <--> CLI
    MCP & CLI & Desktop --> Core
    Core <--> MD
    Core <--> DB
```

---

## 2. 项目目录结构（v0.5.0 实际布局）

```text
srtp-project/
├── pyproject.toml                       # uv 项目配置、可选 extras (dev/local/web/desktop) 与入口
├── src/exphub/
│   ├── cli/main.py                      # Typer CLI (init/reindex/search/show/lint/rules/template/guidance/sync/status/stats/ui/desktop/shortcut/serve-mcp)
│   ├── mcp/server.py                    # MCP SDK v2 Server（8 工具 + ToolAnnotations + 动态握手指令 + config/repo.toml 双 mtime 热重载 + 按需脏同步 + server_version）
│   ├── core/
│   │   ├── config.py                    # 固定两层配置模型（机器级 config.toml + 按需随库 .exphub/repo.toml）、布局自动探测与跨机自动继承
│   │   ├── classification.py            # <repo>/.exphub/classification.toml 无侵入分类清单与失效路径检测
│   │   ├── guidance.py                  # <repo>/.exphub/guidance.toml 集中式个人指令与技能库
│   │   ├── parser.py                    # 多级优先级分类解析、H1/H2 提纲提取、BOM/GB18030+LF 规范化读取、链接解析
│   │   ├── indexer.py                   # 增量索引同步、入向断链实时刷新、空库自愈、懒加载脏向量补算 (sync_dirty_embeddings)、原子分类刷库
│   │   ├── watcher.py                   # 零外部依赖 os.scandir 指纹快照（含 repo.toml）、冷路径按需脏同步与桌面端防抖监听 (RepoWatcher)
│   │   ├── store.py                     # SQLite 存储层（WAL + busy_timeout + RLock 并发防护、FTS5 / embeddings / links / telemetry 与 prune_telemetry）
│   │   ├── embedder/                    # Embedder SPI：none / local (ONNX 懒加载+闲置 TTL 卸载) / 预留 api 扩展口
│   │   ├── search.py                    # FTS5 + 语义向量 RRF 混合检索（热检索前自动触发 sync_dirty_embeddings）
│   │   ├── templates.py                 # 中英兼容统一自然 Markdown 契约模板 + 可选 <repo>/.exphub/entry-template.md 覆盖
│   │   ├── telemetry.py                 # 跨 Harness 遥测汇总、覆盖率、采纳率、P95 延迟与零命中条目识别
│   │   └── linter/                      # LintRule SPI：统一检查方式（kind）模型、8 条默认全关核心规则 + 4 条旧兼容规则 + 声明式单文档规则
│   ├── adapters/
│   │   ├── base.py                      # HarnessAdapter SPI、受管区块幂等合并 (EXPHUB:START/END) 与注册表
│   │   ├── codex.py                     # Codex 适配器（~/.codex/AGENTS.md + TOML MCP 配置）
│   │   └── antigravity.py               # Antigravity 适配器（~/.gemini/config/rules/ + skills/exphub/SKILL.md + JSON MCP 配置）
│   ├── web/
│   │   ├── service.py                   # 冷路径零模型加载业务服务（含 save_lint_rule、open_config_folder、prune_telemetry、RepoWatcher 生命周期）
│   │   ├── app.py                       # 轻量本地 Starlette HTTP API 路由（含 /api/rules/save、/api/config/open-folder、/api/telemetry/prune、/api/heartbeat）
│   │   └── static/index.html            # 离线零外部依赖 7 标签单页工作台（单列默认折叠总览与清理弹窗 + 扁平两块式「⚙ 设置」抽屉 + 统一检测项弹窗 + 智能向导）
│   └── desktop/                         # Windows 原生桌面客户端（launcher.py 单实例探活、splash.py 启动卡、tray.py 原生系统托盘、icon.py、shortcut.py）
├── tests/                               # pytest 单元测试（61 项，覆盖跨机继承 repo.toml、统一规则 CRUD、调用记录清理、系统托盘与关闭拦截、中文路径、BOM/GBK/CRLF 与双轨自动监听）
├── eval/                                # 工程评测数据与复现脚本（查询集、原始 JSON 与摘要 MD）
├── docs/                                # 工程与架构文档（本文件 + roadmap-backlog.md）
└── report/                              # SRTP 汇报与答辩材料（仅引用 docs/ 与 eval/）
```

---

## 3. 核心模块与可扩展性设计

### 3.1 `HarnessAdapter` 插件化扩展层与个人指令中心
以仓库内 `<repo>/.exphub/guidance.toml` 作为唯一指令真相源，通过 `HarnessAdapter` 协议解耦“行为准则 / 执行技能内容”与“具体客户端形态”：
- **`CodexAdapter`**：幂等更新目标目录或 `~/.codex/AGENTS.md` 中的 `<!-- EXPHUB:START/END -->` 受管区块（完整保留手写规则），生成 TOML 格式 MCP 片段；
- **`AntigravityAdapter`**：对齐官方 `~/.gemini/config/`（及项目级 `.agent/`）规范，按语义自动分流编译为 **`rules/exphub-guidance.md`**（常驻行为准则，自动隔离 Codex 专属规则）与 **`skills/exphub/SKILL.md`**（按需执行技能），并生成 JSON 格式 MCP 片段；
- 后续接入 Claude Code、Cursor 或自定义角色仅需新增对应 Adapter 注册，无需修改核心引擎。

### 3.2 渐进展开的 MCP 工具面（MCP SDK v2 · 8 个高内聚工具）
握手阶段 `build_dynamic_instructions()` 从 SQLite 聚合有界长度的领域地图、`[Templates]` 复用模板列表及条件 `[Unclassified]` 待分类提示（归零时 0 Token 开销）；服务端同时监控本机 `config.toml` 与随库 `<repo>/.exphub/repo.toml` 的 `mtime_ns` 实现跨进程双配置热重载；全部工具配备标准 `ToolAnnotations`（只读工具标记 `read_only_hint=True` 消除只读沙箱审批摩擦）：
1. `search_experiences(query, category=None, tags=None, doc_kinds=None, include_all_kinds=False, top_k=5, harness=None)`：默认覆盖 `experience`、`template`、`unclassified`（RRF 权重 `1.0 / 0.99 / 0.90`），仅返回摘要卡片。
2. `get_experience_detail(entry_id, harness=None)`：按需展开单篇文档完整 Markdown 正文。
3. `list_documents(doc_kind=None, category=None, include_outline=True, limit=50)`：无需查询词直接列出指定类型文档（含标题、摘要、H1/H2 提纲与目录配置），专为待分类盘点与模板审计设计。
4. `classify_documents(items=None, remove_doc_ids=None, harness=None)`：校验唯一目录约束后，将打标结果原子持久化至 `<repo>/.exphub/classification.toml` 并即时刷入 SQLite（支持移除覆盖与清理失效条目）。
5. `get_entry_template()`：返回中英兼容统一自然 Markdown 模板（若存在 `<repo>/.exphub/entry-template.md` 则优先返回仓库自定义模板）及当前已启用的质检规则清单。
6. `lint_experience_base(target_path=None, reindex_first=True, harness=None)`：自动增量重建后执行动态规则校验并返回结构化报告（0 条启用时返回清晰空闲状态）。
7. `record_feedback(entry_id, outcome, harness=None, note="")`：回写采纳、有帮助或待修订反馈。
8. `get_index_status()`：查看 `server_version`、`repo_config_active`、索引计数、唯一目录/分类开关状态、未分类/失效清单数量、生效质检数与 Embedder 驻留状态。

### 3.3 固定两层配置与可重建 SQLite 存储（跨机拉取即用）
系统彻底分离“随机器变化的运行配置”与“随经验库共享的项目级资产”，消除重复开关与跨机重配成本：
- **机器级配置（`~/.exphub/config.toml` 或 `--config` 指定路径，永不入库）**：仅存 `repo_path`、`db_path`、`embedder`、`watcher`；
- **项目级配置（`<repo>/.exphub/`，可随 Git 仓库同步）**：固定承载 `repo.toml`（目录组织方式、`meta_files`、`[lint]` 规则）、`guidance.toml`（个人指令库）、按需生成的 `classification.toml`（分类清单）及可选的 `entry-template.md`；平铺零配置仓库不主动创建 `.exphub/repo.toml`（零侵入），一旦配置目录或质检规则即自动落盘；换机 `git clone` 接入时自动读取并继承全部目录与质检规则；
- **可重建 SQLite 缓存（`index.db`）**：启用 `WAL` 模式、`busy_timeout = 5000` 与进程内 `RLock` 并发防护；缺失/离线改动时由 `sync_repository_if_dirty()` 冷路径毫秒级自愈对齐，热语义检索前由 `sync_dirty_embeddings()` 按需增量补算脏向量：
  - `documents`：`id`, `rel_path`, `title`, `doc_kind`, `category`, `summary`, `conditions`, `source_line`, `verification_status`, `tags_json`, `content`, `content_hash`, `mtime`, `updated_at`
  - `documents_fts`：SQLite FTS5 虚拟表（中英双语 bigram + ASCII 子词分词）
  - `embeddings`：`doc_id`, `provider`, `model_name`, `dim`, `vector_blob`, `content_hash`, `updated_at`
  - `links`：`source_doc_id`, `raw_target`, `target_kind`, `resolved_rel_path`, `is_valid`
  - `telemetry_events`：`id`, `timestamp`, `harness`, `event_type`, `query`, `doc_id`, `outcome`, `note`, `latency_ms`

### 3.4 通用 Markdown 兼容性与四态双轨分类体系
为兼容从“结构化中文经验库”到“扁平 Obsidian 笔记”再到“多目录英文工程库”的各类存量仓库，系统定义清晰的 **4 态文档模型**（`experience` / `template` / `meta` / `unclassified`）并严格区分两种目录语义：
1. **唯一集中目录（`experience_root` / `template_root`，可选单路径）**：
   - 强语义契约：**放且仅放该类型正文，且所有该类型文档都须放在其中**（`README.md` / `index.md` 保留为自然导航例外，仍归 `meta`）；
   - **`category` 可选功能仅在配置了对应唯一集中目录时可开启（默认开启，可手动关闭）**：严格按最多嵌套 1 层子目录派生——放在 1 层子目录下取子目录名，直接放在唯一集中目录下为 `root`，消除手输幽灵分类与表里分裂。
2. **辅助打标目录（`experience_dirs` / `template_dirs`，未设唯一目录时可选多路径）**：
   - 单向辅助规则：目录内文件自动打标为对应类型，**不限制**目录外其他文件也被标为该类型，**不开启 `category`**（统一为空串 `""`，彻底杜绝 `general` / `root` 假分类）。
3. **6 级判定优先级与零侵入打标闭环**：
   - `唯一集中目录锁定` > `README/index 导航例外` > `Frontmatter kind:`（兼容旧 `index`→`meta`） > `.exphub/classification.toml` 清单覆盖 > `辅助目录 / 根 meta_files 约定` > **`unclassified`（待分类）**；
   - 未分类文档首日仍以低权重参与默认检索并跳过经验专属 Lint 规则；用户可在桌面端「文档分类」页或交由 Agent 调用 `list_documents` + `classify_documents` 完成批量整理，全程不改写原 Markdown 文件；
   - 读取层采用 `utf-8-sig` → `gb18030` → `utf-8 (replace)` 容错解码并统一规范化 `\r\n`/`\r`→`\n`（消除 Windows CRLF/LF 导致的跨端哈希抖动与正则尾部残留 `\r`），并跳过误命名为 `*.md` 的目录。

### 3.5 统一检查方式 Linter 引擎（`LintRule` SPI + 按 `kind` 驱动单页管理）
与 `Embedder`、`HarnessAdapter` 构成对称的第三条扩展线：
- **默认全关、精简 8 条核心检测项**（全部全中文说明，去除冗余规则编码与「内置/自定义」标签；0 条启用时顶部与体检页呈现中性灰「质检未启用」，绝不误导为绿标通过）：
  - **单文档字段规则（与自定义规则统一为 `required_field`）**：`missing-summary`、`missing-conditions`、`missing-source`（可自由修改检查方式、适用文档类型与字段/模式）；
  - **跨文档与结构引擎检查**：`broken-internal-link`、`canonical-root-structure`、`stale-classification-entries`、`lexical-duplicate`（可调阈值）、`semantic-duplicate`（可调阈值）；
  - **4 条旧兼容规则静默保留**：`broken-external-path`、`orphan-experience`、`missing-verification-status`、`unclassified-documents` 退出新库默认列表，但若旧仓库或个人 `repo.toml` 已显式配置，仍无缝加载、执行、编辑与删除；
- **全规则平等 CRUD**：桌面端通过同一新建/编辑弹窗按「检查方式（`kind`）」动态切换参数区（单文档正则/章节/字段 → 适用类型与模式；查重 → 相似度阈值；断链/目录/清单 → 无需额外参数），统一调用 `POST /api/rules/save` / `DELETE /api/rules` 直写 `<repo>/.exphub/repo.toml` 并自动热同步至 MCP。

### 3.6 原生桌面工作台、双轨自动同步与冷启动优化（`src/exphub/desktop/` & `src/exphub/web/` & `watcher.py`）
- **零终端启动、快速首帧与原生系统托盘常驻**：直连原生基础 `pythonw.exe` + `.pyw` 引导，标准库探活单实例唤醒，采用「纯 Win32 `ctypes` 启动卡 + Uvicorn 服务 + WebView2 窗口」三路并行冷启动（冷导入提速 4.3×，59.5 ms 弹出首帧反馈）；通过零外部依赖 `desktop/tray.py`（Win32 `Shell_NotifyIconW` + `TrackPopupMenu`）默认在关闭窗口时隐藏至任务栏右侧托盘后台，左键托盘或单实例唤醒瞬时恢复、右键菜单「退出 ExpHub」真实退出，支持 `TaskbarCreated` 重连、Windows 关机放行、`--no-tray` 开关及无托盘环境自动降级；
- **7 标签专业工作台与扁平化设置**：`运行总览`（顶部 KPI + 4 块单列全宽默认折叠详情卡片、总记录数实时展示与按条数保留手动清理弹窗 `POST /api/telemetry/prune`）/ `经验检索` / `知识图谱`（原文件名节点、跨目录重名自动展完整相对路径、空列/无分类自适应隐藏）/ `文档分类`（按 `kind` 折叠 + 多分类自动二级折叠、行内/按组批量打标、失效清理、复制 Agent 分类提示词）/ `质量体检`（按严重级别折叠 + 单级复制修复提示词 + 统一检测项管理）/ `Agent 指令`（集中编辑 `guidance.toml` 并同页完成多端编译预览与幂等同步）/ `MCP 接入`（Codex / Antigravity MCP 配置片段一键复制）；
  - **扁平两块式「⚙ 设置」抽屉**：去除折叠「高级选项」与冗余字段，清晰分为「**机器级配置**」与「**项目级配置**」两块，均展示当前配置文件路径并提供一键「**打开目录**」（`POST /api/config/open-folder`）；
  - **智能首次接入向导**：探测到仓库已自带 `.exphub/repo.toml` 时自动展示摘要并折叠跳过目录配置步，全新仓库提供直观的 3 选 1 目录组织模式；
- **零外部依赖双轨自动同步（Auto-Sync）**：基于纯标准库 `os.scandir` 生成毫秒级 `(mtime_ns, size)` 指纹快照（覆盖 `.md`、`classification.toml`、`guidance.toml` 与 `repo.toml`）：
  - **桌面端轨道**：启动先执行 `sync_repository_if_dirty()` 对齐关闭期间的离线移动/编辑，随后启动单线程防抖后台监听 `RepoWatcher`（`[watcher]` 可实时开关），检测到外部改动后仅走冷路径增量更新 SQLite（同步刷新入向内部链接有效性），并通过 `/api/heartbeat` 展示**非侵入式顶部提示条**（内部 UI 写入通过 `reset_baseline()` 静默消噪）；
  - **MCP 端轨道**：不额外常驻后台线程，在 `ExpHubRuntime` 启动及高频只读工具调用前执行 ~1–2 ms 的 `ensure_fresh()` 冷路径脏检查，做到跨工具改文件后零手动 `reindex`。

---

## 4. `local` 模式资源生命周期与降级设计

针对个人开发机“无独立 GPU、不愿常驻高内存后台进程、重视离线与隐私”的约束，系统对本地离线 Embedding 模式（`local`）设计如下生命周期机制：

### 4.1 按需懒加载与增量脏向量解耦（Lazy Loading & Dirty-Only Sync）
- **冷路径零加载**：执行 `lint`、`sync`、`get_experience_detail`、`list_documents`、`ui` / 桌面端看板查看以及**后台双轨自动文件监听（Auto-Sync）**时，**完全不初始化本地模型**（0 MB ONNX 驻留），内存开销与普通 Python 脚本无异。
- **热路径按需增量补算**：仅在发起语义 `search`（通过 `sync_dirty_embeddings()` 仅对缺失或 `content_hash` 过期的文档补算向量）或显式执行全量 `reindex` 时，才按需加载轻量 ONNX 模型（`fastembed` CPU 推理）。

### 4.2 闲置自动释放（Idle TTL Memory Reclamation）
- 为本地模型实例维护最近活跃时间戳 `last_used_at` 与可配置阈值 `idle_ttl_seconds`（默认 300 秒）：
  - 活跃窗口内复用已加载模型，保证温态检索延迟稳定在 **~8 ms**；
  - 超过闲置阈值无向量请求时，后台轻量定时器自动卸载模型引用并触发 `gc.collect()`，主动归还约 **67.2%** 增量工作集内存（同时支持在桌面端「⚙ 设置」中一键立即卸载）。

### 4.3 可插拔策略与优雅降级
- 桌面端与接入引导聚焦已完备落地的 **`none`（纯词法 FTS5）** 与 **`local`（本地 ONNX 混合检索，\$0 费用、100% 离线）** 两档一键切换（`Embedder` SPI 底层同时保留 OpenAI 兼容 `api` 扩展口）；
- 当 `local` 模式不可用时，自动无缝降级至 SQLite FTS5 并附带清晰提示，绝不阻塞编码 Agent 流程。

---

## 5. 分阶段迭代路线图（v0.1 → v0.5.0）

| 阶段 | 核心交付物 | 状态 |
|---|---|---|
| **v0.1 最小可用闭环** | `uv` 脚手架 + Markdown 增量索引 + `Embedder` 接口 + FTS5/向量 RRF 混合检索 + 基础 MCP Server（动态握手指令）+ CLI | ✅ 已完成 |
| **v0.2 质量保障与多 Harness 适配** | 动态规则 Linter（`LintRule` SPI + 声明式自定义规则）+ 模板引导 MCP + `CodexAdapter` & `AntigravityAdapter` | ✅ 已完成 |
| **v0.3 可观测闭环与原生桌面端** | 遥测统计引擎 + 本地离线 Web 看板 + 交互式知识图谱 + 零终端原生桌面客户端（Win32 启动卡、三路并行冷启动、快捷方式） | ✅ 已完成 |
| **v0.4 指令中心、通用分类与双轨自动同步（v0.4.0–v0.4.4）** | `guidance.toml` 个人指令中心 + `~/.gemini/config/` 官方路径对齐与双端盲测闭环 + `ToolAnnotations` + 桌面端可视化设置与 MCP 热重载 + 模板一等召回 + 缺失库自愈 + 唯一集中目录/辅助目录双模式、可选单层 `category`、`unclassified` + `classification.toml` + MCP `list_documents`/`classify_documents` + 「文档分类」工作台 + 6 类仓库集中测试 + 零外部依赖双轨自动监听（Auto-Sync）、懒加载增量脏向量、入向断链实时刷新、CRLF 归一化与折叠分组 UI | ✅ 已完成 |
| **v0.5 跨机配置解耦、统一规则与桌面端常驻（v0.5.0）** | 固定两层配置（本机 `config.toml` vs 按需随库 `<repo>/.exphub/repo.toml`）与双配置 `mtime` 热重载 + 换机拉取自动继承与 3 选 1 接入引导 + 退役 `schema_profile` 的中英兼容统一模板（支持 `entry-template.md` 覆盖）+ 精简 8 条默认全关检测项（4 条旧规则兼容保留）、去除规则编码与内置/自定义标签、全中文说明与按检查方式（`kind`）驱动的统一单页编辑/新建工作台 + 扁平两块式「机器级/项目级」系统设置 + 合并多端同步入「Agent 指令」与「MCP 接入」页 + 单列默认折叠运行总览与按条数手动清理调用记录 + 零依赖 Win32 原生系统托盘后台常驻与右键退出（61 项单测） | ✅ 已完成 |

> 后续待办与可选扩展方向统一维护在 [待做事项与扩展方向清单](roadmap-backlog.md)。
