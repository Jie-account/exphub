"""MCP 反向引用及草稿检查，所有文件均在临时仓库中创建。"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest

from exphub.core.classification import ClassificationOverride, save_classification_manifest
from exphub.core.config import CustomLintRuleConfig, ExpHubConfig, LintConfig, LintRuleOverride
from exphub.core.embedder import Embedder, EmbedderError
from exphub.core.indexer import reindex_repository
from exphub.core.linter import run_lint
from exphub.mcp.server import build_mcp_server

ENTRY = "经验/工程 环境/缓存 同步.md"
TEMPLATE = "模板/操作 记录.md"
NEW = "经验/工程 环境/新 草稿.md"
SECTION = "按目录变化更新元数据，正文变动不影响目录版本，向量缓存只跟随向量变化。"
CONTENT = f"# 缓存同步\n\n多进程共享数据库时按业务版本更新缓存。\n\n## 版本设计\n\n{SECTION}\n"


def write(root: Path, name: str, content: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def config(tmp_path: Path) -> ExpHubConfig:
    repo = tmp_path / "中文 仓库"
    write(repo, ENTRY, CONTENT)
    write(repo, TEMPLATE, "# 操作记录\n\n记录操作。\n")
    return ExpHubConfig(
        repo_path=str(repo), db_path=str(tmp_path / "测试.db"),
        experience_root="经验", template_root="模板", experience_dirs=[], template_dirs=[],
        lint=LintConfig(preset="generic"),
    )


@pytest.fixture
def tools(config):
    mcp, runtime = build_mcp_server(config=config)
    with closing(runtime):
        yield {tool.name: tool.fn for tool in mcp._tool_manager.list_tools()}, runtime.store


def test_backlinks_group_by_source_keep_raw_links_and_respect_visibility(config, tools):
    methods, _ = tools
    detail = methods["get_document_detail"]
    root = config.resolved_repo_path()
    target = "../../" + TEMPLATE
    assert "backlinks" not in detail(doc_id=TEMPLATE)
    assert detail(doc_id=TEMPLATE, include_backlinks=True)["backlinks"] == []
    write(root, ENTRY, f"# 说明\n[一](<{target}>) [二](<{target}#示例>) [三](<{target}>)")
    write(root, TEMPLATE, "# 示例\n[自身](<操作 记录.md>)\n")
    write(root, NEW, f"# 用例\n[引用](<{target}>)")
    write(root, ".agent/隐藏.md", f"[引用](<../{TEMPLATE}>)")
    result = detail(doc_id=TEMPLATE.replace("/", "\\"), include_content=False, include_backlinks=True, backlink_limit=1)
    assert "content" not in result
    assert result["backlink_count"] == 2 and result["backlinks_truncated"]
    assert len(result["backlinks"]) == 1
    all_sources = detail(doc_id=TEMPLATE, include_backlinks=True)
    assert not all_sources["backlinks_truncated"]
    refs = {ref["doc_id"]: ref["raw_targets"] for ref in all_sources["backlinks"]}
    assert refs == {ENTRY: [target, target + "#示例"], NEW: [target]}
    assert detail(doc_id=ENTRY)["linked_documents"][0]["doc_id"] == TEMPLATE
    (root / NEW).unlink()
    (root / TEMPLATE).unlink()
    assert not detail(doc_id=TEMPLATE, include_backlinks=True)["found"]
    write(root, TEMPLATE, "# 恢复\n")
    assert detail(doc_id=TEMPLATE, include_backlinks=True)["backlink_count"] == 1


def test_similarity_exact_summary_sections_and_limits(config, tools):
    methods, store = tools
    find = methods["find_similar_experiences"]
    before = store.get_stats()["telemetry_events"]
    exact = find(content="\ufeff" + CONTENT.replace("\n", "\r\n"))
    assert exact["suggestion"] == "exact_duplicate"
    assert exact["matches"][0]["doc_id"] == ENTRY
    assert exact["checked_count"] == 1 and "semantic" in exact["skipped_checks"]
    summary = find(title="缓存同步", summary="多进程共享数据库时按业务版本更新缓存。")
    assert summary["suggestion"] == "review_for_merge"
    assert summary["matches"][0]["lexical_similarity"] == 1
    assert "sections" in summary["skipped_checks"]
    partial = find(content=f"# 开发流程\n\n先阅读材料。\n\n## 其他主题\n{SECTION}\n")
    assert partial["matches"][0]["matched_sections"] == ["版本设计"]
    assert partial["suggestion"] == "related"
    assert find(content=CONTENT, exclude_doc_id=ENTRY.replace("/", "\\"))["suggestion"] == "no_close_match"
    assert "标题相同" in find(title="缓存同步")["matches"][0]["reasons"]
    assert find(title="改变配色")["matches"] == []
    with pytest.raises(ValueError, match="标题"):
        find()
    write(config.resolved_repo_path(), NEW, CONTENT)
    limited = find(content=CONTENT, top_k=1)
    assert limited["total_matched"] == 2 and limited["truncated"] and len(limited["matches"]) == 1
    assert store.get_stats()["telemetry_events"] == before


@pytest.mark.parametrize(("path", "operation", "rule"), [
    (ENTRY, "create", "target-exists"),
    (NEW, "update", "target-missing"),
    ("../越界.md", "create", "invalid-target-path"),
    ("C:\\其他\\文件.md", "create", "invalid-target-path"),
    ("/root/file.md", "create", "invalid-target-path"),
    ("./.agent/临时.md", "create", "ignored-path"),
    ("资料.txt", "create", "invalid-target-path"),
    ("文件.md/", "create", "invalid-target-path"),
    (ENTRY + "/文档.md", "create", "invalid-target-path"),
])
def test_preflight_path_errors(tools, path, operation, rule):
    methods, _ = tools
    report = methods["validate_draft"](target_path=path, operation=operation, content=CONTENT)
    assert not report["passed"] and report["error_count"] == 1
    assert report["findings"][0]["rule_id"] == rule


def test_preflight_create_matches_real_lint_without_persisting_draft(config):
    root = config.resolved_repo_path()
    write(root, "README.md", f"# 导航\n\n[提前放好链接](<{NEW}>)")
    config.lint = LintConfig(
        preset="zh-k-rules",
        custom_rules=[CustomLintRuleConfig(
            id="need-results", kind="required_section", pattern="处理结果", applies_to=["experience"],
            severity="error", message="补充结果",
        )],
    )
    mcp, runtime = build_mcp_server(config=config)
    with closing(runtime):
        methods = {tool.name: tool.fn for tool in mcp._tool_manager.list_tools()}
        store = runtime.store
        original = store._conn.total_changes
        snapshot = store.get_catalog_snapshot()
        content = CONTENT + "\n[自引](<新 草稿.md>) [模板](<../../模板/操作 记录.md>) [坏链](不存在.md)"
        report = methods["validate_draft"](target_path=NEW.replace("/", "\\"), content=content)
        assert report["target_path"] == NEW
        assert report["predicted_kind"] == "experience" and report["predicted_category"] == "工程 环境"
        assert report["classification_source"] == "canonical_root"
        assert not report["passed"] and report["total_documents_checked"] == 1
        ids = [f["rule_id"] for f in report["findings"]]
        assert "orphan-experience" not in ids and "need-results" in ids
        assert "lexical-duplicate" in ids and ids.count("broken-internal-link") == 1
        assert report["similarity"]["matches"][0]["doc_id"] == ENTRY
        assert not (root / NEW).exists() and store.get_document(NEW) is None
        assert store._conn.total_changes == original and store.get_catalog_snapshot() is snapshot
        assert not store.list_links(source_doc_id="README.md")[0].is_valid
        write(root, NEW, content)
        reindex_repository(config, store)
        actual = run_lint(config, store, target_path=NEW)
        assert report["findings"] == actual.as_dict()["findings"]


def test_update_replaces_old_body_self_links_and_manifest_classification(config):
    root = config.resolved_repo_path()
    path = "其他/待归类.md"
    write(root, path, "# 旧正文\n\n[失效](不存在.md)")
    save_classification_manifest(root, {path: ClassificationOverride(doc_id=path, kind="experience")})
    config.experience_root = ""
    config.experience_dirs = ["经验"]
    mcp, runtime = build_mcp_server(config=config)
    with closing(runtime):
        validate = next(t.fn for t in mcp._tool_manager.list_tools() if t.name == "validate_draft")
        before = runtime.store._conn.total_changes
        result = validate(target_path=path, content=CONTENT, operation="update")
        assert result["classification_source"] == "manifest" and result["manifest_kind"] == "experience"
        assert result["similarity"]["suggestion"] == "exact_duplicate"
        assert result["similarity"]["checked_count"] == 1
        assert not any(f["rule_id"] == "broken-internal-link" for f in result["findings"])
        disabled = validate(target_path=path, content=CONTENT, operation="update", check_duplicates=False)
        assert "similarity" not in disabled and "lexical-duplicate" in disabled["skipped_rules"]
        assert not any("duplicate" in f["rule_id"] for f in disabled["findings"])
        assert runtime.store._conn.total_changes == before
        assert "旧正文" in runtime.store.get_document(path).content


def test_preflight_classification_and_rule_overrides(config, tools):
    methods, _ = tools
    validate = methods["validate_draft"]
    config.lint.overrides["lexical-duplicate"] = LintRuleOverride(severity="error", threshold=0.95)
    report = validate(target_path=NEW, content=CONTENT)
    assert not report["passed"] and report["similarity"]["thresholds"]["lexical"] == 0.95
    report = validate(target_path="经验/分类/子分类/冲突.md", content="---\nkind: template\n---\n# 冲突")
    assert report["predicted_kind"] == "experience" and report["frontmatter_kind"] == "template"
    assert any(f["rule_id"] == "canonical-root-structure" for f in report["findings"])
    assert validate(target_path="未分类.md", content=CONTENT)["predicted_kind"] == "unclassified"
    template = validate(target_path="模板/新模板.md", content=CONTENT)
    assert template["predicted_kind"] == "template" and "similarity" not in template


class DraftEmbedder(Embedder):
    def __init__(self, provider="local"):
        self._provider = provider
        self.calls = []
        self.fail = False

    @property
    def provider(self):
        return self._provider

    @property
    def model_name(self):
        return "test"

    def embed_texts(self, texts):
        self.calls.append(list(texts))
        if self.fail:
            raise EmbedderError("模型加载失败")
        return [[0.0, 1.0] for _ in texts]


@pytest.mark.parametrize("provider", ["local", "api"])
def test_draft_embeddings_are_transient_and_remote_is_opt_in(config, provider):
    embedder = DraftEmbedder(provider)
    write(config.resolved_repo_path(), NEW, "# 已有文档\n\n原文")
    mcp, runtime = build_mcp_server(config=config, embedder=embedder)
    with closing(runtime):
        methods = {tool.name: tool.fn for tool in mcp._tool_manager.list_tools()}
        store = runtime.store
        # 旧正文与另一篇经验的向量正交，预检应使用草稿向量。
        store.upsert_embedding(NEW, provider, "test", [1.0, 0.0], store.get_document(NEW).content_hash)
        store.upsert_embedding(ENTRY, provider, "test", [0.0, 1.0], store.get_document(ENTRY).content_hash)
        before = store._conn.total_changes
        draft = "# 不同标题\n\n另一段全新文字。"
        if provider == "api":
            blocked = methods["find_similar_experiences"](content=draft)
            assert not embedder.calls and "semantic" in blocked["skipped_checks"]
            check = methods["validate_draft"](target_path=NEW, operation="update", content=draft)
            assert "semantic-duplicate" in check["skipped_rules"] and not embedder.calls
        result = methods["validate_draft"](
            target_path=NEW, operation="update", content=draft, allow_remote_embedding=provider == "api",
        )
        assert len(embedder.calls) == 1 and "不同标题" in embedder.calls[0][0]
        assert result["similarity"]["matches"][0]["semantic_similarity"] == 1.0
        assert any(f["rule_id"] == "semantic-duplicate" for f in result["findings"])
        embedder.fail = True
        fallback = methods["find_similar_experiences"](content=CONTENT, allow_remote_embedding=True)
        assert fallback["suggestion"] == "exact_duplicate" and "semantic" in fallback["skipped_checks"]
        assert store._conn.total_changes == before
        embedder.fail = False
        store.upsert_embedding(ENTRY, provider, "test", [0.0, 1.0], "过期")
        stale = methods["find_similar_experiences"](content=draft, exclude_doc_id=NEW, allow_remote_embedding=True)
        assert stale["semantic_checked_count"] == 0 and not stale["matches"]


def test_preflight_external_paths_and_empty_content(config, tools):
    methods, store = tools
    validate = methods["validate_draft"]
    config.lint.preset = "zh-k-rules"
    changes = store._conn.total_changes
    report = validate(target_path=NEW, content="# 资料\n\n[本机](C:/示例/材料.md) [外部](../../../其他.md)")
    assert "broken-external-path" in report["skipped_rules"]
    assert not any(f["rule_id"] == "broken-external-path" for f in report["findings"])
    assert not validate(target_path=NEW, content="\ufeff \n")["passed"]
    assert store._conn.total_changes == changes


def test_large_library_uses_fts_for_section_candidates_without_logging(config):
    root = config.resolved_repo_path()
    for i in range(80):
        write(root, f"经验/其他/{i}.md", f"# 第{i}篇\n\n关于配色与布局的小结 {i}")
    mcp, runtime = build_mcp_server(config=config)
    with closing(runtime):
        find = next(t.fn for t in mcp._tool_manager.list_tools() if t.name == "find_similar_experiences")
        changes = runtime.store._conn.total_changes
        report = find(content=f"# 测试\n\n## 细节\n\n{SECTION}")
        assert report["matches"][0]["doc_id"] == ENTRY
        assert report["matches"][0]["matched_sections"] == ["版本设计"]
        assert 0 < report["section_checked_count"] < report["checked_count"] == 81
        assert "sections" in report["skipped_checks"]
        assert changes == runtime.store._conn.total_changes
