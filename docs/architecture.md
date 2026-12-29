# ExpHub 系统架构设计与迭代路线图

> **项目名**：`ExpHub`（CLI 命令：`exphub`；桌面入口：`exphub-app` / `exphub desktop`）  
> **当前版本**：`v0.6.1`  
> **定位**：面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎  
> **技术栈**：Python 3.11+（`uv` 管理）+ MCP SDK v2 (`MCPServer`) + SQLite（WAL + FTS5 覆盖索引 + `chunk_embeddings` 块级缓存 + 遥测）+ `fastembed` (ONNX) + `numpy` 零拷贝矩阵缓存 + Typer（CLI）+ Starlette/Uvicorn + `pywebview` 原生桌面工作台  
> **首期适配**：Codex、Antigravity（通过插件化 Adapter SPI 保持高可扩展性）  
> **创建日期**：2026-11-24 ｜ **最近同步**：2026-12-22（同步至 v0.6.1 正式发布：`get_document_detail` + `linked_documents` 精确出链解析、知识图谱分类默认折叠与边聚合、阅读弹窗关联跳转、指令库折叠、代码块摘要修复、遥测端标识规范化与 Windows 零终端引导修复）

---

## 1. 总体架构分层

系统采用**本地优先（Local-First）模块化单体架构 + 四大对称 SPI 插件层 + 固定两层配置模型**，严格遵循“**Git + Markdown 真相源（含随库 `.exphub/` 项目级配置）与本机运行配置/可重建 SQLite 缓存分离**”原则：

```mermaid
flowchart TD
    subgraph Harnesses["客户端 / Harness 生态"]
        Codex["Codex (AGENTS.md + MCP)"]
        AGY["Antigravity (rules/ + skills/ + MCP)"]
        Ext["未来新角色 / Harness (Claude Code / Cursor 等)"]
    end

    subgraph Entry["接入与交互层"]
        MCP["本地 MCP Server (MCP SDK v2, 8 Tools + 动态握手指令 + 双配置 mtime 热重载 + streamable-http)"]
        CLI["CLI 命令行 (exphub init/reindex/search/lint/guidance/sync/stats/desktop)"]
        Desktop["原生桌面工作台 (pywebview/Edge + Win32 启动卡/系统托盘常驻 + Starlette 模块化 8-Tab UI)"]
    end

    subgraph Core["核心引擎层 (exphub.core)"]
        Parser["通用双轨解析器 (唯一目录 / Frontmatter / 清单 / 辅助目录 / 词法相对链接归约)"]
        Chunker["Chunker SPI (四级自适应 Markdown 混合分块 + WholeDoc 基线 + 上下文路径前缀)"]
        Indexer["批量事务增量索引器 (chunk_hash 块级增量复用 + 零额外成本均值池化)"]
        Embedder["可插拔 Embedder SPI (none / local 懒加载+TTL卸载；预留 api 接口)"]
        Search["混合检索引擎 (FTS5 覆盖索引 + 进程内 L2 归一化矩阵 Max-Sim + 分值加权 RRF)"]
        Linter["统一检查方式 Linter (LintRule SPI + 8 默认全关规则 + 声明式单文档规则 + 4 兼容规则)"]
        Guidance["个人指令中心 (guidance.toml) & HarnessAdapter SPI"]
        Telemetry["召回遥测与有效性反馈分析"]
    end

    subgraph Data["双层本地存储"]
        MD["项目级随库真相源: Git + Markdown + .exphub/{repo,guidance,classification,entry-template,workflow-hint}.*"]
        DB["机器级运行态: config.toml + 可重建 SQLite WAL (FTS5 / chunk_embeddings / embeddings / index_meta / 遥测)"]
    end

    Codex & AGY & Ext <--> MCP
    Codex & AGY & Ext <--> CLI
    MCP & CLI & Desktop --> Core
    Core <--> MD
    Core <--> DB
```

---

## 2. 项目目录结构（v0.6.0 实际布局）

```text
exphub/
├── LICENSE                              # MIT 开源协议
├── pyproject.toml                       # uv 项目配置 (v0.6.0)、可选 extras (dev/local/web/desktop) 与入口
├── .github/workflows/
│   ├── ci.yml                           # Windows + Ubuntu × Python 3.11/3.13 自动测试、JS 语法校验与 demo-repo 冒烟
│   └── release.yml                      # 版本 Tag 触发自动打包 (.whl / sdist) 与 GitHub Release
├── examples/demo-repo/                  # 零隐私开箱演示经验库（四形态文档、模板、待分类草稿、质检缺陷样例与随仓配置）
├── src/exphub/
│   ├── cli/main.py                      # Typer CLI (init/reindex/search/show/lint/rules/template/guidance/sync/status/stats/ui/desktop/shortcut/serve-mcp)
│   ├── mcp/server.py                    # MCP SDK v2 Server（8 工具 + 无状态目录同步 + 双配置热重载 + stdio/streamable-http）
│   ├── core/
│   │   ├── config.py                    # 固定两层配置模型（本机 config.toml + 可选 [retrieval] + 随库 .exphub/repo.toml）
│   │   ├── ignore.py                    # 统一忽略规则、相对路径校验和 Markdown 目录剪枝
│   │   ├── chunker.py                   # Chunker SPI：四级自适应 Markdown 混合分块器 + WholeDocChunker + Contextual Retrieval 前缀
│   │   ├── classification.py            # <repo>/.exphub/classification.toml 无侵入分类清单与失效路径检测
│   │   ├── guidance.py                  # <repo>/.exphub/guidance.toml 集中式个人指令与技能库
│   │   ├── parser.py                    # 多级优先级分类解析、BOM/GB18030+LF 规范化读取、POSIX 词法相对链接校验
│   │   ├── indexer.py                   # 单事务批量索引、chunk_hash 块级增量复用、均值池化兼容、doc_kinds 作用域脏向量补算
│   │   ├── watcher.py                   # 零外部依赖 os.scandir 指纹快照（含 repo.toml、entry-template.md 与 workflow-hint.md）与双轨自动同步
│   │   ├── store.py                     # SQLite WAL 存储（busy_timeout 前置 + synchronous=NORMAL + 覆盖索引 + chunk_embeddings + index_meta.vector_version）
│   │   ├── embedder/                    # Embedder SPI：none / local (ONNX 懒加载+闲置 TTL 卸载与矩阵缓存联动释放) / api 扩展口
│   │   ├── search.py                    # VectorIndexCache (零拷贝 BLAS Max-Sim) + 分值加权 RRF + 命中章节/片段透传 + 双检锁防惊群
│   │   ├── templates.py                 # 中英兼容统一自然 Markdown 契约模板 + 可选 entry-template.md / workflow-hint.md 覆盖
│   │   ├── telemetry.py                 # 跨 Harness 遥测汇总、覆盖率、采纳率、P95 延迟与零命中条目识别
│   │   └── linter/                      # LintRule SPI：统一检查方式（kind）模型、8 条默认全关核心规则 + 4 条旧兼容规则
│   ├── adapters/
│   │   ├── base.py                      # HarnessAdapter SPI、受管区块幂等合并 (EXPHUB:START/END) 与注册表
│   │   ├── codex.py                     # Codex 适配器（~/.codex/AGENTS.md + TOML MCP 配置）
│   │   └── antigravity.py               # Antigravity 适配器（~/.gemini/config/rules/ + skills/exphub/SKILL.md + JSON MCP 配置）
│   ├── web/
│   │   ├── service.py                   # 冷路径零模型加载业务服务（含经验模板读写、统一规则保存、遥测清理、RepoWatcher 生命周期）
│   │   ├── app.py                       # 轻量本地 Starlette HTTP API 与 /static 静态资源挂载
│   │   └── static/                      # 零构建模块化 8 标签桌面前端（精简 index.html + styles.css + 按职责拆分 js/*.js）
│   └── desktop/                         # 原生桌面客户端（launcher.py 单实例探活、splash.py 启动卡、tray.py 原生系统托盘，已做非 Windows 导入守护）
├── tests/                               # pytest 单元测试（78+ 项，覆盖四形态分块、块级增量复用、并发 WAL、demo-repo 与全端契约）
├── eval/                                # 规模扩容、五路消融、并发压测脚本、实测 JSON/MD 报告与零依赖 SVG 对比图
├── docs/                                # 工程与架构文档（本文件 + roadmap-backlog.md + assets/ 工作台实拍截图）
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
全部工具提供标准 `ToolAnnotations`，通过 `@catalog_tool` 注册并接受可选的 `catalog_version: str | None = None`。下列签名省略这一公共参数。

1. `search_experiences(query, category=None, tags=None, doc_kinds=None, include_all_kinds=False, top_k=5, harness=None)`：默认覆盖 `experience`、`template`、`unclassified`（RRF 权重 `1.0 / 0.99 / 0.90`），仅返回摘要卡片。
2. `get_document_detail(doc_id, harness=None)`：按需展开任意已索引文档（经验正文、复用模板、元数据等）的完整 Markdown 正文，并在存在有效内部相对链接时自动附带已解析去重的 `linked_documents`（含 `doc_id`、`raw_targets`、`doc_kind`、`title`、`summary`），支持零路径心算精准下钻。
3. `list_documents(doc_kind=None, category=None, include_outline=True, limit=50)`：无需查询词直接列出指定类型文档（含标题、摘要、H1/H2 提纲与目录配置），专为待分类盘点与模板审计设计。
4. `classify_documents(items=None, remove_doc_ids=None, harness=None)`：校验唯一目录约束后，将打标结果原子持久化至 `<repo>/.exphub/classification.toml` 并即时刷入 SQLite（支持移除覆盖与清理失效条目）。
5. `get_entry_template()`：返回中英兼容统一自然 Markdown 模板、写入指引及当前已启用的质检规则清单（若存在 `<repo>/.exphub/entry-template.md` 或 `workflow-hint.md` 则优先返回仓库自定义覆盖）。
6. `lint_experience_base(target_path=None, reindex_first=True, harness=None)`：自动增量重建后执行动态规则校验并返回结构化报告（0 条启用时返回清晰空闲状态）。
7. `record_feedback(entry_id, outcome, harness=None, note="")`：回写采纳、有帮助或待修订反馈。
8. `get_index_status(include_catalog=False)` 查看服务版本、仓库配置、索引计数、分类开关、质检规则和向量模型状态，可强制附带目录。

<a id="catalog-sync"></a>

#### 目录同步协议

服务在 `initialize` 或 `server/discover` 时提供当前目录和版本。Agent 每次调用 ExpHub 工具时传入上下文中最新的 `catalog_version`。工具完成后，服务端将请求版本与此时的目录比较，在普通工具结果中返回最新 `catalog_version` 和 `catalog_changed`。修改分类的调用当次即可获得新目录。

| 请求 | `catalog_changed` | `catalog` |
|---|---|---|
| 版本一致 | `false` | 省略 |
| 已过期、未知、空值或省略版本 | `true` | 返回 |
| 版本一致且 `get_index_status(include_catalog=True)` | `false` | 返回 |

收到新快照后，Agent 用它替换旧目录并在后续调用中携带新版本。旧客户端省略版本时每次都能得到目录。服务端只缓存仓库快照，各会话独立携带版本，空闲时无需轮询。目录仅用于提示覆盖范围，相关任务仍应主动检索。

- `core/catalog.py` 对经验、模板及待分类文档的类型、仓库相对 POSIX 路径、分类和标题稳定排序，取 UTF-8 JSON 的 SHA-256 前 16 位十六进制字符。计算覆盖未展示的条目。相同内容在不同机器及重启后具有相同版本。
- 快照包含 `experience_count`、`template_count`、`unclassified_count`、`categories` 和 `templates`。分类按数量降序、同数按名称排序，标题按相对路径取样。每类最多 6 个示例、模板最多 8 个，目录限制在 4096 字符内，省略条目时以 `truncated` 提示。
- SQLite 触发器仅在目录元数据变动时更新 `index_meta.catalog_revision`，供多个连接判断是否复用缓存。对外版本独立于该计数器。修改正文、反馈、向量或 Lint 规则不会改变目录版本。

### 3.3 固定两层配置与可重建 SQLite 存储（跨机拉取即用）
系统彻底分离“随机器变化的运行配置”与“随经验库共享的项目级资产”，消除重复开关与跨机重配成本：
- **机器级配置（`~/.exphub/config.toml` 或 `--config` 指定路径，永不入库）**：仅存 `repo_path`、`db_path`、`embedder`、`watcher`；
- **项目级配置（`<repo>/.exphub/`，可随 Git 仓库同步）** 包括 `repo.toml`（目录组织方式、忽略规则、`meta_files`、`[lint]` 规则）、`guidance.toml`（个人指令库）、按需生成的 `classification.toml`（分类清单）及可选的 `entry-template.md` / `workflow-hint.md`。平铺仓库首次自定义忽略规则、目录或质检规则时创建 `repo.toml`。重新接入时继承已有配置。
- **可重建 SQLite 缓存（`index.db`）**：按严格顺序启用 `PRAGMA busy_timeout = 5000`、`PRAGMA journal_mode = WAL`、`PRAGMA synchronous = NORMAL` 与进程内 `RLock` 并发防护；采用精细表级版本号 `index_meta.vector_version` 驱动多连接/跨进程 `VectorIndexCache` O(1) 精准失效（彻底屏蔽遥测写入引发的伪失效风暴，16 并发多连接 WAL 吞吐提速 17.4×，32 并发 0 `database is locked`）：
  - `documents`：`id`, `rel_path`, `title`, `doc_kind`, `category`, `summary`, `conditions`, `source_line`, `verification_status`, `tags_json`, `content`, `content_hash`, `mtime`, `updated_at`（配 `idx_documents_id_kind_cat` 与 `idx_documents_kind_id_hash` 覆盖索引）
  - `documents_fts`：SQLite FTS5 虚拟表（中英双语 bigram + ASCII 子词分词，配置原生 `bm25(0.0, 4.0, 2.5, 1.5, 1.0)` `rank` 快速路径）
  - `chunk_embeddings`：`doc_id`, `chunk_index`, `provider`, `model_name`, `chunk_strategy`, `heading_path`, `snippet`, `dim`, `vector_blob`, `chunk_hash`, `doc_content_hash`, `updated_at`（支持策略共存与单节修改 `chunk_hash` 零重算复用）
  - `embeddings`：文档级 L2 归一化均值池化向量（由分块向量零额外推理派生，100% 兼容 `SemanticDuplicateRule`）
  - `index_meta`：持久化表级版本号（`vector_version`）
  - `links`：`source_doc_id`, `raw_target`, `target_kind`, `resolved_rel_path`, `is_valid`
  - `telemetry_events`：`id`, `timestamp`, `harness`, `event_type`, `query`, `doc_id`, `outcome`, `note`, `latency_ms`

### 3.4 通用 Markdown 兼容性与四态双轨分类体系
[忽略规则](../README.md#忽略规则)先于分类生效。全量索引、变动监听与 `POST /api/ignore/preview` 复用同一遍历器，命中目录规则时跳过整个子树。预览只读比较两组规则的实际文件集合，`POST /api/config` 保存后同步 SQLite。移出索引时一并清理全文索引和向量，恢复后按需补建向量。单篇分类更新也检查忽略规则，清理失效记录前检查磁盘上的原文件。

扫描范围内的文档按 **4 态文档模型**（`experience` / `template` / `meta` / `unclassified`）分类。系统支持两种目录语义。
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
- **8 标签专业工作台与模块化零构建前端** 包括 `运行总览` / `经验检索`（支持高亮透传分块命中的 `matched_heading` 与紧凑 `matched_snippet`）/ `知识图谱` / `文档分类` / `质量体检` / `经验模板`（四卡统一默认折叠，模板与写入指引均支持只读防误改/显式编辑并实时同步 MCP `get_entry_template`）/ `Agent 指令` / `MCP 接入`。前端采用零 npm/打包依赖的纯静态模块拆分（`index.html` + `styles.css` + `js/*.js`）。
  - **扁平两块式「⚙ 设置」抽屉**：去除折叠「高级选项」与冗余字段，清晰分为「**机器级配置**」与「**项目级配置**」两块，均展示当前配置文件路径并提供一键「**打开目录**」（`POST /api/config/open-folder`）；
  - **智能首次接入向导**：探测到仓库已自带 `.exphub/repo.toml` 时自动展示摘要并折叠跳过目录配置步，全新仓库提供直观的 3 选 1 目录组织模式；
- **零外部依赖双轨自动同步（Auto-Sync）**：基于纯标准库 `os.scandir` 生成毫秒级 `(mtime_ns, size)` 指纹快照（覆盖 `.md`、`classification.toml`、`guidance.toml`、`repo.toml`、`entry-template.md` 与 `workflow-hint.md`）：
  - **桌面端轨道**：启动先执行 `sync_repository_if_dirty()` 对齐关闭期间的离线移动/编辑，随后启动单线程防抖后台监听 `RepoWatcher`（`[watcher]` 可实时开关），检测到外部改动后仅走冷路径增量更新 SQLite（同步刷新入向内部链接有效性），并通过 `/api/heartbeat` 展示**非侵入式顶部提示条**（内部 UI 写入通过 `reset_baseline()` 静默消噪）；
  - **MCP 端轨道**在初始化和工具调用时检查本机与仓库配置及文件指纹，按需增量同步索引。目录检测使用 `NoneEmbedder`，无需加载向量模型。主动要求重建的 Lint 工具沿用自身索引流程。

---

## 4. `local` 模式资源生命周期与降级设计

针对个人开发机“无独立 GPU、不愿常驻高内存后台进程、重视离线与隐私”的约束，系统对本地离线 Embedding 模式（`local`）设计如下生命周期机制：

### 4.1 按需懒加载与增量脏向量解耦（Lazy Loading & Dirty-Only Sync）
- **冷路径零加载**：执行 `lint`、`sync`、`get_document_detail`、`list_documents`、`ui` / 桌面端看板查看以及**后台双轨自动文件监听（Auto-Sync）**时，**完全不初始化本地模型**（0 MB ONNX 驻留），内存开销与普通 Python 脚本无异。
- **热路径按需增量补算**：仅在发起语义 `search`（通过 `sync_dirty_embeddings()` 仅对缺失或 `content_hash` 过期的文档补算向量）或显式执行全量 `reindex` 时，才按需加载轻量 ONNX 模型（`fastembed` CPU 推理）。

### 4.2 闲置自动释放（Idle TTL Memory Reclamation）
- 为本地模型实例维护最近活跃时间戳 `last_used_at` 与可配置阈值 `idle_ttl_seconds`（默认 300 秒）：
  - 活跃窗口内复用已加载模型，保证温态检索延迟稳定在 **~8 ms**；
  - 超过闲置阈值无向量请求时，后台轻量定时器自动卸载模型引用并触发 `gc.collect()`，主动归还约 **67.2%** 增量工作集内存（同时支持在桌面端「⚙ 设置」中一键立即卸载）。

### 4.3 可插拔策略与优雅降级
- 桌面端与接入引导聚焦已完备落地的 **`none`（纯词法 FTS5）** 与 **`local`（本地 ONNX 混合检索，\$0 费用、100% 离线）** 两档一键切换（`Embedder` SPI 底层同时保留 OpenAI 兼容 `api` 扩展口）；
- 当 `local` 模式不可用时，自动无缝降级至 SQLite FTS5 并附带清晰提示，绝不阻塞编码 Agent 流程。

---

## 5. 分阶段迭代路线图（v0.1 → v0.6.1）

| 阶段 | 核心交付物 | 状态 |
|---|---|---|
| **v0.1 最小可用闭环** | `uv` 脚手架 + Markdown 增量索引 + `Embedder` 接口 + FTS5/向量 RRF 混合检索 + 基础 MCP Server（动态握手指令）+ CLI | ✅ 已完成 |
| **v0.2 质量保障与多 Harness 适配** | 动态规则 Linter（`LintRule` SPI + 声明式自定义规则）+ 模板引导 MCP + `CodexAdapter` & `AntigravityAdapter` | ✅ 已完成 |
| **v0.3 可观测闭环与原生桌面端** | 遥测统计引擎 + 本地离线 Web 看板 + 交互式知识图谱 + 零终端原生桌面客户端（Win32 启动卡、三路并行冷启动、快捷方式） | ✅ 已完成 |
| **v0.4 指令中心、通用分类与双轨自动同步（v0.4.0–v0.4.4）** | `guidance.toml` 个人指令中心 + `~/.gemini/config/` 官方路径对齐与双端盲测闭环 + `ToolAnnotations` + 桌面端可视化设置与 MCP 热重载 + 模板一等召回 + 缺失库自愈 + 唯一集中目录/辅助目录双模式、可选单层 `category`、`unclassified` + `classification.toml` + MCP `list_documents`/`classify_documents` + 「文档分类」工作台 + 6 类仓库集中测试 + 零外部依赖双轨自动监听（Auto-Sync）、懒加载增量脏向量、入向断链实时刷新、CRLF 归一化与折叠分组 UI | ✅ 已完成 |
| **v0.5 跨机配置解耦、统一规则与桌面端常驻（v0.5.0）** | 固定两层配置（本机 `config.toml` vs 按需随库 `<repo>/.exphub/repo.toml`）与双配置 `mtime` 热重载 + 换机拉取自动继承与 3 选 1 接入引导 + 退役 `schema_profile` 的中英兼容统一模板（支持 `entry-template.md` 覆盖）+ 精简 8 条默认全关检测项与按检查方式（`kind`）驱动的统一规则工作台 + 独立「经验模板」只读防误改页 + 单列默认折叠运行总览与按条数手动清理调用记录 + 零依赖 Win32 原生系统托盘后台常驻 | ✅ 已完成 |
| **v0.6 检索引擎深度升级、并发加固与开源工程化（v0.6.0）** | `Chunker` SPI + 四级自适应 Markdown 混合分块（短文直通 / 任意 `#`–`######` 标题栈 / 围栏免疫 / 无标题段落重叠 / 表格与代码结构保持）+ `chunk_embeddings` 块级 `chunk_hash` 增量复用 + 零成本均值池化兼容 + 进程内 L2 归一化 `VectorIndexCache`（零拷贝 BLAS Max-Sim，5,000 篇混合 P95 提速 **28.3×**、建库提速 **22.8×**）+ 模型无关分值加权 RRF（长尾纯向量 Top-1 **+40.0 pp**）+ `index_meta.vector_version` 精细并发缓存失效（16 并发多连接 WAL 吞吐 **17.4×**，32 并发 0 锁报错）+ 零构建前端模块拆分 + 零依赖 SVG 图表 + `examples/demo-repo` + MIT / 双平台 CI / Tag 自动发布 | ✅ 已完成 |
| **v0.6.1 渐进出链解析、图谱/指令折叠与稳定性打磨（v0.6.1）** | MCP 工具升级为 `get_document_detail(doc_id)` 并透出 SQLite 去重 `linked_documents`（含 `raw_targets` 精确映射与路径规范化）+ 桌面端阅读弹窗关联模板/文档一键跳转 + 知识图谱经验正文按分类默认折叠、跨类边聚合与重绘提示重置 + Agent 指令库默认折叠与全局浮动提示 + `_extract_summary` 跳过围栏代码块修复 + 遥测 `harness` 大小写归一化与旧库自愈 + Windows 基础 `pythonw.exe` 零终端引导与 `PATH` 回退解析（82 项全绿回归测试） | ✅ 已完成 |

> 后续待办与可选扩展方向统一维护在 [待做事项与扩展方向清单](roadmap-backlog.md)。
