"""Tests for Markdown parsing, Chinese paths, incremental reindex, and CJK+EN FTS5."""

from __future__ import annotations

from pathlib import Path

from exphub.core.config import ExpHubConfig, detect_repository_layout
from exphub.core.indexer import reindex_repository
from exphub.core.parser import parse_markdown_file
from exphub.core.store import ExpHubStore, tokenize_for_fts


def _create_sample_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "项目经验库"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "协作与文档").mkdir(parents=True)
    (repo / "复用材料").mkdir(parents=True)

    (repo / "README.md").write_text(
        "# 项目经验库\n\n总入口索引。\n\n- [Gradle 问题](经验/工程与环境/Windows下Gradle缓存目录无法移动时怎样处理.md)\n",
        encoding="utf-8",
    )
    (repo / "AGENTS.md").write_text("# 项目经验库维护约束\n\n- K1 约束\n", encoding="utf-8")
    (repo / "复用材料" / "经验整理提示.md").write_text("# 经验整理提示\n\n模板内容。\n", encoding="utf-8")

    (repo / "经验" / "工程与环境" / "Windows下Gradle缓存目录无法移动时怎样处理.md").write_text(
        """# Windows 下 Gradle 缓存目录无法移动时怎样处理

先按最内层异常定位构建阶段，再用官方兼容组合选择修复版本。如果最内层是 `AccessDeniedException`，应先核查 Gradle 变换缓存问题。

## 来源与适用条件

该条经验针对 Windows 下 Gradle 8.13 构建的变换缓存失败问题，升级到 Gradle 9.1.0 后测试通过。

- [官方文档](https://github.com/gradle/gradle/issues/31438)
- [原项目记录](<E:/nonexistent/t004-build.md>)
- [协作规则](../协作与文档/规则配置与经验如何分开.md)
- [坏链示例](不存在的文件.md)

更新：2026-10-29；来源：task-widget S-002。
""",
        encoding="utf-8",
    )

    (repo / "经验" / "协作与文档" / "规则配置与经验如何分开.md").write_text(
        """# 规则配置与经验如何分开

**先判断内容的职责和适用范围，再确定它的存放位置。**适用于整理用户约定、项目规则和经验。

## 来源与适用条件

归属以当前项目要求为依据。来源及验证范围见[总入口](../../README.md)。

更新：2026-10-28。
""",
        encoding="utf-8",
    )
    return repo


def test_tokenize_for_fts_mixed_cjk_and_ascii() -> None:
    tokens = tokenize_for_fts("Windows 下 Gradle 缓存目录报 6000 AccessDeniedException")
    assert "windows" in tokens
    assert "gradle" in tokens
    assert "6000" in tokens
    assert "accessdeniedexception" in tokens
    assert "缓存" in tokens
    assert "目录" in tokens


def test_parser_extracts_fields_and_links(tmp_path: Path) -> None:
    repo = _create_sample_repo(tmp_path)
    layout = detect_repository_layout(repo)
    assert layout.schema_profile == "zh-natural"
    assert layout.experience_dirs == ["经验"]

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        schema_profile=layout.schema_profile,
        experience_dirs=layout.experience_dirs,
        template_dirs=layout.template_dirs,
    )
    md_file = repo / "经验" / "工程与环境" / "Windows下Gradle缓存目录无法移动时怎样处理.md"

    doc = parse_markdown_file(md_file, repo, cfg)

    assert doc.doc_id == "经验/工程与环境/Windows下Gradle缓存目录无法移动时怎样处理.md"
    assert doc.doc_kind == "experience"
    assert doc.category == "工程与环境"
    assert doc.title == "Windows 下 Gradle 缓存目录无法移动时怎样处理"
    assert "AccessDeniedException" in doc.summary
    assert "Gradle 8.13" in doc.conditions
    assert doc.verification_status == "verified"
    assert "task-widget" in doc.source_line

    internal_links = [lnk for lnk in doc.links if lnk.target_kind == "internal"]
    assert len(internal_links) == 2
    assert sum(1 for lnk in internal_links if lnk.is_valid) == 1
    assert sum(1 for lnk in internal_links if not lnk.is_valid) == 1


def test_incremental_reindex_and_fts_search(tmp_path: Path) -> None:
    repo = _create_sample_repo(tmp_path)
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))

    with ExpHubStore(cfg.resolved_db_path()) as store:
        first = reindex_repository(cfg, store)
        assert first.total_files == 5
        assert first.added == 5
        assert first.updated == 0
        assert first.removed == 0

        # Second run with no file changes should skip all upserts
        second = reindex_repository(cfg, store)
        assert second.unchanged == 5
        assert second.added == 0
        assert second.updated == 0

        # Modify one file and delete another
        target = repo / "经验" / "协作与文档" / "规则配置与经验如何分开.md"
        target.write_text(target.read_text(encoding="utf-8") + "\n补充待验证说明。\n", encoding="utf-8")
        (repo / "复用材料" / "经验整理提示.md").unlink()

        third = reindex_repository(cfg, store)
        assert third.updated == 1
        assert third.removed == 1
        assert third.unchanged == 3

        # Mixed Chinese + English FTS5 query
        hits = store.search_fts("Gradle 缓存 异常", doc_kinds=("experience",))
        assert hits
        assert hits[0].doc_id == "经验/工程与环境/Windows下Gradle缓存目录无法移动时怎样处理.md"

        stats = store.get_stats()
        assert stats["broken_internal_links"] == 1


def test_parser_handles_permission_error_on_external_path(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    md = repo / "经验" / "工程与环境" / "权限链接测试.md"
    md.write_text("# 权限链接测试\n\n见[外部规则](<C:/restricted/AGENTS.md>)。\n", encoding="utf-8")

    orig_exists = Path.exists

    def _fake_exists(self: Path) -> bool:
        if "restricted" in str(self):
            raise PermissionError("Access denied")
        return orig_exists(self)

    monkeypatch.setattr(Path, "exists", _fake_exists)

    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    doc = parse_markdown_file(md, repo, cfg)
    ext_links = [lnk for lnk in doc.links if lnk.target_kind == "external_path"]
    assert len(ext_links) == 1
    assert ext_links[0].is_valid is False


def test_parser_treats_custom_uri_schemes_as_external_urls(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    md = repo / "uri-test.md"
    md.write_text(
        "# URI Test\n\nSee [Chat](chatgpt-conversation://abc-123) and [Obsidian](obsidian://open?vault=x).\n",
        encoding="utf-8",
    )
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    doc = parse_markdown_file(md, repo, cfg)
    assert len(doc.links) == 2
    assert all(lnk.target_kind == "external_url" and lnk.is_valid for lnk in doc.links)


def test_parser_conditions_prefers_applicability_body_over_reference_section(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    md = repo / "经验" / "工程与环境" / "gradle.md"
    md.write_text(
        """# Gradle 变换缓存问题

首段摘要。

## 本例的判断与处理

该条经验针对具有上述异常形态的 Windows Gradle 构建，版本修复的结果以当前环境为验证范围。

## 原文与验证依据

- [官方问题 #31438](https://github.com/gradle/gradle/issues/31438)
""",
        encoding="utf-8",
    )
    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"), experience_dirs=["经验"])
    doc = parse_markdown_file(md, repo, cfg)
    assert "Windows Gradle 构建" in doc.conditions
    assert "31438" not in doc.conditions


def test_detect_repository_layout_generic_and_flat(tmp_path: Path) -> None:
    # 1. Standard English subfolder repo
    en_repo = tmp_path / "en_repo"
    (en_repo / "notes").mkdir(parents=True)
    (en_repo / "templates").mkdir(parents=True)
    en_layout = detect_repository_layout(en_repo)
    assert en_layout.schema_profile == "generic"
    assert en_layout.experience_dirs == ["notes"]
    assert en_layout.template_dirs == ["templates"]

    # 2. Completely flat Markdown folder
    flat_repo = tmp_path / "flat_repo"
    flat_repo.mkdir()
    (flat_repo / "docker-networking.md").write_text("# Docker DNS Fix\n\nUse host DNS.\n", encoding="utf-8")
    flat_layout = detect_repository_layout(flat_repo)
    assert flat_layout.schema_profile == "generic"
    assert flat_layout.experience_dirs == ["."]
    assert flat_layout.template_dirs == []
    assert "AGENTS.md" in flat_layout.meta_files
    assert "来源与维护.md" not in flat_layout.meta_files

    # 3. Configurable meta_files (zero personal hardcoding in parser)
    (flat_repo / "GOVERNANCE.md").write_text("# Repo Governance\n", encoding="utf-8")
    default_cfg = ExpHubConfig(repo_path=str(flat_repo), db_path=str(tmp_path / "m1.db"))
    assert parse_markdown_file(flat_repo / "GOVERNANCE.md", flat_repo, default_cfg).doc_kind == "experience"
    custom_meta_cfg = ExpHubConfig(
        repo_path=str(flat_repo),
        db_path=str(tmp_path / "m2.db"),
        meta_files=[*default_cfg.meta_files, "GOVERNANCE.md"],
    )
    assert parse_markdown_file(flat_repo / "GOVERNANCE.md", flat_repo, custom_meta_cfg).doc_kind == "meta"

    # 4. README.md and legacy `kind: index` frontmatter unify cleanly into `meta`
    (flat_repo / "README.md").write_text("# Vault Home\n", encoding="utf-8")
    (flat_repo / "legacy-nav.md").write_text("---\nkind: index\n---\n# Legacy Index\n", encoding="utf-8")
    assert parse_markdown_file(flat_repo / "README.md", flat_repo, default_cfg).doc_kind == "meta"
    assert parse_markdown_file(flat_repo / "legacy-nav.md", flat_repo, default_cfg).doc_kind == "meta"


def test_parser_full_frontmatter_override_and_multiline_tags(tmp_path: Path) -> None:
    repo = tmp_path / "fm_repo"
    repo.mkdir()
    md = repo / "custom-entry.md"
    md.write_text(
        """---
title: Avoid Defensive Over-Engineering in Codex
kind: experience
category: agent-guidance
summary: Keep error handling minimal and fail fast instead of wrapping every helper in broad try/except blocks.
conditions: Applies to Codex sessions editing internal Python/Java modules.
source: Local Codex review 2026-11-24
status: verified
tags:
  - codex
  - style
---

# Ignored Heading

Full details here.
""",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    doc = parse_markdown_file(md, repo, cfg)

    assert doc.doc_kind == "experience"
    assert doc.category == "agent-guidance"
    assert doc.title == "Avoid Defensive Over-Engineering in Codex"
    assert "fail fast" in doc.summary
    assert "Codex sessions" in doc.conditions
    assert doc.source_line == "Local Codex review 2026-11-24"
    assert doc.verification_status == "verified"
    assert doc.tags == ["agent-guidance", "codex", "style"]


def test_parser_english_natural_markdown_zero_frontmatter(tmp_path: Path) -> None:
    repo = tmp_path / "plain_en"
    (repo / "backend").mkdir(parents=True)
    (repo / "README.md").write_text("# My Notes\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
    note = repo / "backend" / "spring-transaction-proxy.md"
    note.write_text(
        """# Spring @Transactional Self-Invocation Pitfall

Calling an annotated method from another method in the same bean bypasses the Spring AOP proxy.

## Applicability

Applies to Spring Boot 3.x services using default proxy-based AOP. Verified on JDK 21.

Source: Payment service incident #42.
""",
        encoding="utf-8",
    )

    layout = detect_repository_layout(repo)
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        schema_profile=layout.schema_profile,
        experience_dirs=layout.experience_dirs,
        template_dirs=layout.template_dirs,
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        res = reindex_repository(cfg, store)
        assert res.total_files == 3

        doc = store.get_document("backend/spring-transaction-proxy.md")
        assert doc is not None
        assert doc.doc_kind == "experience"
        assert doc.category == "backend"
        assert "AOP proxy" in doc.summary
        assert "Spring Boot 3.x" in doc.conditions
        assert doc.verification_status == "verified"
        assert "incident #42" in doc.source_line

        hits = store.search_fts("Spring Transactional proxy", doc_kinds=("experience",))
        assert hits and hits[0].doc_id == "backend/spring-transaction-proxy.md"


def test_empty_or_missing_db_auto_builds_index_across_search_mcp_and_web(tmp_path: Path) -> None:
    from exphub.core.search import HybridSearchEngine
    from exphub.mcp.server import build_mcp_server
    from exphub.web import create_web_app

    repo = tmp_path / "vault"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "工程与环境" / "gradle.md").write_text(
        "# Gradle 缓存锁定\n\n升级 Gradle 9.1 修复 Windows 缓存目录移动失败。\n",
        encoding="utf-8",
    )

    # 1. Fresh missing index.db auto-populates on first HybridSearchEngine.search()
    db_search = tmp_path / "auto_search.db"
    assert not db_search.exists()
    cfg_search = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(db_search),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
    )
    with ExpHubStore(db_search) as store:
        engine = HybridSearchEngine(cfg_search, store)
        resp = engine.search("Gradle 缓存锁定", top_k=3)
        assert resp.hits and resp.hits[0].doc_id == "经验/工程与环境/gradle.md"
        assert store.get_stats()["total_documents"] == 1

    # 2. Fresh missing index.db auto-populates on MCP server startup (including handshake instructions)
    db_mcp = tmp_path / "auto_mcp.db"
    cfg_mcp = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(db_mcp),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
    )
    mcp, runtime = build_mcp_server(config=cfg_mcp)
    try:
        assert "Gradle 缓存锁定" in (mcp.instructions or "")
        assert runtime.store.get_stats()["total_documents"] == 1
        assert runtime.embedder.is_loaded is False
    finally:
        runtime.close()

    # 3. Fresh missing index.db auto-populates on Web/Desktop DashboardService startup
    db_web = tmp_path / "auto_web.db"
    cfg_web = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(db_web),
        schema_profile="zh-natural",
        experience_dirs=["经验"],
    )
    _, service, store = create_web_app(config=cfg_web)
    try:
        overview = service.get_overview()
        assert overview["stats"]["total_documents"] == 1
        assert overview["embedder_loaded"] is False
    finally:
        service.close()
        store.close()
