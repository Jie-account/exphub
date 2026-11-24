# ExpHub

面向多编码智能体（Coding Harness）的本地个人经验与引导生命周期管理引擎。

以现有 **Git + Markdown 经验库**为单一真相源（零侵入、零数据锁死），提供：
- **增量解析与 SQLite 混合检索**（中英混合 FTS5 + 可插拔 `none / local / api` 语义向量 + RRF 融合）；
- **`local` 模式资源生命周期治理**（按需懒加载 + 闲置 TTL 自动卸载回收内存 + 自动降级 FTS5）；
- **渐进展开的本地 MCP Server**（默认先返摘要与适用条件，按需展开全文），首期面向 **Codex** 与 **Antigravity**，并通过 `HarnessAdapter` SPI 支持扩展新角色。

## 快速开始（v0.1）

```powershell
# 1. 安装核心依赖与测试依赖
uv sync --extra dev

# （可选）安装本地离线 ONNX Embedding 支持
uv sync --extra dev --extra local

# 2. 初始化指向你的 Markdown 经验库
uv run exphub init --repo E:\workspace\项目经验库 --mode none

# 3. 增量构建本地索引
uv run exphub reindex

# 4. 检索经验（渐进摘要卡片）并按需展开全文
uv run exphub search "Gradle 缓存 移动失败"
uv run exphub show "经验/工程与环境/Windows下Gradle缓存目录无法移动时怎样处理.md"

# 5. 启动本地 MCP Server（供 Codex / Antigravity 挂载）
uv run exphub serve-mcp
```

## 文档导航

- 工程架构与路线图：[docs/architecture.md](docs/architecture.md)
- SRTP 汇报与基线对比材料：[report/README.md](report/README.md)
