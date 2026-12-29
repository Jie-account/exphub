# ExpHub 系统架构设计与迭代路线图

本文记录截至 2026-12-29 的开发版。最新发布标签为 `v0.6.1`，开发版仍沿用包版本 `0.6.1`。发布后新增的忽略规则管理、目录同步、反向引用、草稿检查和维护指引组合已在本地实现，[验证范围见实验 8](../report/evaluation-log.md#maintenance-regression)。

[项目目录](#layout) · [经验维护](#maintenance-workflow) · [MCP 工具](#mcp-tools) · [配置与存储](#storage) · [模型与回退](#embedding-modes) · [历史版本](#versions)

## 1. 总体架构分层

ExpHub 是一个以 Python 3.11+ 实现的本地应用。MCP、CLI 与桌面端共用核心模块。仓库保存 Markdown 和随库配置，本机保存运行配置、可重建索引与独立的调用历史。

```mermaid
flowchart TD
    subgraph Harnesses["客户端 / Harness 生态"]
        Codex["Codex (AGENTS.md + MCP)"]
        AGY["Antigravity (rules/ + skills/ + MCP)"]
        Ext["未来新角色 / Harness (Claude Code / Cursor 等)"]
    end

    subgraph Entry["接入与交互层"]
        MCP["本地 MCP Server (MCP SDK v2, 动态握手指令 + 双配置 mtime 热重载 + streamable-http)"]
        CLI["CLI 命令行 (exphub init/reindex/search/lint/guidance/sync/stats/desktop)"]
        Desktop["原生桌面工作台 (pywebview/Edge + Win32 启动卡/系统托盘常驻 + Starlette 模块化 8-Tab UI)"]
    end

    subgraph Core["核心引擎层 (exphub.core)"]
        Parser["通用双轨解析器 (唯一目录 / Frontmatter / 清单 / 辅助目录 / 词法相对链接归约)"]
        Chunker["Chunker SPI (四级自适应 Markdown 混合分块 + WholeDoc 基线 + 上下文路径前缀)"]
        Indexer["批量事务增量索引器 (chunk_hash 块级增量复用 + 零额外成本均值池化)"]
        Embedder["可插拔 Embedder SPI (none / local ONNX / api)"]
        Search["混合检索引擎 (FTS5 覆盖索引 + 进程内 L2 归一化矩阵 Max-Sim + 分值加权 RRF)"]
        Linter["统一检查方式 Linter (LintRule SPI + 8 默认全关规则 + 声明式单文档规则 + 4 兼容规则)"]
        Workflow["维护指引与模板 (workflow / templates)"]
        Draft["草稿预检与经验查重 (draft / similarity)"]
        Catalog["目录快照与版本 (catalog)"]
        Guidance["个人指令中心 (guidance.toml) & HarnessAdapter SPI"]
        Telemetry["召回遥测与有效性反馈分析"]
    end

    subgraph Data["双层本地存储"]
        MD["项目级随库真相源: Git + Markdown + .exphub/{repo,guidance,classification,entry-template,workflow-hint}.*"]
        DB["本机 config.toml + SQLite WAL (索引、缓存版本与调用历史)"]
    end

    Codex & AGY & Ext <--> MCP
    Codex & AGY & Ext <--> CLI
    MCP & CLI & Desktop --> Core
    Core <--> MD
    Core <--> DB
```

---

<a id="layout"></a>

## 2. 项目目录结构

```text
exphub/
├── LICENSE                              # MIT 开源协议
├── pyproject.toml                       # uv 项目配置、可选 extras (dev/local/web/desktop) 与入口
├── .github/workflows/
│   ├── ci.yml                           # Windows + Ubuntu × Python 3.11/3.13 pytest、JS 语法和编辑器测试、演示库 CLI 冒烟
│   └── release.yml                      # 版本 Tag 触发自动打包 (.whl / sdist) 与 GitHub Release
├── examples/demo-repo/                  # 零隐私开箱演示经验库（四形态文档、模板、待分类草稿、质检缺陷样例与随仓配置）
├── src/exphub/
│   ├── cli/main.py                      # Typer CLI (init/reindex/search/show/lint/rules/template/guidance/sync/status/stats/ui/desktop/shortcut/serve-mcp)
│   ├── mcp/server.py                    # MCP SDK v2 Server（无状态目录同步 + 双配置热重载 + stdio/streamable-http）
│   ├── core/
│   │   ├── config.py                    # 固定两层配置模型（本机 config.toml + 可选 [retrieval] + 随库 .exphub/repo.toml）
│   │   ├── catalog.py                   # MCP 目录样本、稳定版本与快照缓存
│   │   ├── ignore.py                    # 统一忽略规则、相对路径校验和 Markdown 目录剪枝
│   │   ├── chunker.py                   # Chunker SPI：四级自适应 Markdown 混合分块器 + WholeDocChunker + Contextual Retrieval 前缀
│   │   ├── classification.py            # <repo>/.exphub/classification.toml 无侵入分类清单与失效路径检测
│   │   ├── guidance.py                  # <repo>/.exphub/guidance.toml 集中式个人指令与技能库
│   │   ├── parser.py                    # 多级优先级分类解析、BOM/GB18030+LF 规范化读取、POSIX 词法相对链接校验
│   │   ├── similarity.py                # 完整正文、标题摘要、章节及向量查重
│   │   ├── draft.py                     # 仓库相对路径与写入冲突检查、内存预检
│   │   ├── indexer.py                   # 单事务批量索引、chunk_hash 块级增量复用、均值池化兼容、doc_kinds 作用域脏向量补算
│   │   ├── watcher.py                   # 零外部依赖 os.scandir 指纹快照（含 repo.toml、entry-template.md 与 workflow-hint.md）与双轨自动同步
│   │   ├── store.py                     # SQLite WAL 存储（busy_timeout 前置 + synchronous=NORMAL + 覆盖索引 + chunk_embeddings + index_meta 版本）
│   │   ├── embedder/                    # Embedder SPI：none / local (ONNX 懒加载+闲置 TTL 卸载与矩阵缓存联动释放) / api (OpenAI 兼容)
│   │   ├── search.py                    # VectorIndexCache (零拷贝 BLAS Max-Sim) + 分值加权 RRF + 命中章节/片段透传 + 双检锁防惊群
│   │   ├── workflow.py                  # 维护入口、通用流程与个性化规则的模式标记
│   │   ├── templates.py                 # 汇总生效指引、正文模板及质检规则
│   │   ├── telemetry.py                 # 跨 Harness 遥测汇总、覆盖率、采纳率、P95 延迟与零命中条目识别
│   │   └── linter/                      # LintRule SPI：统一检查方式（kind）模型、8 条默认全关核心规则 + 4 条旧兼容规则
│   ├── adapters/
│   │   ├── base.py                      # HarnessAdapter SPI、受管区块幂等合并 (EXPHUB:START/END) 与注册表
│   │   ├── codex.py                     # Codex 适配器（~/.codex/AGENTS.md + TOML MCP 配置）
│   │   └── antigravity.py               # Antigravity 适配器（~/.gemini/config/rules/ + skills/exphub/SKILL.md + JSON MCP 配置）
│   ├── web/
│   │   ├── service.py                   # 桌面服务（模板与指引版本校验、忽略预览、规则保存、遥测清理、RepoWatcher）
│   │   ├── app.py                       # 轻量本地 Starlette HTTP API 与 /static 静态资源挂载
│   │   └── static/                      # 零构建模块化 8 标签桌面前端（精简 index.html + styles.css + 按职责拆分 js/*.js）
│   └── desktop/                         # 原生桌面客户端（launcher.py 单实例探活、splash.py 启动卡、tray.py 原生系统托盘，已做非 Windows 导入守护）
├── tests/                               # pytest 回归测试与 Node 模板编辑器测试
├── eval/                                # 规模扩容、五路消融、并发压测脚本、实测 JSON/MD 报告与零依赖 SVG 对比图
├── docs/                                # 工程与架构文档（本文件 + roadmap-backlog.md + assets/ 工作台实拍截图）
└── report/                              # SRTP 汇报、对比分析与阶段验证记录
```

---

## 3. 核心模块与可扩展性设计

<a id="adapters"></a>

### 3.1 客户端适配与个人指令

`HarnessAdapter` 根据客户端和作用域编译 `guidance.toml` 中的指令。启用 `include_builtin_workflow` 时，编译器附加召回与维护入口。

| 客户端 | 用户级目录 | 项目级目录 | 受管文件 | MCP 配置片段 |
|---|---|---|---|---|
| Codex | `~/.codex/` | 项目根目录 | `AGENTS.md` | TOML |
| Antigravity | `~/.gemini/config/` | 项目下的 `.agent/` | `rules/exphub-guidance.md` 保存匹配的常驻规则，`skills/exphub/SKILL.md` 保存按需执行的工作流 | JSON |

`exphub sync` 默认预览，加 `--apply` 写入受管文件并保留受管区块以外的内容。MCP 连接配置由命令输出，需手动合并到客户端。见[接入与升级](../README.md#connect)。

<a id="maintenance-workflow"></a>

#### 经验维护指引

各端共用 [`core/workflow.py`](../src/exphub/core/workflow.py) 的维护入口。桌面端分类和体检提示词补充任务上下文。Agent 在提议归档或执行维护前调用 `get_entry_template`，以当次返回的 `workflow_hint`、模板和启用规则为准。

| 要修改的内容 | 维护位置 | 何时生效 |
|---|---|---|
| 通用维护步骤及按目录生成的放置建议 | `core/workflow.py` 的 `get_builtin_workflow_hint` | 更新服务后由内置和组合模式采用 |
| 单个仓库的提案格式、审阅细则等 | 「经验模板 → 经验维护指引」或 `.exphub/workflow-hint.md` | 下次读取维护指引 |
| 经验正文结构、目录与质检规则 | `.exphub/entry-template.md`、`.exphub/repo.toml` | [模板模块](../src/exphub/core/templates.py)按当前配置汇总 |
| 客户端常驻偏好、归档触发条件与授权边界 | 「Agent 指令」或 `.exphub/guidance.toml` | 重新同步涉及的客户端及作用域 |

##### 仓库规则如何组合

| `workflow_hint_mode` | 仓库 `.exphub/workflow-hint.md` | 生效内容 |
|---|---|---|
| `builtin` | 文件缺失或正文为空 | 按当前目录配置生成的通用流程 |
| `extend` | 首行是 `<!-- exphub:workflow=extend -->`，下方有正文 | 通用流程加仓库个性化规则 |
| `replace` | 有正文且无组合标记 | 完整使用仓库正文，兼容已有文件 |

`workflow_hint_source` 仍为 `builtin` 或 `repo-custom`。客户端用 `workflow_hint_mode` 区分组合与完整覆盖。CLI 可通过 `exphub template` 核对生效结果。

##### 桌面端编辑与冲突处理

桌面端「经验模板 → 经验维护指引」分别展示通用流程、可编辑的仓库规则和已保存的生效指引。新建默认选择组合。保存接口 `POST /api/entry-template/workflow-hint` 接收 `workflow_hint` 原文与 `workflow_hint_mode`（`extend` 或 `replace`）。组合标记由服务端写入。旧客户端省略模式时，内置和覆盖模式沿用完整覆盖行为，组合模式返回 HTTP 409，避免把整份生效指引写回个性化规则。

桌面端 `GET /api/entry-template` 额外返回供编辑的 `custom_workflow_hint`。MCP 返回生效指引，不单独附加这份可编辑正文。模板与维护指引各有独立的 `template_etag` 和 `workflow_etag`，分别对应目标文件路径、是否存在、来源或模式、编辑正文。保存和恢复默认时，桌面端用 `If-Match` 传回对应版本。版本不符时服务端返回 HTTP 412 和最新快照 `current`，用户可采用磁盘内容，或保留草稿并在核对后再次保存。旧客户端未提供版本时没有该项冲突检查。

当前窗口按仓库暂存草稿，刷新视图、切换仓库再切回时可继续编辑。保存期间的新输入会保留，迟到的响应不会覆盖另一仓库正在编辑的内容。重新加载整个窗口或退出前需保存。

<a id="mcp-tools"></a>

### 3.2 渐进展开的 MCP 工具面（MCP SDK v2 · 10 个工具）
全部工具提供标准 `ToolAnnotations`，通过 `@catalog_tool` 注册并接受可选的 `catalog_version: str | None = None`。下列签名省略这一公共参数。

1. `search_experiences(query, category=None, tags=None, doc_kinds=None, include_all_kinds=False, top_k=5, harness=None)` 默认覆盖 `experience`、`template`、`unclassified`（RRF 权重 `1.0 / 0.99 / 0.90`），返回摘要卡片。`top_k` 限制在 1 到 20 之间。
2. `get_document_detail(doc_id, harness=None, include_backlinks=False, include_content=True, backlink_limit=20)` 默认返回全文，有有效出链时附带 `linked_documents`。开启反向查询后，`backlinks` 按来源文档去重，保留 `raw_targets` 中的原始链接写法，排除自引和未索引来源。`backlink_count` 表示来源总数，`backlinks_truncated` 表示是否截断。返回上限可设为 1 到 100，查询关系时可关闭正文。
3. `list_documents(doc_kind=None, category=None, include_outline=True, limit=50)` 按类型或分类列出标题、摘要、可选提纲和目录配置。`limit` 限制在 1 到 200 之间，比较 `returned` 和 `total_matched` 判断是否截断。
4. `classify_documents(items=None, remove_doc_ids=None, harness=None)` 校验唯一目录约束后，将打标结果原子持久化至 `<repo>/.exphub/classification.toml` 并即时刷入 SQLite（支持移除覆盖与清理失效条目）。
5. `get_entry_template()` 返回[当前经验维护指引](#maintenance-workflow)、正文模板、目录配置与已启用的质检规则。
6. `lint_experience_base(target_path=None, reindex_first=True, harness=None)` 默认先增量重建，再按启用规则返回错误、警告、提示和跳过项。
7. `record_feedback(entry_id, outcome, harness=None, note="")` 记录采纳、有帮助或待修订等反馈。
8. `get_index_status(*, include_catalog=False)` 查看服务版本、仓库配置、索引计数、分类开关、质检规则和向量模型状态，可强制附带目录。
9. `find_similar_experiences(title=None, summary=None, content=None, exclude_doc_id=None, top_k=5, allow_remote_embedding=False)` 至少提供标题、摘要或完整 Markdown 中的一项，与现有经验比较。修改时传入 `exclude_doc_id` 排除自身，默认展示 5 个候选，最多 20 个。
10. `validate_draft(target_path, content, operation="create", check_duplicates=True, allow_remote_embedding=False)` 在拟写入位置模拟创建或更新，返回预测分类、分类依据、规则报告和经验查重结果。

<a id="draft-checks"></a>

#### 草稿检查示例

以下伪代码展示维护工具的参数。`doc_id` 来自检索结果或 `linked_documents`，`markdown` 为拟更新的完整正文。示例省略公共目录版本参数。

```python
# 新提案先检查是否已有相近经验
find_similar_experiences(title="缓存同步", summary="按业务版本更新共享缓存")

# 修订已有经验时排除自身，改动引用目标前核对来源
find_similar_experiences(content=markdown, exclude_doc_id=doc_id)
get_document_detail(doc_id=doc_id, include_backlinks=True, include_content=False)
validate_draft(target_path=doc_id, content=markdown, operation="update")
```

`list_documents` 与反向引用查询目前均无分页。结果截断时可调高上限，超过上限的部分需结合仓库文件核对，尤其是改名、移动和合并前。

- 仅对 `experience` 正文查重。查重按规范化换行及 BOM 后的全文指纹、标题与摘要的词法重叠度、向量余弦相似度和章节正文比对。词法和语义阈值沿用仓库设置，默认分别为 0.65 和 0.85。结果建议包括全文相同 `exact_duplicate`、建议检查是否合并 `review_for_merge`、相关 `related` 和未发现明显匹配 `no_close_match`。超过 64 篇候选时，章节比对只处理全文检索召回或其他信号已命中的候选，实际比较数量见 `section_checked_count`。相似度用于人工判断。
- 预检先检查相对路径、忽略规则及创建或更新冲突，再按拟写入位置解析分类和链接，复用仓库启用的 Lint 规则及严重程度。`passed` 表示未发现错误，查重建议另外见 `similarity`。更新时用新正文、新出链和新草稿向量代替旧数据。设置 `check_duplicates=False` 可跳过查重。
- 两项工具均只在内存中处理草稿，不保存到 Markdown、索引、向量缓存或遥测。语义比较只使用与当前正文、模型匹配的已有向量。远程 API 模式默认跳过语义比较，经用户明确同意后可对本次调用设置 `allow_remote_embedding=True`。查看 `skipped_checks` 和 `skipped_rules` 了解检查范围。经审阅并写入后用 `lint_experience_base` 复检全库。外部路径由正式体检中启用的对应规则检查。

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
- SQLite 触发器仅在目录元数据变动时更新 `index_meta.catalog_revision`，供多个连接判断是否复用缓存。对外版本独立于该计数器。仅正文内容变动且目录字段不变时，目录版本保持不变。反馈、向量或 Lint 规则变动也不会单独触发版本更新。

<a id="storage"></a>

### 3.3 两层配置与 SQLite 存储

| 位置 | 保存内容 | 换机与恢复 |
|---|---|---|
| 本机 `~/.exphub/config.toml` | `repo_path`、`db_path`、`[embedder]`、`[watcher]`、可选 `[retrieval]` 等 | 在新机器上指定仓库、数据库和检索方式 |
| 仓库 `.exphub/` | `repo.toml` 管理目录、忽略和质检，`guidance.toml` 管理个人指令，`classification.toml` 记录分类，可选 `entry-template.md` 和 `workflow-hint.md` | 随 Git 同步。接入已有仓库时继承配置，平铺仓库按需生成 `repo.toml` |
| 本机 `index.db` | 文档、链接、词法及向量索引、缓存版本、调用和反馈记录 | 索引可从仓库重建。调用与反馈记录只保存在本机数据库中，需要保留历史时请一并备份 |

`EXPHUB_HOME` 可更改默认数据目录。`exphub init --config` 只指定本机配置文件，独立演示或多仓库场景还需用 `--db` 指定各自的数据库。`init` 保存设置时也可能更新仓库的 `.exphub/repo.toml`。见[独立演示副本](../examples/demo-repo/README.md)。

SQLite 连接使用 `busy_timeout = 5000`、WAL 与 `synchronous = NORMAL`，进程内使用 `RLock`。主要表按职责划分。

- `documents` 保存文档元数据、内容、哈希和时间戳，`links` 记录来源、原始目标、归一化路径与有效性，供出链、反向引用和断链检查使用。
- `documents_fts` 提供 FTS5 词法检索，`chunk_embeddings` 按模型和分块策略缓存向量，`embeddings` 存放均值池化得到的文档向量。
- `index_meta.vector_version` 控制向量矩阵缓存失效，`index_meta.catalog_revision` 控制目录快照刷新。写入 `telemetry_events` 不会触发这两类缓存失效。历史并发数据见 [WAL 压测](../eval/results/concurrency-wal-v060.md)。
- `telemetry_events` 保存时间戳、客户端、事件、查询词、文档、结果、备注与延迟。桌面端「运行总览」按北京时间显示近期调用记录，可按保留条数清理。

<a id="classification"></a>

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

<a id="lint-rules"></a>

### 3.5 统一检查方式 Linter 引擎

`LintRule` 与 `Chunker`、`Embedder`、`HarnessAdapter` 构成四组扩展接口。正式体检与[单篇草稿预检](#draft-checks)共用规则引擎，预检只报告与当前草稿有关的结果。

- **默认全关、精简 8 条核心检测项**（全部全中文说明，去除冗余规则编码与「内置/自定义」标签；0 条启用时顶部与体检页呈现中性灰「质检未启用」，绝不误导为绿标通过）：
  - **单文档字段规则（与自定义规则统一为 `required_field`）**：`missing-summary`、`missing-conditions`、`missing-source`（可自由修改检查方式、适用文档类型与字段/模式）；
  - **跨文档与结构引擎检查**：`broken-internal-link`、`canonical-root-structure`、`stale-classification-entries`、`lexical-duplicate`（可调阈值）、`semantic-duplicate`（可调阈值）；
  - **4 条旧兼容规则静默保留**：`broken-external-path`、`orphan-experience`、`missing-verification-status`、`unclassified-documents` 退出新库默认列表，但若旧仓库或个人 `repo.toml` 已显式配置，仍无缝加载、执行、编辑与删除；
- **全规则平等 CRUD**：桌面端通过同一新建/编辑弹窗按「检查方式（`kind`）」动态切换参数区（单文档正则/章节/字段 → 适用类型与模式；查重 → 相似度阈值；断链/目录/清单 → 无需额外参数），统一调用 `POST /api/rules/save` / `DELETE /api/rules` 直写 `<repo>/.exphub/repo.toml` 并自动热同步至 MCP。

<a id="desktop"></a>

### 3.6 桌面工作台与自动同步

- **Windows 启动与托盘**。`exphub-app` 和 `exphub desktop` 支持单实例唤醒。默认在关闭窗口后隐藏到托盘，可从托盘退出或用 `--no-tray` 禁用常驻。启动卡、服务和窗口并行启动，历史测量见[实验 4](../report/evaluation-log.md#desktop-startup)。
- **工作台**。前端使用静态 HTML、CSS 和 JavaScript 模块，启动无需打包。运行总览、经验检索与知识图谱提供检索和引用视图。文档分类和质量体检可生成带任务上下文的提示词，经验模板页管理[模板与维护指引](#maintenance-workflow)，Agent 指令和 MCP 接入页分别用于指令同步与连接配置。
- **设置和向导**。设置分为机器级和项目级，分别展示配置文件路径并可打开所在目录。首次接入时，向导优先读取仓库已有的 `.exphub/repo.toml`，新仓库可选择目录组织方式。
- **零外部依赖双轨自动同步（Auto-Sync）**：基于纯标准库 `os.scandir` 生成毫秒级 `(mtime_ns, size)` 指纹快照（覆盖 `.md`、`classification.toml`、`guidance.toml`、`repo.toml`、`entry-template.md` 与 `workflow-hint.md`）：
  - **桌面端轨道**：启动先执行 `sync_repository_if_dirty()` 对齐关闭期间的离线移动/编辑，随后启动单线程防抖后台监听 `RepoWatcher`（`[watcher]` 可实时开关），检测到外部改动后仅走冷路径增量更新 SQLite（同步刷新入向内部链接有效性），并通过 `/api/heartbeat` 展示**非侵入式顶部提示条**（内部 UI 写入通过 `reset_baseline()` 静默消噪）；
  - **MCP 端轨道**在初始化和工具调用时检查本机与仓库配置及文件指纹，按需增量同步索引。目录检测使用 `NoneEmbedder`，无需加载向量模型。主动要求重建的 Lint 工具沿用自身索引流程。

---

<a id="embedding-modes"></a>

## 4. 向量检索配置与资源管理

### 4.1 选择检索方式

`exphub init --mode` 与本机 `[embedder]` 下的 `mode` 支持三种模式。桌面端提供 `none` 和 `local` 两种选择。使用 `api` 时请通过本机配置管理模式。桌面设置会将 `api` 显示为 `none`，直接保存设置会切换到纯词法检索。

| 模式 | 运行条件 | 数据流向 |
|---|---|---|
| `none`（默认） | SQLite FTS5 | 本机词法检索，无需向量模型 |
| `local` | 安装 `local` 依赖，首次使用需准备或下载 ONNX 模型 | 模型就绪后可在本机离线推理 |
| `api` | 配置 `[embedder.api]` 中的 `base_url`、`model` 和 `api_key_env` | 建库补算和语义查询会将对应文本发送至配置的 OpenAI 兼容 `/embeddings` 服务。草稿另有[逐次授权开关](#draft-checks) |

`api_key_env` 默认为 `EXPHUB_EMBEDDING_API_KEY`，也支持回退读取 `OPENAI_API_KEY`。`[embedder]` 中的 `fallback_to_fts` 默认为 `true`，建库或检索遇到向量服务错误时允许回退到词法模式，关闭后相应错误会向调用方报告。

### 4.2 哪些操作会加载本地模型

- 自动扫描、目录同步、指令同步、正文展开和纯规则检查无需加载本地模型。
- 语义检索按需补算缺失或已过期的向量。`reindex`、默认先重建的 `lint` 和 `lint_experience_base` 在需要补算时也可能加载模型。
- 草稿语义比对会按需计算草稿向量，仅与已有的有效向量比较。查重结果中的 `skipped_checks` 说明未执行的检查。

### 4.3 闲置释放

`[embedder.local]` 中的 `idle_ttl_seconds` 默认 300 秒。空闲超过阈值后释放模型引用并触发垃圾回收，桌面端也能手动卸载。实际延迟与内存回收量取决于运行环境、模型和数据规模，历史样本见[内存生命周期实测](../eval/results/memory-lifecycle-local.md)。

---

<a id="versions"></a>

## 5. 版本演进

| 阶段 | 核心交付物 | 状态 |
|---|---|---|
| **v0.1 最小可用闭环** | `uv` 脚手架 + Markdown 增量索引 + `Embedder` 接口 + FTS5/向量 RRF 混合检索 + 基础 MCP Server（动态握手指令）+ CLI | ✅ 已完成 |
| **v0.2 质量保障与多 Harness 适配** | 动态规则 Linter（`LintRule` SPI + 声明式自定义规则）+ 模板引导 MCP + `CodexAdapter` & `AntigravityAdapter` | ✅ 已完成 |
| **v0.3 可观测闭环与原生桌面端** | 遥测统计引擎 + 本地离线 Web 看板 + 交互式知识图谱 + 零终端原生桌面客户端（Win32 启动卡、三路并行冷启动、快捷方式） | ✅ 已完成 |
| **v0.4 指令中心、通用分类与双轨自动同步（v0.4.0–v0.4.4）** | `guidance.toml` 个人指令中心 + `~/.gemini/config/` 官方路径对齐与双端盲测闭环 + `ToolAnnotations` + 桌面端可视化设置与 MCP 热重载 + 模板一等召回 + 缺失库自愈 + 唯一集中目录/辅助目录双模式、可选单层 `category`、`unclassified` + `classification.toml` + MCP `list_documents`/`classify_documents` + 「文档分类」工作台 + 6 类仓库集中测试 + 零外部依赖双轨自动监听（Auto-Sync）、懒加载增量脏向量、入向断链实时刷新、CRLF 归一化与折叠分组 UI | ✅ 已完成 |
| **v0.5 跨机配置解耦、统一规则与桌面端常驻（v0.5.0）** | 固定两层配置（本机 `config.toml` vs 按需随库 `<repo>/.exphub/repo.toml`）与双配置 `mtime` 热重载 + 换机拉取自动继承与 3 选 1 接入引导 + 退役 `schema_profile` 的中英兼容统一模板（支持 `entry-template.md` 覆盖）+ 精简 8 条默认全关检测项与按检查方式（`kind`）驱动的统一规则工作台 + 独立「经验模板」只读防误改页 + 单列默认折叠运行总览与按条数手动清理调用记录 + 零依赖 Win32 原生系统托盘后台常驻 | ✅ 已完成 |
| **v0.6 检索引擎深度升级、并发加固与开源工程化（v0.6.0）** | `Chunker` SPI + 四级自适应 Markdown 混合分块（短文直通 / 任意 `#`–`######` 标题栈 / 围栏免疫 / 无标题段落重叠 / 表格与代码结构保持）+ `chunk_embeddings` 块级 `chunk_hash` 增量复用 + 零成本均值池化兼容 + 进程内 L2 归一化 `VectorIndexCache`（零拷贝 BLAS Max-Sim，5,000 篇混合 P95 提速 **28.3×**、建库提速 **22.8×**）+ 模型无关分值加权 RRF（长尾纯向量 Top-1 **+40.0 pp**）+ `index_meta.vector_version` 精细并发缓存失效（16 并发多连接 WAL 吞吐 **17.4×**，32 并发 0 锁报错）+ 零构建前端模块拆分 + 零依赖 SVG 图表 + `examples/demo-repo` + MIT / 双平台 CI / Tag 自动发布 | ✅ 已完成 |
| **v0.6.1 渐进出链解析、图谱/指令折叠与稳定性打磨（v0.6.1）** | MCP 工具升级为 `get_document_detail(doc_id)` 并透出 SQLite 去重 `linked_documents`（含 `raw_targets` 精确映射与路径规范化）+ 桌面端阅读弹窗关联模板/文档一键跳转 + 知识图谱经验正文按分类默认折叠、跨类边聚合与重绘提示重置 + Agent 指令库默认折叠与全局浮动提示 + `_extract_summary` 跳过围栏代码块修复 + 遥测 `harness` 大小写归一化与旧库自愈 + Windows 基础 `pythonw.exe` 零终端引导与 `PATH` 回退解析（发布时 82 项回归测试通过） | ✅ 已发布 |
| **v0.6.1 之后的开发版** | 忽略规则预览与分类恢复、北京时间展示、[目录同步](#catalog-sync)、反向引用与[草稿预检](#draft-checks)、[统一维护指引和编辑冲突处理](#maintenance-workflow) | [本地已验证](../report/evaluation-log.md#maintenance-regression)，待发布 |

> 后续待办与可选扩展方向统一维护在 [待做事项与扩展方向清单](roadmap-backlog.md)。
