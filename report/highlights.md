# SRTP 汇报亮点与答辩素材索引

> 本文件专门用于归集后续 PPT 汇报与答辩时值得重点展开的工程亮点、叙事角度与对应项目文档引用，避免在 `report/` 中重复维护工程正文。

---

## 核心汇报亮点清单

### 1. 真实痛点驱动与零侵入设计（Local-First）
- **讲什么**：从个人真实使用的文档嵌套型经验库（本地真实基线仓库）出发，剖析规模扩大与多 Harness 并行时的 4 大瓶颈；系统完全寄生在 Git + Markdown 之上，索引可随时重建，零数据锁死。
- **引用依据**：[基线与目标对比分析](baseline-vs-target.md)、[系统架构分层](../docs/architecture.md#1-总体架构分层)

### 2. 混合检索 + 渐进展开 MCP + 动态元数据握手注入（含真实 A/B 实证）
- **讲什么**：针对技术经验中“精确报错码/命令 + 模糊语义描述”并存的特点，采用 `SQLite FTS5 + Embedding 向量 + RRF 融合`（并将复用模板纳入一等默认召回与握手 `[Templates]` 概览，经 18 题查询集校验 0 回归）；MCP 仅暴露 8 个高内聚工具（全量声明标准 `ToolAnnotations` 与 `config.toml` `mtime` 热重载），默认返回摘要卡片、按需展开全文。针对首轮 Codex 纯盲测暴露的“静态 MCP 缺乏主动调用”问题，设计**受控长度的动态元数据 `instructions` 握手注入**，在零改动提示词与零 `AGENTS.md` 触发规则下，实测将盲测主动触发从 **0 次**提升至 **1 次 `search`（4.67 ms）→ 1 次精准 `detail_read` → 1 次主动 `feedback (adopted)`** 完整闭环。
- **引用依据**：[渐进展开的 MCP 工具面](../docs/architecture.md#32-渐进展开的-mcp-工具面mcp-sdk-v2--8-个高内聚工具)、[实验 1：Codex MCP 盲测主动性对照](evaluation-log.md#实验-1codex-mcp-挂载实测与调用主动性对照2026-11-25)

### 3. `local` 模式全生命周期资源管理（重点工程亮点）
- **讲什么**：针对个人开发机无独立 GPU、不希望 AI 辅助工具沦为后台内存黑洞的实际约束，展示一套完整的轻量化资源治理策略：
  1. **冷路径零加载**：规则同步、静态 Linter、正文展开、看板查看及**后台双轨自动文件监听（Auto-Sync）**均完全不触碰模型；
  2. **热路径按需懒加载与增量脏向量补算**：仅在发起语义检索或显式全量重建时按需加载轻量 ONNX 模型（且缺失/空 `index.db` 时支持毫秒级冷启动自愈，`sync_dirty_embeddings()` 仅对新增/改动文档增量补算向量）；
  3. **闲置 TTL 自动释放**：MCP/常驻会话空闲超阈值后主动卸载模型并触发 GC，归还 ~200–400 MB 内存（同时支持桌面端一键立即卸载）；
  4. **可插拔策略与优雅降级**：桌面端聚焦已落地的 `none`（纯词法）与 `local`（本地 ONNX）两档一键切换（底层保留 `api` 扩展口），缺模型或异常时自动降级 FTS5 保证流程不断。
- **配套实测结论**：同义跨措辞召回 Top-1 提升 +22.2 pp（总体 Top-3 达 **94.4%**），冷路径零模型开销（44.88 MiB），热加载峰值 204.46 MiB → 闲置自动回落至 **97.23 MiB**（释放 **67.2%** 增量工作集），温态单次查询均耗时 **7.77 ms**、卸载后重载仅 **493.71 ms**。
- **引用依据**：[`local` 模式资源生命周期与降级设计](../docs/architecture.md#4-local-模式资源生命周期与降级设计)、[召回对比摘要](../eval/results/retrieval-none-vs-local.md)、[内存生命周期实测摘要](../eval/results/memory-lifecycle-local.md)

### 4. 面向多 Harness 的高可扩展 Adapter 架构与双端真实闭环实证
- **讲什么**：通过 `HarnessAdapter` 统一抽象层解耦单一指令源（`guidance.toml`）与具体客户端载体：`CodexAdapter` 幂等编译为 `AGENTS.md`，`AntigravityAdapter` 按语义自动分流为 `rules/exphub-guidance.md`（常驻准则，严格隔离 Codex 专属规则）+ `skills/exphub/SKILL.md`（按需技能）。在 Codex 真实三组消融实验中发现并修复了只读 MCP 缺少标准 `ToolAnnotations(readOnlyHint=True)` 导致的审批拦截问题，实证「`ToolAnnotations` × 规则同步」协同可将盲测 Token 消耗降低 **42.4%**；随后在 Codex 与 Antigravity 双端同题盲测中均实现 `search (hybrid/local) → detail_read (1 篇) → feedback (adopted)` 完整闭环。
- **引用依据**：[`HarnessAdapter` 插件化扩展层与个人指令中心](../docs/architecture.md#31-harnessadapter-插件化扩展层与个人指令中心)、[实验 5：多 Harness 双端盲测与消融实测](evaluation-log.md#实验-5多-harnesscodex--antigravity同题双端盲测与-toolannotations--规则同步消融实测2026-11-26)

### 5. 统一检查方式 Linter 引擎与跨机即用两层配置（三大 SPI 扩展架构）
- **讲什么**：不把校验硬编码为固定规则（如 K1~K4），而是与 `Embedder`、`HarnessAdapter` 一起构成对称的三大 SPI 扩展架构——采用**固定两层配置模型**（本机 `config.toml` 与随库 `<repo>/.exphub/repo.toml` 解耦，换机拉取仓库即自动继承目录与质检规则，平铺仓库按需创建零侵入）；质检默认全关（避免零配置噪音），精简为 8 条核心检测项并静默兼容旧规则，彻底去除「内置/自定义」二分与冗余规则编码，全部通过「检查方式（`kind`）」驱动同一单页编辑/新建表单（并配合中英兼容统一模板与跨 Harness 遥测），形成“沉淀 → 校验 → 召回 → 反馈 → 修订”完整闭环。
- **引用依据**：[基线与目标对比分析](baseline-vs-target.md)、[固定两层配置与可重建存储](../docs/architecture.md#33-固定两层配置与可重建-sqlite-存储跨机拉取即用)、[统一检查方式 Linter 引擎](../docs/architecture.md#35-统一检查方式-linter-引擎lintrule-spi--按-kind-驱动单页管理)

### 6. 通用 Markdown 兼容、零侵入双轨分类与 Agent 协同打标闭环
- **讲什么**：不把系统绑定在某一个人的目录习惯上——创新性区分**唯一集中目录**（`experience_root`/`template_root`，配置后默认开启 1 层子目录 `category`、直属文件为 `root`、禁止目录外乱打标）与**辅助打标目录**（`*_dirs`，多路径自动打标且不开假分类）；未匹配文档显式落入 `unclassified`（首日低权重可搜且跳过误报），通过仓库内 `<repo>/.exphub/classification.toml` + MCP `list_documents`/`classify_documents` + 桌面端「文档分类」管理台形成零污染原 Markdown 的批量整理闭环；经 **6 类不同形态模拟仓库 + 9 项对抗性边界测试**验证，支持 Windows UTF-8 BOM / GBK / 含中文空格路径容错。
- **引用依据**：[通用 Markdown 兼容性与四态双轨分类体系](../docs/architecture.md#34-通用-markdown-兼容性与四态双轨分类体系)、[实验 6：多形态经验库通用接入与对抗性边界集中测试](evaluation-log.md#实验-6多形态经验库通用接入与对抗性边界集中测试2026-11-27v043)

### 7. Windows 桌面客户端零终端启动、59.5 ms 首帧与零依赖原生托盘常驻（真实系统工程排障案例）
- **讲什么**：展示面向个人真实日常使用的桌面端打磨过程——通过 PE 子系统检测、子进程探针与毫秒级导入拆解，定位并根治 `uv` Windows `pythonw` 跳板误拉控制台进程、`runpy` 预导入警告、Python 3.13 venv `init.tcl` 失效与串行导入 1.3s 卡顿四大底层问题；通过「直连原生 `pythonw.exe` + `.pyw` 引导 + 标准库探活 + 三路并行冷启动 + 纯 Win32 `ctypes` 启动卡」，将冷导入耗时压降 **4.3×**（1,297 ms → 296.7 ms），首帧视觉反馈缩短至 **59.5 ms**；进一步以纯 Win32 `ctypes`（`Shell_NotifyIconW` + `TrackPopupMenu`）零外部依赖实现原生系统托盘常驻，关闭窗口默认隐藏至任务栏托盘后台、左键或单实例唤起瞬时恢复、右键菜单真实退出，并兼顾 `TaskbarCreated` 自恢复、Windows 关机放行与无托盘环境自动降级。
- **引用依据**：[实验 4：Windows 桌面客户端零终端与启动提速工程优化](evaluation-log.md#实验-4windows-桌面客户端零终端与启动提速工程优化2026-11-26)、[系统架构文档 §3.6](../docs/architecture.md)

### 8. v0.6.0 规模扩容调优、四级自适应分块消融与 SQLite WAL 并发排障
- **讲什么**：面向 100→5,000 篇规模扩容与多进程并发场景，形成三大实证工程亮点：① **Profiling 驱动全链路提速**：定位 Windows `Path.resolve()` 占 74% 解析耗时并改用词法 POSIX 归约 + 批量事务写库，配合 FTS5 覆盖索引与零拷贝 L2 `numpy` 矩阵缓存（`(mat @ q)[idx]` 0.76 ms），将 5,000 篇建库从 198.62 s 压至 **8.71 s（22.8×）**、混合检索 P95 从 1,506.5 ms 压至 **53.2 ms（28.3×）**，MCP 固定 2 轮较嵌套 README 节省 **85.9%~92.8%** 上下文 Token；② **四级自适应 Markdown 分块与分值加权 RRF**：新增 `Chunker` SPI（短文直通 / 任意 `#` 标题栈并免疫代码块注释 / 无标题段落重叠 / 表格表头保持与 `chunk_hash` 块级增量复用），44 题五路消融将长文档尾部纯向量 Top-1 提升 **+40.0 pp（46.7%→86.7%）**，5,000 篇混合 Top-3 达 **97.7%**；③ **SQLite WAL 伪失效风暴根治**：压测定位遥测写触发库级 `PRAGMA data_version` 递增导致跨连接缓存反复清空，以单行 `index_meta.vector_version` 与 `busy_timeout` 前置将 16 并发吞吐从 2.4 QPS 提至 **41.7 QPS（17.4×）**，32 并发 0 锁错、100% 跨连接一致，560 次 `streamable-http` + 真实 ONNX 并发 100% 成功；全项目已通过双平台 4 矩阵 CI 并正式发布 `v0.6.0` GitHub Release。
- **引用依据**：[实验 7：v0.6.0 规模扩容、五路分块消融与并发压测](evaluation-log.md#实验-7v060-规模扩容五路分块消融与-sqlite-walmcp-并发压测2026-12-06)、[五路消融报告](../eval/results/scale-ablation-v060.md)、[WAL 并发报告](../eval/results/concurrency-wal-v060.md)
