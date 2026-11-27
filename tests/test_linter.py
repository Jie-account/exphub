"""Tests for ExpHub's configurable dynamic Linter engine, presets, overrides, and custom rules."""

from __future__ import annotations

from pathlib import Path

from exphub.core.config import (
    CustomLintRuleConfig,
    ExpHubConfig,
    LintConfig,
    LintRuleOverride,
    load_config,
    save_config,
)
from exphub.core.indexer import reindex_repository
from exphub.core.linter import resolve_rule_plan, run_lint
from exphub.core.store import ExpHubStore
from exphub.core.templates import render_entry_template


def _build_lint_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "README.md").write_text(
        "# 经验库\n\n- [有效条目](经验/工程与环境/有效条目.md)\n",
        encoding="utf-8",
    )
    (repo / "经验" / "工程与环境" / "有效条目.md").write_text(
        """# Windows 下 Gradle 变换缓存移动失败排查

按最内层 AccessDeniedException 定位 Gradle 变换缓存移动失败问题并升级官方兼容版本。

## 来源与适用条件

适用于 Windows 下 Gradle 8.13 构建，升级 9.1.0 后测试通过。

- [坏链](不存在的文档.md)

更新：2026-11-24；来源：本地记录 C:\\Users\\alice\\secret.log。
""",
        encoding="utf-8",
    )
    # Near-duplicate & orphan entry (not linked from README, missing source/conditions)
    (repo / "经验" / "工程与环境" / "重复孤儿条目.md").write_text(
        """# Windows 下 Gradle 变换缓存移动失败排查指南

按最内层 AccessDeniedException 定位 Gradle 变换缓存移动失败问题并升级官方兼容版本。
""",
        encoding="utf-8",
    )
    return repo


def test_dynamic_presets_overrides_and_custom_rules_roundtrip(tmp_path: Path) -> None:
    repo = _build_lint_repo(tmp_path)
    cfg_path = tmp_path / "config.toml"

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
        lint=LintConfig(
            preset="zh-k-rules",
            overrides={
                # Dynamically disable one built-in rule and tune another
                "missing-verification-status": LintRuleOverride(enabled=False),
                "orphan-experience": LintRuleOverride(severity="error", code="CUSTOM-IDX"),
            },
            custom_rules=[
                CustomLintRuleConfig(
                    id="no-user-home-path",
                    code="PRIV-1",
                    severity="error",
                    applies_to=["experience"],
                    kind="forbidden_regex",
                    pattern=r"[A-Za-z]:[\\/]Users[\\/]",
                    message="Personal user home path must be anonymized.",
                )
            ],
        ),
    )

    save_config(cfg, cfg_path)
    reloaded = load_config(cfg_path)
    assert reloaded.lint.preset == "zh-k-rules"
    assert reloaded.lint.overrides["missing-verification-status"].enabled is False
    assert reloaded.lint.overrides["orphan-experience"].code == "CUSTOM-IDX"
    assert len(reloaded.lint.custom_rules) == 1
    assert reloaded.lint.custom_rules[0].id == "no-user-home-path"

    with ExpHubStore(reloaded.resolved_db_path()) as store:
        reindex_repository(reloaded, store)
        report = run_lint(reloaded, store)

    assert report.passed is False
    rule_ids = {f.rule_id for f in report.findings}
    codes = {f.code for f in report.findings}

    # Built-in broken link + overridden orphan + lexical duplicate + custom regex all fired
    assert "broken-internal-link" in rule_ids
    assert "orphan-experience" in rule_ids
    assert "CUSTOM-IDX" in codes
    assert "lexical-duplicate" in rule_ids
    assert "no-user-home-path" in rule_ids
    assert "PRIV-1" in codes
    # Dynamically disabled rule must NOT fire
    assert "missing-verification-status" not in rule_ids
    # Semantic duplicate gracefully skipped in mode=none
    assert "semantic-duplicate" in report.skipped_rules


def test_lint_preset_none_starts_empty_and_allows_selective_enable(tmp_path: Path) -> None:
    repo = _build_lint_repo(tmp_path)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        experience_dirs=["经验"],
        lint=LintConfig(
            preset="none",
            overrides={"broken-internal-link": LintRuleOverride(enabled=True, severity="warning")},
        ),
    )
    specs, _ = resolve_rule_plan(cfg)
    enabled_ids = [s.rule_id for s in specs if s.enabled]
    assert enabled_ids == ["broken-internal-link"]

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        report = run_lint(cfg, store)

    assert report.passed is True  # downgraded to warning -> no errors
    assert report.warning_count == 1
    assert report.findings[0].rule_id == "broken-internal-link"


def test_semantic_duplicate_fires_when_cached_vectors_exist(tmp_path: Path) -> None:
    repo = _build_lint_repo(tmp_path)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        experience_dirs=["经验"],
        lint=LintConfig(preset="generic"),
    )
    cfg.embedder.mode = "local"

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        model = cfg.embedder.local.model_name
        store.upsert_embedding("经验/工程与环境/有效条目.md", "local", model, [1.0, 0.0], "h1")
        store.upsert_embedding("经验/工程与环境/重复孤儿条目.md", "local", model, [0.99, 0.05], "h2")
        report = run_lint(cfg, store)

    assert any(f.rule_id == "semantic-duplicate" for f in report.findings)


def test_entry_template_reflects_profile_and_dynamic_rules() -> None:
    cfg = ExpHubConfig(
        schema_profile="generic",
        experience_dirs=["notes"],
        lint=LintConfig(
            preset="generic",
            custom_rules=[
                CustomLintRuleConfig(
                    id="require-rollback",
                    code="OPS-1",
                    severity="warning",
                    kind="required_section",
                    pattern="Rollback",
                    message="Include a Rollback section.",
                )
            ],
        ),
    )
    guidance = render_entry_template(cfg)
    assert guidance.profile == "generic"
    assert "---" in guidance.template_markdown
    active_ids = {r["rule_id"] for r in guidance.active_rules}
    assert "require-rollback" in active_ids

    zh_guidance = render_entry_template(cfg, profile="zh-natural")
    assert "## 来源与适用条件" in zh_guidance.template_markdown


def test_broken_external_path_rule_optional_in_zh_k_rules(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "README.md").write_text("# Root\n\n- [A](经验/工程与环境/a.md)\n", encoding="utf-8")
    (repo / "经验" / "工程与环境" / "a.md").write_text(
        "# 条目 A\n\n摘要。\n\n## 适用条件\n\n已验证。\n\n- [外部](<E:/definitely/missing/file.md>)\n\n更新：2026-11-25。\n",
        encoding="utf-8",
    )
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        experience_dirs=["经验"],
        lint=LintConfig(preset="zh-k-rules"),
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        report = run_lint(cfg, store)

    assert report.passed is True
    assert any(f.rule_id == "broken-external-path" and f.code == "K2-EXT" for f in report.findings)


def test_unclassified_and_stale_classification_lint_rules(tmp_path: Path) -> None:
    from exphub.core.classification import ClassificationOverride, save_classification_manifest

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "loose-note.md").write_text("# Loose Note\n\nNo sections yet.\n", encoding="utf-8")
    save_classification_manifest(
        repo,
        {
            "deleted-folder/old-file.md": ClassificationOverride(
                doc_id="deleted-folder/old-file.md",
                kind="meta",
                note="legacy",
            )
        },
    )
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        experience_dirs=[],
        lint=LintConfig(preset="zh-k-rules"),
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        report = run_lint(cfg, store)

    assert report.passed is True
    rule_ids = {f.rule_id for f in report.findings}
    assert "unclassified-documents" in rule_ids
    assert "stale-classification-entries" in rule_ids
    # Experience-only rules must NOT spam unclassified documents
    assert "missing-conditions" not in rule_ids
    assert "missing-source" not in rule_ids


def test_canonical_root_structure_lint_rule(tmp_path: Path) -> None:
    repo = tmp_path / "root_repo"
    (repo / "经验" / "工程与环境" / "Windows子层").mkdir(parents=True)
    (repo / "经验" / "错误类型.md").write_text("---\nkind: meta\n---\n# 错放文档\n\n摘要。\n", encoding="utf-8")
    (repo / "经验" / "工程与环境" / "Windows子层" / "过深文档.md").write_text(
        "# 过深文档\n\n摘要。\n",
        encoding="utf-8",
    )
    (repo / "杂项.md").write_text("---\nkind: experience\n---\n# 目录外经验\n\n摘要。\n", encoding="utf-8")

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "root.db"),
        experience_root="经验",
        experience_dirs=[],
        lint=LintConfig(preset="generic"),
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        report = run_lint(cfg, store)

    root_findings = [f for f in report.findings if f.rule_id == "canonical-root-structure"]
    assert len(root_findings) == 3
    flagged_ids = {f.doc_id for f in root_findings}
    assert "经验/工程与环境/Windows子层/过深文档.md" in flagged_ids
    assert "经验/错误类型.md" in flagged_ids
    assert "杂项.md" in flagged_ids


def test_incremental_reindex_refreshes_inbound_links_on_move_and_restore(tmp_path: Path) -> None:
    repo = tmp_path / "move_repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "协作与文档").mkdir(parents=True)

    target_old = repo / "经验" / "工程与环境" / "目标条目.md"
    target_old.write_text("# 目标条目\n\n摘要。\n", encoding="utf-8")
    referrer = repo / "经验" / "协作与文档" / "引用方.md"
    referrer.write_text(
        "# 引用方\n\n参考[目标](../工程与环境/目标条目.md)。\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "move.db"),
        experience_root="经验",
        experience_dirs=[],
        lint=LintConfig(preset="generic"),
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        assert run_lint(cfg, store).passed is True
        assert store.get_stats()["broken_internal_links"] == 0

        # Move target to another category WITHOUT touching referrer
        target_new = repo / "经验" / "协作与文档" / "目标条目.md"
        target_old.rename(target_new)

        # Incremental reindex (force=False) must still invalidate referrer's cached link immediately
        res_move = reindex_repository(cfg, store, force=False)
        assert res_move.added == 1 and res_move.removed == 1 and res_move.unchanged == 1
        assert store.get_stats()["broken_internal_links"] == 1
        report_broken = run_lint(cfg, store)
        assert report_broken.passed is False
        assert any(
            f.rule_id == "broken-internal-link" and f.doc_id == "经验/协作与文档/引用方.md"
            for f in report_broken.findings
        )

        # Moving target back heals referrer's link automatically on incremental reindex
        target_new.rename(target_old)
        reindex_repository(cfg, store, force=False)
        assert store.get_stats()["broken_internal_links"] == 0
        assert run_lint(cfg, store).passed is True
