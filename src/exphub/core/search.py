"""Hybrid search engine combining SQLite FTS5 and pluggable semantic embeddings."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Sequence

from exphub.core.config import ExpHubConfig
from exphub.core.embedder import Embedder, EmbedderError, create_embedder
from exphub.core.store import ExpHubStore, StoredDocument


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


class HybridSearchEngine:
    """RRF hybrid ranker over SQLite FTS5 and cached semantic embeddings."""

    def __init__(
        self,
        config: ExpHubConfig,
        store: ExpHubStore,
        embedder: Embedder | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._owns_embedder = embedder is None
        self._embedder = embedder or create_embedder(config.embedder)

    @property
    def embedder(self) -> Embedder:
        return self._embedder

    def close(self) -> None:
        if self._owns_embedder:
            self._embedder.close()

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        doc_kinds: Sequence[str] | None = ("experience",),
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
            stored_embeddings = self._store.list_embeddings(
                self._embedder.provider,
                self._embedder.model_name,
                doc_kinds=doc_kinds,
                category=category,
            )
            if not stored_embeddings:
                fallback_reason = (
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

        # Reciprocal Rank Fusion (RRF)
        rrf_k = 60.0
        candidate_ids = set(fts_ranks.keys()) | set(vector_ranks.keys())
        fused_scores: list[tuple[str, float, list[str]]] = []
        for doc_id in candidate_ids:
            score = 0.0
            sources: list[str] = []
            if doc_id in fts_ranks:
                score += 1.0 / (rrf_k + fts_ranks[doc_id])
                sources.append("fts")
            if doc_id in vector_ranks:
                score += 1.0 / (rrf_k + vector_ranks[doc_id])
                sources.append(f"vector:{self._embedder.provider}")
            fused_scores.append((doc_id, score, sources))

        fused_scores.sort(key=lambda item: item[1], reverse=True)

        required_tags = {t.strip().lower() for t in (tags or []) if t.strip()}
        hits: list[SearchHit] = []
        for doc_id, score, sources in fused_scores:
            doc: StoredDocument | None = self._store.get_document(doc_id)
            if doc is None:
                continue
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
