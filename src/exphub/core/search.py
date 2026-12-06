"""Hybrid search engine combining SQLite FTS5 and pluggable semantic embeddings."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Sequence

from exphub.core.config import ExpHubConfig
from exphub.core.embedder import Embedder, EmbedderError, create_embedder
from exphub.core.indexer import ensure_index_populated, sync_dirty_embeddings
from exphub.core.store import ExpHubStore, StoredDocument, unpack_vector

try:
    import numpy as _np
except ImportError:  # pragma: no cover - 可选加速依赖缺失时自动回退纯 Python
    _np = None


def _normalize_py_vector(vec: Sequence[float]) -> list[float]:
    """将向量做 L2 归一化，供纯 Python 兜底点积使用。"""
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return [0.0] * len(vec)
    inv = 1.0 / norm
    return [v * inv for v in vec]


class VectorIndexCache:
    """进程内 L2 归一化向量矩阵缓存（优先使用 numpy BLAS 加速，缺失时透明回退纯 Python）。

    缓存键绑定 `(provider, model_name, store_revision, sqlite_data_version)`：
    - 进程内或跨进程任意写入 SQLite 后自动在 O(1) 时间内感知失效并重建；
    - 订阅 `LocalOnnxEmbedder` 闲置卸载回调，确保模型释放内存时同步清空矩阵缓存。
    """

    def __init__(self, *, use_numpy: bool = True) -> None:
        self._use_numpy = use_numpy
        self._lock = threading.RLock()
        self._cache_key: tuple[str, str, int, int] | None = None
        self._doc_ids: list[str] = []
        self._doc_kinds: list[str] = []
        self._categories: list[str] = []
        self._dim: int = 0
        self._matrix: Any | None = None
        self._py_vectors: list[list[float]] | None = None
        self._filter_idx_cache: dict[tuple[tuple[str, ...] | None, str | None], Any] = {}

    @property
    def is_populated(self) -> bool:
        with self._lock:
            return self._cache_key is not None

    @property
    def backend(self) -> str:
        return "numpy" if (_np is not None and self._use_numpy) else "python"

    def clear(self) -> None:
        """立即释放内存向量矩阵与过滤索引缓存。"""
        with self._lock:
            self._cache_key = None
            self._doc_ids = []
            self._doc_kinds = []
            self._categories = []
            self._dim = 0
            self._matrix = None
            self._py_vectors = None
            self._filter_idx_cache.clear()

    def _rebuild_locked(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        cache_key: tuple[str, str, int, int],
        expected_dim: int,
    ) -> None:
        blobs = store.list_embedding_blobs(provider, model_name)
        self._cache_key = cache_key
        self._filter_idx_cache.clear()
        if not blobs:
            self._doc_ids = []
            self._doc_kinds = []
            self._categories = []
            self._dim = 0
            self._matrix = None
            self._py_vectors = []
            return

        target_dim = expected_dim if expected_dim > 0 else blobs[0][3]
        valid = [row for row in blobs if row[3] == target_dim and len(row[4]) == target_dim * 4]
        if not valid and blobs:
            target_dim = blobs[0][3]
            valid = [row for row in blobs if row[3] == target_dim and len(row[4]) == target_dim * 4]

        self._doc_ids = [row[0] for row in valid]
        self._doc_kinds = [row[1] for row in valid]
        self._categories = [row[2] for row in valid]
        self._dim = target_dim

        if not valid:
            self._matrix = None
            self._py_vectors = []
            return

        if _np is not None and self._use_numpy:
            raw_bytes = b"".join(row[4] for row in valid)
            mat = _np.frombuffer(raw_bytes, dtype=_np.float32).reshape(len(valid), target_dim).copy()
            norms = _np.linalg.norm(mat, axis=1, keepdims=True)
            _np.divide(mat, norms, out=mat, where=norms > 0)
            self._matrix = mat
            self._py_vectors = None
        else:
            self._matrix = None
            self._py_vectors = [_normalize_py_vector(unpack_vector(row[4])) for row in valid]

    def _ensure_loaded_locked(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        expected_dim: int = 0,
    ) -> None:
        token = store.get_vector_cache_token()
        expected_key = (provider, model_name, token[0], token[1])
        if self._cache_key != expected_key:
            self._rebuild_locked(store, provider, model_name, expected_key, expected_dim)

    def _resolve_filter_indices_locked(
        self,
        doc_kinds: Sequence[str] | None,
        category: str | None,
    ) -> Any:
        total = len(self._doc_ids)
        kind_key = tuple(sorted(set(doc_kinds))) if doc_kinds else None
        filter_key = (kind_key, category or None)
        if filter_key not in self._filter_idx_cache:
            if kind_key is None and not category:
                self._filter_idx_cache[filter_key] = None
            else:
                kind_set = set(kind_key) if kind_key is not None else None
                matched_idx = [
                    i
                    for i in range(total)
                    if (kind_set is None or self._doc_kinds[i] in kind_set)
                    and (not category or self._categories[i] == category)
                ]
                if len(matched_idx) == total:
                    self._filter_idx_cache[filter_key] = None
                elif _np is not None and self._matrix is not None:
                    self._filter_idx_cache[filter_key] = _np.asarray(matched_idx, dtype=_np.int64)
                else:
                    self._filter_idx_cache[filter_key] = matched_idx
        return self._filter_idx_cache[filter_key]

    def has_candidates(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        *,
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
    ) -> bool:
        """在触发查询向量推理前先检查是否存在匹配的缓存向量，避免空库无意义加载模型。"""
        with self._lock:
            self._ensure_loaded_locked(store, provider, model_name, expected_dim=0)
            if not self._doc_ids:
                return False
            indices = self._resolve_filter_indices_locked(doc_kinds, category)
            return indices is None or len(indices) > 0

    def score(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        query_vec: Sequence[float],
        *,
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
        limit: int = 25,
    ) -> tuple[bool, list[tuple[str, float]]]:
        """计算查询向量与符合过滤条件文档的 Top-N 余弦相似度，返回 `(是否存在候选向量, Top-N 列表)`。"""
        if not query_vec:
            return False, []

        with self._lock:
            self._ensure_loaded_locked(store, provider, model_name, expected_dim=len(query_vec))

            total = len(self._doc_ids)
            if total == 0 or self._dim != len(query_vec):
                return False, []

            indices = self._resolve_filter_indices_locked(doc_kinds, category)
            if indices is not None and len(indices) == 0:
                return False, []

            if _np is not None and self._matrix is not None:
                q_arr = _np.asarray(query_vec, dtype=_np.float32)
                q_norm = float(_np.linalg.norm(q_arr))
                if q_norm <= 0.0:
                    return True, []
                q_unit = q_arr / q_norm
                if indices is None:
                    scores = self._matrix @ q_unit
                    cand_count = total
                elif len(indices) > total * 0.25:
                    # 高覆盖率过滤直接对连续矩阵执行零拷贝 BLAS 点积后再索引 1D 分数，避免整矩阵拷贝
                    scores = (self._matrix @ q_unit)[indices]
                    cand_count = len(indices)
                else:
                    scores = self._matrix[indices] @ q_unit
                    cand_count = len(indices)

                k = min(max(1, limit), cand_count)
                if cand_count > k:
                    top_local = _np.argpartition(-scores, k - 1)[:k]
                    top_local = top_local[_np.argsort(-scores[top_local])]
                else:
                    top_local = _np.argsort(-scores)

                results: list[tuple[str, float]] = []
                for pos in top_local:
                    sim = float(scores[pos])
                    orig_idx = int(pos) if indices is None else int(indices[pos])
                    results.append((self._doc_ids[orig_idx], sim))
                return True, results

            # 纯 Python 兜底路径（无 numpy 时零依赖可用）
            assert self._py_vectors is not None
            q_unit_py = _normalize_py_vector(query_vec)
            if not any(q_unit_py):
                return True, []
            iter_indices = range(total) if indices is None else indices
            scored_py: list[tuple[str, float]] = [
                (
                    self._doc_ids[i],
                    sum(a * b for a, b in zip(self._py_vectors[i], q_unit_py)),
                )
                for i in iter_indices
            ]
            scored_py.sort(key=lambda pair: pair[1], reverse=True)
            return True, scored_py[: max(1, limit)]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cosine similarity in pure Python with zero external math deps."""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


@dataclass(frozen=True)
class SearchHit:
    """Progressive-disclosure summary card returned by hybrid search."""

    doc_id: str
    rel_path: str
    title: str
    doc_kind: str
    category: str
    summary: str
    conditions: str
    source_line: str
    verification_status: str
    tags: list[str]
    score: float
    match_sources: list[str]
    vector_similarity: float | None = None


@dataclass(frozen=True)
class SearchResponse:
    query: str
    mode_used: str
    fallback_reason: str | None
    latency_ms: float
    hits: list[SearchHit]


DEFAULT_SEARCH_KINDS: tuple[str, ...] = ("experience", "template", "unclassified")
# Gentle tie-breaking weights calibrated for RRF (k=60, ~1.6% gap per rank):
# Rank-1 templates still win on template queries, while experiences win ties and normal queries,
# and unclassified docs remain discoverable on Day 1 without outranking curated entries.
_KIND_WEIGHTS: dict[str, float] = {
    "experience": 1.0,
    "template": 0.99,
    "meta": 0.96,
    "unclassified": 0.90,
}


class HybridSearchEngine:
    """RRF hybrid ranker over SQLite FTS5 and cached semantic embeddings."""

    def __init__(
        self,
        config: ExpHubConfig,
        store: ExpHubStore,
        embedder: Embedder | None = None,
        *,
        use_vector_cache: bool = True,
        use_numpy: bool = True,
    ) -> None:
        self._config = config
        self._store = store
        self._owns_embedder = embedder is None
        self._embedder = embedder or create_embedder(config.embedder)
        self._use_vector_cache = use_vector_cache
        self._vector_cache = VectorIndexCache(use_numpy=use_numpy)
        # 按 doc_kinds 维度记录上次已完成脏向量校验的缓存版本号，避免无关类型文档变更触发无效推理
        self._last_synced_tokens: dict[tuple[str, ...] | None, tuple[int, int]] = {}
        self._embedder.register_unload_listener(self._on_embedder_unload)

    def _on_embedder_unload(self) -> None:
        """模型闲置卸载时同步释放内存向量矩阵缓存，守住冷路径零占用目标。"""
        self._vector_cache.clear()

    @property
    def embedder(self) -> Embedder:
        return self._embedder

    @property
    def vector_cache(self) -> VectorIndexCache:
        return self._vector_cache

    def close(self) -> None:
        self._embedder.unregister_unload_listener(self._on_embedder_unload)
        self._vector_cache.clear()
        if self._owns_embedder:
            self._embedder.close()

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        doc_kinds: Sequence[str] | None = DEFAULT_SEARCH_KINDS,
        category: str | None = None,
        tags: Sequence[str] | None = None,
        harness: str = "cli",
        record_telemetry: bool = True,
    ) -> SearchResponse:
        started = time.perf_counter()
        cleaned_query = query.strip()
        if not cleaned_query:
            return SearchResponse(
                query=query,
                mode_used="none",
                fallback_reason=None,
                latency_ms=0.0,
                hits=[],
            )

        # Self-heal empty/missing index.db transparently on first search
        ensure_index_populated(self._config, self._store, include_embeddings=False)

        candidate_limit = max(top_k * 5, 25)
        fts_matches = self._store.search_fts(
            cleaned_query,
            limit=candidate_limit,
            doc_kinds=doc_kinds,
            category=category,
        )
        fts_ranks: dict[str, int] = {
            match.doc_id: rank for rank, match in enumerate(fts_matches, start=1)
        }

        vector_ranks: dict[str, int] = {}
        vector_sims: dict[str, float] = {}
        mode_used = "fts_only"
        fallback_reason: str | None = None

        if self._embedder.is_enabled:
            kind_sync_key = tuple(sorted(set(doc_kinds))) if doc_kinds else None
            current_token = self._store.get_vector_cache_token()
            if self._last_synced_tokens.get(kind_sync_key) != current_token:
                _, embed_warn = sync_dirty_embeddings(
                    self._config,
                    self._store,
                    self._embedder,
                    doc_kinds=doc_kinds,
                )
                if embed_warn:
                    fallback_reason = embed_warn
                else:
                    self._last_synced_tokens[kind_sync_key] = self._store.get_vector_cache_token()

            if self._use_vector_cache:
                if not self._vector_cache.has_candidates(
                    self._store,
                    self._embedder.provider,
                    self._embedder.model_name,
                    doc_kinds=doc_kinds,
                    category=category,
                ):
                    fallback_reason = fallback_reason or (
                        f"No cached embeddings found for {self._embedder.provider}:"
                        f"{self._embedder.model_name}; run `exphub reindex` first. Using FTS5."
                    )
                else:
                    try:
                        query_vec = self._embedder.embed_query(cleaned_query)
                        has_candidates, scored = self._vector_cache.score(
                            self._store,
                            self._embedder.provider,
                            self._embedder.model_name,
                            query_vec,
                            doc_kinds=doc_kinds,
                            category=category,
                            limit=candidate_limit,
                        )
                        if not has_candidates:
                            fallback_reason = fallback_reason or (
                                f"No cached embeddings found for {self._embedder.provider}:"
                                f"{self._embedder.model_name}; run `exphub reindex` first. Using FTS5."
                            )
                        else:
                            for rank, (doc_id, sim) in enumerate(scored, start=1):
                                if sim > 0.0:
                                    vector_ranks[doc_id] = rank
                                    vector_sims[doc_id] = sim
                            mode_used = f"hybrid({self._embedder.provider})"
                    except EmbedderError as exc:
                        if not self._config.embedder.fallback_to_fts:
                            raise
                        fallback_reason = f"Semantic search unavailable, fell back to FTS5: {exc}"
            else:
                stored_embeddings = self._store.list_embeddings(
                    self._embedder.provider,
                    self._embedder.model_name,
                    doc_kinds=doc_kinds,
                    category=category,
                )
                if not stored_embeddings:
                    fallback_reason = fallback_reason or (
                        f"No cached embeddings found for {self._embedder.provider}:"
                        f"{self._embedder.model_name}; run `exphub reindex` first. Using FTS5."
                    )
                else:
                    try:
                        query_vec = self._embedder.embed_query(cleaned_query)
                        scored = [
                            (rec.doc_id, cosine_similarity(query_vec, rec.vector))
                            for rec in stored_embeddings
                        ]
                        scored.sort(key=lambda pair: pair[1], reverse=True)
                        for rank, (doc_id, sim) in enumerate(scored[:candidate_limit], start=1):
                            if sim > 0.0:
                                vector_ranks[doc_id] = rank
                                vector_sims[doc_id] = sim
                        mode_used = f"hybrid({self._embedder.provider})"
                    except EmbedderError as exc:
                        if not self._config.embedder.fallback_to_fts:
                            raise
                        fallback_reason = f"Semantic search unavailable, fell back to FTS5: {exc}"

        # Reciprocal Rank Fusion (RRF) with subtle kind weighting on multi-kind queries
        rrf_k = 60.0
        apply_kind_weights = doc_kinds is None or len(doc_kinds) > 1
        candidate_ids = set(fts_ranks.keys()) | set(vector_ranks.keys())
        # 批量查询候选文档，彻底消除逐 doc_id 触发的 N+1 SQLite 查询
        docs_by_id = self._store.get_documents_by_ids(list(candidate_ids))
        fused_scores: list[tuple[StoredDocument, float, list[str]]] = []
        for doc_id in candidate_ids:
            doc = docs_by_id.get(doc_id)
            if doc is None:
                continue
            score = 0.0
            sources: list[str] = []
            if doc_id in fts_ranks:
                score += 1.0 / (rrf_k + fts_ranks[doc_id])
                sources.append("fts")
            if doc_id in vector_ranks:
                score += 1.0 / (rrf_k + vector_ranks[doc_id])
                sources.append(f"vector:{self._embedder.provider}")
            if apply_kind_weights:
                score *= _KIND_WEIGHTS.get(doc.doc_kind, 1.0)
            fused_scores.append((doc, score, sources))

        fused_scores.sort(key=lambda item: item[1], reverse=True)

        required_tags = {t.strip().lower() for t in (tags or []) if t.strip()}
        hits: list[SearchHit] = []
        for doc, score, sources in fused_scores:
            doc_id = doc.doc_id
            if required_tags:
                doc_tags = {t.lower() for t in doc.tags}
                if not required_tags.issubset(doc_tags):
                    continue
            hits.append(
                SearchHit(
                    doc_id=doc.doc_id,
                    rel_path=doc.rel_path,
                    title=doc.title,
                    doc_kind=doc.doc_kind,
                    category=doc.category,
                    summary=doc.summary,
                    conditions=doc.conditions,
                    source_line=doc.source_line,
                    verification_status=doc.verification_status,
                    tags=doc.tags,
                    score=round(score, 6),
                    match_sources=sources,
                    vector_similarity=(
                        round(vector_sims[doc_id], 4) if doc_id in vector_sims else None
                    ),
                )
            )
            if len(hits) >= top_k:
                break

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if record_telemetry:
            self._store.record_telemetry(
                harness=harness,
                event_type="search",
                query=cleaned_query,
                doc_id=hits[0].doc_id if hits else None,
                outcome=mode_used,
                note=fallback_reason,
                latency_ms=latency_ms,
            )

        return SearchResponse(
            query=cleaned_query,
            mode_used=mode_used,
            fallback_reason=fallback_reason,
            latency_ms=latency_ms,
            hits=hits,
        )
