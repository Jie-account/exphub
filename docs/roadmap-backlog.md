# ExpHub 待做事项与扩展方向清单（Roadmap & Backlog）

> **文档职责**：集中维护 ExpHub 的**已规划待做项**与**可选扩展方向**（单一真相源），便于随个人长期使用与 SRTP 推进按优先级勾选迭代；架构现状见 [architecture.md](architecture.md)，工程评测数据见 [`eval/`](../eval/README.md)，汇报材料仅引用本清单。  
> **最近更新** 2026-12-29。补充忽略规则管理的实现状态和可选扩展，核对近期调用记录与桌面入口的剩余工作。

---

## 一、已规划待完成项（已登记在设计/汇报中的项目）

### 1.1 工程功能与发布
- [ ] **`HarnessAdapter.collect_signals()` 日志信号采集**：可选解析 Codex / Antigravity 本地会话日志，补充统计“未通过 MCP 但涉及规则遵循/忽略”的行为信号（关联：[architecture.md#3.1](architecture.md)）。
- [ ] **存量一般 Markdown 平滑迁移辅助（`lint --fix` 预览 Diff）**：对普通 Markdown 仓库提供机械性 Frontmatter 骨架补全与相对路径修复的干跑预览；语义提炼仍交由编码 Agent 完成（关联：[architecture.md#3.4](architecture.md)）。
- [x] **GitHub Release 打包与发布流程**：已完成并正式发布 v0.6.0（`.github/workflows/release.yml` 推送 `v*` Tag 自动测试、构建 `.whl`/`sdist`、生成 `SHA256SUMS.txt` 并发布 GitHub Release）。

### 1.2 工程评测与数据补齐（沉淀至 `eval/`）
- [x] **实验 7：100 → 5,000 篇规模扩容、五路分块消融与基线对比评测**：已完成 v0.6.0（`eval/scripts/run_scale_and_ablation_eval.py`、`eval/results/scale-ablation-v060.md` 与 `eval/scripts/run_concurrency_eval.py`、`eval/results/concurrency-wal-v060.md`）。
- [ ] **`api` 模式对比实测（可选）**：接入兼容 OpenAI 协议的 Embedding API，补齐 `none` vs `local` vs `api` 三档在同查询集下的召回与延迟对比。
- [ ] **多 Harness 适配与长期自用统计回填**：记录新增项目或切换 Codex / Antigravity 的配置同步耗时与出错率，并汇总真实使用周期内的总召回次数、有效采纳率与修订闭环次数。

### 1.3 答辩与汇报收尾（沉淀至 `report/`）
- [ ] **`report/slides-outline.md`**：编写最终 SRTP 结项答辩 PPT 大纲与现场演示脚本（关联：[report/README.md](../report/README.md)）。

---

## 二、可选扩展方向（长期自用增强与工程打磨）

### 2.1 日常长期自用体验增强
- [x] **Antigravity 真实挂载与双端实测**：已完成 v0.4.1（对齐官方全局目录 `~/.gemini/config/`、补齐 MCP `ToolAnnotations(read_only_hint=True)`、完成 Codex × Antigravity 同题盲测双端 `hybrid(local)` 完整闭环，详见 `report/evaluation-log.md` 实验 5）。
- [x] **个人引导规则（Guidance）集中管理源**：已完成 v0.4.0（`<repo>/.exphub/guidance.toml`、`exphub guidance` CLI、`CodexAdapter`/`AntigravityAdapter` 按 `rule`/`workflow` 语义分流编译，以及桌面客户端独立「Agent 指令」管理与同步预览/写入面板）。
- [x] **桌面客户端可视化配置编辑**：已完成 v0.4.0（顶栏右上角「⚙ 设置」抽屉支持 `none / local / api` 检索模式切换、模型空闲卸载与即时释放内存、仓库路径与解析风格编辑；「质量体检」页支持就地启停/调级单条检测项与切换预设；MCP Server 自动监听 `config.toml` `mtime` 热生效）。
- [x] **通用仓库首启接入、无侵入分类清单与 Agent 批量打标闭环**：已完成 v0.4.2–v0.4.3（区分唯一集中目录 `experience_root`/`template_root` 与多路径辅助打标目录 `*_dirs`；唯一目录默认开启 1 层子目录 `category`、直属文件为 `root`；未匹配文档进 `unclassified`；新增 `<repo>/.exphub/classification.toml` + MCP `list_documents`/`classify_documents` 原子刷库 + 桌面端「文档分类」管理页 + 缺失索引冷启动自愈 + 复用模板一等召回；通过 6 类模拟库集中测试并修复 BOM/GBK/`*.md` 目录等 8 项边界问题）。
- [x] **经验库文件变动自动监听（Auto-Reindex）**：已完成 v0.4.4（纯标准库 `os.scandir` 零外部依赖双轨同步：桌面端启动先对齐离线改动 + 单线程防抖后台监听 + `[watcher]` 设置开关 + 顶部非侵入式刷新提示条；MCP 端启动及高频调用前毫秒级按需冷路径同步，后台全程 **0 MB** ONNX 内存占用，语义检索时通过 `sync_dirty_embeddings()` 按需补算增量脏向量；同步补齐入向断链实时重算、SQLite `busy_timeout`/`RLock` 并发防护与 Windows CRLF→LF 换行归一化）。
- [x] **跨机即用两层配置模型、统一检测项与精简设置工作台**：已完成 v0.5.0（固定两层配置：本机 `config.toml` vs 按需随库 `<repo>/.exphub/repo.toml` + 双配置 `mtime` 自动热重载 + 换机拉取自动继承；退役 `schema_profile` 的中英兼容统一模板 + 可选 `entry-template.md` 覆盖；精简默认全关 8 条核心检测项 + 4 条旧规则兼容保留，去除规则编码与「内置/自定义」标签，全中文说明并按检查方式 `kind` 驱动统一单页编辑/新建弹窗；系统设置扁平为「机器级配置 / 项目级配置」两块并提供路径展示与一键打开目录）。
- [x] **桌面端常驻托盘、单列默认折叠总览与手动调用清理**：已完成（2026-11-28–30：合并多端指令同步入「Agent 指令」页并定名「MCP 接入」页；将「运行总览」4 块详情重构为单列全宽默认折叠列表并展示库内总记录数；新增调用记录按条数手动保留清理弹窗与 `POST /api/telemetry/prune`；新增纯 Win32 `ctypes` (`Shell_NotifyIconW`) 零外部依赖原生系统托盘 `desktop/tray.py`，关闭窗口默认隐藏至托盘后台、左键/单实例唤起恢复、右键菜单真实退出，支持 `TaskbarCreated` 重连、关机放行与 `--no-tray` 开关）。
- [ ] **近期调用记录交互增强**。当前按北京时间显示，待支持跟随本机时区、点击 `doc_id` 查看原文、按客户端或事件类型筛选、切换展示条数。
- [ ] **桌面端托盘生态增强**：支持在「⚙ 设置 → 机器级配置」中开关 Windows 开机自启（默认关），以及在托盘右键菜单增加「立即增量同步索引」等快捷入口。
- [ ] **多语言本地 ONNX 模型对照实验**：测试轻量多语言模型（如 `intfloat/multilingual-e5-small` 等）与 `BAAI/bge-small-zh-v1.5` 的对比，评估中英混排报错与长语义题（如 Q10）的召回提升空间。

### 2.2 工程健壮性与长期维护
- [x] **同步刷新 [docs/architecture.md](architecture.md)**：已完成（已同步至 v0.6.0 最新状态：涵盖四组 SPI、四级自适应分块、分值加权 RRF、精细 WAL 并发缓存、可编辑写入指引、模块化前端与 78 项全绿回归测试）。
- [x] **GitHub Actions CI 工作流（`.github/workflows/ci.yml`）**：已完成 v0.6.0（Windows + Ubuntu × Python 3.11/3.13 自动运行 `pytest`、模块化 JS 语法校验与 `examples/demo-repo` CLI 冒烟；`release.yml` 支持版本 Tag 自动发布）。
- [ ] **遥测 CLI 导出与清理命令（`exphub telemetry export / prune`）**：桌面端已落地按条数保留清理（`POST /api/telemetry/prune`），后续补齐 CLI 侧导出（便于换机迁移）与按条数/天数清理命令。
- [ ] **本机桌面入口同步**。项目已声明桌面入口，`uv.lock` 已包含桌面依赖。本机仍需运行 `uv sync --extra dev --extra desktop`，生成并验证 `.venv/Scripts/exphub-app.exe`。

### 2.3 答辩视觉与演示加分项
- [x] **评测图表自动生成脚本（`eval/scripts/plot_charts.py`）**：已完成 v0.6.0（零外部依赖自动导出 3 张高清矢量 SVG 对比图至 `eval/results/charts/` 并嵌入根 `README.md`）。

### 2.4 忽略规则管理

- [x] **[忽略规则管理第一版](../README.md#忽略规则)**（本地已实现，待发布）。支持按目录名称、目录路径和文件路径忽略，提供单项与批量操作、影响预览、恢复默认、索引刷新和分类恢复。设置页使用「忽略规则」，分类页入口使用「管理忽略规则」，列表标明「忽略对象」。
- [ ] **通配符匹配**。按文件名或路径模式批量匹配。
- [ ] **正则表达式匹配**。支持更复杂的路径条件。
- [ ] **自动识别软件生成的文件**。识别仓库中由工具生成的 Markdown 文件。
- [ ] **MCP 忽略规则管理工具**。通过 MCP 查看和维护仓库的忽略规则。
