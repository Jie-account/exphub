"""Tests for ExpHub v0.3 telemetry analytics, CLI stats, and local Web dashboard service."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from exphub.cli.main import app
from exphub.core.config import ExpHubConfig, LintConfig
from exphub.core.indexer import reindex_repository
from exphub.core.store import ExpHubStore
from exphub.core.telemetry import summarize_telemetry
from exphub.web import DashboardService, create_web_app


def _seed_analytics_repo(tmp_path: Path) -> tuple[ExpHubConfig, Path]:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "协作与文档").mkdir(parents=True)

    (repo / "README.md").write_text(
        "# Root\n\n"
        "- [Gradle](经验/工程与环境/gradle.md)\n"
        "- [Cold](经验/协作与文档/cold.md)\n",
        encoding="utf-8",
    )
    (repo / "经验" / "工程与环境" / "gradle.md").write_text(
        "# Gradle 缓存问题\n\n升级到 Gradle 9.1 修复。\n\n## 适用条件\n\n已验证。\n\n更新：2026-11-25；来源：test。\n",
        encoding="utf-8",
    )
    (repo / "经验" / "协作与文档" / "cold.md").write_text(
        "# 冷门经验条目\n\n从未被检索过的条目。\n\n## 适用条件\n\n已验证。\n\n更新：2026-11-25；来源：test。\n",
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
        store.record_telemetry("codex", "search", query="Gradle", doc_id="经验/工程与环境/gradle.md", outcome="fts_only", latency_ms=4.2)
        store.record_telemetry("codex", "detail_read", doc_id="经验/工程与环境/gradle.md", outcome="found")
        store.record_telemetry("codex", "feedback", doc_id="经验/工程与环境/gradle.md", outcome="adopted")
        store.record_telemetry("antigravity", "feedback", doc_id="经验/工程与环境/gradle.md", outcome="needs_revision", note="Update version")
        store.record_telemetry("codex", "lint", outcome="passed", latency_ms=6.0)

    return cfg, repo


def test_telemetry_summary_metrics_and_zombie_detection(tmp_path: Path) -> None:
    cfg, _ = _seed_analytics_repo(tmp_path)
    with ExpHubStore(cfg.resolved_db_path()) as store:
        report = summarize_telemetry(store)

    assert report.total_events == 5
    assert report.by_harness == {"codex": 4, "antigravity": 1}
    assert report.adoption_rate == 0.5
    assert report.avg_search_latency_ms == 4.2
    assert report.avg_lint_latency_ms == 6.0
    assert report.active_experience_count == 1
    assert report.total_experience_count == 2
    assert report.coverage_rate == 0.5

    assert len(report.top_entries) == 1
    assert report.top_entries[0].doc_id == "经验/工程与环境/gradle.md"
    assert len(report.flagged_entries) == 1
    assert len(report.zombie_entries) == 1
    assert report.zombie_entries[0].doc_id == "经验/协作与文档/cold.md"

    # Harness filter narrows correctly
    with ExpHubStore(cfg.resolved_db_path()) as store:
        codex_only = summarize_telemetry(store, harness="codex")
    assert codex_only.total_events == 4
    assert codex_only.adoption_rate == 1.0


def test_dashboard_service_and_starlette_routes(tmp_path: Path) -> None:
    cfg, _ = _seed_analytics_repo(tmp_path)
    web_app, service, store = create_web_app(config=cfg)
    try:
        # Verify Starlette route wiring & HTML static asset existence
        route_paths = {route.path for route in web_app.routes}
        assert {
            "/",
            "/api/overview",
            "/api/search",
            "/api/document",
            "/api/lint",
            "/api/rules",
            "/api/graph",
            "/api/feedback",
        }.issubset(route_paths)

        # Verify all DashboardService endpoints without loading any embedding model
        overview = service.get_overview()
        assert overview["embedder_loaded"] is False
        assert overview["lint_summary"]["passed"] is True
        assert overview["telemetry"]["total_events"] == 5

        search_res = service.search("Gradle 缓存")
        assert search_res["hits"]
        assert search_res["hits"][0]["doc_id"] == "经验/工程与环境/gradle.md"

        doc = service.get_document("经验/工程与环境/gradle.md")
        assert doc is not None and "Gradle 9.1" in doc["content"]

        rules = service.get_rules()
        assert rules["preset"] == "zh-k-rules"
        assert len(rules["rules"]) >= 9

        graph = service.get_graph()
        assert len(graph["nodes"]) == 3
        assert len(graph["edges"]) == 2
        node_by_id = {n["id"]: n for n in graph["nodes"]}
        assert node_by_id["README.md"]["tier"] == 0
        assert node_by_id["README.md"]["label"] == "README.md"
        assert node_by_id["README.md"]["out_degree"] == 2
        assert node_by_id["经验/工程与环境/gradle.md"]["tier"] == 2
        assert node_by_id["经验/工程与环境/gradle.md"]["label"] == "gradle.md"
        assert node_by_id["经验/工程与环境/gradle.md"]["in_degree"] == 1
        assert all(e["kind"] == "hierarchy" for e in graph["edges"])

        # Duplicate basenames across directories fall back to full relative path
        sub_readme = Path(cfg.repo_path) / "经验" / "工程与环境" / "README.md"
        sub_readme.write_text("# Sub Index\n", encoding="utf-8")
        service.reindex(force=False)
        dup_nodes = {n["id"]: n for n in service.get_graph()["nodes"]}
        assert dup_nodes["README.md"]["label"] == "README.md"
        assert dup_nodes["经验/工程与环境/README.md"]["label"] == "经验/工程与环境/README.md"
        assert dup_nodes["经验/工程与环境/gradle.md"]["label"] == "gradle.md"

        fb = service.submit_feedback(entry_id="经验/协作与文档/cold.md", outcome="helpful")
        assert fb["recorded"] is True
    finally:
        service.close()
        store.close()


def test_dashboard_config_crud_lint_toggle_and_mcp_hot_reload(tmp_path: Path) -> None:
    import os
    import time

    from exphub.core.config import load_config, save_config
    from exphub.mcp.server import build_mcp_server

    cfg, _ = _seed_analytics_repo(tmp_path)
    cfg_path = tmp_path / "config.toml"
    save_config(cfg, cfg_path)

    web_app, service, store = create_web_app(config_path=cfg_path)
    try:
        route_paths = {route.path for route in web_app.routes}
        assert {"/api/config", "/api/config/unload-embedder", "/api/rules/update"}.issubset(route_paths)

        initial = service.get_config()
        assert initial["config"]["embedder"]["mode"] == "none"
        assert initial["repo_exists"] is True

        # Switch embedder mode none -> local with custom TTL and verify persistence + rebuild
        updated = service.update_config(
            {
                "embedder": {
                    "mode": "local",
                    "fallback_to_fts": True,
                    "local": {"model_name": "BAAI/bge-small-zh-v1.5", "idle_ttl_seconds": 120},
                }
            }
        )
        assert updated["saved"] is True
        assert updated["config"]["embedder"]["mode"] == "local"
        assert updated["config"]["embedder"]["local"]["idle_ttl_seconds"] == 120
        assert updated["needs_vector_reindex"] is True
        assert service.search_engine.embedder.provider == "local"
        assert load_config(cfg_path).embedder.mode == "local"

        unloaded = service.unload_embedder()
        assert unloaded["embedder_loaded"] is False

        # Toggle an individual lint rule OFF and change severity via UI API
        lint_res = service.update_lint_config(rule_id="broken-internal-link", enabled=False, severity="info")
        assert lint_res["saved"] is True
        reloaded = load_config(cfg_path)
        assert reloaded.lint.overrides["broken-internal-link"].enabled is False
        assert reloaded.lint.overrides["broken-internal-link"].severity == "info"

        # Switch preset via UI API
        preset_res = service.update_lint_config(preset="generic")
        assert preset_res["rules"]["preset"] == "generic"
        assert load_config(cfg_path).lint.preset == "generic"

        # Verify reveal_file path-containment security & dry_run resolution
        assert "/api/reveal-file" in route_paths
        revealed = service.reveal_file("经验/工程与环境/gradle.md", dry_run=True)
        assert revealed["revealed"] is True
        assert revealed["path"].endswith("gradle.md")
        try:
            service.reveal_file("../../outside.txt", dry_run=True)
            raise AssertionError("Expected ValueError for path traversal")
        except ValueError:
            pass

        # Verify lint findings include actionable Chinese suggestions
        bad_doc = Path(cfg.repo_path) / "经验" / "工程与环境" / "incomplete.md"
        bad_doc.write_text("# 不完整条目\n", encoding="utf-8")
        lint_report = service.get_lint(reindex_first=True)
        assert lint_report["findings"]
        assert all(f.get("suggestion") for f in lint_report["findings"])
    finally:
        service.close()
        store.close()

    # Verify MCP server hot-reloads config.toml changes on disk without restart
    mcp, runtime = build_mcp_server(config_path=cfg_path)
    try:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        status_before = tools["get_index_status"].fn()
        assert status_before["embedder_mode"] == "local"
        assert status_before["lint_preset"] == "generic"

        # Mutate config.toml externally (simulating Desktop Client save) and bump mtime
        disk_cfg = load_config(cfg_path)
        disk_cfg.embedder.mode = "none"
        disk_cfg.lint.preset = "zh-k-rules"
        save_config(disk_cfg, cfg_path)
        bumped = time.time() + 2.0
        os.utime(cfg_path, (bumped, bumped))

        status_after = tools["get_index_status"].fn()
        assert status_after["embedder_mode"] == "none"
        assert status_after["lint_preset"] == "zh-k-rules"
    finally:
        runtime.close()


def test_web_first_run_onboarding_on_flat_vault(tmp_path: Path) -> None:
    from exphub.core.config import load_config

    cfg_path = tmp_path / "fresh_config.toml"
    empty_cfg = ExpHubConfig(repo_path="", db_path=str(tmp_path / "fresh.db"))
    web_app, service, store = create_web_app(config=empty_cfg, config_path=cfg_path)
    try:
        route_paths = {route.path for route in web_app.routes}
        assert "/api/probe-repo" in route_paths
        assert "/api/onboard" in route_paths
        assert "/api/classifications" in route_paths
        assert "/api/classifications/update" in route_paths
        assert service.get_overview()["repo_exists"] is False

        vault = tmp_path / "obsidian_vault"
        (vault / "snippets").mkdir(parents=True)
        (vault / "redis-timeout.md").write_text("# Redis Timeout Fix\n\nRaise socket timeout.\n", encoding="utf-8")
        (vault / "snippets" / "pr.md").write_text("# PR Template\n\nChecklist.\n", encoding="utf-8")

        probed = service.probe_repository(str(vault))
        assert "snippets" in probed["subfolders"]
        assert probed["detected"]["experience_root"] == ""

        # 1. Onboarding with auxiliary template_dirs and no experience_root -> unmatched files stay `unclassified`, categories OFF
        onboarded = service.onboard_repository(
            str(vault),
            embedder_mode="none",
            template_dirs="snippets",
            use_form_dirs=True,
        )
        assert onboarded["initialized"] is True
        assert onboarded["detected"]["experience_root"] == ""
        assert onboarded["detected"]["experience_categories_enabled"] is False
        assert onboarded["detected"]["template_dirs"] == ["snippets"]
        assert onboarded["unclassified_count"] == 1
        assert onboarded["reindex"]["total_files"] == 2
        assert service.get_overview()["repo_exists"] is True
        assert service.get_overview()["unclassified_count"] == 1
        assert load_config(cfg_path).repo_path == str(vault.resolve())

        # 2. Classification management API inspects & updates classifications atomically (category stays "" without experience_root)
        cls_before = service.get_classifications()
        assert cls_before["counts_by_kind"]["unclassified"] == 1
        assert cls_before["counts_by_kind"]["template"] == 1
        assert cls_before["experience_categories_enabled"] is False

        cls_after = service.update_classifications(
            items=[{"doc_id": "redis-timeout.md", "kind": "experience", "note": "web UI"}],
        )
        assert cls_after["updated_count"] == 1
        assert cls_after["unclassified_count"] == 0
        assert cls_after["classifications"]["counts_by_kind"]["experience"] == 1
        assert cls_after["classifications"]["counts_by_source"]["manifest"] == 1

        # 3. Switching to canonical template_root enables template categories (`root` for direct child)
        service.update_config({"template_root": "snippets", "template_dirs": ""})
        assert store.get_document("snippets/pr.md").category == "root"  # type: ignore[union-attr]
        assert service.get_classifications()["template_categories_enabled"] is True
    finally:
        service.close()
        store.close()


def test_cli_stats_command(tmp_path: Path) -> None:
    cfg, _ = _seed_analytics_repo(tmp_path)
    cfg_path = tmp_path / "config.toml"
    from exphub.core.config import save_config

    save_config(cfg, cfg_path)
    runner = CliRunner()

    res_text = runner.invoke(app, ["stats", "--config", str(cfg_path)])
    assert res_text.exit_code == 0, res_text.output
    assert "Top Hit Experiences" in res_text.output
    assert "Cold / Zombie Experiences" in res_text.output

    res_json = runner.invoke(app, ["stats", "--harness", "codex", "--json", "--config", str(cfg_path)])
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.output)
    assert data["harness_filter"] == "codex"
    assert data["total_events"] == 4
