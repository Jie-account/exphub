# ExpHub 系统架构设计与迭代路线图

> **项目名**：`ExpHub`（CLI 命令：`exphub`；桌面入口：`exphub-app` / `exphub desktop`）  
> **当前版本**：`v0.4.4`  
> **定位**：面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎  
> **技术栈**：Python 3.11+（`uv` 管理）+ MCP SDK v2 (`MCPServer`) + SQLite（内置 FTS5 + 向量 BLOB 缓存 + 遥测）+ `fastembed` (ONNX) + Typer（CLI）+ Starlette/Uvicorn + `pywebview` 原生桌面工作台  
> **首期适配**：Codex、Antigravity（通过插件化 Adapter SPI 保持高可扩展性）  
> **创建日期**：2026-11-24 ｜ **最近同步**：2026-11-27（同步至 v0.4.4 实际架构）

---

## 1. 总体架构分层

系统采用**本地优先（Local-First）模块化单体架构 + 三大对称 SPI 插件层**，严格遵循“**Git + Markdown 真相源与可重建 SQLite 索引缓存分离**”原则：

```mermaid
flowchart TD
    subgraph Harnesses["客户端 / Harness 生态"]
        Codex["Codex (AGENTS.md + MCP)"]
        AGY["Antigravity (rules/ + skills/ + MCP)"]
        Ext["未来新角色 / Harness (Claude Code / Cursor 等)"]
    end

    subgraph Entry["接入与交互层"]
        MCP["本地 MCP Server (MCP SDK v2, 8 Tools + 动态握手指令 + mtime 热重载)"]
        CLI["CLI 命令行 (exphub init/reindex/search/lint/guidance/sync/stats/desktop)"]
        Desktop["原生桌面工作台 (pywebview/Edge + Win32 启动卡 + Starlette 7-Tab UI)"]
    end

    subgraph Core["核心引擎层 (exphub.core)"]
        Parser["通用双轨解析器 (唯一目录 / Frontmatter / 清单 / 辅助目录 / BOM+GBK 容错)"]
        Indexer["增量索引器与原子分类刷库 (缺失/空库冷启动自愈)"]
        Embedder["可插拔 Embedder SPI (none / local 懒加载+TTL卸载 / api)"]
        Search["混合检索引擎 (SQLite FTS5 + 余弦相似度 + RRF 分类权重)"]
        Linter["可配置动态规则 Linter (LintRule SPI + 12 原子规则 + 声明式自定义)"]
        Guidance["个人指令中心 (guidance.toml) & HarnessAdapter SPI"]
        Telemetry["召回遥测与有效性反馈分析"]
    end

    subgraph Data["双层本地存储"]
        MD["真相源: Git + Markdown 经验库 + .exphub/guidance.toml & classification.toml (零污染正文)"]
        DB["可重建缓存: SQLite index.db (元数据 / FTS5 / 向量 BLOB / 链接 / 遥测)"]
    end

    Codex & AGY & Ext <--> MCP
    Codex & AGY & Ext <--> CLI
    MCP & CLI & Desktop --> Core
    Core <--> MD
    Core <--> DB
```

---

## 2. 项目目录结构（v0.4.4 实际布局）

```text
srtp-project/
├── pyproject.toml                       # uv 项目配置、可选 extras (dev/local/web/desktop) 与入口
├── src/exphub/
│   ├── cli/main.py                      # Typer CLI (init/reindex/search/show/lint/rules/template/guidance/sync/status/stats/ui/desktop/shortcut/serve-mcp)
│   ├── mcp/server.py                    # MCP SDK v2 Server（8 工具 + ToolAnnotations + 动态握手指令 + mtime 热重载 + 按需脏同步 + server_version）
│   ├── core/
│   │   ├── config.py                    # config.toml 模型（含 [watcher]）、布局自动探测、唯一目录与分类开关校验
│   │   ├── classification.py            # <repo>/.exphub/classification.toml 无侵入分类清单与失效路径检测
│   │   ├── guidance.py                  # <repo>/.exphub/guidance.toml 集中式个人指令与技能库
│   │   ├── parser.py                    # 多级优先级分类解析、H1/H2 提纲提取、BOM/GB18030+LF 规范化读取、链接解析
│   │   ├── indexer.py                   # 增量索引同步、入向断链实时刷新、空库自愈、懒加载脏向量补算 (sync_dirty_embeddings)、原子分类刷库
│   │   ├── watcher.py                   # 零外部依赖 os.scandir 指纹快照、冷路径按需脏同步与桌面端单线程防抖监听 (RepoWatcher)
│   │   ├── store.py                     # SQLite 存储层（WAL + busy_timeout + RLock 并发防护、FTS5 / embeddings / links / telemetry）
│   │   ├── embedder/                    # Embedder SPI：none / local (ONNX 懒加载+闲置 TTL 卸载) / api
│   │   ├── search.py                    # FTS5 + 语义向量 RRF 混合检索（热检索前自动触发 sync_dirty_embeddings）
│   │   ├── templates.py                 # 契约模板渲染（结合唯一目录/分类约束与生效规则）
│   │   ├── telemetry.py                 # 跨 Harness 遥测汇总、覆盖率、采纳率、P95 延迟与零命中条目识别
│   │   └── linter/                      # LintRule SPI：12 条内置原子规则 + 声明式自定义规则 + Preset
│   ├── adapters/
│   │   ├── base.py                      # HarnessAdapter SPI、受管区块幂等合并 (EXPHUB:START/END) 与注册表
│   │   ├── codex.py                     # Codex 适配器（~/.codex/AGENTS.md + TOML MCP 配置）
│   │   └── antigravity.py               # Antigravity 适配器（~/.gemini/config/rules/ + skills/exphub/SKILL.md + JSON MCP 配置）
│   ├── web/
│   │   ├── service.py                   # 冷路径零模型加载业务服务（含启动离线对齐、RepoWatcher 生命周期与内部写基线重置）
│   │   ├── app.py                       # 轻量本地 Starlette HTTP API 路由（含 /api/heartbeat 推送外部变动状态）
│   │   └── static/index.html            # 离线零外部依赖 7 标签单页工作台 + 顶部非侵入式变动提示条 + 「⚙ 设置」抽屉
│   └── desktop/                         # Windows 原生桌面客户端（单实例探活、纯 Win32 ctypes 启动卡、.ico 与快捷方式生成）
├── tests/                               # pytest 单元测试（53 项，覆盖中文/空格路径、BOM/GBK/CRLF、多形态仓库与双轨自动监听）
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
握手阶段 `build_dynamic_instructions()` 从 SQLite 聚合有界长度的领域地图、`[Templates]` 复用模板列表及条件 `[Unclassified]` 待分类提示（归零时 0 Token 开销）；服务端监控 `config.toml` `mtime_ns` 实现跨进程配置热重载；全部工具配备标准 `ToolAnnotations`（只读工具标记 `read_only_hint=True` 消除只读沙箱审批摩擦）：
1. `search_experiences(query, category=None, tags=None, doc_kinds=None, include_all_kinds=False, top_k=5, harness=None)`：默认覆盖 `experience`、`template`、`unclassified`（RRF 权重 `1.0 / 0.99 / 0.90`），仅返回摘要卡片。
2. `get_experience_detail(entry_id, harness=None)`：按需展开单篇文档完整 Markdown 正文。
3. `list_documents(doc_kind=None, category=None, include_outline=True, limit=50)`：无需查询词直接列出指定类型文档（含标题、摘要、H1/H2 提纲与目录配置），专为待分类盘点与模板审计设计。
4. `classify_documents(items=None, remove_doc_ids=None, harness=None)`：校验唯一目录约束后，将打标结果原子持久化至 `<repo>/.exphub/classification.toml` 并即时刷入 SQLite（支持移除覆盖与清理失效条目）。
5. `get_entry_template(profile=None)`：返回符合当前风格与唯一目录约束的合规条目模板及生效规则清单。
6. `lint_experience_base(target_path=None, reindex_first=True, harness=None)`：自动增量重建后执行动态规则校验并返回结构化报告。
7. `record_feedback(entry_id, outcome, harness=None, note="")`：回写采纳、有帮助或待修订反馈。
8. `get_index_status()`：查看 `server_version`、索引计数、唯一目录/分类开关状态、未分类/失效清单数量与 Embedder 驻留状态。

### 3.3 SQLite 核心表结构（可随时重建、并发安全）
索引库默认存放在仓库外或 `.gitignore` 忽略目录中（如 `~/.exphub/index.db`），确保 Git 仓库零污染；SQLite 启用 `WAL` 模式、`busy_timeout = 5000` 与进程内 `RLock` 并发防护；当 `index.db` 缺失、为空或发生离线改动时，`sync_repository_if_dirty()` 会在冷路径毫秒级自动对齐元数据/FTS5/入向链接状态，热语义检索前再由 `sync_dirty_embeddings()` 按需增量补算脏向量：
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

### 3.5 可配置动态规则 Linter 引擎（`LintRule` SPI + 声明式配置）
与 `Embedder`、`HarnessAdapter` 构成对称的第三条扩展线：
- **12 条内置原子规则**：`broken-internal-link`、`broken-external-path`、`orphan-experience`、`missing-summary`、`missing-conditions`、`missing-source`、`missing-verification-status`、`lexical-duplicate`、`semantic-duplicate`、`canonical-root-structure`（`ROOT-1`：校验唯一目录 1 层嵌套上限与类型一致性）、`unclassified-documents`（`CLS-1`）、`stale-classification-entries`（`CLS-2`）；
- **可视化动态管控**：支持通过 `config.toml` 或桌面端「质量体检」页就地开关、调整 `severity`、切换 `generic` / `zh-k-rules` / `none` 预设，并支持 `[[lint.custom_rules]]` 声明式自定义规则。

### 3.6 原生桌面工作台、双轨自动同步与冷启动优化（`src/exphub/desktop/` & `src/exphub/web/` & `watcher.py`）
- **零终端启动与快速首帧**：直连原生基础 `pythonw.exe` + `.pyw` 引导，标准库探活单实例唤醒，采用「纯 Win32 `ctypes` 启动卡 + Uvicorn 服务 + WebView2 窗口」三路并行冷启动（冷导入提速 4.3×，59.5 ms 弹出首帧反馈）；
- **7 标签专业工作台**：`运行总览` / `经验检索` / `知识图谱`（原文件名节点、跨目录重名自动展完整相对路径、空列/无分类自适应隐藏）/ `文档分类`（按 `kind` 分组折叠行展示，开启分类且 `category` 种类 > 1 时自动嵌套二级分类折叠行，支持行内改类型、按组批量操作、恢复自动、失效清单清理、一键复制 Agent 分类提示词）/ `质量体检`（体检报告按 `ERROR`/`WARNING`/`INFO` 严重级别分组折叠展示、支持单级复制修复提示词与就地启停规则）/ `Agent 指令` / `接入与同步` + 右上角「⚙ 设置」滑出抽屉与首启「探测建议目录」接入向导；
- **零外部依赖双轨自动同步（Auto-Sync）**：基于纯标准库 `os.scandir` 生成毫秒级 `(mtime_ns, size)` 指纹快照（覆盖 `.md`、`classification.toml` 与 `guidance.toml`）：
  - **桌面端轨道**：启动先执行 `sync_repository_if_dirty()` 对齐关闭期间的离线移动/编辑，随后启动单线程防抖后台监听 `RepoWatcher`（`[watcher]` 配置项可在设置抽屉实时开关），检测到外部改动后仅走冷路径增量更新 SQLite（同步刷新入向内部链接有效性），并通过 `/api/heartbeat` 展示**非侵入式顶部提示条**（不强制打断当前编辑/多选状态；切 Tab 自动读取最新数据，内部 UI 写入通过 `reset_baseline()` 静默消噪）；
  - **MCP 端轨道**：不额外常驻后台线程，在 `ExpHubRuntime` 启动及 `search_experiences` / `list_documents` / `get_experience_detail` / `get_index_status` 调用前执行 ~1–2 ms 的 `ensure_fresh()` 冷路径脏检查，做到跨工具改文件后零手动 `reindex`。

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

### 4.3 三档可插拔策略与优雅降级
- 支持在 `config.toml` 或桌面端「⚙ 设置」抽屉一键切换 `none`（纯 FTS5）、`local`（本地 ONNX，\$0 费用、100% 离线）与 `api`（兼容 OpenAI Embedding API）；
- 当 `api` 模式断网/超时或 `local` 模式不可用时，自动无缝降级至 SQLite FTS5 并附带清晰提示，绝不阻塞编码 Agent 流程。

---

## 5. 分阶段迭代路线图（v0.1 → v0.4.4）

| 阶段 | 核心交付物 | 状态 |
|---|---|---|
| **v0.1 最小可用闭环** | `uv` 脚手架 + Markdown 增量索引 + `Embedder` 三档接口 + FTS5/向量 RRF 混合检索 + 基础 MCP Server（动态握手指令）+ CLI | ✅ 已完成 |
| **v0.2 质量保障与多 Harness 适配** | 动态规则 Linter（`LintRule` SPI + 声明式自定义规则 + 预设集）+ 模板引导 MCP + `CodexAdapter` & `AntigravityAdapter` | ✅ 已完成 |
| **v0.3 可观测闭环与原生桌面端** | 遥测统计引擎 + 本地离线 Web 看板 + 交互式知识图谱 + 零终端原生桌面客户端（Win32 启动卡、三路并行冷启动、快捷方式） | ✅ 已完成 |
| **v0.4 指令中心、通用分类与双轨自动同步（v0.4.0–v0.4.4）** | `guidance.toml` 个人指令中心 + `~/.gemini/config/` 官方路径对齐与双端盲测闭环 + `ToolAnnotations` + 桌面端可视化设置与 MCP 热重载 + 模板一等召回 + 缺失库自愈 + 唯一集中目录/辅助目录双模式、可选单层 `category`、`unclassified` + `classification.toml` + MCP `list_documents`/`classify_documents` + 「文档分类」工作台 + 6 类仓库集中测试 + 零外部依赖双轨自动监听（Auto-Sync）、懒加载增量脏向量、入向断链实时刷新与 CRLF 归一化 | ✅ 已完成 |

> 后续待办与可选扩展方向统一维护在 [待做事项与扩展方向清单](roadmap-backlog.md)。
