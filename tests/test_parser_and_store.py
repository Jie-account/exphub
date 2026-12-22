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
    assert layout.has_repo_config is False
    assert layout.experience_root == "经验"
    assert layout.template_root == "复用材料"
    assert layout.experience_dirs == []

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "index.db"),
        experience_root=layout.experience_root,
        template_root=layout.template_root,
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

    # Direct file placed immediately inside canonical template_root gets category='root'
    tpl_doc = parse_markdown_file(repo / "复用材料" / "经验整理提示.md", repo, cfg)
    assert tpl_doc.doc_kind == "template"
    assert tpl_doc.category == "root"

    # Meta files have empty category (no fake 'root'/'general')
    meta_doc = parse_markdown_file(repo / "AGENTS.md", repo, cfg)
    assert meta_doc.doc_kind == "meta"
    assert meta_doc.category == ""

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
    import pytest

    # 1. Standard English subfolder repo -> canonical roots detected cleanly
    en_repo = tmp_path / "en_repo"
    (en_repo / "notes").mkdir(parents=True)
    (en_repo / "templates").mkdir(parents=True)
    en_layout = detect_repository_layout(en_repo)
    assert en_layout.has_repo_config is False
    assert en_layout.experience_root == "notes"
    assert en_layout.template_root == "templates"
    assert en_layout.experience_dirs == []
    assert en_layout.template_dirs == []

    # 1b. Multiple conventional experience folders -> auxiliary experience_dirs (no single canonical root)
    multi_repo = tmp_path / "multi_repo"
    (multi_repo / "notes").mkdir(parents=True)
    (multi_repo / "experiences").mkdir(parents=True)
    multi_layout = detect_repository_layout(multi_repo)
    assert multi_layout.experience_root == ""
    assert set(multi_layout.experience_dirs) == {"notes", "experiences"}

    # 2. Completely flat Markdown folder -> leaves unmatched docs `unclassified` until tagged
    flat_repo = tmp_path / "flat_repo"
    flat_repo.mkdir()
    (flat_repo / "docker-networking.md").write_text("# Docker DNS Fix\n\nUse host DNS.\n", encoding="utf-8")
    flat_layout = detect_repository_layout(flat_repo)
    assert flat_layout.has_repo_config is False
    assert flat_layout.experience_root == ""
    assert flat_layout.experience_dirs == []
    assert flat_layout.template_root == ""
    assert flat_layout.template_dirs == []
    assert "AGENTS.md" in flat_layout.meta_files
    assert "来源与维护.md" not in flat_layout.meta_files

    flat_cfg = ExpHubConfig(
        repo_path=str(flat_repo),
        db_path=str(tmp_path / "flat.db"),
        experience_root=flat_layout.experience_root,
        experience_dirs=flat_layout.experience_dirs,
        template_root=flat_layout.template_root,
        template_dirs=flat_layout.template_dirs,
        meta_files=flat_layout.meta_files,
    )
    doc_flat = parse_markdown_file(flat_repo / "docker-networking.md", flat_repo, flat_cfg)
    assert doc_flat.doc_kind == "unclassified"
    assert doc_flat.category == ""

    # 2b. Validation rejects repo root `.` and overlapping canonical roots
    with pytest.raises(ValueError):
        ExpHubConfig(repo_path=str(flat_repo), experience_root=".")
    with pytest.raises(ValueError):
        ExpHubConfig(repo_path=str(flat_repo), experience_root="docs", template_root="docs/tpl")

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


def test_classification_manifest_priority_cjk_paths_and_incremental_flush(tmp_path: Path) -> None:
    from exphub.core.classification import load_classification_manifest
    from exphub.core.indexer import apply_document_classifications
    from exphub.core.search import HybridSearchEngine

    repo = tmp_path / "中文知识库"
    (repo / "杂项文档").mkdir(parents=True)
    loose = repo / "杂项文档" / "环境规范说明.md"
    loose.write_text("# 环境规范说明\n\n统一使用 UTF-8 编码与 POSIX 相对路径。\n", encoding="utf-8")
    fm_locked = repo / "杂项文档" / "显式模板.md"
    fm_locked.write_text("---\nkind: template\n---\n# 显式模板\n\n固定模板正文。\n", encoding="utf-8")

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "cls.db"),
        experience_root="",
        template_root="",
        experience_dirs=[],
        template_dirs=[],
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        assert store.get_document("杂项文档/环境规范说明.md").doc_kind == "unclassified"  # type: ignore[union-attr]
        assert store.get_document("杂项文档/显式模板.md").doc_kind == "template"  # type: ignore[union-attr]

        # Default search still recalls unclassified docs on Day 1
        engine = HybridSearchEngine(cfg, store)
        try:
            resp = engine.search("POSIX 相对路径", top_k=5)
            assert resp.hits and resp.hits[0].doc_id == "杂项文档/环境规范说明.md"
            assert resp.hits[0].doc_kind == "unclassified"
        finally:
            engine.close()

        # Apply classification via manifest -> persists UTF-8 TOML & immediately flushes into SQLite
        res = apply_document_classifications(
            cfg,
            store,
            items=[
                {"doc_id": "杂项文档/环境规范说明.md", "kind": "experience", "note": "人工归类"},
                {"doc_id": "杂项文档/显式模板.md", "kind": "meta"},  # Frontmatter takes precedence -> warning
            ],
        )
        assert res["updated_count"] == 1
        assert res["unclassified_count"] == 0
        assert len(res["warnings"]) == 1
        assert "Frontmatter" in res["warnings"][0]

        manifest = load_classification_manifest(repo)
        assert "杂项文档/环境规范说明.md" in manifest
        assert manifest["杂项文档/环境规范说明.md"].kind == "experience"
        assert manifest["杂项文档/环境规范说明.md"].note == "人工归类"

        # Partial update omitting `note` preserves the existing note cleanly
        apply_document_classifications(
            cfg,
            store,
            items=[{"doc_id": "杂项文档/环境规范说明.md", "kind": "meta"}],
        )
        assert load_classification_manifest(repo)["杂项文档/环境规范说明.md"].note == "人工归类"
        assert store.get_document("杂项文档/环境规范说明.md").doc_kind == "meta"  # type: ignore[union-attr]
        assert store.get_document("杂项文档/环境规范说明.md").category == ""  # type: ignore[union-attr]

        # Subsequent full force reindex preserves manifest classification
        reindex_repository(cfg, store, force=True)
        assert store.get_document("杂项文档/环境规范说明.md").doc_kind == "meta"  # type: ignore[union-attr]

        # Removing override reverts cleanly back to unclassified in SQLite
        reset_res = apply_document_classifications(cfg, store, remove_doc_ids=["杂项文档/环境规范说明.md"])
        assert reset_res["removed_count"] == 1
        assert store.get_document("杂项文档/环境规范说明.md").doc_kind == "unclassified"  # type: ignore[union-attr]


def test_parser_full_frontmatter_override_and_multiline_tags(tmp_path: Path) -> None:
    repo = tmp_path / "fm_repo"
    repo.mkdir()
    md = repo / "custom-entry.md"
    md.write_text(
        """---
title: Avoid Defensive Over-Engineering in Codex
kind: experience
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
    assert doc.category == ""  # category feature disabled when no experience_root is set
    assert doc.title == "Avoid Defensive Over-Engineering in Codex"
    assert "fail fast" in doc.summary
    assert "Codex sessions" in doc.conditions
    assert doc.source_line == "Local Codex review 2026-11-24"
    assert doc.verification_status == "verified"
    assert doc.tags == ["codex", "style"]


def test_parser_english_natural_markdown_zero_frontmatter(tmp_path: Path) -> None:
    repo = tmp_path / "plain_en"
    (repo / "backend" / "spring").mkdir(parents=True)
    (repo / "README.md").write_text("# My Notes\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
    note = repo / "backend" / "spring" / "spring-transaction-proxy.md"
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
        experience_root=layout.experience_root,
        experience_dirs=layout.experience_dirs,
        template_root=layout.template_root,
        template_dirs=layout.template_dirs,
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        res = reindex_repository(cfg, store)
        assert res.total_files == 3

        doc = store.get_document("backend/spring/spring-transaction-proxy.md")
        assert doc is not None
        # Custom folder `backend/` is not a conventional experience dir -> starts `unclassified`
        assert doc.doc_kind == "unclassified"
        assert doc.category == ""
        assert "AOP proxy" in doc.summary
        assert "Spring Boot 3.x" in doc.conditions
        assert doc.verification_status == "verified"
        assert "incident #42" in doc.source_line

        hits = store.search_fts("Spring Transactional proxy", doc_kinds=("experience", "template", "unclassified"))
        assert hits and hits[0].doc_id == "backend/spring/spring-transaction-proxy.md"

        # 1. Auxiliary experience_dirs auto-tags as `experience` WITHOUT enabling category
        cfg_aux = cfg.model_copy(update={"experience_dirs": ["backend"]})
        res_aux = reindex_repository(cfg_aux, store)
        assert res_aux.updated == 1
        aux_doc = store.get_document("backend/spring/spring-transaction-proxy.md")
        assert aux_doc is not None and aux_doc.doc_kind == "experience" and aux_doc.category == ""

        # 2. Canonical experience_root enables 1-level subfolder category (`spring`) and can be toggled OFF
        cfg_root = cfg.model_copy(update={"experience_root": "backend", "experience_dirs": []})
        reindex_repository(cfg_root, store)
        assert store.get_document("backend/spring/spring-transaction-proxy.md").category == "spring"  # type: ignore[union-attr]

        cfg_root_off = cfg_root.model_copy(update={"experience_categories_enabled": False})
        reindex_repository(cfg_root_off, store)
        assert store.get_document("backend/spring/spring-transaction-proxy.md").category == ""  # type: ignore[union-attr]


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


def test_parser_resilient_to_utf8_bom_gbk_and_md_directories(tmp_path: Path) -> None:
    repo = tmp_path / "edge_repo"
    (repo / "weird.md").mkdir(parents=True)
    (repo / "weird.md" / "bom.md").write_bytes(
        "\ufeff---\nkind: template\ntitle: BOM Template\n---\n# Ignored\n\nBody.\n".encode("utf-8")
    )
    (repo / "legacy_gbk.md").write_bytes("# 中文 GBK 文档\n\nGBK 正文内容。\n".encode("gbk"))

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "edge.db"),
        experience_root="",
        experience_dirs=[],
    )
    with ExpHubStore(cfg.resolved_db_path()) as store:
        res = reindex_repository(cfg, store)
        assert res.total_files == 2
        bom_doc = store.get_document("weird.md/bom.md")
        assert bom_doc is not None
        assert bom_doc.doc_kind == "template"
        assert bom_doc.title == "BOM Template"
        gbk_doc = store.get_document("legacy_gbk.md")
        assert gbk_doc is not None
        assert "GBK" in gbk_doc.title


def test_read_markdown_text_normalizes_crlf_line_endings(tmp_path: Path) -> None:
    repo = tmp_path / "line_endings"
    (repo / "经验" / "协作与文档").mkdir(parents=True)
    lf_file = repo / "经验" / "协作与文档" / "lf.md"
    crlf_file = repo / "经验" / "协作与文档" / "crlf.md"

    sample = "# 换行规范测试\n\n更新：2026-11-27\n\n摘要正文段落。\n"
    lf_file.write_bytes(sample.encode("utf-8"))
    crlf_file.write_bytes(sample.replace("\n", "\r\n").encode("utf-8"))

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "le.db"),
        experience_root="经验",
        experience_dirs=[],
    )
    lf_doc = parse_markdown_file(lf_file, repo, cfg)
    crlf_doc = parse_markdown_file(crlf_file, repo, cfg)

    assert lf_doc.content_hash == crlf_doc.content_hash
    assert "\r" not in crlf_doc.content
    assert "\r" not in crlf_doc.source_line
    assert crlf_doc.title == lf_doc.title == "换行规范测试"
    assert crlf_doc.source_line == lf_doc.source_line == "更新：2026-11-27"


def test_extract_summary_skips_leading_fenced_code_block(tmp_path: Path) -> None:
    """模板或文档首段以围栏代码块开头时，摘要提取应跳过代码块内部并提取后续真实说明段落。"""
    repo = tmp_path / "tpl_summary_repo"
    (repo / "templates").mkdir(parents=True)
    tpl = repo / "templates" / "项目约束模板.md"
    tpl.write_text(
        """# 项目约束模板

```markdown
# 对应事项的项目约束

## 占位小节

适用范围与示例正文。
```

逐条核对是否属于用户要求或项目必须遵守的条件，优先写清应采取的行动。

[职责归属判断](../experiences/Agent协作/规则配置与经验如何分开.md)
""",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "tpl_summary.db"),
        template_root="templates",
        template_dirs=[],
    )
    doc = parse_markdown_file(tpl, repo, cfg)
    assert doc.doc_kind == "template"
    assert doc.title == "项目约束模板"
    assert doc.summary == "逐条核对是否属于用户要求或项目必须遵守的条件，优先写清应采取的行动。"
    assert "对应事项的项目约束" not in doc.summary
