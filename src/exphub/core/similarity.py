"""草稿单篇查重。只读已有经验和有效向量，草稿及其向量只在本次调用内使用。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any

from exphub.core.chunker import MarkdownHybridChunker, create_chunker
from exphub.core.classification import normalize_doc_id
from exphub.core.config import ExpHubConfig
from exphub.core.embedder import Embedder, EmbedderError
from exphub.core.indexer import _mean_pool_vectors
from exphub.core.parser import ParsedDocument, parse_markdown_text
from exphub.core.search import cosine_similarity
from exphub.core.store import ExpHubStore, StoredDocument, tokenize_for_fts

LEXICAL_THRESHOLD = 0.65
SEMANTIC_THRESHOLD = 0.85
SECTION_CANDIDATES = 64


def lexical_tokens(text: str) -> set[str]:
    return {t for t in tokenize_for_fts(text).split() if len(t) >= 2}


def document_tokens(doc: ParsedDocument | StoredDocument) -> set[str]:
    return lexical_tokens(f"{doc.title} {doc.summary}")


def jaccard(left: set[str], right: set[str]) -> float:
    common = len(left & right)
    return common / (len(left) + len(right) - common) if common else 0.0


def _sections(doc: ParsedDocument | StoredDocument) -> list[tuple[str, set[str]]]:
    """仅用正文比较，排除通用小标题和很短的模板提示。"""
    return [
        (heading or "正文", tokens)
        for heading, text in MarkdownHybridChunker.section_texts(doc)
        if len(tokens := lexical_tokens(text)) >= 6
    ]


@dataclass(frozen=True)
class Match:
    doc_id: str
    title: str
    category: str
    lexical_similarity: float
    semantic_similarity: float | None
    matched_sections: list[str]
    reasons: list[str]
    suggestion: str


@dataclass
class Comparison:
    matches: list[Match]
    skipped_checks: dict[str, str]
    checked_count: int
    semantic_checked_count: int
    section_checked_count: int
    thresholds: dict[str, float]

    def as_dict(self, top_k: int = 5) -> dict[str, Any]:
        shown = self.matches[:max(1, min(top_k, 20))]
        return {
            "suggestion": shown[0].suggestion if shown else "no_close_match",
            "matches": [asdict(match) for match in shown],
            "total_matched": len(self.matches),
            "truncated": len(shown) < len(self.matches),
            "checked_count": self.checked_count,
            "semantic_checked_count": self.semantic_checked_count,
            "section_checked_count": self.section_checked_count,
            "thresholds": self.thresholds,
            "skipped_checks": self.skipped_checks,
        }


def _semantic_scores(
    draft: ParsedDocument,
    peers: list[StoredDocument],
    config: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    allow_remote_embedding: bool,
    skipped: dict[str, str],
) -> dict[str, float]:
    if not peers:
        skipped["semantic"] = "没有可比较的其他经验。"
        return {}
    if not embedder.is_enabled or embedder.provider == "none":
        skipped["semantic"] = "未启用向量模型，仅进行本地文本比较。"
        return {}
    if embedder.provider == "api" and not allow_remote_embedding:
        skipped["semantic"] = "默认不向远程 API 发送草稿。"
        return {}

    hashes = {doc.doc_id: doc.content_hash for doc in peers}
    vectors = [
        record for record in store.list_embeddings(embedder.provider, embedder.model_name, doc_kinds=("experience",))
        if hashes.get(record.doc_id) == record.content_hash
    ]
    if not vectors:
        skipped["semantic"] = "当前模型没有可用的最新经验向量。"
        return {}
    chunks = create_chunker(config.retrieval).chunk_document(draft)
    try:
        vector = _mean_pool_vectors(embedder.embed_texts([chunk.embed_text for chunk in chunks]))
    except EmbedderError:
        skipped["semantic"] = "向量模型不可用，已完成本地文本比较。"
        return {}
    scores = {
        record.doc_id: cosine_similarity(vector, record.vector)
        for record in vectors if vector and len(vector) == record.dim
    }
    if len(scores) < len(peers):
        skipped["semantic"] = f"{len(peers) - len(scores)} 篇经验缺少最新的同维度向量，已跳过这些经验的语义比较。"
    return scores


def compare_draft(
    draft: ParsedDocument,
    peers: list[StoredDocument],
    config: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    *,
    allow_remote_embedding: bool = False,
) -> Comparison:
    """分别计算词法、语义及局部重叠证据。阈值沿用仓库查重规则。"""
    def threshold(rule_id: str, default: float) -> float:
        override = config.lint.overrides.get(rule_id)
        return override.threshold if override and override.threshold is not None else default

    lexical_limit = threshold("lexical-duplicate", LEXICAL_THRESHOLD)
    semantic_limit = threshold("semantic-duplicate", SEMANTIC_THRESHOLD)
    skipped: dict[str, str] = {}
    semantic = _semantic_scores(draft, peers, config, store, embedder, allow_remote_embedding, skipped)
    tokens = document_tokens(draft)
    sections = _sections(draft) if draft.content else []
    section_ids = set()
    if sections and len(peers) > SECTION_CANDIDATES:
        # 大库只对 FTS 召回的正文和已命中的候选分节，全文指纹及词法仍覆盖全部经验。
        terms = " ".join(sorted({term for _, section in sections for term in section})[:128])
        section_ids = {
            hit.doc_id for hit in store.search_fts(terms, limit=SECTION_CANDIDATES, doc_kinds=("experience",))
        }
    if not draft.content:
        skipped["exact"] = skipped["sections"] = "仅提供标题或摘要。"
    elif not sections:
        skipped["sections"] = "草稿缺少足够长的正文段落。"

    matches = []
    section_count = 0
    for peer in peers:
        exact = bool(draft.content) and draft.content_hash == peer.content_hash
        other_tokens = document_tokens(peer)
        lexical = jaccard(tokens, other_tokens)
        similarity = semantic.get(peer.doc_id)
        reasons = []
        if exact:
            reasons.append("规范化后的完整 Markdown 相同")
        if tokens and other_tokens and lexical >= lexical_limit:
            reasons.append("标题与摘要词法相似度达到阈值")
        if similarity is not None and similarity >= semantic_limit:
            reasons.append("语义相似度达到阈值")
        near = bool(reasons)

        if not near and draft.title and draft.title.casefold() == peer.title.casefold():
            reasons.append("标题相同")
        if not near and draft.summary and draft.summary == peer.summary:
            reasons.append("摘要相同")
        if not near and lexical >= 0.35:
            reasons.append("标题与摘要有部分重叠")
        matched_sections = []
        if sections and (len(peers) <= SECTION_CANDIDATES or peer.doc_id in section_ids or reasons):
            section_count += 1
            for heading, other in _sections(peer):
                if any(jaccard(section, other) >= LEXICAL_THRESHOLD for _, section in sections):
                    matched_sections.append(heading)
                    if len(matched_sections) == 3:
                        break
        if matched_sections:
            reasons.append("存在正文重叠的章节")
        if not reasons:
            continue
        suggestion = "exact_duplicate" if exact else "review_for_merge" if near else "related"
        matches.append(Match(
            peer.doc_id, peer.title, peer.category, lexical, similarity, matched_sections, reasons, suggestion
        ))

    rank = {"exact_duplicate": 0, "review_for_merge": 1, "related": 2}
    matches.sort(key=lambda m: (
        rank[m.suggestion], -max(m.lexical_similarity, m.semantic_similarity or 0),
        -len(m.matched_sections), m.doc_id,
    ))
    if sections and section_count < len(peers):
        skipped["sections"] = f"仅对召回和已匹配的 {section_count} 篇经验比较章节。"
    return Comparison(
        matches, skipped, len(peers), len(semantic), section_count,
        {"lexical": lexical_limit, "semantic": semantic_limit},
    )


def find_similar_experiences(
    config: ExpHubConfig,
    store: ExpHubStore,
    embedder: Embedder,
    *,
    title: str | None = None,
    summary: str | None = None,
    content: str | None = None,
    exclude_doc_id: str | None = None,
    top_k: int = 5,
    allow_remote_embedding: bool = False,
) -> dict[str, Any]:
    """归档提议阶段使用标题和摘要，完整草稿阶段可额外对比正文和章节。"""
    title, summary = (title or "").strip(), (summary or "").strip()
    if not (title or summary or (content or "").removeprefix("\ufeff").strip()):
        raise ValueError("请提供经验标题、摘要或完整 Markdown 草稿。")
    excluded = normalize_doc_id(exclude_doc_id or "")
    draft = parse_markdown_text(content or "", "", config)
    draft = replace(draft, title=title or draft.title, summary=summary or draft.summary)
    peers = [doc for doc in store.list_documents(doc_kinds=("experience",)) if doc.doc_id != excluded]
    return compare_draft(
        draft, peers, config, store, embedder, allow_remote_embedding=allow_remote_embedding
    ).as_dict(top_k)
