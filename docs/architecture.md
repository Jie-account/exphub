# ExpHub 系统架构设计与迭代路线图

> **暂定项目名**：`ExpHub`（CLI 命令：`exphub`；后续可随时按偏好重命名）  
> **定位**：面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎  
> **技术栈**：Python 3.11+（`uv` 管理）+ FastMCP + SQLite（内置 FTS5 + 向量存储）+ Typer（CLI）+ FastAPI + 极简本地 Web 看板  
> **首期适配**：Codex、Antigravity（通过插件化 Adapter SPI 保持高可扩展性）  
> **创建日期**：2026-11-24

---

## 1. 总体架构分层

系统采用**本地优先（Local-First）模块化单体架构 + 插件化适配器层**，严格遵循“**Markdown 真相源与索引缓存分离**”原则：

```mermaid
flowchart TD
    subgraph Harnesses["客户端 / Harness 生态"]
        Codex["Codex"]
        AGY["Antigravity"]
        Ext["未来新角色 / Harness (Claude Code / Cursor 等)"]
    end

    subgraph Entry["接入与交互层"]
        MCP["本地 MCP Server (FastMCP: stdio / Streamable HTTP)"]
        CLI["CLI 命令行 (exphub reindex / search / lint / sync / ui)"]
        Web["轻量本地 Web 看板 (FastAPI + 极简前端，按需启动)"]
    end

    subgraph Core["核心引擎层 (exphub.core)"]
        Parser["Markdown 解析与增量同步器"]
        Embedder["可插拔 Embedder (none / local / api)"]
        Search["混合检索引擎 (SQLite FTS5 + 余弦相似度 + RRF)"]
        Linter["可配置动态规则 Linter (LintRule SPI + 声明式规则)"]
        AdapterMgr["Harness Adapter SPI 与规则编译器"]
        Telemetry["召回遥测与有效性反馈模块"]
    end

    subgraph Data["双层本地存储"]
        MD["真相源: Git + Markdown 经验库 (零侵入)"]
        DB["可重建缓存: SQLite index.db (索引 / 向量 / 遥测)"]
    end

    Codex & AGY & Ext <--> MCP
    Codex & AGY & Ext <--> CLI
    MCP & CLI & Web --> Core
    Core <--> MD
    Core <--> DB
```

---

## 2. 推荐项目目录结构

```text
srtp-project/
├── pyproject.toml                  # uv 项目配置、依赖与 exphub CLI 入口
├── src/exphub/
│   ├── cli/                        # Typer CLI 命令（init/reindex/search/lint/sync/serve/ui）
│   ├── mcp/                        # FastMCP 服务与渐进展开工具定义
│   ├── core/
│   │   ├── config.py               # 配置加载（config.toml，含 Windows UTF-8 路径规范化）
│   │   ├── parser.py               # Markdown 解析、元信息/标题/链接/哈希提取
│   │   ├── store.py                # SQLite 存储层（FTS5 + 向量 BLOB + 遥测表）
│   │   ├── embedder/
│   │   │   ├── base.py             # Embedder 抽象接口
│   │   │   ├── none_embedder.py    # 纯关键词降级模式
│   │   │   ├── local_embedder.py   # 本地 ONNX 轻量模型（按需加载 + 闲置自动释放）
│   │   │   └── api_embedder.py     # 兼容 OpenAI 协议的在线 Embedding API
│   │   ├── search.py               # FTS5 + 向量混合检索与 RRF 融合排序
│   │   ├── linter/                 # 动态规则 Linter（LintRule SPI / 内置原子规则 / 声明式配置 / Preset）
│   │   └── telemetry.py            # 召回日志与规则命中/采纳统计
│   ├── adapters/
│   │   ├── base.py                 # HarnessAdapter 抽象基类（SPI）与注册表
│   │   ├── codex.py                # Codex 适配器（AGENTS.md / MCP 配置 / 纠偏规则装配）
│   │   └── antigravity.py          # Antigravity 适配器（Skills / Rules / MCP 配置装配）
│   └── web/                        # 辅助本地 Web 看板（FastAPI 路由 + 轻量静态页面）
├── tests/                          # pytest 单元测试（强制覆盖 Windows 中文路径与边界场景）
├── eval/                           # 对比评测脚本与测试查询集（基线 vs 目标 / local vs api）
├── docs/                           # 项目工程文档（架构设计、接口规范、开发说明等）
└── report/                         # SRTP 汇报与答辩专属材料（对比分析、亮点索引、PPT 大纲）
```

---

## 3. 核心模块与可扩展性设计

### 3.1 `HarnessAdapter` 插件化扩展层（面向多角色扩展）
通过统一的策略/适配器接口解耦“经验/引导内容”与“具体客户端形态”，首期支持 Codex 与 Antigravity，后续引入新 Harness（如 Claude Code、Cursor 或自定义角色）无需修改核心引擎。

每个适配器实现统一的 `HarnessAdapter` 协议：
- `name: str`：适配器标识（如 `codex`、`antigravity`）。
- `detect(project_dir) -> bool`：检测目标环境或项目是否启用该 Harness。
- `compile_rules(guidance_items, project_context) -> list[GeneratedFile]`：
  - 将统一维护的个人引导规则（如针对 Codex 的“禁止过度防御性编程”、通用工程约束）按目标 Harness 的格式、路径与上下文长度预算编译为对应文件，并做幂等写入/Diff 预览。
- `generate_mcp_config(server_spec) -> dict`：生成该 Harness 可直接使用的本地 MCP 接入配置片段。
- `collect_signals(log_sources) -> list[UsageSignal]`（v0.3 扩展）：可选解析对应 Harness 的本地会话记录，用于统计引导遵守与命中情况。

### 3.2 渐进展开的 MCP 工具面
为控制上下文开销并契合经验库的“渐进展开”原则，MCP 层仅暴露 4 个高内聚工具：
1. `search_experiences(query, tags=None, env=None, top_k=5)`：返回轻量摘要卡片（条目 ID、相对路径、标题、核心认识、适用条件、匹配来源与得分），不直接倾倒全文。
2. `get_experience_detail(entry_id)`：按需读取完整 Markdown 正文与短案例。
3. `lint_experience_base(target_path=None)`：在 Agent 整理完经验后调用，按当前启用的动态规则集确定性返回违规清单与疑似重复条目。
4. `record_feedback(entry_id, harness, outcome, note="")`：记录经验被采纳、未生效或需修订的反馈。
5. `get_entry_template(profile=None)`（v0.2 新增）：按当前仓库风格返回合规条目模板与生效规则摘要，引导 Agent 生成符合契约的文档。

### 3.3 SQLite 核心表结构（可随时重建）
索引库默认存放在经验库之外或 `.gitignore` 忽略目录（如 `~/.exphub/index.db`），确保 Git 仓库零污染：
- `documents`：`id`, `rel_path`, `title`, `doc_kind`, `category`, `summary`, `conditions`, `source_line`, `verification_status`, `tags_json`, `content_hash`, `updated_at`
- `documents_fts`：SQLite FTS5 虚拟表（全文关键词检索，处理精确错误码、命令与专有名词）
- `embeddings`：`doc_id`, `provider`, `model_name`, `dim`, `vector_blob`, `updated_at`
- `links`：`source_doc_id`, `target_path`, `is_valid`（用于断链与孤儿文档检测）
- `telemetry_events`：`id`, `timestamp`, `harness`, `event_type`, `query`, `doc_id`, `outcome`, `latency_ms`

### 3.4 文档契约与通用 Markdown 兼容性机制（宽进 + 有规 + 可迁）
为避免系统绑定于单一中文个人目录结构、确保面向任意 Markdown 仓库和开源分发的通用性，系统采用三层渐进兼容机制：

1. **宽进（双轨解析 + 仓库布局自动探测）**：
   - **标准 Frontmatter 优先**：支持可选的轻量 YAML Frontmatter 字段（`title`、`kind`、`category`、`summary`、`conditions`、`source`、`status`、`tags`），显式声明可覆盖一切目录与语言约定；
   - **中英双语启发式兜底**：对无 Frontmatter 的自然写法 Markdown，解析器同时支持中英文常见章节（如 `适用条件` / `验证范围` / `Applicability` / `Conditions` / `Scope` / `References`）与来源行（`更新/来源`、`Updated/Source`）；
   - **仓库结构自动探测**：`exphub init` 自动探测仓库布局——识别到 `经验/` 时采用 `zh-natural` 风格；遇到通用英文或扁平 Markdown 仓库时自动回退至 `experience_dirs = ["."]` 与 `generic` 风格，确保普通 Markdown 文件夹零改动开箱即搜。
2. **有规（Schema 模板 + Linter 引导编码 Agent，v0.2 落地）**：
   - 通过 `HarnessAdapter` 规则与 MCP 模板工具向 Codex / Antigravity 暴露当前仓库的文档契约（支持 `generic` 标准 Frontmatter 风格与 `zh-natural` 干净自然写作风格）；
   - Agent 沉淀或整理条目后调用 `lint_experience_base` 进行确定性验收，形成“模板引导 → 编写 → 校验 → 修订”闭环。
3. **可迁（平滑规范化，不强迫改写旧文件）**：
   - 普通 Markdown 仓库先零改动接入检索；需要规范化时，由 Linter 输出结构化缺项清单（或机械性 Frontmatter 骨架预览 Diff），语义提炼部分交给用户当前的编码 Agent 完成，ExpHub 本身不引入重型 LLM。

### 3.5 可配置动态规则 Linter 引擎（`LintRule` SPI + 声明式配置）
不将校验逻辑硬编码为固定规则编号（如 `K1~K4`），而是抽象为与 `Embedder`、`HarnessAdapter` 同构的第三条扩展线：
- **内置原子规则库**：`broken-internal-link`、`orphan-experience`、`index-sync`、`missing-summary`、`missing-conditions`、`missing-source`、`missing-verification-status`、`semantic-duplicate` 等，全部支持通过配置独立开关、修改 `severity` 与调整阈值；
- **声明式动态增删规则**：用户可在 `config.toml` 或仓库级规则文件中通过 `[[lint.custom_rules]]` 动态添加/删除基于正则、必填章节或字段约束的自定义规则，并自定义分组/规则编码；
- **可选预设集（Preset）**：内置 `generic`（通用最小规则集）与 `zh-k-rules`（将 K2/K3/K4 语义映射到原子规则的预设组合），开箱即用且随时可被 `overrides` 覆盖或移除。

---

## 4. `local` 模式资源生命周期与降级设计

针对个人开发机“无独立 GPU、不愿常驻高内存后台进程、重视离线与隐私”的约束，系统对本地离线 Embedding 模式（`local`）设计如下生命周期机制：

### 4.1 按需懒加载（Lazy Loading）
- **冷路径零加载**：执行 `lint`（静态链接/索引校验）、`sync`（多 Harness 规则编译）、`get_experience_detail`（正文展开）、`ui`（查看统计看板）时，**完全不初始化本地模型**，内存开销与普通 Python 脚本无异。
- **热路径按需触发**：仅在真正需要计算新文本向量（`reindex` 中存在变更文件，或发起语义 `search`）时才按需加载轻量 ONNX 模型（如 `fastembed` CPU 推理）。

### 4.2 闲置自动释放（Idle TTL Memory Reclamation）
- 当以常驻/MCP 会话模式运行时，为本地模型实例维护最近活跃时间戳 `last_used_at` 与可配置阈值 `idle_ttl_seconds`（如默认 300 秒）：
  - 活跃窗口内复用已加载模型，保证多次检索延迟稳定在 **10~30ms**；
  - 超过闲置阈值无向量请求时，后台轻量定时器自动卸载模型引用并触发 `gc.collect()`，主动归还约 **200~400 MB 内存**给操作系统；
  - 短生命周期 CLI 命令执行完毕即退出，由 OS 立即回收全部内存。

### 4.3 三档可插拔策略与优雅降级
- **三档切换**：通过 `config.toml` 一键切换 `local`（本地轻量 ONNX，\$0 费用、100% 离线）、`api`（兼容 OpenAI Embedding API，0 本地模型占用、中英混合强）与 `none`（纯 SQLite FTS5）。
- **优雅降级（Graceful Degradation）**：当 `api` 模式断网/超时，或 `local` 模式首次尚未下载模型时，检索层自动无缝回退至 SQLite FTS5 关键词检索并给出轻量提示，不阻塞编码 Agent 正常流程。

---

## 5. 分阶段迭代路线图（MVP → 长期演进）

| 阶段 | 目标与交付物 | 验收标准（立刻可用） |
|---|---|---|
| **v0.1 最小可用闭环** | 项目脚手架（`uv`）+ Markdown 解析与 SQLite 增量索引 + `Embedder` 三档接口 + 混合检索 + 基础 MCP Server + CLI (`reindex` / `search`) | 能在 `E:\workspace\项目经验库` 上秒级建索引，Codex 与 Antigravity 可通过本地 MCP 渐进召回经验，并跑出第一版 `none` vs `local` vs `api` 对比数据 |
| **v0.2 质量保障与多 Harness 适配** | 可配置动态规则 Linter（`LintRule` SPI + 声明式规则增删 + `generic`/`zh-k-rules` Preset + 语义查重）+ 模板引导 MCP + `HarnessAdapter` (`CodexAdapter` & `AntigravityAdapter`) | Agent 整理经验后可按当前启用的动态规则集自动自检并拦截重复条目；支持自由增删规则；一键同步 Codex / Antigravity 规则与 MCP 配置 |
| **v0.3 可观测闭环与辅助看板** | 遥测日志收集 + 命中率/僵尸条目/反馈统计 + 轻量本地 Web 看板 + GitHub Release 打包发布脚本 | 能直观查看各 Harness 的经验命中与失效反馈；完成 `report/` 全部对比实测数据沉淀与答辩素材整理 |

> 后续待办与可选扩展方向统一维护在 [待做事项与扩展方向清单](roadmap-backlog.md)。
