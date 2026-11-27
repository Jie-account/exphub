"""Tests for CodexAdapter, AntigravityAdapter, SPI extensibility, and v0.2 MCP/CLI flows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from exphub.adapters import (
    AntigravityAdapter,
    CodexAdapter,
    GeneratedFile,
    GuidanceItem,
    HarnessAdapter,
    create_default_registry,
    default_exphub_guidance,
)
from exphub.cli.main import app
from exphub.core.config import ExpHubConfig, LintConfig
from exphub.core.indexer import reindex_repository
from exphub.core.store import ExpHubStore
from exphub.mcp.server import build_mcp_server


class _DummyClaudeAdapter(HarnessAdapter):
    @property
    def name(self) -> str:
        return "claude-code"

    def detect(self, project_dir: Path) -> bool:
        return (project_dir / "CLAUDE.md").exists()

    def compile_rules(self, guidance_items: list[GuidanceItem], project_dir: Path) -> list[GeneratedFile]:
        return [GeneratedFile(project_dir / "CLAUDE.md", "# Claude\n", "Dummy adapter")]

    def generate_mcp_config(self, command: str, args: list[str]) -> dict[str, Any]:
        return {"mcpServers": {"exphub": {"command": command, "args": args}}}


def test_codex_adapter_idempotent_merge_preserves_user_rules(tmp_path: Path) -> None:
    agents_file = tmp_path / "AGENTS.md"
    agents_file.write_text("# My Hand-Written Codex Rules\n\n- Never over-engineer.\n", encoding="utf-8")

    adapter = CodexAdapter()
    assert adapter.detect(tmp_path) is True

    items = [
        *default_exphub_guidance(),
        GuidanceItem(
            item_id="codex-no-defensive",
            title="Avoid Over-Defensive Code",
            body="Do not wrap internal helpers in redundant try/except.",
            target_harnesses=("codex",),
        ),
        GuidanceItem(
            item_id="agy-only",
            title="Antigravity Specific",
            body="Should not leak into Codex.",
            target_harnesses=("antigravity",),
        ),
    ]

    first = adapter.compile_rules(items, tmp_path)[0]
    assert "# My Hand-Written Codex Rules" in first.content
    assert "Never over-engineer." in first.content
    assert "codex-no-defensive" in first.content
    assert "agy-only" not in first.content

    # Simulate applying and re-running sync -> managed block must be updated idempotently without duplication
    agents_file.write_text(first.content, encoding="utf-8")
    second = adapter.compile_rules(items, tmp_path)[0]
    assert second.content == first.content
    assert second.content.count("<!-- EXPHUB:START -->") == 1

    toml_snippet = adapter.format_mcp_config(
        r"E:\workspace\srtp-project\.venv\Scripts\exphub.exe",
        ["serve-mcp", "--config", r"E:\workspace\srtp-project\.exphub\config.toml"],
    )
    assert "[mcp_servers.exphub]" in toml_snippet
    assert '"--default-harness", "codex"' in toml_snippet
    assert 'PYTHONUTF8 = "1"' in toml_snippet


def test_antigravity_adapter_and_registry_extensibility(tmp_path: Path) -> None:
    registry = create_default_registry()
    assert registry.list_names() == ["antigravity", "codex"]

    # Register a new third-party role without touching core
    registry.register(_DummyClaudeAdapter())
    assert registry.list_names() == ["antigravity", "claude-code", "codex"]

    agy = AntigravityAdapter()
    generated = agy.compile_rules(default_exphub_guidance(), tmp_path)[0]
    assert generated.target_path == (tmp_path / ".agent" / "skills" / "exphub" / "SKILL.md").resolve()
    assert "name: exphub" in generated.content
    assert "<!-- EXPHUB:START -->" in generated.content

    mcp_json = json.loads(agy.format_mcp_config("exphub", ["serve-mcp"]))
    assert mcp_json["mcpServers"]["exphub"]["args"] == ["serve-mcp", "--default-harness", "antigravity"]


def test_v02_mcp_template_and_lint_tools(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "README.md").write_text("# Root\n\n- [Good](经验/工程与环境/good.md)\n", encoding="utf-8")
    (repo / "经验" / "工程与环境" / "good.md").write_text(
        "# Good Entry\n\nConcise summary.\n\n## 适用条件\n\n已验证。\n\n更新：2026-11-25；来源：test。\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
        lint=LintConfig(preset="zh-k-rules"),
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)

    mcp, runtime = build_mcp_server(config=cfg, default_harness="codex")
    try:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        assert "get_entry_template" in tools
        assert "lint_experience_base" in tools

        tpl = tools["get_entry_template"].fn()
        assert tpl["template_source"] == "builtin"
        assert len(tpl["active_rules"]) >= 5

        lint_res = tools["lint_experience_base"].fn()
        assert lint_res["passed"] is True
        assert lint_res["error_count"] == 0
    finally:
        runtime.close()


def test_v02_cli_rules_template_lint_and_sync(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "协作与文档").mkdir(parents=True)
    (repo / "README.md").write_text("# Root\n\n- [A](经验/协作与文档/a.md)\n", encoding="utf-8")
    (repo / "经验" / "协作与文档" / "a.md").write_text(
        "# 条目 A\n\n摘要说明。\n\n## 适用条件\n\n已验证。\n\n更新：2026-11-25；来源：test。\n",
        encoding="utf-8",
    )

    cfg_path = tmp_path / "config.toml"
    db_path = tmp_path / "index.db"
    proj_dir = tmp_path / "target_proj"
    proj_dir.mkdir()
    runner = CliRunner()

    assert runner.invoke(app, ["init", "--repo", str(repo), "--db", str(db_path), "--config", str(cfg_path)]).exit_code == 0

    r_rules = runner.invoke(app, ["rules", "--json", "--config", str(cfg_path)])
    assert r_rules.exit_code == 0
    rules_payload = json.loads(r_rules.output)
    assert rules_payload["preset"] == "none"
    assert rules_payload["active_rule_count"] == 0

    r_tpl = runner.invoke(app, ["template", "--json", "--config", str(cfg_path)])
    assert r_tpl.exit_code == 0
    assert json.loads(r_tpl.output)["template_source"] == "builtin"

    r_lint = runner.invoke(app, ["lint", "--json", "--config", str(cfg_path)])
    assert r_lint.exit_code == 0
    lint_payload = json.loads(r_lint.output)
    assert lint_payload["passed"] is True
    assert lint_payload["active_rule_count"] == 0

    # Dry-run sync does not create files
    r_dry = runner.invoke(app, ["sync", "--harness", "all", "--project", str(proj_dir), "--config", str(cfg_path)])
    assert r_dry.exit_code == 0
    assert not (proj_dir / "AGENTS.md").exists()

    # Apply sync creates both Codex AGENTS.md and Antigravity SKILL.md
    r_apply = runner.invoke(app, ["sync", "--harness", "all", "--project", str(proj_dir), "--apply", "--config", str(cfg_path)])
    assert r_apply.exit_code == 0
    assert (proj_dir / "AGENTS.md").exists()
    assert (proj_dir / ".agent" / "skills" / "exphub" / "SKILL.md").exists()
