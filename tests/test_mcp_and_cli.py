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
            "get_document_detail",
            "record_feedback",
            "get_index_status",
        }.issubset(tools.keys())

        # Validate MCP JSON schema generation and standard ToolAnnotations (readOnlyHint)
        assert "query" in tools["search_experiences"].parameters.get("properties", {})
        assert "doc_id" in tools["get_document_detail"].parameters.get("properties", {})
        for ro_name in ("search_experiences", "get_document_detail", "get_entry_template", "lint_experience_base", "get_index_status"):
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

        # 2. Detail call expands full content (omits linked_documents when there are no internal links)
        detail = tools["get_document_detail"].fn(doc_id=hit["doc_id"], harness="codex")
        assert detail["found"] is True
        assert "EFS 加密属性" in detail["content"]
        assert "linked_documents" not in detail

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
        experience_root="经验",
        experience_dirs=[],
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
        assert status_data["experience_root"] == "经验"
        assert status_data["experience_categories_enabled"] is True

        rows = runtime.store._conn.execute(
            "SELECT harness, event_type FROM telemetry_events ORDER BY id"
        ).fetchall()
        assert len(rows) == 2
        assert all(row["harness"] == "codex" for row in rows)
    finally:
        runtime.close()


def test_mcp_list_documents_and_classify_documents_and_cli_init_dirs(tmp_path: Path) -> None:
    import pytest

    repo = tmp_path / "custom_repo"
    (repo / "lessons" / "ci").mkdir(parents=True)
    (repo / "snippets").mkdir(parents=True)
    (repo / "misc").mkdir(parents=True)
    (repo / "lessons" / "ci" / "fix.md").write_text("# Build Fix\n\nSummary.\n", encoding="utf-8")
    (repo / "lessons" / "direct.md").write_text("# Direct Lesson\n\nSummary.\n", encoding="utf-8")
    (repo / "snippets" / "tpl.md").write_text("# PR Template\n\nChecklist.\n", encoding="utf-8")
    (repo / "misc" / "guide.md").write_text(
        "# Team Guide\n\nOverview of repo conventions.\n\n## Rules\n\nKeep PRs small.\n",
        encoding="utf-8",
    )

    cfg_path = tmp_path / "custom_config.toml"
    db_path = tmp_path / "custom.db"
    runner = CliRunner()
    r_init = runner.invoke(
        app,
        [
            "init",
            "--repo",
            str(repo),
            "--db",
            str(db_path),
            "--experience-root",
            "lessons",
            "--template-dir",
            "snippets",
            "--config",
            str(cfg_path),
        ],
    )
    assert r_init.exit_code == 0, r_init.output

    mcp, runtime = build_mcp_server(config_path=cfg_path, default_harness="antigravity")
    try:
        assert "[Unclassified]" in (mcp.instructions or "")
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        assert tools["list_documents"].annotations.read_only_hint is True
        assert tools["classify_documents"].annotations.read_only_hint is False
        assert tools["classify_documents"].annotations.idempotent_hint is True

        # Canonical experience_root derives 1-level folder category and `root` for direct children
        assert runtime.store.get_document("lessons/ci/fix.md").category == "ci"  # type: ignore[union-attr]
        assert runtime.store.get_document("lessons/direct.md").category == "root"  # type: ignore[union-attr]
        # Auxiliary template_dir does NOT enable categories
        assert runtime.store.get_document("snippets/tpl.md").category == ""  # type: ignore[union-attr]

        listed = tools["list_documents"].fn(doc_kind="unclassified", include_outline=True)
        assert listed["total_matched"] == 1
        assert listed["experience_root"] == "lessons"
        assert listed["experience_categories_enabled"] is True
        assert listed["template_categories_enabled"] is False
        assert listed["documents"][0]["doc_id"] == "misc/guide.md"
        assert "## Rules" in listed["documents"][0]["headings"]

        # Tagging an external doc as `experience` is blocked because `experience_root="lessons"` is active
        with pytest.raises(ValueError, match="唯一经验目录"):
            tools["classify_documents"].fn(items=[{"doc_id": "misc/guide.md", "kind": "experience"}])

        # Tagging as `meta` succeeds and flushes immediately into SQLite
        res = tools["classify_documents"].fn(
            items=[{"doc_id": "misc/guide.md", "kind": "meta", "note": "team doc"}],
        )
        assert res["updated_count"] == 1
        assert res["unclassified_count"] == 0
        assert runtime.store.get_document("misc/guide.md").doc_kind == "meta"  # type: ignore[union-attr]

        status = tools["get_index_status"].fn()
        assert status["unclassified_count"] == 0
        assert status["stale_classification_count"] == 0
    finally:
        runtime.close()


def test_mcp_get_document_detail_resolves_linked_templates_and_docs(tmp_path: Path) -> None:
    """验证 get_document_detail 返回去重后的有效内部出链 doc_id，并支持精准拉取关联模板与规范化路径。"""
    repo = tmp_path / "经验库"
    (repo / "experiences" / "Agent协作").mkdir(parents=True)
    (repo / "templates").mkdir(parents=True)

    (repo / "templates" / "项目AGENTS模板.md").write_text(
        "# 项目AGENTS模板\n\n填入项目真实目标、强制约束与核心入口。\n",
        encoding="utf-8",
    )
    (repo / "templates" / "项目约束模板.md").write_text(
        "# 项目约束模板\n\n约束变长时拆分为独立约束文档。\n",
        encoding="utf-8",
    )
    (repo / "experiences" / "Agent协作" / "规则配置与经验如何分开.md").write_text(
        "# 规则配置与经验如何分开\n\n按职责划分规则、配置与经验。\n",
        encoding="utf-8",
    )
    (repo / "experiences" / "Agent协作" / "新项目怎样按规模搭建协作骨架.md").write_text(
        """# 新项目怎样按规模搭建协作骨架

多轮迭代起步使用 [项目AGENTS模板](../../templates/项目AGENTS模板.md)，规则划分见[规则配置与经验如何分开](规则配置与经验如何分开.md)。

再次提及同一模板 [项目AGENTS模板](../../templates/项目AGENTS模板.md#L1)；约束变长时套用 [项目约束模板](../../templates/项目约束模板.md)。

忽略失效链接 [不存在](../../templates/missing.md) 与外链 [GitHub](https://github.com)。
""",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "linked.db"),
        experience_root="experiences",
        template_root="templates",
        experience_dirs=[],
        template_dirs=[],
    )
    mcp, runtime = build_mcp_server(config=cfg, default_harness="antigravity")
    try:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        assert "get_document_detail" in (mcp.instructions or "")

        exp_detail = tools["get_document_detail"].fn(
            doc_id="experiences/Agent协作/新项目怎样按规模搭建协作骨架.md"
        )
        assert exp_detail["found"] is True
        linked = exp_detail.get("linked_documents")
        assert linked is not None
        # 有效内部出链按首次出现顺序去重，排除断链与外链
        assert [item["doc_id"] for item in linked] == [
            "templates/项目AGENTS模板.md",
            "experiences/Agent协作/规则配置与经验如何分开.md",
            "templates/项目约束模板.md",
        ]
        assert linked[0]["doc_kind"] == "template"
        assert linked[0]["title"] == "项目AGENTS模板"
        assert linked[0]["raw_targets"] == [
            "../../templates/项目AGENTS模板.md",
            "../../templates/项目AGENTS模板.md#L1",
        ]
        assert "核心入口" in linked[0]["summary"]
        assert linked[1]["doc_kind"] == "experience"
        assert linked[2]["doc_kind"] == "template"

        # 直接使用 linked_documents 返回的精确 doc_id 拉取模板全文（同时验证反斜杠/前导 ./ 规范化）
        tpl_detail = tools["get_document_detail"].fn(doc_id=linked[0]["doc_id"])
        assert tpl_detail["found"] is True
        assert tpl_detail["doc_kind"] == "template"
        assert "填入项目真实目标" in tpl_detail["content"]
        assert "linked_documents" not in tpl_detail

        tpl_norm = tools["get_document_detail"].fn(doc_id=r".\templates\项目约束模板.md")
        assert tpl_norm["found"] is True
        assert tpl_norm["doc_id"] == "templates/项目约束模板.md"
    finally:
        runtime.close()
