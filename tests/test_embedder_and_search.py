"""Tests for LocalOnnxEmbedder lifecycle (lazy load + idle TTL unload) and hybrid search."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Sequence

from exphub.core.config import ExpHubConfig, LocalEmbedderConfig
from exphub.core.embedder import Embedder, EmbedderError, LocalOnnxEmbedder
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
