"""Incremental repository indexer syncing Git + Markdown into SQLite."""

from __future__ import annotations

import time
from dataclasses import dataclass

from exphub.core.config import ExpHubConfig
from exphub.core.embedder import Embedder, EmbedderError, NoneEmbedder, create_embedder
from exphub.core.parser import ParsedDocument, parse_markdown_file, scan_markdown_files
from exphub.core.store import ExpHubStore


@dataclass(frozen=True)
class ReindexResult:
    total_files: int
    added: int
    updated: int
    unchanged: int
    removed: int
    embedded: int
    embed_mode: str
    embed_warning: str | None
    latency_ms: float


def _build_embedding_text(doc: ParsedDocument) -> str:
    parts = [doc.title]
    if doc.category and doc.category != "root":
        parts.append(f"分类：{doc.category}")
    if doc.summary:
        parts.append(doc.summary)
    if doc.conditions:
        parts.append(f"适用条件：{doc.conditions}")
    # Include truncated body for richer semantic matching without excessive length
    body_snippet = doc.content[:1500].strip()
    if body_snippet:
        parts.append(body_snippet)
    return "\n".join(parts)


def reindex_repository(
    config: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder | None = None,
    *,
    force: bool = False,
) -> ReindexResult:
    """Incrementally index all Markdown files in `config.repo_path`."""
    started = time.perf_counter()
    repo_root = config.resolved_repo_path()
    if not repo_root.exists():
        raise FileNotFoundError(f"Experience repository not found: {repo_root}")

    existing_hashes = store.get_document_hashes()
    seen_ids: set[str] = set()
    parsed_docs: dict[str, ParsedDocument] = {}

    added = 0
    updated = 0
    unchanged = 0

    for md_file in scan_markdown_files(repo_root, config):
        doc = parse_markdown_file(md_file, repo_root, config)
        seen_ids.add(doc.doc_id)
        parsed_docs[doc.doc_id] = doc

        prev_hash = existing_hashes.get(doc.doc_id)
        if prev_hash is None:
            store.upsert_document(doc)
            added += 1
        elif force or prev_hash != doc.content_hash:
            store.upsert_document(doc)
            updated += 1
        else:
            unchanged += 1

    removed_ids = [doc_id for doc_id in existing_hashes if doc_id not in seen_ids]
    removed = store.delete_documents(removed_ids)

    owns_embedder = embedder is None
    active_embedder = embedder or create_embedder(config.embedder)
    embedded = 0
    embed_warning: str | None = None

    try:
        if active_embedder.is_enabled:
            existing_emb = store.get_embedding_hashes(
                active_embedder.provider,
                active_embedder.model_name,
            )
            docs_needing_embed = [
                doc
                for doc_id, doc in parsed_docs.items()
                if force or existing_emb.get(doc_id) != doc.content_hash
            ]
            if docs_needing_embed:
                try:
                    texts = [_build_embedding_text(doc) for doc in docs_needing_embed]
                    vectors = active_embedder.embed_texts(texts)
                    for doc, vec in zip(docs_needing_embed, vectors, strict=True):
                        store.upsert_embedding(
                            doc_id=doc.doc_id,
                            provider=active_embedder.provider,
                            model_name=active_embedder.model_name,
                            vector=vec,
                            content_hash=doc.content_hash,
                        )
                    embedded = len(docs_needing_embed)
                except EmbedderError as exc:
                    if not config.embedder.fallback_to_fts:
                        raise
                    embed_warning = f"Embedding skipped (fallback to FTS5): {exc}"
    finally:
        if owns_embedder:
            active_embedder.close()

    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return ReindexResult(
        total_files=len(seen_ids),
        added=added,
        updated=updated,
        unchanged=unchanged,
        removed=removed,
        embedded=embedded,
        embed_mode=active_embedder.provider,
        embed_warning=embed_warning,
        latency_ms=latency_ms,
    )


def ensure_index_populated(
    config: ExpHubConfig,
    store: ExpHubStore,
    *,
    embedder: Embedder | None = None,
    include_embeddings: bool = False,
) -> ReindexResult | None:
    """Automatically build the initial SQLite index when `index.db` is missing or empty.

    Cold paths pass `include_embeddings=False` (default) so initial metadata + FTS5 + link
    indexing finishes in milliseconds without loading local ONNX weights. Hot semantic
    search paths populate vector caches lazily on demand.
    """
    if not config.repo_path.strip():
        return None
    repo_root = config.resolved_repo_path()
    if not repo_root.exists() or not repo_root.is_dir():
        return None
    if store.get_document_hashes():
        return None

    active_embedder = embedder if include_embeddings else NoneEmbedder()
    return reindex_repository(config, store, embedder=active_embedder)
