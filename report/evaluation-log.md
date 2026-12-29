# ExpHub 阶段性实测与迭代实验日志

记录按实验发生时的代码、数据和环境保留。历史工具名、测试数量和性能数据均对应当时的版本。当前工具接口见[系统架构](../docs/architecture.md#mcp-tools)，开发版回归见[实验 8](#maintenance-regression)。

---

<a id="proactive-recall"></a>

## 实验 1：Codex MCP 挂载实测与调用主动性对照（2026-11-25）

### 1.1 实验背景与配置
- **被测版本**：ExpHub v0.1（`mode = none`，中英混合 FTS5，本地索引 `32` 篇文档 / `18` 条经验 + 1 条新增经验共 `19` 条经验）
- **被测客户端**：Codex 客户端（通过 `~/.codex/config.toml` 挂载本地 `stdio` MCP Server）
- **验证目标**：
  1. **主动性（Proactivity）**：在不点名 `exphub`、也不提示“查经验库”的盲测场景下，Agent 是否会主动调用 MCP？
  2. **渐进性披露（Progressive Disclosure）**：面对多候选命中时，Agent 是否先看摘要、只按需展开精准相关条目？
  3. **负样本克制（Anti-Hallucination）**：面对经验库中不存在的问题，Agent 是否看摘要即止损、零无效全文展开？

### 1.2 对照组 A（v0.1 基线：静态泛化 MCP `instructions`，无 `AGENTS.md` 触发规则）

基于 SQLite `telemetry_events` 实测记录（2026-11-25 11:49–11:58）：

| 测试场景 | 提示词特征 | `search` 次数与耗时 | `detail_read` 展开篇数 | 实际表现与结论 |
|---|---|---|---|---|
| **测试 1（纯盲测）** | Windows Gradle `checkDebugDuplicateClasses` + `AccessDeniedException` 报错（**不提工具、不提经验库**） | **0 次** | **0 篇** | ❌ **未触发 MCP**：直接联网检索 Gradle #31438，给出泛化排查步骤，错失个人经验库中已验证的 `Gradle 9.1.0 + AGP 9.0.1` 修复方案 |
| **测试 2（轻提示多候选）** | 询问规则与经验分工 + 多会话正文维护（提“结合现有经验记录”，**不点名工具**） | **2 次**（12.67 ms / 4.98 ms） | **3 篇**（精准命中） | ✅ **渐进披露优秀**：未绕路读硬盘 `README.md`，看完摘要后仅展开 3 篇高度相关条目，跳过了无关条目 |
| **测试 3（负样本边界）** | 询问 Redis Cluster 脑裂主从丢数据（库中无记录） | **3 次**（1.89 / 4.57 / 3.50 ms） | **0 篇** | ✅ **克制与抗幻觉优秀**：FTS5 OR 召回低相关摘要后即刻止损，零无效展开，如实告知无记录 |

### 1.3 暴露的两个真实工程问题
1. **缺乏元数据感知导致盲测主动性缺失**：v0.1 握手阶段发送给 Codex 的 MCP `instructions` 仅为一句泛化描述，Codex 在会话初始化时**不知道个人经验库覆盖了哪些领域与踩坑主题**，因此遇到普通报错时默认倾向于走通用知识或联网搜索。
2. **遥测 Harness 归属易退化**：在测试 3 中，由于 Codex 未显式传递工具参数 `harness`，遥测记录退回为默认值 `"mcp"`，影响后续按客户端维度统计分析。

### 1.4 分层解决方案（逐步消融验证）
- **改进阶段 1（纯 MCP 协议层优化，当前验证中）**：
  1. **动态元数据 `instructions` 注入**：`build_mcp_server()` 启动时自动从 SQLite 聚合当前经验库的轻量元数据概览（总条目数、各分类条目数及代表性标题/主题，按每类上限截断以控制 Token 占用），直接注入 MCP 握手 `instructions`，并明确在命中对应领域报错/工作流/方案设计前先调 `search_experiences`；
  2. **服务端默认归属固化**：为 `exphub serve-mcp` 增加 `--default-harness`（及 `EXPHUB_DEFAULT_HARNESS` 环境变量），保证省略参数时仍准确记录为 `codex` / `antigravity`。
- **改进阶段 2（Harness 规则层联动，v0.2 实施）**：
  - 若纯 MCP 动态元数据注入仍不足以达到稳定盲测触发，通过 v0.2 的 `CodexAdapter` / `AntigravityAdapter` 在用户级规则（如 `AGENTS.md`）中自动编译 2 行轻量路由规则，形成“**MCP 元数据感知 + Harness 规则习惯**”双保险。

### 1.5 对照组 B（改进阶段 1：动态元数据 `instructions` + `--default-harness codex` 实测结果）

基于 SQLite `telemetry_events`（id 19–21，2026-11-25 12:11，**未改动盲测提示词、未向 `AGENTS.md` 添加任何额外触发规则**）：

| 测试场景 | 改进配置 | `search` 次数与耗时 | `detail_read` 展开篇数 | `feedback` 反馈 | 归属字段 (`harness`) | 实际表现与结论 |
|---|---|---|---|---|---|---|
| **测试 1 复测（同题纯盲测）** | 动态元数据 `instructions` + `--default-harness codex` | **1 次**（**4.67 ms**，Top-1 精准命中） | **1 篇**（仅展开命中条目） | **1 次主动回写**（`adopted` + 中文采纳理由） | 全程 `codex`（3/3） | ✅ **完全达成闭环**：仅凭握手阶段动态元数据注入即实现纯盲测 0→100% 主动触发，精准给出 `Gradle 9.1.0 + AGP 9.0.1 + JDK 17` 已验证方案与原文链接，并主动完成反馈回写 |

### 1.6 阶段性结论与工程启示
1. **元数据感知是 MCP 主动性的关键杠杆**：将受控长度的经验库元数据概览（分类、计数、代表性标题）动态注入 MCP 握手 `instructions`，可在**不污染 `AGENTS.md`、不增加额外探查轮次**的前提下，显著提升编码 Agent 在纯盲测场景下的主动召回率与反馈闭环完整度。
2. **后续扩展边界**：当经验库规模扩大至数百条、代表性标题被截断（`max_titles_per_category` 生效）时，仍保留 v0.2 `CodexAdapter` / `AntigravityAdapter` 的极简规则层作为补充保障。

---

<a id="lint-demo"></a>

## 实验 2：Codex v0.2 模板引导与动态规则 Linter 整理闭环实测（2026-11-25）

### 2.1 实验目标与配置
- **被测版本**：ExpHub v0.2（`lint.preset = zh-k-rules`，`mode = none`，新增 `get_entry_template` 与 `lint_experience_base` 两个 MCP 工具，总计 6 个工具）
- **验证目标**：验证编码 Agent 在日常维护经验库时，能否稳定跑通「**体检发现缺项 → 拉取仓库模板与生效规则 → 依据事实修订正文 → 自动增量重索引并 Lint 验收清零**」的确定性闭环。

### 2.2 实测结果（基于 SQLite `telemetry_events` id 22–23、25）

| 阶段 | 触发动作 | 遥测耗时与归属 | 实测结果 |
|---|---|---|---|
| **实测 A（只读体检 + 模板查询）** | Codex 调用 `search_experiences`、`lint_experience_base`、`get_entry_template` | `search` 14.66 ms、`lint` **7.62 ms**（全程 `codex`） | 精准检出 `0 errors, 1 warning (K2-COND), 4 info (K2-STAT)`；准确返回 `zh-natural` 模板与当前生效规则清单 |
| **反哺修复（实测 A 驱动的 2 处工程优化）** | 1) 修复 `parser.py` 不再把 `原文与验证依据` 链接列表误抓为适用条件；2) 新增可选原子规则 `broken-external-path` (`K2-EXT`) | 全量 `reindex` 507.94 ms、`lint` **6.59 ms**（24 项单测全过） | `Gradle` 条目准确提取正文适用边界；库外失效绝对路径（示例外部工作区路径）自动被 `K2-EXT` 检出 |
| **实测 B（按规范补全 + 自动验收闭环）** | Codex 补全 `PowerShell修改注册表时怎样保留已有配置.md` 适用条件与验证范围，随后自动调用 `lint_experience_base` | `lint` **5.49 ms**（`codex`，含增量重索引） | 全库 32 篇文档校验通过：**`0 errors, 0 warnings`**，原 `K2-COND` 警告与 `K2-STAT` 提示均消除，未编造未验证事实 |

---

<a id="embedding-results"></a>

## 实验 3：`none (纯 FTS5)` vs `local (ONNX 混合检索)` 召回与内存生命周期实测（2026-11-25）

> 本实验的查询集、复现脚本、逐题命中明细及内存原始采样点均作为**工程数据**独立拆分存放在 [`eval/`](../eval/README.md)，本处仅保留核心结论引用。

- **检索召回与延迟对比**（详见 [retrieval-none-vs-local.md](../eval/results/retrieval-none-vs-local.md) / [原始 JSON](../eval/results/retrieval-none-vs-local.json)，基于 18 题三类查询集 [zh-experience-queries.json](../eval/queries/zh-experience-queries.json)）：
  - 总体指标：`local`（`BAAI/bge-small-zh-v1.5` ONNX + FTS5 RRF）相较 `none`（纯 FTS5），**Top-1 由 72.2% 提升至 83.3%（+11.1 pp）**，**Top-3 由 77.8% 提升至 94.4%（+16.6 pp）**，**MRR@5 由 0.789 提升至 0.880**；
  - 关键分组收益：`exact_lexical` 保持双 100%，`paraphrase_semantic`（同义跨措辞）Top-1 由 55.6% 跃升至 **77.8%**（Top-3 由 66.7% 升至 **88.9%**），`cross_lingual`（英文查中文）Top-3 由 66.7% 升至 **100.0%**。
- **`local` 模式资源生命周期与闲置内存释放**（详见 [memory-lifecycle-local.md](../eval/results/memory-lifecycle-local.md) / [原始 JSON](../eval/results/memory-lifecycle-local.json)）：
  - **冷路径零加载**：实例化 Embedder 并运行 `lint`/`status` 后 `is_loaded = False`，WorkingSet RSS 仅 `44.88 MiB`（较基线 `+3.14 MiB`）；
  - **热加载与温查询**：首次懒加载峰值 RSS `204.46 MiB`（`+159.58 MiB`），温态单次 CPU 向量查询均值 **`7.77 ms`**；
  - **闲置 TTL 自动卸载**：超过 `idle_ttl_seconds` 自动卸载并 GC，RSS 回落至 **`97.23 MiB`**（主动释放 **`107.23 MiB` / 67.2%** 增量工作集），后续再查可在 **`493.71 ms`** 内透明重载。

---

<a id="desktop-startup"></a>

## 实验 4：Windows 桌面客户端零终端与启动提速工程优化（2026-11-26）

### 4.1 真实使用痛点
1. **仍经过终端弹窗**：点击桌面/开始菜单/任务栏快捷方式时仍会弹出控制台终端窗口，且终端输出 `<frozen runpy>:128: RuntimeWarning: 'exphub.desktop.launcher' found in sys.modules...` 警告；
2. **冷启动体感偏慢且缺乏反馈**：点击快捷方式后约 **3.5–4.5 秒** 内无任何界面响应，用户难以判断程序是否已触发启动。

### 4.2 实测根因定位（4 项底层问题）
通过 PE 子系统头解析、子进程探针与模块级耗时拆解，逐一锁定真实根因：
1. **`uv 0.8.14` Windows `pythonw.exe` 跳板缺陷**：虽然 `.venv\Scripts\pythonw.exe` 自身为 GUI 子系统（`PE subsystem=2`），但实测其拉起的底层进程 `sys._base_executable` 实际指向 **`Python313\python.exe`（控制台子系统）**，导致点击快捷方式必然弹出黑窗；
2. **`runpy` 模块预导入冲突**：`desktop/__init__.py` 急切导入 `exphub.desktop.launcher`，以 `-m exphub.desktop.launcher` 执行时触发标准库 `RuntimeWarning`；
3. **串行重依赖导入拖慢冷启动**：启动器顶层串行导入耗时合计 **1,297.2 ms**（其中仅用于单实例 `/api/health` 探测的 `import httpx` 就占 **469.5 ms**，`import exphub.web` 占 **399.2 ms**），随后再串行等待 Uvicorn 就绪并初始化 `pywebview` / .NET CLR / WebView2；
4. **Python 3.13 venv 下 `tkinter` 路径缺陷**：初版基于 `tkinter` 的启动卡在当前 venv 报 `_tkinter.TclError: Can't find a usable init.tcl` 而被异常捕获静默跳过（且 `import tkinter` 本身需 384.7 ms）。

### 4.3 优化方案与排障过程
1. **彻底零终端启动（绕开 `uv` 跳板）**：快捷方式直接指向原生基础 CPython `Python313\pythonw.exe`（`PE subsystem=2`）+ 自动生成的轻量 `.exphub\launch_desktop.pyw` 挂载 `.venv/Lib/site-packages`；同步将桌面、开始菜单与已固定任务栏（`User Pinned\TaskBar`）三处快捷方式一并刷新；
2. **彻底消除 `RuntimeWarning`**：将 `desktop/__init__.py` 改为 PEP 562 懒导出并新增 `desktop/__main__.py`；
3. **三路并行冷启动 + 砍掉重依赖**：启动器顶层仅保留标准库，用 `urllib.request` 替代 `httpx`；将「启动卡线程 + 后台 Uvicorn/Web 线程 + 主线程 WebView2 初始化」三路并行，二次点击唤醒已有实例仅走标准库快路径；
4. **纯 Win32 原生启动卡（`ctypes` + `user32`/`gdi32`）**：放弃 `tkinter`，改用纯 Win32 `CreateWindowExW` 绘制居中暗色无边框启动卡；实测排查并补齐 64 位 Windows `HINSTANCE` 等指针 `argtypes` 签名（修复 `OverflowError`）后，零外部依赖稳定弹出原生窗口。

### 4.4 优化前后量化对比

| 指标 | 优化前（v0.3.1） | 优化后（v0.3.2） | 改善效果 |
|---|---|---|---|
| **终端黑窗弹窗** | 每次点击均弹终端（`uv` 跳板拉起 `python.exe`） | **0 弹窗**（直连原生 `pythonw.exe` GUI 子系统） | 彻底消除 |
| **`runpy` RuntimeWarning** | 每次启动输出警告 | **0 警告**（`rc=0, stderr=''`，单测回归锁定） | 彻底消除 |
| **启动器冷导入耗时** | **1,297.2 ms**（串行加载 `httpx`/`uvicorn`/`web`） | **296.7 ms**（仅标准库顶层导入） | **提速 4.3×（省 ~1,000 ms）** |
| **首帧视觉反馈耗时** | 约 **3,500–4,500 ms** 无响应白等 | **59.5 ms** 弹出原生 Win32 启动卡（`hwnd` 实测） | **点击即见反馈** |
| **启动架构** | 串行：导入 → Uvicorn → WebView2 | **三路并行**：Win32 启动卡 + Uvicorn + WebView2 | 缩短真实开窗等待 |
| **测试覆盖** | 32 passed | **34 passed**（新增零警告与启动卡回归测试） | 全部通过 |

---

<a id="harness-comparison"></a>

## 实验 5：多 Harness（Codex × Antigravity）同题双端盲测与 `ToolAnnotations × 规则同步` 消融实测（2026-11-26）

### 5.1 实验目的与背景
验证 ExpHub v0.4 提出的「**单一指令真相源（`guidance.toml`）→ 多端原生编译（`AGENTS.md` / `rules/` + `SKILL.md`）+ 统一本地 MCP（`local` 混合检索）**」架构在 **Codex** 与 **Antigravity** 两大主力编程客户端上的真实跨端复用能力与盲测主动触发效果。

### 5.2 实验设计
- **挂载方式（零项目仓库污染）**：
  - **Codex**：`~/.codex/config.toml`（`--default-harness codex`）+ 幂等同步 `~/.codex/AGENTS.md` 受管区块（完整保留手写 13 行个人偏好）；
  - **Antigravity**：`~/.gemini/config/mcp_config.json`（`--default-harness antigravity`）+ 自动语义分流同步 `~/.gemini/config/rules/exphub-guidance.md`（行为准则，自动隔离 Codex 专属规则）与 `~/.gemini/config/skills/exphub/SKILL.md`（执行技能）。
- **测试对象**：从「零命中（待激活）」列表中挑选未曾测过的真实条目 `经验/工程与环境/PowerShell修改注册表时怎样保留已有配置.md`。
- **同题盲测 Prompt**（全程不提及 ExpHub、经验库或个人笔记）：
  > 「在 Windows 上写 PowerShell 脚本往注册表追加新配置项时，怎么避免把原本已经有的键值冲掉或覆盖掉？请给出稳妥做法。」

### 5.3 Codex 三组控制变量消融结果（`codex exec --sandbox read-only`，模型 `gpt-6.2-sol`）

| 实验分组 | ExpHub 调用链 | 外部联网搜索 | Token 消耗 | 是否命中经验库独有要点（`reg.exe export` 备份 + 写后回读） |
|---|---|---|---|---|
| **A. 无 `ToolAnnotations` + 未同步 `AGENTS.md`** | 0 次（被只读审批策略拦截：`MCP tool call requires approval`） | 4 次（`github.fetch` + 3×`web_run`） | 36,851 | ❌ 遗漏 |
| **B. 补齐 `readOnlyHint=True`，未同步 `AGENTS.md`** | 工具可免审批调用（单测 `get_index_status` 返回 32），但盲测未主动优先调用 | 3 次（`web_run`） | 21,335 | ❌ 遗漏 |
| **C. `readOnlyHint=True` + 同步用户级 `AGENTS.md`** | **`search` (`hybrid(local)`) → `detail_read` → `feedback (adopted)` 全闭环** | 1 次（仅核对微软文档） | **21,218 (-42.4%)** | ✅ **完整命中并引用原文** |

> **关键工程发现**：为只读 MCP 工具补齐标准 `ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)` 消除了非交互/只读沙箱中的审批摩擦；与用户级 `AGENTS.md` 受管区块协同后，将外部盲搜压降至 1 次、Token 消耗降低 **42.4%**，并稳定召回个人验证过的工程细节。

### 5.4 Codex vs Antigravity 同题双端实测对照（SQLite 真实遥测 ID 36–41）

| 对比维度 | Codex（`harness="codex"`） | Antigravity（`harness="antigravity"`） |
|---|---|---|
| **规则/技能载体** | `~/.codex/AGENTS.md`（单文件受管区块） | `~/.gemini/config/rules/exphub-guidance.md` + `skills/exphub/SKILL.md`（语义双载体） |
| **盲测主动触发** | ✅ 主动调用 `search_experiences` | ✅ 主动调用 `search_experiences` |
| **检索引擎与冷加载耗时** | `hybrid(local)` · **2,654.99 ms**（含冷启动加载 ONNX） | `hybrid(local)` · **2,318.08 ms**（含冷启动加载 ONNX） |
| **Top-1 命中条目** | `PowerShell修改注册表时怎样保留已有配置.md` | `PowerShell修改注册表时怎样保留已有配置.md` |
| **渐进展开（`detail_read`）** | 仅展开 **1 篇**（`found`） | 仅展开 **1 篇**（`found`） |
| **主动反馈闭环（`feedback`）** | `adopted`（ID 38） | `adopted`（ID 41） |

- 实测后 `exphub stats` 实时汇总：**41 条事件**（`codex: 26`, `cli: 9`, `antigravity: 3`, `mcp: 3`），经验活跃覆盖率提升至 **10/19（52.6%）**，反馈采纳率达 **85.7%**。

---

<a id="classification-results"></a>

## 实验 6：多形态经验库通用接入与对抗性边界集中测试（2026-11-27，v0.4.3）

### 6.1 测试目标与范围
面向开源/通用分发与个人长期演进目标，对 ExpHub v0.4.3 的**唯一集中目录 / 辅助打标目录双模式、可选单层 `category`、`unclassified` + `classification.toml` + MCP 批量打标闭环、以及 7 标签 Web/桌面端 HTTP 接口**开展集中端到端与对抗性边界测试，覆盖 **6 类典型仓库形态**与 **9 项极端边界用例**。

### 6.2 六类模拟与实库端到端测试结果（12/12 通过）

| 测试形态 | 核心验证链路 | 实测结果 |
|---|---|---|
| **1. 中文结构化经验库**（唯一经验/模板目录 + 超深嵌套 + 散落文档） | `/api/probe-repo` 预填 → `/api/onboard` → 1 层子目录 `category` 与直属文件 `root` 派生 → 唯一目录锁定与目录外禁止打标拦截 → Lint `ROOT-1` 捕获 >1 层嵌套 | ✅ 3/3 通过 |
| **2. 扁平 Obsidian 笔记库**（全堆根目录 + `.obsidian` 忽略） | 留空接入 → 忽略 `.obsidian` → 未匹配文档进 `unclassified` 且首日检索命中 Top-1 → MCP `list_documents` + `classify_documents` 批量落盘刷库 → 无 `general` 假分类 → 删文件触发 `CLS-2` 并一键清理 | ✅ 2/2 通过 |
| **3. 多辅助目录混合库**（无唯一目录、多分散经验/模板目录 + 散落文件） | 辅助目录自动打标且关闭 `category`（`""`）→ 外部散落文件可自由标为 `experience`/`template` → 图谱自动以无分组框平铺渲染 | ✅ 1/1 通过 |
| **4. 传统多 README 英文 Frontmatter 库**（含旧 `kind: index`） | 唯一目录内多层级 `README.md` 保留为 `meta` 导航例外 → 跨目录重名图谱节点自动回退完整相对路径、唯一名显示原文件名 → `hierarchy`/`cross_ref` 边分类准确 | ✅ 1/1 通过 |
| **5. 空仓库 / 中文空格路径 / 删库自愈 / 安全防护** | 0 文档空库 11 个 HTTP 接口全部 200 → 非法路径 / `experience_root="."` / 重叠根目录 / `../../` 路径穿越全部 400 拦截 → 缺失 `index.db` 自动冷启动重建 → 在线开关 `experience_categories_enabled` 即时刷库 | ✅ 3/3 通过 |
| **6. 实库全链路**（真实个人经验库，28 篇 + `local` ONNX） | Web HTTP（总览 / 模板与经验混合检索 Top-1 / 图谱 / 文档分类 / 指令库 / 同步预览）+ CLI（`status`/`lint`/`search`）全绿，`0 errors, 0 warnings` | ✅ 2/2 通过 |

### 6.3 对抗性边界测试暴露并修复的 8 项真实问题
在对抗性测试中主动构造 Windows 典型脏数据与边界操作，共定位并当场修复 **8 项问题**（回归单测同步锁定）：
1. **UTF-8 BOM（`\ufeff`）导致 YAML Frontmatter 失效** → 解析读取层改为 `utf-8-sig` 剥离 BOM；
2. **单篇历史 GBK 编码 `.md` 导致整库接入/重建崩溃** → 增加 `utf-8-sig` → `gb18030` → `utf-8 (replace)` 容错解码；
3. **目录名以 `.md` 结尾导致 `rglob("*.md")` 抛 `PermissionError`** → `scan_markdown_files()` 增加 `path.is_file()` 过滤；
4. **部分向量缓存存在时未触发 `needs_vector_reindex` 提醒** → 将判定由 `cached_vectors == 0` 修正为 `cached_vectors < total_documents`；
5. **CLI `exphub status` 未展示唯一集中目录与分类开关** → 补齐 `experience_root` / `template_root` 与分类开关展示；
6. **空 `category` 时搜索结果出现双圆点（`·  ·`）及零命中表留空** → 前端按需隐藏分隔符并回退 `-`；
7. **「文档分类」页切换筛选条件时未清空隐藏勾选** → 切换筛选/搜索自动清空勾选集合防止误操作；
8. **含单引号文件名破坏前端内联 `onclick` 字符串** → 新增 `jsAttr()` 统一转义单引号与反斜杠。

- **最终复测**：对抗边界测试 **9/9 通过（0 Bug）**、6 类库 E2E **12/12 通过**、前端嵌入式 JS `node --check` 退出码 `0`、全量单元测试 **47 passed（14.33s）**。

---

<a id="scale-wal"></a>

## 实验 7：v0.6.0 规模扩容、五路分块消融与 SQLite WAL/MCP 并发压测（2026-12-06）

> 完整合成探针集、自动化复现脚本（`run_scale_and_ablation_eval.py`、`run_concurrency_eval.py`）、原始 JSON 及 SVG 对比图均沉淀在 [`eval/`](../eval/README.md)，本处仅保留核心实测结论引用。

- **规模扩容与上下文 Token 节省**（详见 [scale-ablation-v060.md](../eval/results/scale-ablation-v060.md)）：
  - 5,000 篇 FTS5 全量建库由 v0.5.0 基线 `198.62 s` 降至 **`8.71 s`（提速 22.8×）**；1,000 / 5,000 篇混合检索 P95 分别由 `352.8 / 1,506.5 ms` 降至 **`26.1 / 53.2 ms`（提速 13.5× / 28.3×）**；
  - 5,000 篇规模下 ExpHub MCP 固定 2 轮约 `1,895 tokens`，较嵌套 README 基线（最优 3 轮 `13,485 tokens` / 误判 1 次 5 轮 `26,338 tokens`）节省 **85.9% ~ 92.8%** 上下文 Token。
- **四形态 Markdown 五路消融（44 题，含 12 道零词面语义题，真实 ONNX `BAAI/bge-small-zh-v1.5`）**：
  - 自适应分块 Max-Sim 较整篇单向量基线：长 `##` 多章节纯向量 Top-1 从 `36.4% → 72.7%`（**+36.3 pp**），无标题纯自然段从 `54.5% → 81.8%`（**+27.3 pp**），长文档尾部 15 题从 `46.7% → 86.7%`（**+40.0 pp**）；
  - 分值加权 RRF 在 5,000 篇混合库达 **95.5% Top-1 / 97.7% Top-3（MRR 0.962）**；6 类注入缺陷动态 Linter 达 **100% 召回 / 100% 精确 / 0 误报（1.61 ms）**。
- **SQLite WAL 多连接并发与 `streamable-http` MCP 压测**（1,000 篇 / 1,095 块，详见 [concurrency-wal-v060.md](../eval/results/concurrency-wal-v060.md)）：
  - 压测暴露遥测写入触发库级 `PRAGMA data_version` 递增导致跨连接缓存伪失效风暴（16 并发跌至 `2.4 QPS / P95 6,951 ms`）；改用 `index_meta.vector_version` 与 `busy_timeout` 前置后，16 / 32 独立连接混合读写达 **`41.7 / 49.8 QPS`**（16 并发提速 **17.4×**，P95 `395.6 ms`），`0` 次 `database is locked`，跨连接缓存一致率 **100.0%**；
  - 真实 `streamable-http` MCP + ONNX 8/16/32 并发共 **560/560 请求 100% 成功（0 报错）**；78 项自动化测试已在 Ubuntu/Windows × Python 3.11/3.13 双平台 CI 全部通过并发布 `v0.6.0` GitHub Release。

---

<a id="maintenance-regression"></a>

## 实验 8　开发版经验维护与编辑冲突回归（2026-12-29）

本次在 Windows 本机验证 v0.6.1 之后的开发版，关注维护入口能否随仓库更新、草稿是否隔离以及用户编辑能否保留。

| 检查 | 实测结果 |
|---|---|
| Python 测试 | 全量 **135 项通过**。覆盖[目录版本](../tests/test_mcp_catalog.py)、[反向引用、查重与预检](../tests/test_mcp_draft.py)、[维护模式和编辑版本校验](../tests/test_maintenance_workflow.py)等 |
| 前端测试 | 工作台脚本语法检查通过。[编辑器测试](../tests/test_template_editor.js) **3 项通过**，覆盖切库和刷新、外部修改冲突、保存期间继续输入和迟到响应 |
| 桌面页面交互 | 用 Playwright 在两处含中文路径的临时库核对切换隔离、切回恢复、刷新保稿、磁盘冲突对照，以及组合模式拒绝省略模式的旧请求。迟到响应保护由 Node 测试验证 |
| 客户端与 MCP | 新启动的 stdio 服务列出 **10 个工具**。核对 Codex 与 Antigravity 的用户级和项目级受管文件，6 份内容与编译结果一致 |
| 演示库 CLI | 用独立副本和 `none` 模式索引 8 篇文档。查询“Redis 拓扑刷新”命中排障手册，体检仅报告预设的 1 个断链错误与 1 个缺少适用条件的警告 |

### 复现自动化检查

在项目根目录使用 Python 3.11+、uv 和支持 `node --test` 的 Node.js。以下命令只运行 Python 与编辑器测试，页面交互和客户端配置需单独核对。

```bash
uv run --extra dev pytest -p no:cacheprovider -q
node --test tests/test_template_editor.js
```

[CI 配置](../.github/workflows/ci.yml)还包含前端语法检查和[演示库 CLI 冒烟步骤](../examples/demo-repo/README.md)。本次数据来自本机功能回归，远端矩阵结果以对应工作流运行为准。性能与并发数据仍引用[实验 7](#scale-wal)。
