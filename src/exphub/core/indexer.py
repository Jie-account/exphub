"""Incremental repository indexer syncing Git + Markdown into SQLite."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Sequence

from exphub.core.classification import (
    ASSIGNABLE_DOC_KINDS,
    ClassificationOverride,
    load_classification_manifest,
    normalize_doc_id,
    save_classification_manifest,
)
from exphub.core.config import ExpHubConfig
from exphub.core.embedder import Embedder, EmbedderError, NoneEmbedder, create_embedder
from exphub.core.parser import (
    ParsedDocument,
    canonical_root_subparts,
    inspect_document_classification,
    is_navigation_file,
    parse_markdown_file,
    read_markdown_text,
    scan_markdown_files,
)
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

    existing_state = store.get_document_index_state()
    classification_overrides = load_classification_manifest(repo_root)
    repo_root_resolved = repo_root.resolve()
    md_files = list(scan_markdown_files(repo_root_resolved, config))
    known_md_rel_paths = {
        md_file.relative_to(repo_root_resolved).as_posix()
        for md_file in md_files
    }
    link_exists_cache: dict[str, bool] = {}

    seen_ids: set[str] = set()
    parsed_docs: dict[str, ParsedDocument] = {}
    docs_to_upsert: list[ParsedDocument] = []

    added = 0
    updated = 0
    unchanged = 0

    for md_file in md_files:
        doc = parse_markdown_file(
            md_file,
            repo_root,
            config,
            classification_overrides=classification_overrides,
            repo_root_resolved=repo_root_resolved,
            already_resolved=True,
            known_existing_rel_paths=known_md_rel_paths,
            link_exists_cache=link_exists_cache,
        )
        seen_ids.add(doc.doc_id)
        parsed_docs[doc.doc_id] = doc

        prev = existing_state.get(doc.doc_id)
        if prev is None:
            docs_to_upsert.append(doc)
            added += 1
        elif force or prev != (doc.content_hash, doc.doc_kind, doc.category):
            docs_to_upsert.append(doc)
            updated += 1
        else:
            unchanged += 1

    # 单事务批量落库文档、FTS5 与出向链接，避免大仓库下逐篇 WAL 提交瓶颈
    if docs_to_upsert:
        store.upsert_documents_batch(docs_to_upsert)

    removed_ids = [doc_id for doc_id in existing_state if doc_id not in seen_ids]
    removed = store.delete_documents(removed_ids)
    # 全量首建时所有文档链接均已基于最新文件集合校验，仅在增量增删/强刷且存在未重解析旧文档时刷新旧链接状态
    if existing_state and unchanged > 0 and (added > 0 or removed > 0 or force):
        store.refresh_internal_link_validity(repo_root_resolved)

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
                    store.upsert_embeddings_batch(
                        [
                            (
                                doc.doc_id,
                                active_embedder.provider,
                                active_embedder.model_name,
                                vec,
                                doc.content_hash,
                            )
                            for doc, vec in zip(docs_needing_embed, vectors, strict=True)
                        ]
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
    if store.has_any_documents():
        return None

    active_embedder = embedder if include_embeddings else NoneEmbedder()
    return reindex_repository(config, store, embedder=active_embedder)


def sync_dirty_embeddings(
    config: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    *,
    doc_kinds: Sequence[str] | None = None,
) -> tuple[int, str | None]:
    """Incrementally compute embeddings ONLY for documents missing or stale in SQLite.

    Keeps background auto-sync at 0 MB model memory while ensuring semantic search
    always reflects newly created or edited Markdown documents.
    """
    if not embedder.is_enabled:
        return 0, None

    # 仅拉取目标 doc_kinds 的轻量 (doc_id, content_hash) 对比，无脏文档时零正文读取直接返回
    doc_hashes = store.get_document_hashes(doc_kinds=doc_kinds)
    if not doc_hashes:
        return 0, None

    existing_emb = store.get_embedding_hashes(embedder.provider, embedder.model_name)
    dirty_ids = [doc_id for doc_id, content_hash in doc_hashes.items() if existing_emb.get(doc_id) != content_hash]
    if not dirty_ids:
        return 0, None

    dirty_map = store.get_documents_by_ids(dirty_ids)
    dirty_docs = [dirty_map[doc_id] for doc_id in dirty_ids if doc_id in dirty_map]
    if not dirty_docs:
        return 0, None

    try:
        texts = [_build_embedding_text(doc) for doc in dirty_docs]  # type: ignore[arg-type]
        vectors = embedder.embed_texts(texts)
        store.upsert_embeddings_batch(
            [
                (
                    doc.doc_id,
                    embedder.provider,
                    embedder.model_name,
                    vec,
                    doc.content_hash,
                )
                for doc, vec in zip(dirty_docs, vectors, strict=True)
            ]
        )
        return len(dirty_docs), None
    except EmbedderError as exc:
        if not config.embedder.fallback_to_fts:
            raise
        return 0, f"Embedding skipped (fallback to FTS5): {exc}"


def apply_document_classifications(
    config: ExpHubConfig,
    store: ExpHubStore,
    *,
    items: Sequence[dict[str, Any]] | None = None,
    remove_doc_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Persist explicit document classifications to `.exphub/classification.toml` and flush into SQLite."""
    if not config.repo_path.strip():
        raise ValueError("repo_path is not configured.")
    repo_root = config.resolved_repo_path()
    if not repo_root.exists() or not repo_root.is_dir():
        raise FileNotFoundError(f"Experience repository not found: {repo_root}")

    ensure_index_populated(config, store, include_embeddings=False)
    manifest_file = config.resolved_classification_path()
    manifest_existed = manifest_file.exists()
    overrides = load_classification_manifest(repo_root)

    touched_ids: set[str] = set()
    removed: list[str] = []
    warnings: list[str] = []

    for raw_id in remove_doc_ids or ():
        doc_id = normalize_doc_id(str(raw_id))
        if not doc_id:
            continue
        if doc_id in overrides:
            del overrides[doc_id]
            removed.append(doc_id)
            touched_ids.add(doc_id)

    exp_root = config.clean_experience_root()
    tpl_root = config.clean_template_root()

    for entry in items or ():
        if not isinstance(entry, dict):
            raise ValueError("Each classification item must be an object with 'doc_id' and 'kind'.")
        doc_id = normalize_doc_id(str(entry.get("doc_id", "")))
        if not doc_id:
            raise ValueError("Classification item is missing 'doc_id'.")
        raw_kind = str(entry.get("kind", "")).strip().lower()
        if raw_kind == "index":
            raw_kind = "meta"
        if raw_kind not in (*ASSIGNABLE_DOC_KINDS, "unclassified"):
            raise ValueError(
                f"Invalid kind {raw_kind!r} for {doc_id!r}. "
                f"Expected one of: {', '.join(ASSIGNABLE_DOC_KINDS)} (or 'unclassified' to reset)."
            )

        target_file = (repo_root / doc_id).resolve()
        if not target_file.is_relative_to(repo_root):
            raise ValueError(f"Access denied: target path escapes repository: {doc_id}")
        if not target_file.exists() or not target_file.is_file():
            raise FileNotFoundError(f"Document not found in repository: {doc_id}")

        is_nav = is_navigation_file(doc_id)
        in_exp_root = (not is_nav) and (canonical_root_subparts(doc_id, exp_root) is not None)
        in_tpl_root = (not is_nav) and (canonical_root_subparts(doc_id, tpl_root) is not None)

        if in_exp_root and raw_kind != "experience":
            raise ValueError(
                f"文档 `{doc_id}` 位于唯一经验目录 `{exp_root}/` 内，类型已由目录锁定为 experience，不可改为 {raw_kind}。"
            )
        if in_tpl_root and raw_kind != "template":
            raise ValueError(
                f"文档 `{doc_id}` 位于唯一模板目录 `{tpl_root}/` 内，类型已由目录锁定为 template，不可改为 {raw_kind}。"
            )
        if raw_kind == "experience" and exp_root and not in_exp_root:
            raise ValueError(
                f"已配置唯一经验目录 `{exp_root}/`，所有经验正文必须放在该目录内；请将 `{doc_id}` 移入 `{exp_root}/`。"
            )
        if raw_kind == "template" and tpl_root and not in_tpl_root:
            raise ValueError(
                f"已配置唯一模板目录 `{tpl_root}/`，所有复用模板必须放在该目录内；请将 `{doc_id}` 移入 `{tpl_root}/`。"
            )

        content = read_markdown_text(target_file)
        base_kind, _, _, frontmatter_kind = inspect_document_classification(doc_id, config, content, {})
        if frontmatter_kind is not None and frontmatter_kind != raw_kind:
            warnings.append(
                f"`{doc_id}` 已在 YAML Frontmatter 中声明 `kind: {frontmatter_kind}`（优先级高于清单），"
                "如需更改请直接编辑文档头部 Frontmatter。"
            )
            continue

        if raw_kind == "unclassified":
            if doc_id in overrides:
                del overrides[doc_id]
                removed.append(doc_id)
            touched_ids.add(doc_id)
            continue

        prev_override = overrides.get(doc_id)
        if "note" in entry:
            raw_note = entry.get("note")
            note = str(raw_note).strip() if isinstance(raw_note, str) else ""
        else:
            note = prev_override.note if prev_override is not None else ""

        # Auto-converge redundant manifest overrides when target kind matches default convention/root
        if base_kind == raw_kind and not note:
            if doc_id in overrides:
                del overrides[doc_id]
                removed.append(doc_id)
            touched_ids.add(doc_id)
            continue

        overrides[doc_id] = ClassificationOverride(
            doc_id=doc_id,
            kind=raw_kind,  # type: ignore[arg-type]
            category=None,
            note=note,
        )
        touched_ids.add(doc_id)

    if overrides or manifest_existed:
        saved_path = save_classification_manifest(repo_root, overrides)
    else:
        saved_path = manifest_file

    applied: list[dict[str, Any]] = []
    parsed_to_upsert: list[ParsedDocument] = []
    missing_to_delete: list[str] = []
    for doc_id in sorted(touched_ids):
        target_file = (repo_root / doc_id).resolve()
        if target_file.exists() and target_file.is_file():
            parsed = parse_markdown_file(
                target_file,
                repo_root,
                config,
                classification_overrides=overrides,
            )
            parsed_to_upsert.append(parsed)
            applied.append(
                {
                    "doc_id": parsed.doc_id,
                    "doc_kind": parsed.doc_kind,
                    "category": parsed.category,
                }
            )
        else:
            missing_to_delete.append(doc_id)

    if parsed_to_upsert:
        store.upsert_documents_batch(parsed_to_upsert)
    if missing_to_delete:
        store.delete_documents(missing_to_delete)

    return {
        "manifest_path": str(saved_path),
        "updated_count": len(applied),
        "removed_count": len(removed),
        "applied": applied,
        "removed": removed,
        "warnings": warnings,
        "unclassified_count": store.get_unclassified_count(),
        "stats": store.get_stats(),
    }
