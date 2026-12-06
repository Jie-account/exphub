"""Tests for LocalOnnxEmbedder lifecycle (lazy load + idle TTL unload) and hybrid search."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Sequence

from exphub.core.config import ExpHubConfig, LocalEmbedderConfig
from exphub.core.embedder import Embedder, EmbedderError, LocalOnnxEmbedder, NoneEmbedder
from exphub.core.indexer import reindex_repository
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore


class _FakeOnnxModel:
    """Deterministic lightweight mock for fastembed.TextEmbedding."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            if any(k in text for k in ("事务", "Transactional", "数据库回滚")):
                vectors.append([1.0, 0.0, 0.0])
            elif any(k in text for k in ("Gradle", "缓存", "AccessDenied")):
                vectors.append([0.0, 1.0, 0.0])
            else:
                vectors.append([0.0, 0.0, 1.0])
        return vectors


class _FailingEmbedder(Embedder):
    @property
    def provider(self) -> str:
        return "api"

    @property
    def model_name(self) -> str:
        return "broken-model"

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbedderError("Simulated network outage")


def test_local_embedder_lazy_load_and_idle_ttl_unload() -> None:
    cfg = LocalEmbedderConfig(model_name="fake-onnx", idle_ttl_seconds=1)
    embedder = LocalOnnxEmbedder(cfg, model_factory=lambda _: _FakeOnnxModel())
    try:
        # Cold path: model must NOT be loaded on initialization
        assert embedder.is_loaded is False
        assert embedder.load_count == 0

        # Hot path: first embed triggers lazy load
        vecs = embedder.embed_texts(["Gradle 缓存"])
        assert vecs == [[0.0, 1.0, 0.0]]
        assert embedder.is_loaded is True
        assert embedder.load_count == 1
        assert embedder.unload_count == 0

        # Second call within TTL reuses loaded model
        embedder.embed_query("事务")
        assert embedder.load_count == 1

        # Wait past idle_ttl_seconds -> model must auto-unload to reclaim memory
        deadline = time.monotonic() + 3.0
        while embedder.is_loaded and time.monotonic() < deadline:
            time.sleep(0.1)

        assert embedder.is_loaded is False
        assert embedder.unload_count == 1

        # Subsequent call transparently reloads model
        embedder.embed_query("Gradle")
        assert embedder.is_loaded is True
        assert embedder.load_count == 2
    finally:
        embedder.close()
        assert embedder.is_loaded is False


def test_hybrid_search_recalls_semantic_synonym_with_zero_keyword_overlap(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)

    (repo / "经验" / "工程与环境" / "Spring代理失效排查.md").write_text(
        "# Spring Transactional 代理失效排查\n\n同类内部方法自调用会绕过代理。\n",
        encoding="utf-8",
    )
    (repo / "经验" / "工程与环境" / "Gradle构建问题.md").write_text(
        "# Gradle 缓存目录锁定\n\n升级 Gradle 版本修复 AccessDenied。\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    cfg.embedder.mode = "local"
    embedder = LocalOnnxEmbedder(
        LocalEmbedderConfig(model_name="fake-onnx", idle_ttl_seconds=60),
        model_factory=lambda _: _FakeOnnxModel(),
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        try:
            reindex_res = reindex_repository(cfg, store, embedder=embedder)
            assert reindex_res.embedded == 2

            engine = HybridSearchEngine(cfg, store, embedder=embedder)
            # Query shares ZERO lexical tokens with "Spring Transactional 代理失效排查"
            response = engine.search("数据库回滚", top_k=3)
            assert response.mode_used == "hybrid(local)"
            assert response.hits
            assert response.hits[0].doc_id == "经验/工程与环境/Spring代理失效排查.md"
            assert "vector:local" in response.hits[0].match_sources
        finally:
            embedder.close()


def test_hybrid_search_graceful_fallback_to_fts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "工程与环境" / "Gradle构建问题.md").write_text(
        "# Gradle 缓存目录锁定\n\n升级 Gradle 版本修复 AccessDenied。\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(repo_path=str(repo), db_path=str(tmp_path / "index.db"))
    cfg.embedder.mode = "api"
    cfg.embedder.fallback_to_fts = True
    failing = _FailingEmbedder()

    with ExpHubStore(cfg.resolved_db_path()) as store:
        reindex_res = reindex_repository(cfg, store, embedder=failing)
        assert reindex_res.embedded == 0
        assert reindex_res.embed_warning is not None

        # Pre-seed a dummy embedding so search actually attempts embed_query and triggers fallback
        store.upsert_embedding(
            "经验/工程与环境/Gradle构建问题.md",
            failing.provider,
            failing.model_name,
            [1.0, 0.0],
            "dummy",
        )

        engine = HybridSearchEngine(cfg, store, embedder=failing)
        response = engine.search("Gradle 缓存", top_k=3)
        assert response.mode_used == "fts_only"
        assert response.fallback_reason is not None
        assert len(response.hits) == 1
        assert response.hits[0].doc_id == "经验/工程与环境/Gradle构建问题.md"


def test_vector_cache_equivalence_unload_cleanup_and_cross_connection_invalidation(tmp_path: Path) -> None:
    """验证 numpy/纯Python 向量矩阵缓存一致性、闲置卸载联动清空及跨连接写入自动失效。"""
    repo = tmp_path / "中文缓存测试库"
    (repo / "经验" / "工程与环境").mkdir(parents=True)
    (repo / "经验" / "协作与文档").mkdir(parents=True)

    (repo / "经验" / "工程与环境" / "Spring代理.md").write_text(
        "# Spring Transactional 代理失效\n\n同类自调用绕过事务代理。\n",
        encoding="utf-8",
    )
    (repo / "经验" / "工程与环境" / "Gradle缓存.md").write_text(
        "# Gradle 缓存目录锁定\n\n升级 Gradle 版本修复 AccessDenied。\n",
        encoding="utf-8",
    )
    (repo / "经验" / "协作与文档" / "评审规范.md").write_text(
        "# 代码评审规范\n\n小步提交便于审阅。\n",
        encoding="utf-8",
    )

    cfg = ExpHubConfig(
        repo_path=str(repo),
        db_path=str(tmp_path / "vec_cache.db"),
        experience_root="经验",
        experience_dirs=[],
    )
    cfg.embedder.mode = "local"
    embedder = LocalOnnxEmbedder(
        LocalEmbedderConfig(model_name="fake-onnx-cache", idle_ttl_seconds=60),
        model_factory=lambda _: _FakeOnnxModel(),
    )

    with ExpHubStore(cfg.resolved_db_path()) as store:
        assert store.has_any_documents() is False
        reindex_repository(cfg, store, embedder=embedder)
        assert store.has_any_documents() is True

        # 批量 ID 查询应准确返回且去重
        fetched = store.get_documents_by_ids(
            ["经验/工程与环境/Gradle缓存.md", "经验/工程与环境/Gradle缓存.md", "不存在.md"]
        )
        assert list(fetched.keys()) == ["经验/工程与环境/Gradle缓存.md"]

        eng_numpy = HybridSearchEngine(cfg, store, embedder=embedder, use_vector_cache=True, use_numpy=True)
        eng_py = HybridSearchEngine(cfg, store, embedder=embedder, use_vector_cache=True, use_numpy=False)
        eng_raw = HybridSearchEngine(cfg, store, embedder=embedder, use_vector_cache=False)
        try:
            r_np = eng_numpy.search("数据库回滚", top_k=3, category="工程与环境")
            r_py = eng_py.search("数据库回滚", top_k=3, category="工程与环境")
            r_raw = eng_raw.search("数据库回滚", top_k=3, category="工程与环境")

            assert [h.doc_id for h in r_np.hits] == [h.doc_id for h in r_py.hits] == [h.doc_id for h in r_raw.hits]
            assert r_np.hits[0].doc_id == "经验/工程与环境/Spring代理.md"
            assert abs((r_np.hits[0].vector_similarity or 0.0) - (r_raw.hits[0].vector_similarity or 0.0)) < 1e-4

            # 模型卸载时，矩阵缓存必须联动清空（冷路径零内存占用）
            assert eng_numpy.vector_cache.is_populated is True
            assert embedder.unload() is True
            assert eng_numpy.vector_cache.is_populated is False

            # 下一次查询透明重建矩阵缓存
            r_reload = eng_numpy.search("数据库回滚", top_k=3)
            assert eng_numpy.vector_cache.is_populated is True
            assert r_reload.hits[0].doc_id == "经验/工程与环境/Spring代理.md"

            # 跨连接写入遥测事件（record_telemetry）不得引发向量矩阵缓存伪失效
            token_before_tel = store.get_vector_cache_token()
            with ExpHubStore(cfg.resolved_db_path()) as tel_store:
                tel_store.record_telemetry(
                    harness="other-mcp",
                    event_type="search",
                    query="noop",
                    outcome="fts_only",
                    latency_ms=1.0,
                )
            assert store.get_vector_cache_token() == token_before_tel

            # 跨连接写入新文档与向量（模拟桌面端/MCP 双进程共享 index.db）必须通过 index_meta.vector_version 自动触发缓存失效
            new_doc = repo / "经验" / "协作与文档" / "新增事务回滚.md"
            new_doc.write_text("# 新增事务回滚记录\n\n演示跨进程数据库回滚写入。\n", encoding="utf-8")
            with ExpHubStore(cfg.resolved_db_path()) as other_store:
                reindex_repository(cfg, other_store, embedder=embedder)

            r_after = eng_numpy.search("数据库回滚", top_k=5)
            returned_ids = {h.doc_id for h in r_after.hits}
            assert "经验/协作与文档/新增事务回滚.md" in returned_ids

            # 修改 meta 导航文档（README.md）后，仅检索 experience 时不应为 README 触发多余向量推理
            (repo / "README.md").write_text("# 导航页变更\n\n仅更新目录索引。\n", encoding="utf-8")
            reindex_repository(cfg, store, embedder=NoneEmbedder())
            emb_before = store.get_embedding_hashes(embedder.provider, embedder.model_name)
            assert "README.md" not in emb_before
            eng_numpy.search("数据库回滚", top_k=3, doc_kinds=("experience",))
            emb_after = store.get_embedding_hashes(embedder.provider, embedder.model_name)
            assert "README.md" not in emb_after
        finally:
            eng_numpy.close()
            eng_py.close()
            eng_raw.close()
            embedder.close()
