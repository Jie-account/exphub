"""Tests for MCPServer (MCP SDK v2) progressive-disclosure tools and Typer CLI."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from exphub.cli.main import app
from exphub.core.config import ExpHubConfig
from exphub.core.indexer import reindex_repository
from exphub.core.store import ExpHubStore
from exphub.mcp.server import build_dynamic_instructions, build_mcp_server


def _seed_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "经验仓库"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "工程与环境" / "WindowsApps复制报错6000.md").write_text(
        """# WindowsApps 文件复制报 6000 或 UNKNOWN 时怎样处理

遇到错误码 6000 时优先核查 EFS 加密属性，不要直接忽略权限异常。

## 适用条件

仅适用于 Windows 平台下读取受保护 WindowsApps 目录文件的场景。

更新：2026-10-28；来源：本地排查记录。
""",
        encoding="utf-8",
    )
    return repo


def test_cli_init_reindex_search_show_status(tmp_path: Path) -> None:
    repo = _seed_repo(tmp_path)
    cfg_path = tmp_path / "config.toml"
    db_path = tmp_path / "index.db"
    runner = CliRunner()

    r_init = runner.invoke(
        app,
        ["init", "--repo", str(repo), "--db", str(db_path), "--mode", "none", "--config", str(cfg_path)],
    )
    assert r_init.exit_code == 0, r_init.output
    assert cfg_path.exists()

    r_reindex = runner.invoke(app, ["reindex", "--config", str(cfg_path)])
    assert r_reindex.exit_code == 0, r_reindex.output
    assert "added=1" in r_reindex.output

    r_search = runner.invoke(app, ["search", "WindowsApps 6000", "--json", "--config", str(cfg_path)])
    assert r_search.exit_code == 0, r_search.output
    payload = json.loads(r_search.output)
    assert len(payload["hits"]) == 1
    assert payload["hits"][0]["title"] == "WindowsApps 文件复制报 6000 或 UNKNOWN 时怎样处理"

    entry_id = payload["hits"][0]["doc_id"]
    r_show = runner.invoke(app, ["show", entry_id, "--config", str(cfg_path)])
    assert r_show.exit_code == 0, r_show.output
    assert "EFS 加密属性" in r_show.output

    r_status = runner.invoke(app, ["status", "--config", str(cfg_path)])
    assert r_status.exit_code == 0, r_status.output
    assert '"total_documents": 1' in r_status.output


def test_mcp_progressive_disclosure_tools(tmp_path: Path) -> None:
    repo = _seed_repo(tmp_path)
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)

    mcp, runtime = build_mcp_server(config=cfg)
    try:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        assert {
            "search_experiences",
            "get_experience_detail",
            "record_feedback",
            "get_index_status",
        }.issubset(tools.keys())

        # Validate MCP JSON schema generation and standard ToolAnnotations (readOnlyHint)
        assert "query" in tools["search_experiences"].parameters.get("properties", {})
        for ro_name in ("search_experiences", "get_experience_detail", "get_entry_template", "lint_experience_base", "get_index_status"):
            if ro_name in tools:
                assert tools[ro_name].annotations is not None
                assert tools[ro_name].annotations.read_only_hint is True
                assert tools[ro_name].annotations.destructive_hint is False
        assert tools["record_feedback"].annotations is not None
        assert tools["record_feedback"].annotations.read_only_hint is False

        # 1. Search returns progressive summary cards without dumping full body content
        structured = tools["search_experiences"].fn(query="WindowsApps 6000", harness="codex")
        assert len(structured["hits"]) == 1
        hit = structured["hits"][0]
        assert "content" not in hit
        assert "summary" in hit

        # 2. Detail call expands full content
        detail = tools["get_experience_detail"].fn(entry_id=hit["doc_id"], harness="codex")
        assert detail["found"] is True
        assert "EFS 加密属性" in detail["content"]

        # 3. Record feedback and inspect status
        fb = tools["record_feedback"].fn(
            entry_id=hit["doc_id"],
            outcome="adopted",
            harness="codex",
        )
        assert fb["recorded"] is True

        status_data = tools["get_index_status"].fn()
        assert status_data["embedder_loaded"] is False
        assert status_data["stats"]["telemetry_events"] >= 3
    finally:
        runtime.close()


def test_mcp_template_discovery_and_default_recall(tmp_path: Path) -> None:
    repo = _seed_repo(tmp_path)
    tpl_dir = repo / "复用材料"
    tpl_dir.mkdir(parents=True)
    (tpl_dir / "会话行动记录模板.md").write_text(
        "# 会话行动记录模板\n\n用于多会话交接记录行动与验证结果。\n",
        encoding="utf-8",
    )
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "tpl_index.db"),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
        template_dirs=["复用材料"],
    )

    mcp, runtime = build_mcp_server(config=cfg, default_harness="antigravity")
    try:
        # Handshake instructions expose template overview automatically
        assert "[Templates]" in (mcp.instructions or "")
        assert "会话行动记录模板" in (mcp.instructions or "")

        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        # Default search recalls template directly without needing include_all_kinds=True
        res = tools["search_experiences"].fn(query="会话行动记录模板")
        assert res["hits"]
        assert res["hits"][0]["doc_kind"] == "template"
        assert res["hits"][0]["doc_id"] == "复用材料/会话行动记录模板.md"

        # Explicit doc_kinds filter narrows strictly to experience
        exp_only = tools["search_experiences"].fn(query="会话行动记录模板", doc_kinds=["experience"])
        assert all(h["doc_kind"] == "experience" for h in exp_only["hits"])
    finally:
        runtime.close()


def test_mcp_dynamic_metadata_instructions_and_default_harness(tmp_path: Path) -> None:
    repo = _seed_repo(tmp_path)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        experience_dirs=["经验"],
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)

    mcp, runtime = build_mcp_server(config=cfg, default_harness="codex")
    try:
        # 1. Handshake instructions dynamically contain live category metadata and sample titles
        assert mcp.instructions is not None
        assert "PROACTIVE USAGE RULE" in mcp.instructions
        assert "工程与环境 (1)" in mcp.instructions
        assert "WindowsApps 文件复制报 6000 或 UNKNOWN 时怎样处理" in mcp.instructions

        # Verify bounded overview helper caps titles per category
        bounded = build_dynamic_instructions(runtime.store, max_titles_per_category=1)
        assert "工程与环境 (1)" in bounded

        # 2. Omitting `harness` falls back to configured `default_harness` ("codex")
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        tools["search_experiences"].fn(query="WindowsApps 6000")
        fb = tools["record_feedback"].fn(
            entry_id="经验/工程与环境/WindowsApps复制报错6000.md",
            outcome="adopted",
        )
        assert fb["harness"] == "codex"

        status_data = tools["get_index_status"].fn()
        assert status_data["default_harness"] == "codex"

        rows = runtime.store._conn.execute(
            "SELECT harness, event_type FROM telemetry_events ORDER BY id"
        ).fetchall()
        assert len(rows) == 2
        assert all(row["harness"] == "codex" for row in rows)
    finally:
        runtime.close()
