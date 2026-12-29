# ExpHub

[![CI](https://github.com/Jie-account/exphub/actions/workflows/ci.yml/badge.svg)](https://github.com/Jie-account/exphub/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP SDK v2](https://img.shields.io/badge/MCP-SDK%20v2-10B981)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-0F172A.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-v0.6.1-4F46E5)](pyproject.toml)

ExpHub 让 Codex、Antigravity 等编程助手跨项目复用你的 Git + Markdown 经验库。经验正文、模板和仓库规则随 Git 管理，检索索引和调用记录保存在本机。

**[快速体验](#quick-start) · [接入与升级](#connect) · [经验维护指引](#经验维护指引) · [MCP 工具](docs/architecture.md#mcp-tools) · [开发版验证](report/evaluation-log.md#maintenance-regression)**

最近发布的是 [v0.6.1](https://github.com/Jie-account/exphub/releases/tag/v0.6.1)，已支持通过 `linked_documents` 展开相关文档。下文按本地开发版说明。部分功能尚未发布，克隆仓库后可按[升级检查](#connect)核对可用工具。开发版新增[目录同步](docs/architecture.md#catalog-sync)、反向引用、草稿查重与预检、维护指引组合和[忽略规则管理](#忽略规则)。

## 核心能力

- **按需阅读**。先检索摘要和命中章节，再按 `doc_id` 展开正文、关联模板或引用来源。MCP 在目录版本过期或缺失时随工具结果返回目录快照。
- **统一维护**。Agent 通过 `get_entry_template` 获取当前流程、正文模板和已启用的质检规则。桌面端可单独编辑仓库偏好，通用流程随 ExpHub 更新。
- **本地检索**。默认使用 SQLite FTS5。可选本地 ONNX 或兼容 OpenAI 的向量 API，按 Markdown 结构分块，复用未变分块的向量，再结合词法和向量排名返回结果。
- **多端协作**。桌面端管理文档分类、忽略规则、质量体检和个人指令，CLI 可预览并同步 Codex、Antigravity 的受管文件。

---

<a id="quick-start"></a>

## 快速体验

准备 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。以下命令首次运行时复制[演示库](examples/demo-repo/README.md)，用独立配置和数据库完成一次纯词法检索，无需下载模型。

```bash
git clone git@github.com:Jie-account/exphub.git
cd exphub
uv run python -c "import shutil; shutil.copytree('examples/demo-repo', '.exphub/demo/repo')"
uv run exphub init --repo .exphub/demo/repo --mode none --config .exphub/demo/config.toml --db .exphub/demo/index.db
uv run exphub reindex --config .exphub/demo/config.toml
uv run exphub search "Redis 拓扑刷新" --config .exphub/demo/config.toml
```

结果应包含 Redis 集群排障手册。再次体验时可从 `reindex` 开始。更多示例见[演示库的体检和维护检查](examples/demo-repo/README.md)。

<a id="connect"></a>

## 接入与升级

### 首次接入自己的经验库

在项目根目录选择一种启动方式。桌面端通过向导选择经验库，CLI 示例会写入默认本机配置，请将示例路径换成自己的仓库。

```bash
# Windows 桌面工作台，包含本地语义检索依赖
uv run --extra web --extra desktop --extra local exphub desktop

# 或在命令行初始化并检索
uv run exphub init --repo /path/to/my-experience-repo --mode none
uv run exphub reindex
uv run exphub search "数据库连接池超时"
```

Windows 可用 `uv run --extra web --extra desktop --extra local exphub shortcut` 创建桌面和开始菜单快捷方式。

CLI 使用本地语义检索时，在 `init` 中选择 `--mode local`，通过 `uv run --extra local exphub ...` 运行建库、检索等命令。首次使用需准备或下载模型。各模式的数据流向和回退行为见[向量检索配置](docs/architecture.md#embedding-modes)。

### 配置 Codex 和 Antigravity

```bash
# 首次建立个人指令库，已有 guidance.toml 时跳过
uv run exphub guidance init

# 先查看目标文件及内容，确认后写入用户级受管指令
uv run exphub sync --harness all --scope user
uv run exphub sync --harness all --scope user --apply
```

只使用一个客户端时，将 `all` 改为 `codex` 或 `antigravity`。项目级同步改用 `--scope project --project /path/to/project`。`--apply` 只写入受管指令，MCP 连接配置需将输出片段合并到对应客户端。仅查看片段可用 `uv run exphub sync --mcp-only`。客户端按配置启动 `serve-mcp`。

### 从 v0.6.1 升级到开发版

更新服务所用的源码或安装环境，重启 ExpHub 服务并重新连接 MCP。检查客户端是否能看到 `find_similar_experiences` 和 `validate_draft`。按原先使用的客户端和作用域各同步一次受管指令。已有自定义指引继续完整覆盖通用流程，可按[经验维护指引](#经验维护指引)切换为组合模式。

---

## 日常使用

| 要做的事 | 入口 |
|---|---|
| 查看仓库位置、数据库和模型状态 | `exphub status` 或「运行总览」。[两层配置与数据恢复](docs/architecture.md#storage) |
| 调整分块策略或相似度阈值 | 本机配置的 `[retrieval]`，支持 `chunk_strategy`、`max_chunk_chars`、`min_vector_similarity` 等，见[配置定义](src/exphub/core/config.py) |
| 查看当前目录和版本 | `get_index_status(include_catalog=True)`，后续工具调用携带 `catalog_version`。见[目录同步协议](docs/architecture.md#catalog-sync) |
| 核对谁引用了某篇文档 | 使用检索结果中的 `doc_id` 调用 `get_document_detail(doc_id=doc_id, include_backlinks=True, include_content=False)` |
| 归档、修订或整理待分类文档 | 先读取[当前维护指引](#经验维护指引)。查重、预检及远程授权见[草稿检查示例](docs/architecture.md#draft-checks) |

### 经验维护指引

在桌面端「经验模板 → 经验维护指引」查看当前生效内容。新建个性化规则默认使用组合模式，只需填写提案格式、审阅偏好或版本同步约定。旧版自定义文件继续完整覆盖通用流程。切换到组合模式时，先删去与通用流程重复的步骤。

模板和维护指引的未保存草稿按仓库暂存在当前窗口。刷新视图或切回原仓库可继续编辑。遇到外部修改，先对照磁盘内容，再选择保留草稿或使用磁盘版本。保留草稿后需再次点击保存。关闭或重新载入整个窗口前请保存草稿。

Agent 在提议归档或维护经验库前调用 `get_entry_template`，读取当次生效的 `workflow_hint`、正文模板和质检规则。也可用 `exphub template` 查看。修改维护指引后，下一次调用即生效。详见[维护指引的来源与模式](docs/architecture.md#maintenance-workflow)。

### 忽略规则

在「文档分类」中点击某行的「忽略」，选择该文件、所在目录或任意上级目录。勾选多篇后，可一次忽略所选文件。预览会列出将排除和恢复的路径，以及索引总数和待分类数量的变化。点击「应用规则」后生效。

在「设置 → 忽略规则」中可以添加、编辑、移除规则或恢复默认值。也可以从「文档分类 → 管理忽略规则」直接打开这份列表。规则保存在仓库的 `.exphub/repo.toml` 顶层，放在 `[lint]` 等表之前。

首次接入未配置的仓库时，默认忽略根目录的 `.agent/`，同时保留 `examples/project/.agent/` 等嵌套目录的扫描。Antigravity 指令同步照常写入文件。已有仓库沿用原配置，如需启用这条规则，可单独添加目录路径 `.agent/`。选择「恢复默认」会同时清空其他自定义规则。

| 字段 | 示例 | 匹配范围 |
|---|---|---|
| `ignored_dirs` | `[".git", ".exphub", ".obsidian", "node_modules", ".venv"]` | 任意层级的同名目录。示例为内置默认值 |
| `ignored_dir_paths` | `[".agent/"]` | 指定目录及其子目录。示例为内置默认值，设为 `[]` 可清空目录路径规则 |
| `ignored_files` | `["资料/临时 记录.md"]` | 仅指定的 Markdown 文件 |

路径相对于仓库根目录，使用 `/` 分隔并精确匹配。命中任一规则的文档会退出索引、图谱、统计和正文检查，原文件和手动分类记录保留。移除最后一条匹配规则后恢复扫描，分类沿用现有判定顺序。手动修改配置时，启用监听的桌面端会自动同步，也可运行 `exphub reindex`。

---

## 系统架构

```mermaid
flowchart TB
    subgraph SSOT["单一真相源 (Git + Markdown 经验库)"]
        MD["Markdown 经验正文 / 复用模板 / 待分类文档"]
        REPO_CFG[".exphub/ 仓库配置 · 个人指令 · 分类清单 · 模板与维护指引"]
    end

    subgraph SPI["四组对称核心 SPI"]
        CHUNKER["Chunker SPI<br/>四级自适应 Markdown 混合分块 / WholeDoc"]
        EMBEDDER["Embedder SPI<br/>none / local ONNX (闲置 TTL) / api"]
        LINTER["LintRule SPI<br/>8 项核心规则 + 统一检查方式表单"]
        ADAPTER["HarnessAdapter SPI<br/>CodexAdapter / AntigravityAdapter"]
    end

    subgraph ENGINE["本地索引与混合检索引擎 (SQLite WAL)"]
        FTS["SQLite FTS5 + 覆盖索引<br/>中英双语 Bigram + 原生 BM25 rank"]
        VEC["chunk_embeddings + embeddings<br/>块级 chunk_hash 增量复用 + 均值池化兼容"]
        CACHE["VectorIndexCache (进程内 L2 归一化矩阵)<br/>零拷贝 BLAS Max-Sim + vector_version 精细失效"]
        RRF["分值加权 RRF 融合器<br/>BM25 相对置信度 + 余弦置信度 + 命中章节透传"]
    end

    subgraph RUNTIME["多端运行时与交互层"]
        MCP["MCP Server (SDK v2)<br/>摘要和引用 · 目录同步 · 查重和草稿预检"]
        FLOW["维护指引与模板<br/>生效流程 · 正文模板 · 质检规则"]
        UI["原生 8 标签桌面工作台<br/>pywebview + Win32 托盘 + 双轨 Auto-Sync"]
        CLI["Typer CLI<br/>init / reindex / search / lint / guidance / sync"]
    end

    MD --> CHUNKER
    MD --> FTS
    REPO_CFG --> FLOW
    FLOW --> MCP & UI & CLI
    REPO_CFG --> LINTER
    REPO_CFG --> ADAPTER
    CHUNKER --> EMBEDDER --> VEC --> CACHE
    FTS --> RRF
    CACHE --> RRF
    RRF --> MCP
    RRF --> UI
    RRF --> CLI
    LINTER --> FLOW
    LINTER --> MCP & UI & CLI
    ADAPTER --> UI
    ADAPTER --> CLI
```

---

## 历史基准（v0.5.0 → v0.6.0）

下表保留当时的实测结果。分块消融使用合成语料中的 20 篇探针文档和 44 道题，向量模型为 `BAAI/bge-small-zh-v1.5`（ONNX CPU）。100 篇规模全部使用真实 ONNX 编码，更大规模的部分干扰文档使用模拟向量。详见[评测方法](eval/README.md)和[规模与消融报告](eval/results/scale-ablation-v060.md)。开发版的功能验证单独记录在[实验 8](report/evaluation-log.md#maintenance-regression)。

| 评估维度 | 指标 | v0.5.0 基线 | **v0.6.0 升级后** | 提升幅度 |
|---|---|---:|---:|---:|
| **建库吞吐** | 5,000 篇 FTS5 + 元数据全量建库 | 198.62 s | **8.71 s** | **22.8× 提速** |
| **千级检索延迟** | 1,000 篇混合检索 均值 / P95 | 311.6 / 352.8 ms | **21.2 / 26.1 ms** | **14.7× / 13.5× 提速** |
| **五千级检索延迟** | 5,000 篇混合检索 均值 / P95 | 1,316.5 / 1,506.5 ms | **39.5 / 53.2 ms** | **33.4× / 28.3× 提速** |
| **长 `##` 多章节** | 纯向量 Top-1 / Top-3 召回 | 36.4% / 45.5% | **72.7% / 72.7%** | **+36.3 pp (2.0×)** |
| **无标题纯自然段** | 纯向量 Top-1 / Top-3 召回 | 54.5% / 63.6% | **81.8% / 81.8%** | **+27.3 pp** |
| **长文档尾部 15 题** | 纯向量 Top-1 / Top-3 召回 | 46.7% / 53.3% | **86.7% / 93.3%** | **+40.0 pp** |
| **混合检索精度** | 原 32 题混合 RRF Top-1 / Top-3 / MRR | 78.1% / 84.4% / 0.847 | **100.0% / 100.0% / 1.000** | **+21.9 pp / +15.6 pp** |
| **上下文 Token 节省** | 5,000 篇 MCP vs 嵌套 README（最优/误判1次） | 87.9% / 93.8% | **85.9% / 92.8%**（含章节片段） | 固定返回规模下近似恒定 |
| **动态规则 Linter** | 6 类注入缺陷 召回率 / 精确率 / 耗时 | 100% / 100% / 1.59 ms | **100% / 100% / 1.61 ms** | 合规样本 0 误报 |
| **多连接 WAL 并发** | 16 / 32 独立连接混合读写 + 跨连接缓存失效 | 2.4 QPS / 6.95 s (伪失效) | **41.7 / 49.8 QPS · 0 锁错** | **17.4× 吞吐 · 100% 一致** |
| **MCP HTTP 并发** | `streamable-http` + 真实 ONNX（8/16/32 并发） | — | **560 / 560 请求 100% 成功** | 0 报错稳定服务 |

> 完整并发压测数据（含通过精细 `index_meta.vector_version` 解决遥测写入引发的 `PRAGMA data_version` 伪缓存失效风暴）见 [eval/results/concurrency-wal-v060.md](eval/results/concurrency-wal-v060.md)。

### 实测对比图表

![文档嵌套基线 vs ExpHub MCP 上下文 Token 开销](eval/results/charts/token-scaling.svg)

![检索引擎性能演进：v0.5.0 基线 vs v0.6.0 架构升级](eval/results/charts/latency-speedup.svg)

![多形态 Markdown 检索消融（四形态 + 长文档尾部）](eval/results/charts/chunk-ablation-by-style.svg)

---

## 原生桌面工作台实拍（基于 `examples/demo-repo`）

<details open>
<summary><strong>1. 经验检索：本地混合检索（温态 8.67 ms）与分块命中章节/片段透传</strong></summary>

![ExpHub 经验检索界面](docs/assets/ui-search.png)

</details>

<details>
<summary><strong>2. 知识图谱：四态文档与子目录分类关系可视化</strong></summary>

![ExpHub 知识图谱界面](docs/assets/ui-graph.png)

</details>

<details>
<summary><strong>3. 质量体检：静态缺陷定位与统一检查方式规则管理</strong></summary>

![ExpHub 质量体检界面](docs/assets/ui-lint.png)

</details>

---

## 文档与评测导航

- **演示经验库**：[examples/demo-repo/README.md](examples/demo-repo/README.md)
- **工程架构与设计演进**：[docs/architecture.md](docs/architecture.md)
- **工程评测脚本与复现指南**：[eval/README.md](eval/README.md)
- **v0.6.0 五路消融报告**：[eval/results/scale-ablation-v060.md](eval/results/scale-ablation-v060.md)
- **并发与 WAL 稳定性压测报告**：[eval/results/concurrency-wal-v060.md](eval/results/concurrency-wal-v060.md)
- **路线图与待做扩展**：[docs/roadmap-backlog.md](docs/roadmap-backlog.md)
- **SRTP 汇报与实测记录**：[report/README.md](report/README.md)

## License

本项目采用 [MIT License](LICENSE) 开源。
