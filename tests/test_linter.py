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
                # Dynamically disable one built-in rule and tune another (legacy `code` ignored cleanly)
                "missing-verification-status": LintRuleOverride(enabled=False),
                "orphan-experience": LintRuleOverride(severity="error", description="自定义孤儿经验说明"),
            },
            custom_rules=[
                CustomLintRuleConfig(
                    id="no-user-home-path",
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
    assert reloaded.lint.overrides["orphan-experience"].description == "自定义孤儿经验说明"
    assert len(reloaded.lint.custom_rules) == 1
    assert reloaded.lint.custom_rules[0].id == "no-user-home-path"

    with ExpHubStore(reloaded.resolved_db_path()) as store:
        reindex_repository(reloaded, store)
        report = run_lint(reloaded, store)

    assert report.passed is False
    rule_ids = {f.rule_id for f in report.findings}

    # Built-in broken link + overridden orphan + lexical duplicate + custom regex all fired
    assert "broken-internal-link" in rule_ids
    assert "orphan-experience" in rule_ids
    assert "lexical-duplicate" in rule_ids
    assert "no-user-home-path" in rule_ids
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


def test_entry_template_unified_bilingual_and_custom_repo_override(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "experiences").mkdir(parents=True)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        experience_root="experiences",
        experience_dirs=[],
        lint=LintConfig(
            overrides={"broken-internal-link": LintRuleOverride(enabled=True, severity="error")},
            custom_rules=[
                CustomLintRuleConfig(
                    id="require-rollback",
                    severity="warning",
                    kind="required_section",
                    pattern="Rollback",
                    message="Include a Rollback section.",
                )
            ],
        ),
    )
    guidance = render_entry_template(cfg)
    assert guidance.template_source == "builtin"
    assert guidance.active_rule_count == 2
    assert "Applicability" in guidance.template_markdown
    assert "来源与适用条件" in guidance.template_markdown
    assert "---" not in guidance.template_markdown
    active_ids = {r["rule_id"] for r in guidance.active_rules}
    assert active_ids == {"broken-internal-link", "require-rollback"}

    # Optional repo-level `.exphub/entry-template.md` cleanly overrides the built-in template
    custom_tpl = repo / ".exphub" / "entry-template.md"
    custom_tpl.parent.mkdir(parents=True, exist_ok=True)
    custom_tpl.write_text("# Custom Team ADR\n\n## Context\n\n## Decision\n", encoding="utf-8")
    custom_guidance = render_entry_template(cfg)
    assert custom_guidance.template_source == "repo-custom"
    assert "# Custom Team ADR" in custom_guidance.template_markdown
    assert custom_guidance.workflow_hint_source == "builtin"

    # Optional repo-level `.exphub/workflow-hint.md` cleanly overrides built-in workflow guidance
    custom_wf = repo / ".exphub" / "workflow-hint.md"
    custom_wf.write_text("1. 自定义步骤一\n2. 写入新经验后自动推送至远端仓库。\n", encoding="utf-8")
    custom_wf_guidance = render_entry_template(cfg)
    assert custom_wf_guidance.workflow_hint_source == "repo-custom"
    assert "自动推送至远端仓库" in custom_wf_guidance.workflow_hint


def test_default_lint_config_starts_all_rules_off(tmp_path: Path) -> None:
    repo = _build_lint_repo(tmp_path)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "default_off.db"),
        experience_dirs=["经验"],
    )
    assert cfg.lint.preset == "none"
    specs, _ = resolve_rule_plan(cfg)
    rule_ids = {s.rule_id for s in specs}
    # Curated 8 default built-in rules (Chinese descriptions); retired 4 stay hidden on fresh repos
    assert len(specs) == 8
    assert all(not s.enabled for s in specs)
    assert all(any("\u4e00" <= ch <= "\u9fff" for ch in s.description) for s in specs)
    for retired in (
        "broken-external-path",
        "orphan-experience",
        "missing-verification-status",
        "unclassified-documents",
    ):
        assert retired not in rule_ids

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        report = run_lint(cfg, store)
    assert report.active_rule_count == 0
    assert report.total_rule_count == 8
    assert report.findings == []


def test_builtin_rule_edit_remove_restore_and_compat_rules_preservation(tmp_path: Path) -> None:
    from exphub.core.linter import list_removed_builtin_rules

    repo = _build_lint_repo(tmp_path)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "compat.db"),
        experience_dirs=["经验"],
        lint=LintConfig(
            preset="none",
            removed_rules=["missing-summary"],
            overrides={
                "broken-internal-link": LintRuleOverride(
                    enabled=True,
                    severity="warning",
                    description="自定义内部链接检查说明",
                ),
                # Legacy/personal retired rules still execute seamlessly when explicitly configured
                "orphan-experience": LintRuleOverride(enabled=True, severity="info"),
                "broken-external-path": LintRuleOverride(enabled=True, severity="info"),
            },
        ),
    )
    specs, _ = resolve_rule_plan(cfg)
    spec_by_id = {s.rule_id: s for s in specs}
    assert "missing-summary" not in spec_by_id
    assert "orphan-experience" in spec_by_id
    assert "broken-external-path" in spec_by_id
    assert spec_by_id["broken-internal-link"].description == "自定义内部链接检查说明"
    assert [r["rule_id"] for r in list_removed_builtin_rules(cfg)] == ["missing-summary"]

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        report = run_lint(cfg, store)
    assert report.active_rule_count == 3
    assert any(f.rule_id == "broken-internal-link" for f in report.findings)
    assert any(f.rule_id == "orphan-experience" for f in report.findings)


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
    assert any(f.rule_id == "broken-external-path" for f in report.findings)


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
