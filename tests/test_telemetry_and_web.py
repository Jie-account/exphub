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


def test_telemetry_harness_case_normalization_and_legacy_cleanup(tmp_path: Path) -> None:
    """验证遥测写入自动小写归一化，且旧库中的大小写分裂历史记录在重开库时自动合并清洗。"""
    db_path = tmp_path / "legacy_harness.db"
    with ExpHubStore(db_path) as store:
        # 1. 新写入的大写与带空白 harness 自动归并为小写
        store.record_telemetry("Codex", "search", query="q1", outcome="fts_only", latency_ms=2.0)
        store.record_telemetry(" codex ", "detail_read", outcome="found")
        # 2. 模拟旧库中已存在的未规范化历史记录
        with store._conn:
            store._conn.execute(
                """
                INSERT INTO telemetry_events (
                    timestamp, harness, event_type, query, doc_id, outcome, note, latency_ms
                ) VALUES ('2026-12-01T00:00:00+00:00', 'Codex', 'lint', NULL, NULL, 'passed', NULL, 1.5)
                """
            )
            store._conn.execute(
                """
                INSERT INTO telemetry_events (
                    timestamp, harness, event_type, query, doc_id, outcome, note, latency_ms
                ) VALUES ('2026-12-01T00:00:01+00:00', ' Antigravity ', 'search', 'q2', NULL, 'fts_only', NULL, 3.0)
                """
            )

    # 3. 重新打开数据库时自动清洗历史脏值，各端汇总与筛选不再分裂
    with ExpHubStore(db_path) as reopened:
        raw_harnesses = {
            row[0]
            for row in reopened._conn.execute("SELECT DISTINCT harness FROM telemetry_events").fetchall()
        }
        assert raw_harnesses == {"codex", "antigravity"}

        report = summarize_telemetry(reopened)
        assert report.by_harness == {"codex": 3, "antigravity": 1}

        filtered = summarize_telemetry(reopened, harness="CODEX")
        assert filtered.harness_filter == "codex"
        assert filtered.total_events == 3
        assert filtered.by_harness == {"codex": 3}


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
        assert "linked_documents" not in doc

        readme_doc = service.get_document("README.md")
        assert readme_doc is not None
        assert {item["doc_id"] for item in readme_doc["linked_documents"]} == {
            "经验/工程与环境/gradle.md",
            "经验/协作与文档/cold.md",
        }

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


def test_portable_repo_config_clone_onboard_and_mcp_hot_reload(tmp_path: Path) -> None:
    import os
    import time

    from exphub.core.config import LintRuleOverride, default_repo_config_path, load_config, save_config
    from exphub.mcp.server import build_mcp_server

    # 1. Zero-intrusion on an unconfigured flat repo with no dir rules & no lint enabled
    flat_repo = tmp_path / "flat-notes"
    flat_repo.mkdir()
    (flat_repo / "note.md").write_text("# Quick Note\n\nBody.\n", encoding="utf-8")
    flat_cfg_path = tmp_path / "flat_machine" / "config.toml"
    _, flat_svc, flat_store = create_web_app(
        config=ExpHubConfig(repo_path="", db_path=str(tmp_path / "flat_machine" / "index.db")),
        config_path=flat_cfg_path,
    )
    try:
        flat_res = flat_svc.onboard_repository(str(flat_repo), embedder_mode="none")
        assert flat_res["initialized"] is True
        assert not default_repo_config_path(flat_repo).exists()
        assert flat_svc.get_lint()["active_rule_count"] == 0
        assert flat_svc.get_lint()["total_rule_count"] == 8
    finally:
        flat_svc.close()
        flat_store.close()

    # 2. Machine A: structured repo -> fixed two-bucket model automatically writes `<repo>/.exphub/repo.toml`
    repo = tmp_path / "project-experience-library"
    (repo / "experiences" / "infra").mkdir(parents=True)
    (repo / "templates").mkdir(parents=True)
    (repo / "experiences" / "infra" / "fix.md").write_text(
        "# DNS Fix\n\nFlush cache.\n\nSee [Broken](missing.md).\n",
        encoding="utf-8",
    )
    (repo / "templates" / "tpl.md").write_text("# Reusable Template\n\nBody.\n", encoding="utf-8")

    cfg_a_path = tmp_path / "machine_a" / "config.toml"
    db_a_path = tmp_path / "machine_a" / "index.db"
    cfg_a = ExpHubConfig(repo_path="", db_path=str(db_a_path))
    web_app_a, svc_a, store_a = create_web_app(config=cfg_a, config_path=cfg_a_path)
    try:
        route_paths = {route.path for route in web_app_a.routes}
        assert {"/api/rules/custom", "/api/rules/save", "/api/rules/restore", "/api/config/open-folder"}.issubset(route_paths)

        onboard_a = svc_a.onboard_repository(str(repo), embedder_mode="none", watcher_enabled=False)
        assert onboard_a["initialized"] is True
        assert svc_a.get_lint()["active_rule_count"] == 0
        assert svc_a.get_lint()["total_rule_count"] == 8
        assert load_config(cfg_a_path).watcher.enabled is False

        repo_toml = default_repo_config_path(repo)
        assert repo_toml.exists()  # auto-created because experience_root/template_root were detected
        assert "experience_root" not in cfg_a_path.read_text(encoding="utf-8")  # local config stays lean

        # Verify open_config_folder dry_run for both machine & project buckets
        opened_m = svc_a.open_config_folder("machine", dry_run=True)
        assert opened_m["opened"] is True and opened_m["path"].endswith("config.toml")
        opened_p = svc_a.open_config_folder("project", dry_run=True)
        assert opened_p["opened"] is True and opened_p["path"].endswith("repo.toml")

        # Unified save_lint_rule handles editing engine rules, declarative field rules, and new rules identically
        svc_a.save_lint_rule(
            {
                "id": "broken-internal-link",
                "kind": "broken_internal_link",
                "enabled": True,
                "severity": "error",
                "description": "内部链接不可失效",
            }
        )
        svc_a.update_lint_config(rule_id="missing-conditions", enabled=True, severity="warning")
        # Editing `missing-summary` applies_to to include template actually enforces it on templates!
        svc_a.save_lint_rule(
            {
                "id": "missing-summary",
                "kind": "required_field",
                "enabled": True,
                "severity": "info",
                "applies_to": "experience, template",
                "pattern": "summary",
                "description": "经验与模板均需写摘要",
            }
        )
        # Creating a brand-new declarative rule via unified save_lint_rule
        svc_a.save_lint_rule(
            {
                "id": "forbid-todo",
                "kind": "forbidden_regex",
                "severity": "info",
                "enabled": True,
                "applies_to": "experience",
                "pattern": "FIXME_TOKEN",
                "description": "Do not leave FIXME_TOKEN in experiences.",
            }
        )
        # Deleting and re-adding an engine rule seamlessly via unified save_lint_rule
        del_eng = svc_a.delete_lint_rule("lexical-duplicate")
        assert all(r["rule_id"] != "lexical-duplicate" for r in del_eng["rules"]["rules"])
        readded = svc_a.save_lint_rule(
            {
                "kind": "lexical_duplicate",
                "enabled": False,
                "severity": "warning",
                "threshold": 0.7,
                "description": "词法查重",
            }
        )
        assert any(r["rule_id"] == "lexical-duplicate" and r["threshold"] == 0.7 for r in readded["rules"]["rules"])

        # Delete `missing-summary` so remaining active rules match expectations
        svc_a.delete_lint_rule("missing-summary")
        restored = svc_a.restore_removed_lint_rules()
        assert restored["rules"]["removed_builtin_rules"] == []
        assert any(r["rule_id"] == "missing-summary" and r["enabled"] is False for r in restored["rules"]["rules"])

        repo_toml_text = repo_toml.read_text(encoding="utf-8")
        assert "[lint.rules.broken-internal-link]" in repo_toml_text
        assert "[lint.rules.missing-conditions]" in repo_toml_text
        assert 'id = "forbid-todo"' in repo_toml_text
        assert "code =" not in repo_toml_text
        assert "repo_path" not in repo_toml_text
        lint_a = svc_a.get_lint()
        assert lint_a["active_rule_count"] == 3
        assert lint_a["error_count"] == 1
        assert lint_a["warning_count"] == 1

        # Deleting a custom rule removes it cleanly
        svc_a.delete_lint_rule("forbid-todo")
        assert svc_a.get_lint()["active_rule_count"] == 2
    finally:
        svc_a.close()
        store_a.close()

    # 3. Machine B: brand-new config/db pointing to the cloned repo auto-inherits `.exphub/repo.toml`!
    cfg_b_path = tmp_path / "machine_b" / "config.toml"
    db_b_path = tmp_path / "machine_b" / "index.db"
    cfg_b = ExpHubConfig(repo_path="", db_path=str(db_b_path))
    _, svc_b, store_b = create_web_app(config=cfg_b, config_path=cfg_b_path)
    try:
        probed = svc_b.probe_repository(str(repo))
        assert probed["has_repo_config"] is True
        assert probed["detected"]["active_lint_rules"] == 2
        assert probed["detected"]["experience_root"] == "experiences"
        assert probed["detected"]["template_root"] == "templates"

        onboard_b = svc_b.onboard_repository(str(repo), embedder_mode="none", use_form_dirs=False)
        assert onboard_b["detected"]["has_repo_config"] is True
        assert svc_b.get_lint()["active_rule_count"] == 2
        assert svc_b.get_lint()["error_count"] == 1
        assert load_config(cfg_b_path).clean_experience_root() == "experiences"
        assert load_config(cfg_b_path).lint.overrides["broken-internal-link"].description == "内部链接不可失效"
    finally:
        svc_b.close()
        store_b.close()

    # 4. MCP server hot-reloads when `.exphub/repo.toml` changes (even if local config.toml wasn't touched!)
    mcp, runtime = build_mcp_server(config_path=cfg_b_path)
    try:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        st_before = tools["get_index_status"].fn()
        assert st_before["repo_config_active"] is True
        assert st_before["active_lint_rules"] == 2

        # Mutate only `.exphub/repo.toml` and bump mtime
        repo_toml = default_repo_config_path(repo)
        reloaded_b = load_config(cfg_b_path)
        reloaded_b.lint.overrides["missing-source"] = LintRuleOverride(enabled=True, severity="info")
        save_config(reloaded_b, cfg_b_path)
        bumped = time.time() + 3.0
        os.utime(repo_toml, (bumped, bumped))

        st_after = tools["get_index_status"].fn()
        assert st_after["active_lint_rules"] == 3
    finally:
        runtime.close()


def test_telemetry_prune_and_overview_ui_contract(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    cfg, _ = _seed_analytics_repo(tmp_path)
    web_app, service, store = create_web_app(config=cfg)
    try:
        route_paths = {route.path for route in web_app.routes}
        assert "/api/telemetry/prune" in route_paths

        # 1. Store-level validation & boundary checks
        for bad_val in (-1, True):
            try:
                store.prune_telemetry(bad_val)  # type: ignore[arg-type]
                raise AssertionError(f"Expected ValueError for {bad_val!r}")
            except ValueError:
                pass

        with TestClient(web_app) as client:
            # 2. Verify UI contract: all 4 overview sections sit in single-column stack and are collapsed by default
            html = client.get("/").text
            assert 'class="overview-stack"' in html
            for card_id in ("ov-card-harness", "ov-card-top", "ov-card-zombie", "ov-card-recent"):
                assert f'class="card overview-card" id="{card_id}"' in html
            assert 'id="recent-events-count"' in html
            assert 'id="btn-telemetry-prune"' in html
            assert 'id="telemetry-prune-modal"' in html
            assert 'id="prune-keep-input"' in html
            assert 'href="/static/styles.css"' in html
            assert 'src="/static/js/overview-search.js"' in html
            assert client.get("/static/styles.css").status_code == 200
            overview_js = client.get("/static/js/overview-search.js")
            assert overview_js.status_code == 200
            assert "/api/telemetry/prune" in overview_js.text

            # 3. Invalid payloads rejected with HTTP 400
            for bad_payload in ({}, {"keep_recent": -2}, {"keep_recent": True}, {"keep_recent": "abc"}, {"keep_recent": 1.5}):
                resp_bad = client.post("/api/telemetry/prune", json=bad_payload)
                assert resp_bad.status_code == 400, bad_payload

            # 4. Keep more than current total (5) deletes 0 rows
            resp_noop = client.post("/api/telemetry/prune", json={"keep_recent": 10})
            assert resp_noop.status_code == 200
            d_noop = resp_noop.json()
            assert d_noop["before_count"] == 5
            assert d_noop["deleted_count"] == 0
            assert d_noop["remaining_count"] == 5
            assert d_noop["overview"]["telemetry"]["total_events"] == 5

            # 5. Keep latest 2 rows removes earliest 3 and preserves exact latest 2 IDs
            before_ids = [ev["id"] for ev in d_noop["overview"]["telemetry"]["recent_events"]]
            expected_kept_ids = before_ids[:2]  # recent_events is ordered DESC by id

            resp_keep2 = client.post("/api/telemetry/prune", json={"keep_recent": 2})
            assert resp_keep2.status_code == 200
            d_keep2 = resp_keep2.json()
            assert d_keep2["before_count"] == 5
            assert d_keep2["deleted_count"] == 3
            assert d_keep2["remaining_count"] == 2
            assert d_keep2["overview"]["telemetry"]["total_events"] == 2
            kept_ids = [ev["id"] for ev in d_keep2["overview"]["telemetry"]["recent_events"]]
            assert kept_ids == expected_kept_ids

            # 6. Keep 0 clears all remaining telemetry events
            resp_clear = client.post("/api/telemetry/prune", json={"keep_recent": 0})
            assert resp_clear.status_code == 200
            d_clear = resp_clear.json()
            assert d_clear["deleted_count"] == 2
            assert d_clear["remaining_count"] == 0
            assert d_clear["overview"]["telemetry"]["total_events"] == 0
            assert d_clear["overview"]["telemetry"]["recent_events"] == []
    finally:
        service.close()
        store.close()


def test_entry_template_api_mcp_sync_and_ui_contract(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    from exphub.core.config import WatcherConfig, save_config
    from exphub.mcp.server import build_mcp_server

    # 使用含中文目录名验证 Windows 中文路径与 UTF-8 规范
    repo = tmp_path / "中文经验库"
    (repo / "experiences" / "工程排障").mkdir(parents=True)
    (repo / "experiences" / "工程排障" / "示例.md").write_text("# 示例\n\n摘要。\n", encoding="utf-8")

    cfg_path = tmp_path / "config.toml"
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "tpl.db"),
        experience_root="experiences",
        experience_dirs=[],
        lint=LintConfig(preset="zh-k-rules"),
        watcher=WatcherConfig(enabled=True, poll_interval_seconds=10.0, debounce_seconds=0.5),
    )
    save_config(cfg, cfg_path)

    web_app, service, store = create_web_app(config=cfg, config_path=cfg_path)
    mcp, runtime = build_mcp_server(config_path=cfg_path)
    try:
        route_paths = {route.path for route in web_app.routes}
        assert {
            "/api/entry-template",
            "/api/entry-template/reset",
            "/api/entry-template/workflow-hint",
            "/api/entry-template/workflow-hint/reset",
        }.issubset(route_paths)

        tools = {t.name: t for t in mcp._tool_manager.list_tools()}

        with TestClient(web_app) as client:
            # 1. 验证前端「经验模板」页面结构契约（菜单栏位于质量体检与 Agent 指令之间）
            html = client.get("/").text
            idx_lint = html.index('data-tab="lint"')
            idx_tpl = html.index('data-tab="template">经验模板</button>')
            idx_guidance = html.index('data-tab="guidance"')
            assert idx_lint < idx_tpl < idx_guidance
            for marker in (
                'id="tab-template"',
                'id="tpl-mode-pill"',
                'id="tpl-editor" class="template-editor" readonly',
                'id="btn-tpl-edit"',
                'id="btn-tpl-cancel-edit"',
                'id="btn-tpl-save" type="button" style="display:none;"',
                'id="btn-tpl-reset"',
                'id="tpl-builtin-modal"',
                'id="tpl-reset-modal"',
                'class="overview-stack" id="tpl-context-stack"',
                'class="card overview-card" id="tpl-card-editor"',
                'class="card overview-card" id="tpl-card-rules"',
                'class="card overview-card" id="tpl-card-workflow"',
                'id="wf-source-pill"',
                'id="wf-mode-pill"',
                'id="tpl-workflow-hint" class="template-editor template-workflow-editor" readonly',
                'id="btn-wf-edit"',
                'id="btn-wf-save"',
                'id="btn-wf-reset"',
                'id="wf-builtin-modal"',
                'id="wf-reset-modal"',
                'class="card overview-card" id="tpl-json-card"',
                'src="/static/js/template.js"',
            ):
                assert marker in html
            tpl_js = client.get("/static/js/template.js")
            assert tpl_js.status_code == 200
            assert "/api/entry-template" in tpl_js.text

            # 验证「Agent 指令库」区块复用可折叠卡片且默认收起（不含 expanded）
            assert 'class="card overview-card" id="guidance-lib-card"' in html
            assert "toggleGuidanceCard('guidance-lib-card')" in html
            guidance_js = client.get("/static/js/guidance-sync.js")
            assert guidance_js.status_code == 200
            assert "function toggleGuidanceCard(" in guidance_js.text
            assert "showToast(savedMsg" in guidance_js.text

            # 验证「知识图谱」经验正文按分类默认折叠契约、重绘提示重置、聚合边线宽及弹窗关联文档区
            assert 'id="graph-cat-fold-controls"' in html
            assert 'id="btn-graph-expand-cats"' in html
            assert 'id="btn-graph-collapse-cats"' in html
            assert 'id="modal-linked-wrap"' in html
            graph_js = client.get("/static/js/graph.js")
            assert graph_js.status_code == 200
            assert "const graphExpandedCategories = new Set()" in graph_js.text
            assert "function toggleGraphCategory(" in graph_js.text
            assert "function setAllGraphCategories(" in graph_js.text
            assert 'data-base-width="' in graph_js.text
            assert 'document.getElementById("modal-linked-wrap")' in graph_js.text

            # 2. 初始状态为内置默认模板且不主动污染仓库目录
            r_init = client.get("/api/entry-template")
            assert r_init.status_code == 200
            d_init = r_init.json()
            assert d_init["template_source"] == "builtin"
            assert d_init["custom_file_exists"] is False
            assert d_init["repo_exists"] is True
            assert d_init["active_rule_count"] > 0
            assert d_init["template_markdown"] == d_init["builtin_template_markdown"]
            assert d_init["workflow_hint_source"] == "builtin"
            assert d_init["custom_workflow_hint_exists"] is False
            assert d_init["workflow_hint"] == d_init["builtin_workflow_hint"]
            assert d_init["mcp_payload"]["template_source"] == "builtin"
            assert d_init["mcp_payload"]["workflow_hint_source"] == "builtin"
            assert not (repo / ".exphub" / "entry-template.md").exists()
            assert not (repo / ".exphub" / "workflow-hint.md").exists()

            # 3. 空正文或非法字段被拒绝（HTTP 400）
            assert client.post("/api/entry-template", json={"template_markdown": "   \r\n\t  "}).status_code == 400
            assert client.post("/api/entry-template", json={"template_markdown": 123}).status_code == 400
            assert client.post("/api/entry-template", json={}).status_code == 400
            assert client.post("/api/entry-template/workflow-hint", json={"workflow_hint": "  \r\n "}).status_code == 400
            assert client.post("/api/entry-template/workflow-hint", json={"workflow_hint": 123}).status_code == 400
            assert client.post("/api/entry-template/workflow-hint", json={}).status_code == 400

            # 4. 保存自定义中文模板（含 CRLF 自动归一为 LF + UTF-8 编码），并即时生效于 MCP get_entry_template
            custom_md = "# <自定义问题标题>\r\n\r\n首段结论。\r\n\r\n## 处理步骤\r\n\r\n1. 步骤一\r\n"
            r_save = client.post("/api/entry-template", json={"template_markdown": custom_md})
            assert r_save.status_code == 200
            d_save = r_save.json()
            assert d_save["saved"] is True
            assert d_save["template_source"] == "repo-custom"
            assert d_save["custom_file_exists"] is True
            assert "# <自定义问题标题>" in d_save["template_markdown"]

            tpl_file = repo / ".exphub" / "entry-template.md"
            assert tpl_file.exists()
            raw_bytes = tpl_file.read_bytes()
            assert b"\r\n" not in raw_bytes
            assert raw_bytes.decode("utf-8").startswith("# <自定义问题标题>\n")

            # MCP 端无需重启即可读到最新自定义模板
            mcp_tpl = tools["get_entry_template"].fn()
            assert mcp_tpl["template_source"] == "repo-custom"
            assert "# <自定义问题标题>" in mcp_tpl["template_markdown"]

            # open_config_folder(scope="entry_template") 选中文件
            opened = service.open_config_folder("entry_template", dry_run=True)
            assert opened["opened"] is True
            assert opened["selected_file"] is True
            assert opened["path"].endswith("entry-template.md")

            # 5. 恢复内置默认模板后删除自定义文件，且 MCP 立即回退内置模板
            r_reset = client.post("/api/entry-template/reset")
            assert r_reset.status_code == 200
            d_reset = r_reset.json()
            assert d_reset["reset"] is True
            assert d_reset["removed"] is True
            assert d_reset["template_source"] == "builtin"
            assert d_reset["custom_file_exists"] is False
            assert not tpl_file.exists()
            assert tools["get_entry_template"].fn()["template_source"] == "builtin"

            # 幂等重复重置依然成功
            r_reset_again = client.post("/api/entry-template/reset")
            assert r_reset_again.status_code == 200
            assert r_reset_again.json()["removed"] is False

            # 5.5 保存自定义中文写入指引（CRLF -> LF + UTF-8），并即时热生效于 MCP 与重置恢复
            custom_wf = "1. 先查重。\r\n2. 写入新经验后，自动完成经验库最新版本推送。\r\n"
            r_wf_save = client.post("/api/entry-template/workflow-hint", json={"workflow_hint": custom_wf})
            assert r_wf_save.status_code == 200
            d_wf_save = r_wf_save.json()
            assert d_wf_save["saved"] is True
            assert d_wf_save["workflow_hint_source"] == "repo-custom"
            assert d_wf_save["custom_workflow_hint_exists"] is True
            assert "自动完成经验库最新版本推送" in d_wf_save["workflow_hint"]

            wf_file = repo / ".exphub" / "workflow-hint.md"
            assert wf_file.exists()
            wf_raw = wf_file.read_bytes()
            assert b"\r\n" not in wf_raw
            assert wf_raw.decode("utf-8").startswith("1. 先查重。\n")

            mcp_wf = tools["get_entry_template"].fn()
            assert mcp_wf["workflow_hint_source"] == "repo-custom"
            assert "自动完成经验库最新版本推送" in mcp_wf["workflow_hint"]

            opened_wf = service.open_config_folder("workflow_hint", dry_run=True)
            assert opened_wf["opened"] is True
            assert opened_wf["selected_file"] is True
            assert opened_wf["path"].endswith("workflow-hint.md")

            r_wf_reset = client.post("/api/entry-template/workflow-hint/reset")
            assert r_wf_reset.status_code == 200
            d_wf_reset = r_wf_reset.json()
            assert d_wf_reset["reset"] is True
            assert d_wf_reset["removed"] is True
            assert d_wf_reset["workflow_hint_source"] == "builtin"
            assert d_wf_reset["custom_workflow_hint_exists"] is False
            assert not wf_file.exists()
            assert tools["get_entry_template"].fn()["workflow_hint_source"] == "builtin"

            r_wf_reset_again = client.post("/api/entry-template/workflow-hint/reset")
            assert r_wf_reset_again.status_code == 200
            assert r_wf_reset_again.json()["removed"] is False
    finally:
        runtime.close()
        service.close()
        store.close()

    # 6. 未接入仓库时只读返回内置模板，拒绝写入
    empty_cfg = ExpHubConfig(repo_path="", db_path=str(tmp_path / "empty_tpl.db"))
    empty_app, empty_svc, empty_store = create_web_app(config=empty_cfg, config_path=tmp_path / "empty_cfg.toml")
    try:
        with TestClient(empty_app) as client:
            d_empty = client.get("/api/entry-template").json()
            assert d_empty["repo_exists"] is False
            assert d_empty["template_source"] == "builtin"
            assert client.post("/api/entry-template", json={"template_markdown": "# Test"}).status_code == 400
            assert client.post("/api/entry-template/workflow-hint", json={"workflow_hint": "1. Step"}).status_code == 400
    finally:
        empty_svc.close()
        empty_store.close()


def test_resolve_exphub_cli_path_falls_back_to_path_for_pyw_bootstrap(
    tmp_path: Path, monkeypatch
) -> None:
    """模拟 Windows 基础 pythonw.exe + launch_desktop.pyw 场景，验证能从 PATH 还原 .venv 的 exphub 绝对路径。"""
    import os
    import sys

    from exphub.web.app import _resolve_exphub_cli_path

    base_py_dir = tmp_path / "base_python"
    base_py_dir.mkdir()
    fake_pythonw = base_py_dir / ("pythonw.exe" if sys.platform == "win32" else "python3")
    fake_pythonw.write_text("", encoding="utf-8")

    venv_scripts = tmp_path / "exphub" / ".venv" / "Scripts"
    venv_scripts.mkdir(parents=True)
    exe_name = "exphub.exe" if sys.platform == "win32" else "exphub"
    fake_exphub = venv_scripts / exe_name
    fake_exphub.write_text("", encoding="utf-8")
    if sys.platform != "win32":
        fake_exphub.chmod(0o755)

    monkeypatch.setattr(sys, "executable", str(fake_pythonw))
    monkeypatch.setenv("PATH", str(venv_scripts))
    assert Path(_resolve_exphub_cli_path()) == fake_exphub.resolve()

    # 若 PATH 与基础解释器目录均不含可执行文件，则回退为默认命令名
    monkeypatch.setenv("PATH", os.fspath(tmp_path / "empty_bin"))
    assert _resolve_exphub_cli_path() == "exphub"
