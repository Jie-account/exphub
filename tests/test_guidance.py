"""Tests for centralized guidance.toml store, dual-carrier compilation, Web CRUD, and CLI."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from exphub.adapters import AntigravityAdapter, CodexAdapter
from exphub.cli.main import app
from exphub.core.config import ExpHubConfig, save_config
from exphub.core.guidance import (
    GuidanceRule,
    collect_compiled_guidance,
    init_guidance_book,
    load_guidance_book,
    remove_guidance_rule,
    save_guidance_book,
    toggle_guidance_rule,
    upsert_guidance_rule,
)
from exphub.web import create_web_app


def test_guidance_default_path_and_toml_roundtrip(tmp_path: Path) -> None:
    repo = tmp_path / "项目经验库"
    repo.mkdir()
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    g_path = cfg.resolved_guidance_path()
    assert g_path == (repo / ".exphub" / "guidance.toml").resolve()

    path, created = init_guidance_book(g_path)
    assert created is True
    assert path.exists()

    # Idempotent init without force
    _, created_again = init_guidance_book(g_path, force=False)
    assert created_again is False

    book = load_guidance_book(g_path)
    assert book.settings.include_builtin_workflow is True
    assert len(book.rules) >= 2

    # Cross-platform neutral starter book omits Windows-only rule on non-Windows OS
    linux_path = tmp_path / "linux_guidance.toml"
    init_guidance_book(linux_path, platform="linux")
    linux_ids = [r.id for r in load_guidance_book(linux_path).rules]
    assert "windows-utf8-path" not in linux_ids
    assert "design-extensibility-ask" in linux_ids

    win_path = tmp_path / "win_guidance.toml"
    init_guidance_book(win_path, platform="win32")
    win_ids = [r.id for r in load_guidance_book(win_path).rules]
    assert "windows-utf8-path" in win_ids

    custom = GuidanceRule(
        id="java-null-safety",
        title="Java 边界空值校验",
        category="rule",
        priority=15,
        targets=["codex", "antigravity"],
        tags=["java"],
        body="第一行说明。\n第二行：优先使用 Objects.requireNonNull。",
    )
    book = upsert_guidance_rule(book, custom)
    save_guidance_book(book, g_path)

    reloaded = load_guidance_book(g_path)
    matched = [r for r in reloaded.rules if r.id == "java-null-safety"]
    assert len(matched) == 1
    assert "\n" in matched[0].body
    assert matched[0].targets == ["codex", "antigravity"]

    toggled_book, toggled_rule = toggle_guidance_rule(reloaded, "java-null-safety")
    assert toggled_rule.enabled is False
    removed_book, removed = remove_guidance_rule(toggled_book, "java-null-safety")
    assert removed is True
    assert all(r.id != "java-null-safety" for r in removed_book.rules)


def test_antigravity_splits_rules_and_skill_and_isolates_codex_rules(tmp_path: Path) -> None:
    g_path = tmp_path / "guidance.toml"
    init_guidance_book(g_path)
    book = load_guidance_book(g_path)
    items = collect_compiled_guidance(book)

    # Antigravity splits always-on rules (.agent/rules/exphub-guidance.md) from workflows (SKILL.md)
    agy = AntigravityAdapter()
    agy_files = agy.compile_rules(items, tmp_path / "proj")
    by_name = {f.target_path.name: f for f in agy_files}
    assert "SKILL.md" in by_name
    assert "exphub-guidance.md" in by_name
    assert "exphub-proactive-recall" in by_name["SKILL.md"].content
    assert "design-extensibility-ask" in by_name["exphub-guidance.md"].content
    # Codex-only rule MUST NOT leak into Antigravity
    assert "codex-no-over-defensive" not in by_name["exphub-guidance.md"].content
    assert "codex-no-over-defensive" not in by_name["SKILL.md"].content

    # User-level Antigravity root (~/.gemini/config) writes directly to rules/ and skills/ without nested .agent/
    user_agy_root = tmp_path / ".gemini" / "config"
    user_agy_files = agy.compile_rules(items, user_agy_root)
    user_paths = {f.target_path.relative_to(user_agy_root).as_posix() for f in user_agy_files}
    assert user_paths == {"skills/exphub/SKILL.md", "rules/exphub-guidance.md"}

    # Codex receives codex-only rule + global rules + workflows in AGENTS.md
    codex = CodexAdapter()
    codex_file = codex.compile_rules(items, tmp_path / "proj")[0]
    assert "codex-no-over-defensive" in codex_file.content
    assert "design-extensibility-ask" in codex_file.content
    assert "exphub-proactive-recall" in codex_file.content


def test_web_guidance_crud_and_sync_apply(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target_proj = tmp_path / "app_proj"
    target_proj.mkdir()
    (target_proj / "AGENTS.md").write_text("# Hand-written Project Rules\n\n- Keep me.\n", encoding="utf-8")

    cfg_path = tmp_path / "config.toml"
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    save_config(cfg, cfg_path)

    web_app, service, store = create_web_app(config=cfg, config_path=cfg_path)
    try:
        route_paths = {route.path for route in web_app.routes}
        assert {"/api/guidance", "/api/guidance/init", "/api/guidance/rule", "/api/guidance/toggle", "/api/sync-apply"}.issubset(
            route_paths
        )

        # Record feedback on a guidance rule ID to verify telemetry linkage
        store.record_telemetry("codex", "feedback", doc_id="codex-no-over-defensive", outcome="rule_ignored")

        init_res = service.init_guidance()
        assert init_res["exists"] is True
        codex_rule = [r for r in init_res["rules"] if r["id"] == "codex-no-over-defensive"][0]
        assert codex_rule["feedback"] == {"rule_ignored": 1}

        # Upsert new rule
        after_add = service.upsert_guidance(
            {
                "id": "custom-test-rule",
                "title": "自定义测试规则",
                "body": "写完代码运行 pytest。",
                "category": "rule",
                "targets": ["*"],
                "tags": ["python"],
                "priority": 5,
            }
        )
        assert any(r["id"] == "custom-test-rule" for r in after_add["rules"])

        # Toggle built-in workflow off and back on
        toggled = service.toggle_guidance(include_builtin_workflow=False)
        assert toggled["settings"]["include_builtin_workflow"] is False

        # Preview and apply sync to target_proj
        preview = service.get_sync_preview(project_dir=str(target_proj), scope="project")
        assert preview["guidance_exists"] is True
        applied = service.apply_sync(harnesses=["all"], project_dir=str(target_proj), scope="project")
        assert applied["applied"] is True
        assert len(applied["written_files"]) == 3  # AGENTS.md + SKILL.md + exphub-guidance.md

        agents_text = (target_proj / "AGENTS.md").read_text(encoding="utf-8")
        assert "# Hand-written Project Rules" in agents_text
        assert "Keep me." in agents_text
        assert "custom-test-rule" in agents_text
        assert (target_proj / ".agent" / "rules" / "exphub-guidance.md").exists()

        # Delete custom rule
        after_del = service.delete_guidance("custom-test-rule")
        assert after_del["removed"] is True
    finally:
        service.close()
        store.close()


def test_cli_guidance_and_sync_workflow(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    cfg_path = tmp_path / "config.toml"
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    save_config(cfg, cfg_path)

    runner = CliRunner()
    assert runner.invoke(app, ["guidance", "init", "--config", str(cfg_path)]).exit_code == 0
    assert (repo / ".exphub" / "guidance.toml").exists()

    r_add = runner.invoke(
        app,
        [
            "guidance",
            "add",
            "--id",
            "cli-added-rule",
            "--title",
            "CLI Added",
            "--body",
            "Always check edge cases.",
            "--target",
            "codex",
            "--tag",
            "java",
            "--config",
            str(cfg_path),
        ],
    )
    assert r_add.exit_code == 0, r_add.output

    r_list = runner.invoke(app, ["guidance", "list", "--harness", "codex", "--json", "--config", str(cfg_path)])
    assert r_list.exit_code == 0, r_list.output
    ids = {r["id"] for r in json.loads(r_list.output)["rules"]}
    assert "cli-added-rule" in ids

    r_sync = runner.invoke(
        app,
        ["sync", "--harness", "codex", "--project", str(proj), "--tag", "java", "--apply", "--config", str(cfg_path)],
    )
    assert r_sync.exit_code == 0, r_sync.output
    agents_content = (proj / "AGENTS.md").read_text(encoding="utf-8")
    assert "cli-added-rule" in agents_content

    assert runner.invoke(app, ["guidance", "toggle", "cli-added-rule", "--config", str(cfg_path)]).exit_code == 0
    assert runner.invoke(app, ["guidance", "remove", "cli-added-rule", "--config", str(cfg_path)]).exit_code == 0
