# ExpHub 演示经验库

这里有四种结构的 Markdown 经验、[排障复盘模板](templates/排障复盘模板.md)和一份[待归类草稿](待归类草稿.md)。仓库已配置经验目录、模板目录、个人指令和质检规则。选用 `none` 模式即可体验，无需准备向量模型。

## 创建独立副本

在 ExpHub 项目根目录运行。已按项目首页完成快速体验时，直接进入下一节。首次复制要求目标目录尚未创建，后续可复用副本，从 `reindex` 开始。

```bash
uv run python -c "import shutil; shutil.copytree('examples/demo-repo', '.exphub/demo/repo')"
uv run exphub init --repo .exphub/demo/repo --mode none --config .exphub/demo/config.toml --db .exphub/demo/index.db
uv run exphub reindex --config .exphub/demo/config.toml
uv run exphub search "Redis 拓扑刷新" --config .exphub/demo/config.toml
```

`init` 会保存仓库设置，使用副本可保留原始样例。`--config` 指定本机配置文件，`--db` 单独指定数据库。后续命令只需传同一份 `--config`。检索结果应包含[Redis 集群主从切换与槽位迁移排障手册](experiences/后端与存储/Redis集群主从切换与槽位迁移排障手册.md)。

## 查看状态与体检结果

```bash
uv run exphub status --config .exphub/demo/config.toml
uv run exphub guidance list --config .exphub/demo/config.toml
uv run exphub template --config .exphub/demo/config.toml
uv run exphub lint --config .exphub/demo/config.toml
```

演示库启用 5 条规则。[质量体检演示样例](experiences/系统与环境/质量体检演示样例.md)故意保留断链和缺失的适用条件。`lint` 应报告断链错误和缺少条件的警告，并因错误返回退出码 `1`。可在副本中修正后再次运行体检。

## 体验开发版维护工具

用 `uv run exphub sync --mcp-only --config .exphub/demo/config.toml` 查看演示库的连接片段。将测试客户端指向该副本后，先用 `get_index_status` 核对仓库路径。

- 调用 `get_entry_template` 查看生效流程、正文模板和质检规则。用 `list_documents(doc_kind="unclassified")` 查找待归类草稿。
- 用 `find_similar_experiences` 比较拟定标题和摘要。用 `validate_draft` 传入仓库相对路径和完整 Markdown，查看分类、质检结果与相似项。这两项检查都不会写入草稿。
- 在桌面端打开副本，可预览忽略某篇文件前后待分类数量的变化。移除匹配的忽略规则后，该文件会重新参与扫描。
