"""Tests for dual-track auto-sync: debounced RepoWatcher, MCP ensure_fresh, and lazy dirty embeddings."""

from __future__ import annotations

from pathlib import Path

from exphub.core.config import ExpHubConfig, LocalEmbedderConfig, WatcherConfig
from exphub.core.embedder import LocalOnnxEmbedder
from exphub.core.indexer import reindex_repository
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.core.watcher import RepoWatcher
from exphub.mcp.server import build_mcp_server
from exphub.web import create_web_app


class _CountingFakeModel:
    def __init__(self) -> None:
        self.embedded_batches: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.embedded_batches.append(list(texts))
        vecs: list[list[float]] = []
        for t in texts:
            if "Redis" in t or "超时" in t:
                vecs.append([1.0, 0.0])
            else:
                vecs.append([0.0, 1.0])
        return vecs


def test_repo_watcher_debounce_cold_sync_and_no_self_trigger(tmp_path: Path) -> None:
    repo = tmp_path / "中文经验库"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "工程与环境" / "初始条目.md").write_text("# 初始条目\n\n摘要。\n", encoding="utf-8")

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "watch.db"),
        experience_root="经验",
        experience_dirs=[],
        watcher=WatcherConfig(enabled=True, poll_interval_seconds=0.5, debounce_seconds=1.0),
    )
    cfg.embedder.mode = "local"
    fake_model = _CountingFakeModel()
    embedder = LocalOnnxEmbedder(
        LocalEmbedderConfig(model_name="fake-watch", idle_ttl_seconds=60),
        model_factory=lambda _: fake_model,
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        try:
            reindex_repository(cfg, store, embedder=embedder)
            assert embedder.load_count == 1
            embedder.unload()
            assert embedder.is_loaded is False

            # Build watcher bound to cold-path sync (must NEVER wake up local ONNX model)
            watcher = RepoWatcher(
                get_config=lambda: cfg,
                run_cold_sync=lambda: reindex_repository(cfg, store),
            )
            watcher.reset_baseline()
            assert watcher.get_status()["sync_revision"] == 0

            # External file created on disk
            (repo / "经验" / "工程与环境" / "新增踩坑.md").write_text(
                "# Redis 超时排查\n\n启用 keepalive 防止连接断开。\n",
                encoding="utf-8",
            )

            # First tick records pending change (within debounce window -> does NOT sync yet)
            assert watcher.poll_once(now=100.0) is False
            assert watcher.poll_once(now=100.5) is False
            assert store.get_document("经验/工程与环境/新增踩坑.md") is None

            # After quiet debounce window (>= 1.0s) -> syncs metadata/FTS5 with ZERO ONNX load!
            assert watcher.poll_once(now=101.2) is True
            status = watcher.get_status()
            assert status["sync_revision"] == 1
            assert status["last_external_change"]["added"] == 1
            assert store.get_document("经验/工程与环境/新增踩坑.md") is not None
            assert embedder.is_loaded is False  # cold-path guaranteed!

            # Next semantic search lazily computes embedding ONLY for the 1 newly added doc!
            fake_model.embedded_batches.clear()
            engine = HybridSearchEngine(cfg, store, embedder=embedder)
            resp = engine.search("Redis 超时", top_k=3)
            assert resp.mode_used == "hybrid(local)"
            assert resp.hits and resp.hits[0].doc_id == "经验/工程与环境/新增踩坑.md"
            # Batch 1: only the 1 dirty doc; Batch 2: the query itself
            assert len(fake_model.embedded_batches[0]) == 1
            assert "Redis 超时排查" in fake_model.embedded_batches[0][0]
        finally:
            embedder.close()


def test_mcp_ensure_fresh_detects_external_edits_and_moves_on_demand(tmp_path: Path) -> None:
    repo = tmp_path / "mcp_fresh_repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "协作与文档").mkdir(parents=True)
    a_file = repo / "经验" / "工程与环境" / "alpha.md"
    a_file.write_text("# Alpha Guide\n\nOriginal alpha note.\n", encoding="utf-8")

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "mcp_fresh.db"),
        experience_root="经验",
        experience_dirs=[],
    )
    mcp, runtime = build_mcp_server(config=cfg, default_harness="codex")
    try:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        assert tools["get_index_status"].fn()["stats"]["total_documents"] == 1

        # Add a brand new file and move alpha.md externally without calling reindex manually
        (repo / "经验" / "工程与环境" / "beta.md").write_text(
            "# Beta Docker Fix\n\nRestart daemon cleanly.\n",
            encoding="utf-8",
        )
        moved = repo / "经验" / "协作与文档" / "alpha.md"
        a_file.rename(moved)

        # Next MCP search_experiences automatically syncs metadata/FTS5 on demand!
        res = tools["search_experiences"].fn(query="Beta Docker Fix")
        assert res["hits"] and res["hits"][0]["doc_id"] == "经验/工程与环境/beta.md"

        listed = tools["list_documents"].fn(doc_kind="experience")
        ids = {d["doc_id"]: d["category"] for d in listed["documents"]}
        assert ids == {
            "经验/工程与环境/beta.md": "工程与环境",
            "经验/协作与文档/alpha.md": "协作与文档",
        }
        assert runtime.embedder.is_loaded is False
    finally:
        runtime.close()


def test_dashboard_heartbeat_reports_external_change_and_ignores_internal_actions(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    repo = tmp_path / "web_watch_repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "工程与环境" / "a.md").write_text("# A\n\nAlpha.\n", encoding="utf-8")

    cfg_path = tmp_path / "cfg.toml"
    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "web_watch.db"),
        experience_root="经验",
        experience_dirs=[],
        watcher=WatcherConfig(enabled=True, poll_interval_seconds=10.0, debounce_seconds=0.5),
    )
    web_app, service, store = create_web_app(config=cfg, config_path=cfg_path)
    client = TestClient(web_app)
    try:
        hb0 = client.post("/api/heartbeat").json()
        assert hb0["ok"] is True
        assert hb0["watcher_enabled"] is True
        assert hb0["sync_revision"] == 0

        # Internal UI action (creating guidance.toml or saving entry-template.md / workflow-hint.md via API) must NOT trigger alert
        assert client.post("/api/guidance/init").status_code == 200
        assert client.post("/api/entry-template", json={"template_markdown": "# 内部保存模板\n\n正文。\n"}).status_code == 200
        assert client.post("/api/entry-template/workflow-hint", json={"workflow_hint": "1. 内部保存指引\n"}).status_code == 200
        assert service._watcher.poll_once(now=10.0) is False
        assert service._watcher.poll_once(now=12.0) is False
        assert client.post("/api/heartbeat").json()["sync_revision"] == 0

        # External edit to .exphub/entry-template.md surfaces via /api/heartbeat without loading ONNX
        (repo / ".exphub" / "entry-template.md").write_text("# 外部修改模板\n\n新正文。\n", encoding="utf-8")
        assert service._watcher.poll_once(now=15.0) is False
        assert service._watcher.poll_once(now=16.0) is True
        hb_tpl = client.post("/api/heartbeat").json()
        assert hb_tpl["sync_revision"] == 1
        assert hb_tpl["last_external_change"]["entry_template_changed"] is True

        # External edit to .exphub/workflow-hint.md surfaces via /api/heartbeat without loading ONNX
        (repo / ".exphub" / "workflow-hint.md").write_text("1. 外部修改写入指引\n", encoding="utf-8")
        assert service._watcher.poll_once(now=17.0) is False
        assert service._watcher.poll_once(now=18.0) is True
        hb_wf = client.post("/api/heartbeat").json()
        assert hb_wf["sync_revision"] == 2
        assert hb_wf["last_external_change"]["workflow_hint_changed"] is True

        # External file addition triggers sync after debounce and surfaces via /api/heartbeat
        (repo / "经验" / "工程与环境" / "b.md").write_text("# B\n\nBeta.\n", encoding="utf-8")
        assert service._watcher.poll_once(now=20.0) is False
        assert service._watcher.poll_once(now=21.0) is True
        hb1 = client.post("/api/heartbeat").json()
        assert hb1["sync_revision"] == 3
        assert hb1["last_external_change"]["added"] == 1

        # Disabling watcher via Settings stops thread cleanly
        r_off = client.post("/api/config", json={"watcher": {"enabled": False}})
        assert r_off.status_code == 200
        hb2 = client.post("/api/heartbeat").json()
        assert hb2["watcher_enabled"] is False
        assert hb2["watcher_running"] is False
    finally:
        service.close()
        store.close()


def test_dashboard_startup_syncs_offline_file_moves_before_watcher_starts(tmp_path: Path) -> None:
    repo = tmp_path / "offline_move_repo"
    (repo / "复用材料").mkdir(parents=True)
    (repo / "经验" / "协作与文档").mkdir(parents=True)
    tpl_file = repo / "复用材料" / "经验整理提示.md"
    tpl_file.write_text("# 经验整理提示\n\n整理规则说明。\n", encoding="utf-8")

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "offline_move.db"),
        experience_root="经验",
        template_root="复用材料",
        experience_dirs=[],
        template_dirs=[],
    )
    # Initial index built while file was under 复用材料/
    with ExpHubStore(cfg.resolved_db_path()) as st:
        reindex_repository(cfg, st)
        assert st.get_document("复用材料/经验整理提示.md") is not None

    # User moves file while Desktop Client is CLOSED
    moved = repo / "经验" / "协作与文档" / "经验整理提示.md"
    tpl_file.rename(moved)

    # Opening Desktop Client immediately reconciles offline move in SQLite (0 ONNX load)
    _, service, store = create_web_app(config=cfg, config_path=tmp_path / "cfg.toml")
    try:
        cls = service.get_classifications()
        by_id = {d["doc_id"]: d for d in cls["documents"]}
        assert "复用材料/经验整理提示.md" not in by_id
        assert "经验/协作与文档/经验整理提示.md" in by_id
        assert by_id["经验/协作与文档/经验整理提示.md"]["doc_kind"] == "experience"
        assert by_id["经验/协作与文档/经验整理提示.md"]["category"] == "协作与文档"
        assert service.search_engine.embedder.is_loaded is False
    finally:
        service.close()
        store.close()
