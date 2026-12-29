"""扫描范围从磁盘配置到界面、监听和增量索引的回归测试。"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from exphub.cli.main import app as cli
from exphub.core.config import (
    ExpHubConfig, LintRuleOverride, WatcherConfig, load_config, save_config, save_repo_config,
)
from exphub.core.embedder import LocalOnnxEmbedder
from exphub.core.indexer import apply_document_classifications, reindex_repository
from exphub.core.linter import run_lint
from exphub.core.parser import scan_markdown_files
from exphub.core.store import ExpHubStore
from exphub.core.watcher import capture_repo_fingerprint
from exphub.mcp.server import build_mcp_server
from exphub.web import create_web_app
from exphub.web.service import DashboardService


def make_repo(base: Path, *paths: str) -> ExpHubConfig:
    root = base / "中文 经验库"
    root.mkdir(parents=True)
    for path in paths:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# {target.stem}\n\n测试内容\n", encoding="utf-8")
    return ExpHubConfig(
        repo_path=str(root), db_path=str(base / "test.db"), experience_dirs=[], template_dirs=[],
        watcher=WatcherConfig(enabled=False),
    )


def test_pruning_paths_and_watcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = make_repo(
        tmp_path, "archive/x.md", "docs/archive/x.md", "docs/test/x.md", "docs/testing/x.md",
        "资料/临时 记录.md", "资料/其他.MD", "a/SKILL.md", "b/SKILL.md", "README.md",
    )
    root = cfg.resolved_repo_path()
    cfg = ExpHubConfig.model_validate({
        **cfg.model_dump(),
        "ignored_dirs": ["archive", "archive"],
        "ignored_dir_paths": [r".\docs\test", "docs//test/"],
        "ignored_files": [r"资料\临时 记录.md", "./资料/临时 记录.md", "a/SKILL.md"],
    })
    assert cfg.ignored_dirs == ["archive"]
    assert cfg.ignored_dir_paths == ["docs/test/"]
    assert cfg.ignored_files == ["资料/临时 记录.md", "a/SKILL.md"]
    visited = []
    scandir = os.scandir

    def trace_scan(path):
        visited.append(Path(path).relative_to(root).as_posix())
        return scandir(path)

    monkeypatch.setattr(os, "scandir", trace_scan)
    expected = {"docs/testing/x.md", "资料/其他.MD", "b/SKILL.md", "README.md"}
    assert {p.relative_to(root).as_posix() for p in scan_markdown_files(root, cfg)} == expected
    fp = capture_repo_fingerprint(root, cfg)
    assert set(fp.md_files) == expected
    (root / "资料/临时 记录.md").write_text("修改内容", encoding="utf-8")
    (root / "docs/test/新增.md").write_text("新增内容", encoding="utf-8")
    assert fp == capture_repo_fingerprint(root, cfg)
    assert not set(visited).intersection({"archive", "docs/archive", "docs/test"})


@pytest.mark.parametrize(("key", "invalid"), [
    ("ignored_dir_paths", ""), ("ignored_dir_paths", "./"), ("ignored_dir_paths", "/"),
    ("ignored_dir_paths", "docs/../"), ("ignored_dir_paths", r"C:\资料"), ("ignored_dirs", "a/b"),
    ("ignored_files", "../outside.md"), ("ignored_files", r"\\share\doc.md"),
    ("ignored_files", "/docs/doc.md"), ("ignored_files", "./*.md"), ("ignored_files", "a.md/"),
])
def test_reject_invalid_rules(key: str, invalid: str) -> None:
    with pytest.raises(ValueError):
        ExpHubConfig.model_validate({key: [invalid]})


def test_default_agent_rule_sync_remove_and_reset(tmp_path: Path) -> None:
    nested = "examples/project/.agent/示例.md"
    cfg = make_repo(tmp_path, nested, ".agents/保留.md", ".agent/自定义.md")
    root = cfg.resolved_repo_path()
    local = tmp_path / "local.toml"
    save_config(cfg, local)
    assert not cfg.resolved_repo_config_path().exists()
    assert load_config(local).ignored_dir_paths == [".agent/"]
    with ExpHubStore(cfg.resolved_db_path()) as store:
        svc = DashboardService(load_config(local), store, config_path=local)
        try:
            defaults = svc.get_config()["default_ignore_rules"]
            assert defaults["ignored_dir_paths"] == [".agent/"]
            assert ".agent" not in defaults["ignored_dirs"]
            assert set(store.get_document_mtimes()) == {nested, ".agents/保留.md"}
            before = capture_repo_fingerprint(root, svc.config)
            svc.init_guidance()
            svc.apply_sync(harnesses=["antigravity"], scope="project")
            generated = [".agent/rules/exphub-guidance.md", ".agent/skills/exphub/SKILL.md"]
            assert all((root / path).is_file() for path in generated)
            assert capture_repo_fingerprint(root, svc.config).md_files == before.md_files

            agent_paths = sorted([*generated, ".agent/自定义.md"])
            remove = svc.preview_ignore({"ignored_dir_paths": []})
            assert remove["restored_paths"] == agent_paths
            svc.update_config(remove["rules"])
            assert cfg.resolved_repo_config_path().exists()
            assert load_config(local).ignored_dir_paths == []
            svc.onboard_repository(cfg.repo_path, watcher_enabled=False)
            assert set(store.get_document_mtimes()) == {nested, ".agents/保留.md", *agent_paths}
            assert svc.preview_ignore(defaults)["excluded_paths"] == agent_paths
            svc.update_config(defaults)
            assert load_config(local).ignored_dir_paths == [".agent/"]
            assert set(store.get_document_mtimes()) == {nested, ".agents/保留.md"}
        finally:
            svc.close()


def test_preview_apply_and_reconnect(tmp_path: Path) -> None:
    agent_files = [".agent/rules/exphub-guidance.md", ".agent/skills/exphub/SKILL.md"]
    cfg = make_repo(tmp_path, *agent_files, "README.md", "资料/临时 记录.md")
    cfg_file = tmp_path / "local.toml"
    # 已接入的旧版平铺仓库仅有本机配置，升级时继续扫描 .agent/。
    cfg_file.write_text(
        f'repo_path = "{cfg.resolved_repo_path().as_posix()}"\n'
        f'db_path = "{cfg.resolved_db_path().as_posix()}"\n'
        'experience_dirs = []\ntemplate_dirs = []\n[watcher]\nenabled = false\n',
        encoding="utf-8",
    )
    repo_file = cfg.resolved_repo_config_path()
    assert not repo_file.exists()
    app, service, store = create_web_app(config_path=cfg_file)
    try:
        with TestClient(app) as client:
            page = client.get("/").text
            assert "管理忽略规则" in page and "忽略规则 <span" in page
            ignore_js = client.get("/static/js/ignore.js").text
            assert "忽略对象" in ignore_js and "跳过扫描和索引" in ignore_js
            initial = client.get("/api/config").json()
            assert initial["config"]["ignored_dir_paths"] == []
            assert initial["config"]["ignored_files"] == []
            rules = {"ignored_dir_paths": [".agent/"], "ignored_files": ["资料/临时 记录.md"]}
            assert client.post("/api/ignore/preview", json={"ignored_files": ["../x.md"]}).status_code == 400
            preview = client.post("/api/ignore/preview", json=rules).json()
            assert preview["excluded_paths"] == [*agent_files, "资料/临时 记录.md"]
            assert (preview["excluded_count"], preview["restored_count"]) == (3, 0)
            assert (preview["document_count_before"], preview["document_count_after"]) == (4, 1)
            assert (preview["unclassified_count_before"], preview["unclassified_count_after"]) == (3, 0)
            assert not repo_file.exists()
            assert store.get_stats()["total_documents"] == 4
            assert client.post("/api/config", json=preview["rules"]).json()["total_documents"] == 1
            assert client.get("/api/classifications").json()["counts_by_kind"]["unclassified"] == 0
            assert [n["id"] for n in client.get("/api/graph").json()["nodes"]] == ["README.md"]
            assert not service.search("SKILL", all_kinds=True)["hits"]
            assert load_config(cfg_file).ignored_files == rules["ignored_files"]
            assert "ignored_files" not in tomllib.loads(cfg_file.read_text(encoding="utf-8"))
            assert tomllib.loads(repo_file.read_text(encoding="utf-8"))["ignored_dir_paths"] == [".agent/"]
            assert all((cfg.resolved_repo_path() / p).is_file() for p in preview["excluded_paths"])
    finally:
        service.close()
        store.close()

    with ExpHubStore(tmp_path / "new.db") as new_store:
        svc = DashboardService(ExpHubConfig(db_path=str(new_store.db_path)), new_store,
                               config_path=tmp_path / "new.toml", start_watcher=False)
        try:
            svc.onboard_repository(cfg.repo_path, embedder_mode="none", watcher_enabled=False)
            assert new_store.get_stats()["total_documents"] == 1
            assert svc.config.ignored_dir_paths == [".agent/"]
            svc.update_config({"ignored_files": [agent_files[0]]})
            diff = svc.preview_ignore({"ignored_dir_paths": []})
            assert diff["restored_paths"] == [agent_files[1]]
            assert svc.update_config({"ignored_dir_paths": []})["total_documents"] == 3
            assert svc.update_config({"ignored_files": [], "ignored_dirs": []})["total_documents"] == 4
            assert load_config(svc.config_path).ignored_dirs == []
            assert load_config(svc.config_path).ignored_files == []
            svc.update_config({"ignored_dirs": ["资料"]})
            assert new_store.get_stats()["total_documents"] == 3
            other = make_repo(tmp_path / "另一个仓库", "资料/记录.md")
            svc.onboard_repository(other.repo_path, embedder_mode="none", watcher_enabled=False)
            assert new_store.get_document("资料/记录.md")
            assert svc.config.ignored_dirs == ExpHubConfig().ignored_dirs
        finally:
            svc.close()


def test_paused_manifest_lint_graph_vectors_and_cleanup(tmp_path: Path) -> None:
    path = "资料/草稿.md"
    cfg = make_repo(tmp_path, path, "README.md")
    cfg.lint.overrides["stale-classification-entries"] = LintRuleOverride(enabled=True)
    cfg.lint.overrides["broken-internal-link"] = LintRuleOverride(enabled=True)
    root = cfg.resolved_repo_path()
    (root / "README.md").write_text("[查看](资料/草稿.md)", encoding="utf-8")
    (root / path).write_text("# 草稿\n\n[失效](缺失.md)", encoding="utf-8")

    class Model:
        def embed(self, texts):
            return [[1.0, 0.0] for _ in texts]

    with ExpHubStore(cfg.resolved_db_path()) as store:
        svc = DashboardService(cfg, store, config_path=tmp_path / "local.toml")
        embedder = LocalOnnxEmbedder(cfg.embedder.local, model_factory=lambda _: Model())
        try:
            item = {"doc_id": path, "kind": "experience", "note": "保留备注"}
            svc.update_classifications(items=[item])
            manifest = cfg.resolved_classification_path()
            original = manifest.read_bytes()
            indexed = reindex_repository(cfg, store, embedder=embedder)
            assert indexed.embedded == 2, indexed.embed_warning
            assert len(svc.get_graph()["edges"]) == 1
            assert run_lint(cfg, store).error_count == 1
            svc.update_config({"ignored_dir_paths": ["资料"]})
            assert svc.get_graph()["edges"] == []
            assert not run_lint(svc.config, store).findings
            assert not svc.get_classifications()["stale_entries"]
            assert set(store.get_embedding_hashes(embedder.provider, embedder.model_name)) == {"README.md"}
            assert set(store.get_chunk_doc_hashes(
                embedder.provider, embedder.model_name, cfg.retrieval.chunk_strategy
            )) == {"README.md"}
            for kwargs in ({"items": [item]}, {"remove_doc_ids": [path]}):
                with pytest.raises(ValueError, match="已被忽略"):
                    apply_document_classifications(svc.config, store, **kwargs)
            assert store.get_document(path) is None
            assert manifest.read_bytes() == original
            assert svc.preview_ignore({"ignored_dir_paths": []})["unclassified_count_after"] == 0
            svc.update_config({"ignored_dir_paths": []})
            assert store.get_document(path).doc_kind == "experience"
            assert manifest.read_bytes() == original
            svc.update_config({"ignored_files": [path]})
            (root / path).rename(root / "移动.md")
            assert [e["doc_id"] for e in svc.get_classifications()["stale_entries"]] == [path]
            assert [f.rule_id for f in run_lint(svc.config, store).findings] == ["stale-classification-entries"]
            assert svc.update_classifications(remove_doc_ids=[path])["removed_count"] == 1
        finally:
            embedder.close()
            svc.close()


def test_external_rules_reload_watcher_mcp_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = make_repo(tmp_path, "docs/草稿.md", "保留.md")
    cfg.watcher.enabled = True
    local = tmp_path / "config.toml"
    save_config(cfg, local)
    monkeypatch.setenv("EXPHUB_CONFIG", str(local))
    mcp, runtime = build_mcp_server()
    tools = {t.name: t.fn for t in mcp._tool_manager.list_tools()}
    path = "docs/草稿.md"
    with ExpHubStore(cfg.resolved_db_path()) as store:
        svc = DashboardService(cfg, store, config_path=local, start_watcher=False)
        try:
            svc.update_classifications(items=[{"doc_id": path, "kind": "experience"}])
            watcher = svc._watcher
            watcher.reset_baseline()
            external = ExpHubConfig.model_validate({**cfg.model_dump(), "ignored_dir_paths": ["docs/"]})
            save_repo_config(external)
            assert not watcher.poll_once(now=1)
            assert watcher.poll_once(now=3)
            assert store.get_document(path) is None
            assert not watcher.poll_once(now=5)
            (cfg.resolved_repo_path() / path).write_text("# 依然忽略", encoding="utf-8")
            assert not watcher.poll_once(now=7)
            assert not watcher.poll_once(now=9)
            assert not tools["get_document_detail"](doc_id=path)["found"]
            assert tools["get_index_status"]()["stale_classification_count"] == 0
            with pytest.raises(ValueError, match="已被忽略"):
                tools["classify_documents"](items=[{"doc_id": path, "kind": "meta"}])
            save_repo_config(cfg)
            assert tools["get_document_detail"](doc_id=path)["doc_kind"] == "experience"

            runner = CliRunner()
            save_repo_config(external)
            result = runner.invoke(cli, ["show", path, "--config", str(local)])
            assert result.exit_code == 1 and "entry not found" in result.output
            result = runner.invoke(cli, [
                "init", "--repo", cfg.repo_path, "--db", cfg.db_path, "--config", str(local),
                "--mode", "none", "--lint-preset", "none",
            ])
            assert result.exit_code == 0, result.output
            assert load_config(local).ignored_dir_paths == ["docs/"]
            save_repo_config(cfg)
            restored = runner.invoke(cli, ["show", path, "--config", str(local)])
            assert restored.exit_code == 0 and "依然忽略" in restored.output
        finally:
            svc.close()
            runtime.close()


def test_legacy_config_and_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = make_repo(tmp_path, "legacy/x.md", "draft.md")
    local = tmp_path / "local.toml"
    save_config(cfg, local)
    repo_file = cfg.resolved_repo_config_path()
    repo_file.parent.mkdir(exist_ok=True)
    repo_file.write_text('ignored_dirs = ["legacy"]\n', encoding="utf-8")
    app, service, store = create_web_app(config_path=local)
    assert service.config.ignored_dir_paths == []
    initial = service.config.model_dump(include={"repo_path", "ignored_files", "ignored_dir_paths", "ignored_dirs"})
    rules = {**service.preview_ignore({"ignored_files": ["draft.md"]})["rules"], "ignore_base": initial}

    def fail(*args, **kwargs):
        raise OSError("模拟失败")

    try:
        with TestClient(app) as client:
            assert set(store.get_document_mtimes()) == {"draft.md"}
            with monkeypatch.context() as ctx:
                ctx.setattr("exphub.web.service.save_config", fail)
                response = client.post("/api/config", json=rules)
                assert response.status_code == 400
                assert service.config.ignored_files == []
            with monkeypatch.context() as ctx:
                ctx.setattr("exphub.web.service.reindex_repository", fail)
                response = client.post("/api/config", json=rules)
                assert response.status_code == 400
                assert "索引刷新失败" in response.json()["error"]
            assert client.post("/api/config", json=rules).json()["total_documents"] == 0
            assert not service.search("draft", all_kinds=True)["hits"]
            stale = client.post("/api/config", json={**rules, "ignored_files": ["other.md"]})
            assert stale.status_code == 400 and "已变更" in stale.json()["error"]
            assert client.post("/api/config", json={"ignored_files": []}).json()["total_documents"] == 1
    finally:
        service.close()
        store.close()


def test_preview_counts_offline_changes_without_index_writes(tmp_path: Path) -> None:
    cfg = make_repo(tmp_path, "保留.md", "待处理.md")
    with ExpHubStore(cfg.resolved_db_path()) as store:
        svc = DashboardService(cfg, store, config_path=tmp_path / "cfg.toml")
        try:
            path = cfg.resolved_repo_path() / "保留.md"
            path.write_text("---\nkind: meta\n---\n# 保留\n", encoding="utf-8")
            future = path.stat().st_mtime + 10
            os.utime(path, (future, future))
            impact = svc.preview_ignore({"ignored_files": ["待处理.md"]})
            assert (impact["unclassified_count_before"], impact["unclassified_count_after"]) == (1, 0)
            assert store.get_unclassified_count() == 2
        finally:
            svc.close()


def test_lint_skipping_reindex_uses_latest_ignore_rules(tmp_path: Path) -> None:
    cfg = make_repo(tmp_path, "a.md", "b.md")
    cfg.lint.overrides["unclassified-documents"] = LintRuleOverride(enabled=True)
    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_repository(cfg, store)
        cfg.ignored_files = ["a.md"]
        assert [f.doc_id for f in run_lint(cfg, store).findings] == ["b.md"]


@pytest.mark.parametrize("source", ["new", "legacy_local", "legacy_repo", "explicit_empty", "custom"])
def test_init_ignore_defaults_and_existing_choices(tmp_path: Path, source: str) -> None:
    cfg = make_repo(tmp_path, ".agent/文档.md")
    local = tmp_path / "config.toml"
    portable = cfg.resolved_repo_config_path()
    if source == "legacy_local":
        local.write_text(f'repo_path = "{cfg.resolved_repo_path().as_posix()}"\n', encoding="utf-8")
    elif source != "new":
        portable.parent.mkdir()
        portable.write_text({
            "legacy_repo": 'ignored_dirs = [".git"]',
            "explicit_empty": "ignored_dir_paths = []",
            "custom": 'ignored_dir_paths = ["资料/"]',
        }[source], encoding="utf-8")
    expected = {"new": [".agent/"], "custom": ["资料/"]}.get(source, [])
    args = ["init", "--repo", cfg.repo_path, "--db", cfg.db_path, "--config", str(local), "--mode", "none"]
    for extra in ([], ["--lint-preset", "none"]):
        result = CliRunner().invoke(cli, [*args, *extra])
        assert result.exit_code == 0, result.output
        assert load_config(local).ignored_dir_paths == expected
