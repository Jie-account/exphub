# ExpHub

[![CI](https://github.com/Jie-account/exphub/actions/workflows/ci.yml/badge.svg)](https://github.com/Jie-account/exphub/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP SDK v2](https://img.shields.io/badge/MCP-SDK%20v2-10B981)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-0F172A.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-v0.6.0-4F46E5)](pyproject.toml)

面向多编码智能体（Coding Harness）的**本地优先（Local-First）个人经验与引导生命周期管理引擎**。

以现有 **Git + Markdown 经验库**为单一真相源（零侵入、零数据锁死），通过四组对称 SPI 扩展架构、四级自适应 Markdown 混合分块检索、渐进展开 MCP Server 与原生桌面工作台，让 Codex、Antigravity 等不同 AI 编程助手在跨会话、跨项目协作中持续复用已验证的个人/团队工程经验。

---

## 核心亮点

- **渐进展开 MCP（`O(1)` 上下文开销）**：传统逐层读取嵌套 `README.md` 的上下文消耗随库规模线性增长；ExpHub 固定 2 轮调用（摘要卡片 + 按需展开命中全文），在 5,000 篇文档规模下节省 **85.9% ~ 92.8%** 上下文 Token。
- **四级自适应 Markdown 分块 + 分值加权混合检索**：不写死 `##` 标题层级，自动兼容短文档直通、任意 `#`–`######` 标题栈（免疫代码块内 `#` 注释）、无标题长文段落重叠打包与表格/代码结构保持；配合 `chunk_hash` 块级增量复用（改一节只重算一节）、进程内 L2 归一化 `numpy` 矩阵缓存（零拷贝 BLAS Max-Sim）与模型无关的分值加权 RRF，5,000 篇混合检索 P95 仅 **53.2 ms**（较 v0.5.0 提速 **28.3×**），长文档尾部纯向量 Top-1 召回提升 **+40.0 pp**。
- **冷路径 0 MB 驻留与按需内存回收**：目录监听、状态查询、质量体检与详情阅读等冷路径完全不加载 ONNX 模型；本地语义检索懒加载并内置闲置 TTL 自动卸载与矩阵缓存联动释放。
- **跨机即用两层配置 + 零命令行 8 标签桌面工作台**：解耦本机配置（`~/.exphub/config.toml`）与随仓便携配置（`<repo>/.exphub/{repo,guidance,classification}.toml`），内置双轨自动同步、动态规则 Linter 与原生系统托盘常驻客户端。

---

## 系统架构

```mermaid
flowchart TB
    subgraph SSOT["单一真相源 (Git + Markdown 经验库)"]
        MD["Markdown 经验正文 / 复用模板 / 待分类文档"]
        REPO_CFG[".exphub/repo.toml · guidance.toml · classification.toml"]
    end

    subgraph SPI["四组对称核心 SPI"]
        CHUNKER["Chunker SPI\n四级自适应 Markdown 混合分块 / WholeDoc"]
        EMBEDDER["Embedder SPI\nnone / local ONNX (闲置 TTL) / api"]
        LINTER["LintRule SPI\n8 项核心规则 + 统一检查方式表单"]
        ADAPTER["HarnessAdapter SPI\nCodexAdapter / AntigravityAdapter"]
    end

    subgraph ENGINE["本地索引与混合检索引擎 (可随时重建 SQLite WAL)"]
        FTS["SQLite FTS5 + 覆盖索引\n中英双语 Bigram + 原生 BM25 rank"]
        VEC["chunk_embeddings + embeddings\n块级 chunk_hash 增量复用 + 均值池化兼容"]
        CACHE["VectorIndexCache (进程内 L2 归一化矩阵)\n零拷贝 BLAS Max-Sim + vector_version 精细失效"]
        RRF["分值加权 RRF 融合器\nBM25 相对置信度 + 余弦置信度 + 命中章节透传"]
    end

    subgraph RUNTIME["多端运行时与交互层"]
        MCP["MCP Server (SDK v2)\n8 个渐进展开工具 + 动态握手地图"]
        UI["原生 8 标签桌面工作台\npywebview + Win32 托盘 + 双轨 Auto-Sync"]
        CLI["Typer CLI\ninit / reindex / search / lint / guidance / sync"]
    end

    MD --> CHUNKER
    MD --> FTS
    REPO_CFG --> LINTER
    REPO_CFG --> ADAPTER
    CHUNKER --> EMBEDDER --> VEC --> CACHE
    FTS --> RRF
    CACHE --> RRF
    RRF --> MCP
    RRF --> UI
    RRF --> CLI
    LINTER --> MCP
    LINTER --> UI
    ADAPTER --> UI
    ADAPTER --> CLI
```

---

## 工程基准实测（v0.5.0 → v0.6.0）

全部评测基于自包含零隐私合成语料（20 篇四形态探针文档 × 44 道题，含 12 道零/极低词面重叠口语难题）在本地 ONNX CPU（`BAAI/bge-small-zh-v1.5`）一键复现，完整报告见 [eval/results/scale-ablation-v060.md](eval/results/scale-ablation-v060.md)。

| 评估维度 | 指标 | v0.5.0 基线 | **v0.6.0 升级后** | 提升幅度 |
|---|---|---:|---:|---:|
| **建库吞吐** | 5,000 篇 FTS5 + 元数据全量建库 | 198.62 s | **8.71 s** | **22.8× 提速** |
| **千级检索延迟** | 1,000 篇混合检索 均值 / P95 | 311.6 / 352.8 ms | **21.2 / 26.1 ms** | **14.7× / 13.5× 提速** |
| **五千级检索延迟** | 5,000 篇混合检索 均值 / P95 | 1,316.5 / 1,506.5 ms | **39.5 / 53.2 ms** | **33.4× / 28.3× 提速** |
| **长 `##` 多章节** | 纯向量 Top-1 / Top-3 召回 | 36.4% / 45.5% | **72.7% / 72.7%** | **+36.3 pp (2.0×)** |
| **无标题纯自然段** | 纯向量 Top-1 / Top-3 召回 | 54.5% / 63.6% | **81.8% / 81.8%** | **+27.3 pp** |
| **长文档尾部 15 题** | 纯向量 Top-1 / Top-3 召回 | 46.7% / 53.3% | **86.7% / 93.3%** | **+40.0 pp** |
| **混合检索精度** | 原 32 题混合 RRF Top-1 / Top-3 / MRR | 78.1% / 84.4% / 0.847 | **100.0% / 100.0% / 1.000** | **+21.9 pp / +15.6 pp** |
| **上下文 Token 节省** | 5,000 篇 MCP vs 嵌套 README（最优/误判1次） | 87.9% / 93.8% | **85.9% / 92.8%**（含章节片段） | 近常量 `O(1)` |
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

## 1 分钟快速体验（内置零隐私演示库）

仓库自带开箱即用的 [examples/demo-repo/](examples/demo-repo/)（含四形态 Markdown 经验、复用模板、待分类文档与故意注入的质检缺陷样例）：

```bash
# 1. 克隆仓库并安装基础与开发依赖
git clone git@github.com:Jie-account/exphub.git
cd exphub
uv sync --extra dev

# （可选）按需安装原生桌面窗口与本地 ONNX 语义检索引擎
uv sync --extra desktop --extra local

# 2. 用内置演示经验库一键跑通全链路（纯 FTS5 零模型下载即可秒级运行）
uv run exphub init --repo examples/demo-repo --mode none
uv run exphub reindex
uv run exphub search "Redis 拓扑刷新"
uv run exphub lint
uv run exphub guidance list
uv run exphub status
```

### 接入你自己的 Git + Markdown 经验库

```bash
# 方式 A：零命令行启动 8 标签原生桌面工作台（首启自动探测目录结构，支持直接继承 .exphub/repo.toml）
uv run exphub desktop
uv run exphub shortcut                  # Windows 一键生成桌面与开始菜单快捷方式

# 方式 B：CLI 初始化并启用本地 ONNX 语义混合检索
uv run exphub init --repo /path/to/my-experience-repo --mode local
uv run exphub reindex
uv run exphub search "数据库连接池超时"

# 同步个人行为准则与 MCP 配置到 Codex / Antigravity（幂等标记块，不破坏手动内容）
uv run exphub guidance init
uv run exphub sync --harness all --scope user --apply

# 启动本地 MCP Server（支持 --default-harness 固化调用来源遥测）
uv run exphub serve-mcp --default-harness codex
```

---

## 核心模块与功能一览

1. **两层配置与可选 `[retrieval]` 调优**：
   - 机器级配置（`~/.exphub/config.toml`）：本机 `repo_path`、`db_path`、`[embedder]`、`[watcher]` 及可选 `[retrieval]`（`chunk_strategy = "markdown_hybrid" | "whole_doc"`、`max_chunk_chars`、`min_vector_similarity` 等）；
   - 项目级配置（`<repo>/.exphub/repo.toml`、`guidance.toml`、`classification.toml`、可选 `entry-template.md` 与 `workflow-hint.md`）：纯便携相对路径，随 Git 同步实现跨机即用。
2. **渐进展开 MCP Server（8 个高内聚工具）**：
   - 全部附带标准 `ToolAnnotations`（区分只读/幂等写/追加遥测），支持双配置文件 `mtime` 自动热重载，并在握手阶段动态注入领域地图：
     `search_experiences` · `get_experience_detail` · `list_documents` · `classify_documents` · `get_entry_template` · `lint_experience_base` · `record_feedback` · `get_index_status`。
3. **原生 8 标签桌面工作台（零构建模块化前端）**：
   - 基于 Starlette + `pywebview`（自动降级浏览器 App 模式）+ 纯 Win32 启动卡与系统托盘常驻，提供「运行总览 / 经验检索 / 知识图谱 / 文档分类 / 质量体检 / 经验模板 / Agent 指令 / MCP 接入」8 标签完整工作流；前端采用零 npm/打包依赖的 `index.html` + `styles.css` + 10 个独立 `js/*.js` 模块。

---

## 文档与评测导航

- **演示经验库**：[examples/demo-repo/README.md](examples/demo-repo/README.md)
- **工程架构与设计演进**：[docs/architecture.md](docs/architecture.md)
- **工程评测脚本与复现指南**：[eval/README.md](eval/README.md)
- **阶段 2 完整五路消融报告**：[eval/results/scale-ablation-v060.md](eval/results/scale-ablation-v060.md)
- **并发与 WAL 稳定性压测报告**：[eval/results/concurrency-wal-v060.md](eval/results/concurrency-wal-v060.md)
- **路线图与待做扩展**：[docs/roadmap-backlog.md](docs/roadmap-backlog.md)
- **SRTP 汇报与实测记录**：[report/README.md](report/README.md)

## License

本项目采用 [MIT License](LICENSE) 开源。
