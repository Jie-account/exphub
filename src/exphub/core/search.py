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
    """进程内 L2 归一化分块/文档向量矩阵缓存（优先使用 numpy BLAS 加速，缺失时透明回退纯 Python）。

    缓存键绑定 `(provider, model_name, chunk_strategy, store_revision, sqlite_data_version)`：
    - 优先加载 `chunk_embeddings` 并通过 Max-Sim 聚合回文档级排名，旧库无分块记录时透明回退 `embeddings` 表；
    - 进程内或跨进程任意写入 SQLite 后自动在 O(1) 时间内感知失效并重建；
    - 订阅 `LocalOnnxEmbedder` 闲置卸载回调，确保模型释放内存时同步清空矩阵缓存。
    """

    def __init__(self, *, use_numpy: bool = True) -> None:
        self._use_numpy = use_numpy
        self._lock = threading.RLock()
        self._cache_key: tuple[str, str, str, int, int] | None = None
        self._doc_ids: list[str] = []
        self._chunk_indices: list[int] = []
        self._doc_chunk_counts: dict[str, int] = {}
        self._is_chunk_source: bool = False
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
    def is_chunk_source(self) -> bool:
        with self._lock:
            return self._is_chunk_source

    @property
    def backend(self) -> str:
        return "numpy" if (_np is not None and self._use_numpy) else "python"

    def doc_chunk_count(self, doc_id: str) -> int:
        """返回缓存中指定文档包含的分块数量（用于决定是否展示分块命中片段）。"""
        with self._lock:
            return self._doc_chunk_counts.get(doc_id, 0)

    def clear(self) -> None:
        """立即释放内存向量矩阵与过滤索引缓存。"""
        with self._lock:
            self._cache_key = None
            self._doc_ids = []
            self._chunk_indices = []
            self._doc_chunk_counts = {}
            self._is_chunk_source = False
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
        chunk_strategy: str,
        cache_key: tuple[str, str, str, int, int],
        expected_dim: int,
    ) -> None:
        chunk_blobs = store.list_chunk_embedding_blobs(provider, model_name, chunk_strategy)
        if chunk_blobs:
            blobs = chunk_blobs
            self._is_chunk_source = True
        else:
            # 兼容仅填充了旧 `embeddings` 表的数据库或单测夹具
            legacy_blobs = store.list_embedding_blobs(provider, model_name)
            blobs = [
                (doc_id, -1, doc_kind, category, dim, blob)
                for doc_id, doc_kind, category, dim, blob in legacy_blobs
            ]
            self._is_chunk_source = False

        self._cache_key = cache_key
        self._filter_idx_cache.clear()
        if not blobs:
            self._doc_ids = []
            self._chunk_indices = []
            self._doc_chunk_counts = {}
            self._doc_kinds = []
            self._categories = []
            self._dim = 0
            self._matrix = None
            self._py_vectors = []
            return

        target_dim = expected_dim if expected_dim > 0 else blobs[0][4]
        valid = [row for row in blobs if row[4] == target_dim and len(row[5]) == target_dim * 4]
        if not valid and blobs:
            target_dim = blobs[0][4]
            valid = [row for row in blobs if row[4] == target_dim and len(row[5]) == target_dim * 4]

        self._doc_ids = [row[0] for row in valid]
        self._chunk_indices = [row[1] for row in valid]
        self._doc_kinds = [row[2] for row in valid]
        self._categories = [row[3] for row in valid]
        counts: dict[str, int] = {}
        for doc_id in self._doc_ids:
            counts[doc_id] = counts.get(doc_id, 0) + 1
        self._doc_chunk_counts = counts
        self._dim = target_dim

        if not valid:
            self._matrix = None
            self._py_vectors = []
            return

        if _np is not None and self._use_numpy:
            raw_bytes = b"".join(row[5] for row in valid)
            mat = _np.frombuffer(raw_bytes, dtype=_np.float32).reshape(len(valid), target_dim).copy()
            norms = _np.linalg.norm(mat, axis=1, keepdims=True)
            _np.divide(mat, norms, out=mat, where=norms > 0)
            self._matrix = mat
            self._py_vectors = None
        else:
            self._matrix = None
            self._py_vectors = [_normalize_py_vector(unpack_vector(row[5])) for row in valid]

    def _ensure_loaded_locked(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        chunk_strategy: str = "markdown_hybrid",
        expected_dim: int = 0,
    ) -> None:
        token = store.get_vector_cache_token()
        expected_key = (provider, model_name, chunk_strategy, token[0], token[1])
        if self._cache_key != expected_key:
            self._rebuild_locked(store, provider, model_name, chunk_strategy, expected_key, expected_dim)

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
        chunk_strategy: str = "markdown_hybrid",
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
    ) -> bool:
        """在触发查询向量推理前先检查是否存在匹配的缓存向量，避免空库无意义加载模型。"""
        with self._lock:
            self._ensure_loaded_locked(
                store,
                provider,
                model_name,
                chunk_strategy=chunk_strategy,
                expected_dim=0,
            )
            if not self._doc_ids:
                return False
            indices = self._resolve_filter_indices_locked(doc_kinds, category)
            return indices is None or len(indices) > 0

    def score_with_chunks(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        query_vec: Sequence[float],
        *,
        chunk_strategy: str = "markdown_hybrid",
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
        limit: int = 25,
    ) -> tuple[bool, list[tuple[str, float, int]]]:
        """计算查询向量与所有候选分块的余弦相似度，并以精确 Max-Sim 聚合返回 Top-N 文档。

        返回 `(是否存在候选向量, [(doc_id, max_similarity, best_chunk_index), ...])`。
        """
        if not query_vec:
            return False, []

        with self._lock:
            self._ensure_loaded_locked(
                store,
                provider,
                model_name,
                chunk_strategy=chunk_strategy,
                expected_dim=len(query_vec),
            )

            total = len(self._doc_ids)
            if total == 0 or self._dim != len(query_vec):
                return False, []

            indices = self._resolve_filter_indices_locked(doc_kinds, category)
            if indices is not None and len(indices) == 0:
                return False, []

            target_docs = max(1, limit)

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

                # 先取 Top-fetch_k 分块做精确 Max-Sim 文档聚合；若个别超长文档占满前排则倍增扩窗，确保数学 100% 精确
                fetch_k = min(cand_count, max(target_docs * 12, 256))
                while True:
                    if cand_count > fetch_k:
                        top_local = _np.argpartition(-scores, fetch_k - 1)[:fetch_k]
                        top_local = top_local[_np.argsort(-scores[top_local])]
                    else:
                        top_local = _np.argsort(-scores)

                    results: list[tuple[str, float, int]] = []
                    seen_docs: set[str] = set()
                    for pos in top_local:
                        orig_idx = int(pos) if indices is None else int(indices[pos])
                        doc_id = self._doc_ids[orig_idx]
                        if doc_id in seen_docs:
                            continue
                        seen_docs.add(doc_id)
                        results.append((doc_id, float(scores[pos]), self._chunk_indices[orig_idx]))
                        if len(results) >= target_docs:
                            break

                    if len(results) >= target_docs or fetch_k >= cand_count:
                        return True, results
                    fetch_k = min(cand_count, fetch_k * 4)

            # 纯 Python 兜底路径（无 numpy 时零依赖可用，保持 Max-Sim 严格等价）
            assert self._py_vectors is not None
            q_unit_py = _normalize_py_vector(query_vec)
            if not any(q_unit_py):
                return True, []
            iter_indices = range(total) if indices is None else indices
            best_by_doc: dict[str, tuple[float, int]] = {}
            for i in iter_indices:
                sim = sum(a * b for a, b in zip(self._py_vectors[i], q_unit_py))
                doc_id = self._doc_ids[i]
                prev = best_by_doc.get(doc_id)
                if prev is None or sim > prev[0]:
                    best_by_doc[doc_id] = (sim, self._chunk_indices[i])
            ranked_py = sorted(
                ((doc_id, pair[0], pair[1]) for doc_id, pair in best_by_doc.items()),
                key=lambda item: item[1],
                reverse=True,
            )
            return True, ranked_py[:target_docs]

    def score(
        self,
        store: ExpHubStore,
        provider: str,
        model_name: str,
        query_vec: Sequence[float],
        *,
        chunk_strategy: str = "markdown_hybrid",
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
        limit: int = 25,
    ) -> tuple[bool, list[tuple[str, float]]]:
        """计算查询向量与符合过滤条件文档的 Top-N 余弦相似度（兼容接口）。"""
        has_candidates, scored = self.score_with_chunks(
            store,
            provider,
            model_name,
            query_vec,
            chunk_strategy=chunk_strategy,
            doc_kinds=doc_kinds,
            category=category,
            limit=limit,
        )
        return has_candidates, [(doc_id, sim) for doc_id, sim, _ in scored]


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
    matched_heading: str | None = None
    matched_snippet: str | None = None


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
        # 按 doc_kinds 维度记录上次已完成脏向量校验的缓存版本号，并用互斥锁防止高并发首查惊群重复补算
        self._sync_lock = threading.Lock()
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
        # 计算当前查询下的 BM25 相对置信度（模型无关），避免单字噪声命中借助 RRF 压过精确词法 Top-1
        fts_bm25: dict[str, float] = {
            match.doc_id: max(0.0, -float(match.bm25_score)) for match in fts_matches
        }
        best_bm25 = max(fts_bm25.values(), default=0.0)

        vector_ranks: dict[str, int] = {}
        vector_sims: dict[str, float] = {}
        vector_best_chunk: dict[str, int] = {}
        raw_doc_chunk_counts: dict[str, int] = {}
        used_chunk_source = False
        mode_used = "fts_only"
        fallback_reason: str | None = None
        chunk_strategy = self._config.retrieval.chunk_strategy
        min_vec_sim = max(0.0, float(self._config.retrieval.min_vector_similarity))

        if self._embedder.is_enabled:
            kind_sync_key = tuple(sorted(set(doc_kinds))) if doc_kinds else None
            current_token = self._store.get_vector_cache_token()
            if self._last_synced_tokens.get(kind_sync_key) != current_token:
                with self._sync_lock:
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
                    chunk_strategy=chunk_strategy,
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
                        has_candidates, scored = self._vector_cache.score_with_chunks(
                            self._store,
                            self._embedder.provider,
                            self._embedder.model_name,
                            query_vec,
                            chunk_strategy=chunk_strategy,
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
                            used_chunk_source = self._vector_cache.is_chunk_source
                            rank = 0
                            for doc_id, sim, chunk_idx in scored:
                                if sim > min_vec_sim:
                                    rank += 1
                                    vector_ranks[doc_id] = rank
                                    vector_sims[doc_id] = sim
                                    if chunk_idx >= 0:
                                        vector_best_chunk[doc_id] = chunk_idx
                            mode_used = f"hybrid({self._embedder.provider})"
                    except EmbedderError as exc:
                        if not self._config.embedder.fallback_to_fts:
                            raise
                        fallback_reason = f"Semantic search unavailable, fell back to FTS5: {exc}"
            else:
                chunk_blobs = self._store.list_chunk_embedding_blobs(
                    self._embedder.provider,
                    self._embedder.model_name,
                    chunk_strategy,
                )
                kind_set = set(doc_kinds) if doc_kinds else None
                filtered_chunks = [
                    row
                    for row in chunk_blobs
                    if (kind_set is None or row[2] in kind_set)
                    and (not category or row[3] == category)
                ]
                if filtered_chunks:
                    used_chunk_source = True
                    for row in filtered_chunks:
                        raw_doc_chunk_counts[row[0]] = raw_doc_chunk_counts.get(row[0], 0) + 1
                    try:
                        query_vec = self._embedder.embed_query(cleaned_query)
                        best_by_doc: dict[str, tuple[float, int]] = {}
                        for doc_id, chunk_idx, _, _, _, blob in filtered_chunks:
                            sim = cosine_similarity(query_vec, unpack_vector(blob))
                            prev = best_by_doc.get(doc_id)
                            if prev is None or sim > prev[0]:
                                best_by_doc[doc_id] = (sim, chunk_idx)
                        ranked_raw = sorted(
                            ((d_id, pair[0], pair[1]) for d_id, pair in best_by_doc.items()),
                            key=lambda item: item[1],
                            reverse=True,
                        )
                        rank = 0
                        for doc_id, sim, chunk_idx in ranked_raw[:candidate_limit]:
                            if sim > min_vec_sim:
                                rank += 1
                                vector_ranks[doc_id] = rank
                                vector_sims[doc_id] = sim
                                vector_best_chunk[doc_id] = chunk_idx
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
                            scored_legacy = [
                                (rec.doc_id, cosine_similarity(query_vec, rec.vector))
                                for rec in stored_embeddings
                            ]
                            scored_legacy.sort(key=lambda pair: pair[1], reverse=True)
                            rank = 0
                            for doc_id, sim in scored_legacy[:candidate_limit]:
                                if sim > min_vec_sim:
                                    rank += 1
                                    vector_ranks[doc_id] = rank
                                    vector_sims[doc_id] = sim
                            mode_used = f"hybrid({self._embedder.provider})"
                        except EmbedderError as exc:
                            if not self._config.embedder.fallback_to_fts:
                                raise
                            fallback_reason = f"Semantic search unavailable, fell back to FTS5: {exc}"

        # 分值加权 RRF（Score-Weighted RRF, k=60）：保留秩融合稳定性，同时引入当前查询内的
        # BM25 相对置信度与余弦相似度置信度，兼顾零词面语义召回与精确词法 Top-1 抗噪声能力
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
                fts_rel = (fts_bm25[doc_id] / best_bm25) if best_bm25 > 0.0 else 1.0
                score += fts_rel / (rrf_k + fts_ranks[doc_id])
                sources.append("fts")
            if doc_id in vector_ranks:
                sim_conf = min(1.0, max(0.0, vector_sims[doc_id]))
                score += sim_conf / (rrf_k + vector_ranks[doc_id])
                sources.append(f"vector:{self._embedder.provider}")
            if apply_kind_weights:
                score *= _KIND_WEIGHTS.get(doc.doc_kind, 1.0)
            fused_scores.append((doc, score, sources))

        fused_scores.sort(key=lambda item: item[1], reverse=True)

        required_tags = {t.strip().lower() for t in (tags or []) if t.strip()}
        selected: list[tuple[StoredDocument, float, list[str]]] = []
        for doc, score, sources in fused_scores:
            if required_tags:
                doc_tags = {t.lower() for t in doc.tags}
                if not required_tags.issubset(doc_tags):
                    continue
            selected.append((doc, score, sources))
            if len(selected) >= top_k:
                break

        # 仅针对最终 Top-K 命中的分块文档回查章节路径与精简片段，短单块文档不重复注入片段以节省 Token
        chunk_previews: dict[tuple[str, int], tuple[str, str]] = {}
        if used_chunk_source and selected:
            preview_pairs = [
                (doc.doc_id, vector_best_chunk[doc.doc_id])
                for doc, _, _ in selected
                if doc.doc_id in vector_best_chunk
            ]
            if preview_pairs:
                chunk_previews = self._store.get_chunk_previews(
                    preview_pairs,
                    self._embedder.provider,
                    self._embedder.model_name,
                    chunk_strategy,
                )

        hits: list[SearchHit] = []
        for doc, score, sources in selected:
            doc_id = doc.doc_id
            matched_heading: str | None = None
            matched_snippet: str | None = None
            if used_chunk_source and doc_id in vector_best_chunk:
                c_idx = vector_best_chunk[doc_id]
                hp, snip = chunk_previews.get((doc_id, c_idx), ("", ""))
                chunk_cnt = (
                    self._vector_cache.doc_chunk_count(doc_id)
                    if self._use_vector_cache
                    else raw_doc_chunk_counts.get(doc_id, 0)
                )
                if hp:
                    matched_heading = hp
                # 仅在命中非首块或章节正文与文档摘要不重复时附加紧凑片段，防止重复输出摘要推高 MCP Token
                summary_overlap = bool(snip and doc.summary and snip[:24] in doc.summary)
                if snip and not summary_overlap and (c_idx > 0 or (hp and chunk_cnt > 1)):
                    matched_snippet = snip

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
                    matched_heading=matched_heading,
                    matched_snippet=matched_snippet,
                )
            )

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
