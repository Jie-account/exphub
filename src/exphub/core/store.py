"""SQLite index, CJK+English FTS5 search, vector cache, and telemetry store."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from array import array
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from exphub.core.catalog import MAX_CATEGORY_TITLES, MAX_TEMPLATE_TITLES, CatalogSnapshot
from exphub.core.parser import ParsedDocument

_TOKEN_PART_RE = re.compile(r"[A-Za-z0-9_.\-]+|[\u4e00-\u9fff]+")
_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_harness(harness: str | None, *, default: str = "unknown") -> str:
    """将遥测调用端标识统一规范化为去空白小写，避免 Codex/codex 等大小写分裂。"""
    cleaned = (harness or "").strip().lower()
    return cleaned or default.strip().lower() or "unknown"


def tokenize_for_fts(text: str) -> str:
    """Tokenize mixed Chinese + English text for zero-dependency SQLite FTS5.

    - Preserves ASCII identifiers/numbers/versions (lowercased).
    - Splits CJK runs into overlapping bigrams (plus unigram if length == 1) so
      2+ character Chinese phrases match reliably under SQLite unicode61.
    """
    tokens: list[str] = []
    for match in _TOKEN_PART_RE.finditer(text):
        part = match.group(0)
        if _CJK_RE.match(part):
            if len(part) == 1:
                tokens.append(part)
            else:
                for i in range(len(part) - 1):
                    tokens.append(part[i : i + 2])
        else:
            lowered = part.lower().strip(".-")
            if not lowered:
                continue
            tokens.append(lowered)
            # Also split dotted/hyphenated tokens (e.g. gradle-9.1 -> gradle, 9, 1)
            subparts = [p for p in re.split(r"[.\-_]+", lowered) if p]
            if len(subparts) > 1:
                tokens.extend(subparts)
    return " ".join(tokens)


def build_fts_query(raw_query: str) -> str:
    """Convert a natural-language query into a safe FTS5 OR query expression."""
    tokenized = tokenize_for_fts(raw_query)
    unique_terms = list(dict.fromkeys(tokenized.split()))
    if not unique_terms:
        return ""
    escaped = ['"' + term.replace('"', '""') + '"' for term in unique_terms]
    return " OR ".join(escaped)


def pack_vector(vector: Sequence[float]) -> bytes:
    return array("f", vector).tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    arr = array("f")
    arr.frombytes(blob)
    return list(arr)


@dataclass(frozen=True)
class StoredDocument:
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
    content: str
    content_hash: str
    mtime: float
    updated_at: str


@dataclass(frozen=True)
class FtsMatch:
    doc_id: str
    bm25_score: float


@dataclass(frozen=True)
class EmbeddingRecord:
    doc_id: str
    provider: str
    model_name: str
    dim: int
    vector: list[float]
    content_hash: str


@dataclass(frozen=True)
class StoredLink:
    source_doc_id: str
    raw_target: str
    target_kind: str
    resolved_rel_path: str | None
    is_valid: bool


class ExpHubStore:
    """Rebuildable local SQLite database for documents, FTS5, embeddings, links, and telemetry."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # 目录与向量分别失效，遥测写入不影响两类缓存。
        self._catalog_cache: tuple[int, CatalogSnapshot] | None = None
        self._embedding_revision = 0
        self._conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> ExpHubStore:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                PRAGMA busy_timeout = 5000;
                PRAGMA journal_mode = WAL;
                PRAGMA synchronous = NORMAL;
                PRAGMA foreign_keys = ON;

                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    rel_path TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    doc_kind TEXT NOT NULL,
                    category TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    conditions TEXT NOT NULL,
                    source_line TEXT NOT NULL,
                    verification_status TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    content TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
                    doc_id UNINDEXED,
                    title_tokens,
                    summary_tokens,
                    conditions_tokens,
                    body_tokens
                );

                CREATE TABLE IF NOT EXISTS embeddings (
                    doc_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector_blob BLOB NOT NULL,
                    content_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (doc_id, provider, model_name),
                    FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS chunk_embeddings (
                    doc_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    chunk_strategy TEXT NOT NULL,
                    heading_path TEXT NOT NULL,
                    snippet TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector_blob BLOB NOT NULL,
                    chunk_hash TEXT NOT NULL,
                    doc_content_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (doc_id, chunk_index, provider, model_name, chunk_strategy),
                    FOREIGN KEY (doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_doc_id TEXT NOT NULL,
                    raw_target TEXT NOT NULL,
                    target_kind TEXT NOT NULL,
                    resolved_rel_path TEXT,
                    is_valid INTEGER NOT NULL,
                    FOREIGN KEY (source_doc_id) REFERENCES documents(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS telemetry_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    harness TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    query TEXT,
                    doc_id TEXT,
                    outcome TEXT,
                    note TEXT,
                    latency_ms REAL
                );

                CREATE TABLE IF NOT EXISTS index_meta (
                    key TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO index_meta (key, value) VALUES ('vector_version', 0);
                INSERT OR IGNORE INTO index_meta (key, value) VALUES ('catalog_revision', 0);

                -- 仅用于跨连接缓存失效。对外版本由目录内容计算。
                CREATE TRIGGER IF NOT EXISTS catalog_insert AFTER INSERT ON documents
                WHEN NEW.doc_kind != 'meta'
                BEGIN
                    UPDATE index_meta SET value = value + 1 WHERE key = 'catalog_revision';
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_delete AFTER DELETE ON documents
                WHEN OLD.doc_kind != 'meta'
                BEGIN
                    UPDATE index_meta SET value = value + 1 WHERE key = 'catalog_revision';
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_update AFTER UPDATE ON documents
                WHEN OLD.doc_kind != NEW.doc_kind OR (NEW.doc_kind != 'meta' AND (
                    OLD.rel_path != NEW.rel_path OR OLD.category != NEW.category OR OLD.title != NEW.title
                ))
                BEGIN
                    UPDATE index_meta SET value = value + 1 WHERE key = 'catalog_revision';
                END;

                CREATE INDEX IF NOT EXISTS idx_documents_kind_cat
                    ON documents(doc_kind, category);
                CREATE INDEX IF NOT EXISTS idx_documents_id_kind_cat
                    ON documents(id, doc_kind, category);
                CREATE INDEX IF NOT EXISTS idx_documents_kind_id_hash
                    ON documents(doc_kind, id, content_hash);
                CREATE INDEX IF NOT EXISTS idx_embeddings_provider_model
                    ON embeddings(provider, model_name);
                CREATE INDEX IF NOT EXISTS idx_embeddings_pm_id_hash
                    ON embeddings(provider, model_name, doc_id, content_hash);
                CREATE INDEX IF NOT EXISTS idx_chunk_emb_doc_hash
                    ON chunk_embeddings(provider, model_name, chunk_strategy, doc_id, doc_content_hash);
                CREATE INDEX IF NOT EXISTS idx_chunk_emb_chunk_hash
                    ON chunk_embeddings(provider, model_name, chunk_strategy, doc_id, chunk_hash);
                CREATE INDEX IF NOT EXISTS idx_links_source
                    ON links(source_doc_id);
                CREATE INDEX IF NOT EXISTS idx_links_target
                    ON links(target_kind, resolved_rel_path);

                INSERT INTO documents_fts(documents_fts, rank)
                    VALUES('rank', 'bm25(0.0, 4.0, 2.5, 1.5, 1.0)');
                """
            )
            # 仅在旧库存在大小写或空白不规范的历史 harness 时原地清洗，避免正常连接触发写锁
            dirty_harness = self._conn.execute(
                """
                SELECT 1 FROM telemetry_events
                WHERE harness != LOWER(TRIM(harness)) OR TRIM(harness) = ''
                LIMIT 1
                """
            ).fetchone()
            if dirty_harness is not None:
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE telemetry_events
                        SET harness = CASE
                            WHEN TRIM(harness) = '' THEN 'unknown'
                            ELSE LOWER(TRIM(harness))
                        END
                        WHERE harness != LOWER(TRIM(harness)) OR TRIM(harness) = ''
                        """
                    )

    def has_any_documents(self) -> bool:
        """O(1) 判断索引库是否已包含任意文档，避免高频冷检拉取全表哈希。"""
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM documents LIMIT 1").fetchone()
            return row is not None

    def _bump_vector_version_locked(self) -> None:
        """仅在文档或向量实际变更时递增持久化版本号，避免遥测写入引发多连接缓存伪失效风暴。"""
        self._embedding_revision += 1
        self._conn.execute(
            """
            INSERT INTO index_meta (key, value) VALUES ('vector_version', 1)
            ON CONFLICT(key) DO UPDATE SET value = value + 1
            """
        )

    def get_vector_cache_token(self) -> tuple[int, int]:
        """返回 `(进程内写版本号, 持久化 vector_version)` 用于跨进程/多连接 O(1) 精确缓存失效校验。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM index_meta WHERE key = 'vector_version'"
            ).fetchone()
            persisted_ver = int(row[0]) if row else 0
            return (self._embedding_revision, persisted_ver)

    def get_document_hashes(self, doc_kinds: Sequence[str] | None = None) -> dict[str, str]:
        """获取文档内容哈希映射，支持按 `doc_kinds` 过滤以避免对无关类型触发脏向量补算。"""
        with self._lock:
            if doc_kinds:
                placeholders = ", ".join("?" for _ in doc_kinds)
                rows = self._conn.execute(
                    f"SELECT id, content_hash FROM documents WHERE doc_kind IN ({placeholders})",
                    list(doc_kinds),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT id, content_hash FROM documents").fetchall()
            return {row["id"]: row["content_hash"] for row in rows}

    def get_document_index_state(self) -> dict[str, tuple[str, str, str]]:
        """Return `{doc_id: (content_hash, doc_kind, category)}` for incremental sync."""
        with self._lock:
            rows = self._conn.execute("SELECT id, content_hash, doc_kind, category FROM documents").fetchall()
            return {
                str(row["id"]): (str(row["content_hash"]), str(row["doc_kind"]), str(row["category"]))
                for row in rows
            }

    def get_document_mtimes(self) -> dict[str, float]:
        """Return `{doc_id: mtime}` for fast disk-vs-DB freshness checks."""
        with self._lock:
            rows = self._conn.execute("SELECT id, mtime FROM documents").fetchall()
            return {str(row["id"]): float(row["mtime"]) for row in rows}

    def get_unclassified_count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM documents WHERE doc_kind = 'unclassified'").fetchone()
            return int(row[0]) if row else 0

    def upsert_document(self, doc: ParsedDocument) -> None:
        self.upsert_documents_batch([doc])

    def upsert_documents_batch(self, docs: Sequence[ParsedDocument]) -> int:
        """在单个 SQLite 事务内批量写入文档、FTS5 分词与出向链接，大幅削减大规模重建时的 WAL 提交开销。"""
        if not docs:
            return 0
        now = utc_now_iso()
        doc_rows = [
            (
                doc.doc_id,
                doc.rel_path,
                doc.title,
                doc.doc_kind,
                doc.category,
                doc.summary,
                doc.conditions,
                doc.source_line,
                doc.verification_status,
                json.dumps(doc.tags, ensure_ascii=False),
                doc.content,
                doc.content_hash,
                doc.mtime,
                now,
            )
            for doc in docs
        ]
        fts_delete_rows = [(doc.doc_id,) for doc in docs]
        fts_insert_rows = [
            (
                doc.doc_id,
                tokenize_for_fts(doc.title),
                tokenize_for_fts(doc.summary),
                tokenize_for_fts(doc.conditions),
                tokenize_for_fts(doc.content),
            )
            for doc in docs
        ]
        link_insert_rows = [
            (
                doc.doc_id,
                link.raw_target,
                link.target_kind,
                link.resolved_rel_path,
                1 if link.is_valid else 0,
            )
            for doc in docs
            for link in doc.links
        ]

        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO documents (
                    id, rel_path, title, doc_kind, category, summary, conditions,
                    source_line, verification_status, tags_json, content, content_hash,
                    mtime, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    rel_path = excluded.rel_path,
                    title = excluded.title,
                    doc_kind = excluded.doc_kind,
                    category = excluded.category,
                    summary = excluded.summary,
                    conditions = excluded.conditions,
                    source_line = excluded.source_line,
                    verification_status = excluded.verification_status,
                    tags_json = excluded.tags_json,
                    content = excluded.content,
                    content_hash = excluded.content_hash,
                    mtime = excluded.mtime,
                    updated_at = excluded.updated_at
                """,
                doc_rows,
            )
            self._conn.executemany("DELETE FROM documents_fts WHERE doc_id = ?", fts_delete_rows)
            self._conn.executemany(
                """
                INSERT INTO documents_fts (
                    doc_id, title_tokens, summary_tokens, conditions_tokens, body_tokens
                ) VALUES (?, ?, ?, ?, ?)
                """,
                fts_insert_rows,
            )
            self._conn.executemany("DELETE FROM links WHERE source_doc_id = ?", fts_delete_rows)
            if link_insert_rows:
                self._conn.executemany(
                    """
                    INSERT INTO links (
                        source_doc_id, raw_target, target_kind, resolved_rel_path, is_valid
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    link_insert_rows,
                )
            self._bump_vector_version_locked()
        return len(docs)

    def delete_documents(self, doc_ids: Sequence[str]) -> int:
        if not doc_ids:
            return 0
        id_rows = [(doc_id,) for doc_id in doc_ids]
        with self._lock, self._conn:
            self._conn.executemany("DELETE FROM documents_fts WHERE doc_id = ?", id_rows)
            self._conn.executemany("DELETE FROM documents WHERE id = ?", id_rows)
            self._bump_vector_version_locked()
        return len(doc_ids)

    def _row_to_document(self, row: sqlite3.Row) -> StoredDocument:
        return StoredDocument(
            doc_id=row["id"],
            rel_path=row["rel_path"],
            title=row["title"],
            doc_kind=row["doc_kind"],
            category=row["category"],
            summary=row["summary"],
            conditions=row["conditions"],
            source_line=row["source_line"],
            verification_status=row["verification_status"],
            tags=json.loads(row["tags_json"]),
            content=row["content"],
            content_hash=row["content_hash"],
            mtime=row["mtime"],
            updated_at=row["updated_at"],
        )

    def get_document(self, doc_id: str) -> StoredDocument | None:
        """按规范化后的 doc_id 或 rel_path 查询单篇文档。"""
        cleaned = doc_id.strip().replace("\\", "/")
        while cleaned.startswith("./"):
            cleaned = cleaned[2:]
        if not cleaned:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM documents WHERE id = ? OR rel_path = ?",
                (cleaned, cleaned),
            ).fetchone()
            return self._row_to_document(row) if row else None

    def get_documents_by_ids(self, doc_ids: Sequence[str]) -> dict[str, StoredDocument]:
        """按 ID 列表分批查询文档，消除搜索排序与脏向量补算时的 N+1 查询。"""
        unique_ids = list(dict.fromkeys(doc_ids))
        if not unique_ids:
            return {}
        result: dict[str, StoredDocument] = {}
        chunk_size = 500
        with self._lock:
            for start in range(0, len(unique_ids), chunk_size):
                batch = unique_ids[start : start + chunk_size]
                placeholders = ", ".join("?" for _ in batch)
                rows = self._conn.execute(
                    f"SELECT * FROM documents WHERE id IN ({placeholders})",
                    batch,
                ).fetchall()
                for row in rows:
                    doc = self._row_to_document(row)
                    result[doc.doc_id] = doc
        return result

    def list_documents(
        self,
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
    ) -> list[StoredDocument]:
        clauses: list[str] = []
        params: list[object] = []
        if doc_kinds:
            placeholders = ", ".join("?" for _ in doc_kinds)
            clauses.append(f"doc_kind IN ({placeholders})")
            params.extend(doc_kinds)
        if category:
            clauses.append("category = ?")
            params.append(category)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM documents {where} ORDER BY rel_path",
                params,
            ).fetchall()
            return [self._row_to_document(row) for row in rows]

    def search_fts(
        self,
        query: str,
        limit: int = 20,
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
    ) -> list[FtsMatch]:
        fts_expr = build_fts_query(query)
        if not fts_expr:
            return []

        clauses = ["documents_fts MATCH ?"]
        params: list[object] = [fts_expr]
        if doc_kinds:
            placeholders = ", ".join("?" for _ in doc_kinds)
            clauses.append(f"d.doc_kind IN ({placeholders})")
            params.extend(doc_kinds)
        if category:
            clauses.append("d.category = ?")
            params.append(category)

        params.append(limit)
        # 依赖 idx_documents_id_kind_cat 覆盖索引与 FTS5 原生 rank 快速路径，避免回表读取大正文页
        sql = f"""
            SELECT documents_fts.doc_id AS doc_id,
                   documents_fts.rank AS score
            FROM documents_fts
            JOIN documents d ON d.id = documents_fts.doc_id
            WHERE {' AND '.join(clauses)}
            ORDER BY documents_fts.rank ASC
            LIMIT ?
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [FtsMatch(doc_id=row["doc_id"], bm25_score=float(row["score"])) for row in rows]

    def get_embedding_hashes(self, provider: str, model_name: str) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT doc_id, content_hash FROM embeddings WHERE provider = ? AND model_name = ?",
                (provider, model_name),
            ).fetchall()
            return {row["doc_id"]: row["content_hash"] for row in rows}

    def upsert_embedding(
        self,
        doc_id: str,
        provider: str,
        model_name: str,
        vector: Sequence[float],
        content_hash: str,
    ) -> None:
        self.upsert_embeddings_batch([(doc_id, provider, model_name, vector, content_hash)])

    def upsert_embeddings_batch(
        self,
        items: Sequence[tuple[str, str, str, Sequence[float], str]],
    ) -> int:
        """单事务批量写入文档向量并递增缓存版本号。"""
        if not items:
            return 0
        now = utc_now_iso()
        rows = [
            (doc_id, provider, model_name, len(vector), pack_vector(vector), content_hash, now)
            for doc_id, provider, model_name, vector, content_hash in items
        ]
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO embeddings (
                    doc_id, provider, model_name, dim, vector_blob, content_hash, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id, provider, model_name) DO UPDATE SET
                    dim = excluded.dim,
                    vector_blob = excluded.vector_blob,
                    content_hash = excluded.content_hash,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
            self._bump_vector_version_locked()
        return len(items)

    def list_embedding_blobs(
        self,
        provider: str,
        model_name: str,
    ) -> list[tuple[str, str, str, int, bytes]]:
        """以原始 float32 BLOB 批量读取指定模型全部向量及文档分类元数据，供矩阵缓存零装箱构建。"""
        sql = """
            SELECT e.doc_id, d.doc_kind, d.category, e.dim, e.vector_blob
            FROM embeddings e
            JOIN documents d ON d.id = e.doc_id
            WHERE e.provider = ? AND e.model_name = ?
        """
        with self._lock:
            rows = self._conn.execute(sql, (provider, model_name)).fetchall()
            return [
                (
                    str(row["doc_id"]),
                    str(row["doc_kind"]),
                    str(row["category"]),
                    int(row["dim"]),
                    bytes(row["vector_blob"]),
                )
                for row in rows
            ]

    def list_embeddings(
        self,
        provider: str,
        model_name: str,
        doc_kinds: Sequence[str] | None = None,
        category: str | None = None,
    ) -> list[EmbeddingRecord]:
        clauses = ["e.provider = ?", "e.model_name = ?"]
        params: list[object] = [provider, model_name]
        if doc_kinds:
            placeholders = ", ".join("?" for _ in doc_kinds)
            clauses.append(f"d.doc_kind IN ({placeholders})")
            params.extend(doc_kinds)
        if category:
            clauses.append("d.category = ?")
            params.append(category)

        sql = f"""
            SELECT e.doc_id, e.provider, e.model_name, e.dim, e.vector_blob, e.content_hash
            FROM embeddings e
            JOIN documents d ON d.id = e.doc_id
            WHERE {' AND '.join(clauses)}
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [
                EmbeddingRecord(
                    doc_id=row["doc_id"],
                    provider=row["provider"],
                    model_name=row["model_name"],
                    dim=int(row["dim"]),
                    vector=unpack_vector(row["vector_blob"]),
                    content_hash=row["content_hash"],
                )
                for row in rows
            ]

    def get_chunk_doc_hashes(
        self,
        provider: str,
        model_name: str,
        chunk_strategy: str,
    ) -> dict[str, str]:
        """按覆盖索引 O(N) 读取每个文档在指定分块策略下已缓存的 `doc_content_hash`。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT doc_id, doc_content_hash
                FROM chunk_embeddings
                WHERE provider = ? AND model_name = ? AND chunk_strategy = ?
                GROUP BY doc_id
                """,
                (provider, model_name, chunk_strategy),
            ).fetchall()
            return {str(row["doc_id"]): str(row["doc_content_hash"]) for row in rows}

    def get_chunk_vectors_by_hash(
        self,
        doc_ids: Sequence[str],
        provider: str,
        model_name: str,
        chunk_strategy: str,
    ) -> dict[tuple[str, str], tuple[int, bytes]]:
        """批量查询指定文档已存在的 `(doc_id, chunk_hash) -> (dim, vector_blob)`，实现单节修改时未变分块零重算。"""
        unique_ids = list(dict.fromkeys(doc_ids))
        if not unique_ids:
            return {}
        result: dict[tuple[str, str], tuple[int, bytes]] = {}
        batch_size = 400
        with self._lock:
            for start in range(0, len(unique_ids), batch_size):
                batch = unique_ids[start : start + batch_size]
                placeholders = ", ".join("?" for _ in batch)
                rows = self._conn.execute(
                    f"""
                    SELECT doc_id, chunk_hash, dim, vector_blob
                    FROM chunk_embeddings
                    WHERE provider = ? AND model_name = ? AND chunk_strategy = ?
                      AND doc_id IN ({placeholders})
                    """,
                    [provider, model_name, chunk_strategy, *batch],
                ).fetchall()
                for row in rows:
                    result[(str(row["doc_id"]), str(row["chunk_hash"]))] = (
                        int(row["dim"]),
                        bytes(row["vector_blob"]),
                    )
        return result

    def replace_doc_chunk_embeddings_batch(
        self,
        provider: str,
        model_name: str,
        chunk_strategy: str,
        doc_ids: Sequence[str],
        chunk_rows: Sequence[tuple[str, int, str, str, int, bytes, str, str]],
    ) -> int:
        """单事务替换一批文档的分块向量（先清旧块再批量写新块，避免残留失效 chunk_index）。

        `chunk_rows` 元组格式：
        `(doc_id, chunk_index, heading_path, snippet, dim, vector_blob, chunk_hash, doc_content_hash)`。
        """
        unique_ids = list(dict.fromkeys(doc_ids))
        if not unique_ids and not chunk_rows:
            return 0
        now = utc_now_iso()
        delete_rows = [(doc_id, provider, model_name, chunk_strategy) for doc_id in unique_ids]
        insert_rows = [
            (
                doc_id,
                chunk_index,
                provider,
                model_name,
                chunk_strategy,
                heading_path,
                snippet,
                dim,
                vector_blob,
                chunk_hash,
                doc_content_hash,
                now,
            )
            for (
                doc_id,
                chunk_index,
                heading_path,
                snippet,
                dim,
                vector_blob,
                chunk_hash,
                doc_content_hash,
            ) in chunk_rows
        ]
        with self._lock, self._conn:
            if delete_rows:
                self._conn.executemany(
                    """
                    DELETE FROM chunk_embeddings
                    WHERE doc_id = ? AND provider = ? AND model_name = ? AND chunk_strategy = ?
                    """,
                    delete_rows,
                )
            if insert_rows:
                self._conn.executemany(
                    """
                    INSERT INTO chunk_embeddings (
                        doc_id, chunk_index, provider, model_name, chunk_strategy,
                        heading_path, snippet, dim, vector_blob, chunk_hash,
                        doc_content_hash, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    insert_rows,
                )
            self._bump_vector_version_locked()
        return len(insert_rows)

    def list_chunk_embedding_blobs(
        self,
        provider: str,
        model_name: str,
        chunk_strategy: str,
    ) -> list[tuple[str, int, str, str, int, bytes]]:
        """批量读取指定策略下的全部块向量原始 BLOB 与文档分类，供分块矩阵缓存零装箱构建。"""
        sql = """
            SELECT c.doc_id, c.chunk_index, d.doc_kind, d.category, c.dim, c.vector_blob
            FROM chunk_embeddings c
            JOIN documents d ON d.id = c.doc_id
            WHERE c.provider = ? AND c.model_name = ? AND c.chunk_strategy = ?
        """
        with self._lock:
            rows = self._conn.execute(sql, (provider, model_name, chunk_strategy)).fetchall()
            return [
                (
                    str(row["doc_id"]),
                    int(row["chunk_index"]),
                    str(row["doc_kind"]),
                    str(row["category"]),
                    int(row["dim"]),
                    bytes(row["vector_blob"]),
                )
                for row in rows
            ]

    def get_chunk_previews(
        self,
        pairs: Sequence[tuple[str, int]],
        provider: str,
        model_name: str,
        chunk_strategy: str,
    ) -> dict[tuple[str, int], tuple[str, str]]:
        """仅针对最终 Top-K 命中的 `(doc_id, chunk_index)` 批量回查 `(heading_path, snippet)`，避免常驻内存膨胀。"""
        unique_pairs = list(dict.fromkeys(pairs))
        if not unique_pairs:
            return {}
        out: dict[tuple[str, int], tuple[str, str]] = {}
        with self._lock:
            for doc_id, chunk_index in unique_pairs:
                row = self._conn.execute(
                    """
                    SELECT heading_path, snippet
                    FROM chunk_embeddings
                    WHERE doc_id = ? AND chunk_index = ?
                      AND provider = ? AND model_name = ? AND chunk_strategy = ?
                    """,
                    (doc_id, chunk_index, provider, model_name, chunk_strategy),
                ).fetchone()
                if row is not None:
                    out[(doc_id, chunk_index)] = (str(row["heading_path"]), str(row["snippet"]))
        return out

    def list_links(self, *, source_doc_id: str | None = None) -> list[StoredLink]:
        with self._lock:
            if source_doc_id:
                rows = self._conn.execute(
                    "SELECT source_doc_id, raw_target, target_kind, resolved_rel_path, is_valid "
                    "FROM links WHERE source_doc_id = ? ORDER BY id",
                    (source_doc_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT source_doc_id, raw_target, target_kind, resolved_rel_path, is_valid "
                    "FROM links ORDER BY source_doc_id, id"
                ).fetchall()
            return [
                StoredLink(
                    source_doc_id=row["source_doc_id"],
                    raw_target=row["raw_target"],
                    target_kind=row["target_kind"],
                    resolved_rel_path=row["resolved_rel_path"],
                    is_valid=bool(row["is_valid"]),
                )
                for row in rows
            ]

    def list_linked_documents(self, source_doc_id: str) -> list[dict[str, Any]]:
        """查询指定文档的有效内部出链目标摘要，按 doc_id 去重并保留正文原始链接映射。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    l.raw_target,
                    d.id AS doc_id,
                    d.title,
                    d.doc_kind,
                    d.category,
                    d.summary
                FROM links AS l
                JOIN documents AS d ON d.id = l.resolved_rel_path
                WHERE l.source_doc_id = ?
                  AND l.target_kind = 'internal'
                  AND l.is_valid = 1
                  AND l.resolved_rel_path IS NOT NULL
                  AND l.resolved_rel_path != l.source_doc_id
                ORDER BY l.id
                """,
                (source_doc_id,),
            ).fetchall()

        return self._group_linked_documents(rows)

    def list_backlinks(self, doc_id: str, *, limit: int) -> tuple[int, list[dict[str, Any]]]:
        """按来源文档截取结果，保留每个来源的全部有效链接写法。"""
        with self._lock:
            rows = self._conn.execute(
                """
                WITH sources AS (
                    SELECT source_doc_id, COUNT(*) OVER () AS total
                    FROM links
                    WHERE resolved_rel_path = ? AND source_doc_id != ?
                      AND target_kind = 'internal' AND is_valid = 1
                    GROUP BY source_doc_id ORDER BY source_doc_id LIMIT ?
                )
                SELECT s.total, l.raw_target, d.id AS doc_id, d.title, d.doc_kind, d.category, d.summary
                FROM sources s
                JOIN documents d ON d.id = s.source_doc_id
                JOIN links l ON l.source_doc_id = d.id AND l.resolved_rel_path = ?
                WHERE l.target_kind = 'internal' AND l.is_valid = 1
                ORDER BY d.id, l.id
                """,
                (doc_id, doc_id, limit, doc_id),
            ).fetchall()
        return (int(rows[0]["total"]) if rows else 0), self._group_linked_documents(rows)

    @staticmethod
    def _group_linked_documents(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        by_doc: dict[str, dict[str, Any]] = {}
        for row in rows:
            target_id = str(row["doc_id"])
            raw_target = str(row["raw_target"])
            entry = by_doc.get(target_id)
            if entry is None:
                by_doc[target_id] = {
                    "doc_id": target_id,
                    "raw_targets": [raw_target],
                    "doc_kind": str(row["doc_kind"]),
                    "category": str(row["category"] or ""),
                    "title": str(row["title"]),
                    "summary": str(row["summary"] or "")[:240],
                }
            elif raw_target not in entry["raw_targets"]:
                entry["raw_targets"].append(raw_target)
        return list(by_doc.values())

    def refresh_internal_link_validity(self, repo_root: Path) -> int:
        """Re-verify cached internal link targets against disk so moves/deletes update untouched referrers."""
        resolved_root = repo_root.resolve()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, resolved_rel_path, is_valid FROM links WHERE target_kind = 'internal'"
            ).fetchall()
            updates: list[tuple[int, int]] = []
            exists_cache: dict[str, int] = {}
            for row in rows:
                rel = row["resolved_rel_path"]
                if not rel:
                    now_valid = 0
                else:
                    rel_str = str(rel)
                    cached = exists_cache.get(rel_str)
                    if cached is None:
                        try:
                            candidate = (resolved_root / rel_str).resolve()
                            cached = 1 if (candidate.is_relative_to(resolved_root) and candidate.exists()) else 0
                        except OSError:
                            cached = 0
                        exists_cache[rel_str] = cached
                    now_valid = cached
                if int(row["is_valid"]) != now_valid:
                    updates.append((now_valid, int(row["id"])))

            if updates:
                with self._conn:
                    self._conn.executemany("UPDATE links SET is_valid = ? WHERE id = ?", updates)
            return len(updates)

    def record_telemetry(
        self,
        harness: str,
        event_type: str,
        *,
        query: str | None = None,
        doc_id: str | None = None,
        outcome: str | None = None,
        note: str | None = None,
        latency_ms: float | None = None,
    ) -> None:
        normalized_harness = normalize_harness(harness)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO telemetry_events (
                    timestamp, harness, event_type, query, doc_id, outcome, note, latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    normalized_harness,
                    event_type,
                    query,
                    doc_id,
                    outcome,
                    note,
                    latency_ms,
                ),
            )

    def prune_telemetry(self, keep_recent: int) -> dict[str, int]:
        """按条数清理历史调用记录，仅保留最近 keep_recent 条（0 表示全部清空）。"""
        if isinstance(keep_recent, bool) or not isinstance(keep_recent, int) or keep_recent < 0:
            raise ValueError("keep_recent 必须为大于等于 0 的整数。")
        with self._lock, self._conn:
            before_count = int(
                self._conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0]
            )
            if keep_recent == 0:
                cur = self._conn.execute("DELETE FROM telemetry_events")
            else:
                cur = self._conn.execute(
                    """
                    DELETE FROM telemetry_events
                    WHERE id NOT IN (
                        SELECT id FROM telemetry_events ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (keep_recent,),
                )
            deleted_count = int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)
            remaining_count = int(
                self._conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0]
            )
        return {
            "before_count": before_count,
            "deleted_count": deleted_count,
            "remaining_count": remaining_count,
            "keep_recent": keep_recent,
        }

    def get_stats(self) -> dict[str, object]:
        with self._lock:
            total_docs = self._conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            kind_rows = self._conn.execute(
                "SELECT doc_kind, COUNT(*) AS cnt FROM documents GROUP BY doc_kind ORDER BY doc_kind"
            ).fetchall()
            cat_rows = self._conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM documents WHERE doc_kind = 'experience' GROUP BY category ORDER BY cnt DESC"
            ).fetchall()
            emb_rows = self._conn.execute(
                "SELECT provider, model_name, COUNT(*) AS cnt FROM embeddings GROUP BY provider, model_name"
            ).fetchall()
            chunk_emb_rows = self._conn.execute(
                """
                SELECT provider, model_name, chunk_strategy, COUNT(*) AS chunk_cnt, COUNT(DISTINCT doc_id) AS doc_cnt
                FROM chunk_embeddings
                GROUP BY provider, model_name, chunk_strategy
                """
            ).fetchall()
            broken_links = self._conn.execute(
                "SELECT COUNT(*) FROM links WHERE target_kind = 'internal' AND is_valid = 0"
            ).fetchone()[0]
            telemetry_count = self._conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone()[0]

            return {
                "total_documents": total_docs,
                "by_kind": {row["doc_kind"]: row["cnt"] for row in kind_rows},
                "experience_by_category": {row["category"]: row["cnt"] for row in cat_rows},
                "embeddings": [
                    {"provider": row["provider"], "model_name": row["model_name"], "count": row["cnt"]}
                    for row in emb_rows
                ],
                "chunk_embeddings": [
                    {
                        "provider": row["provider"],
                        "model_name": row["model_name"],
                        "chunk_strategy": row["chunk_strategy"],
                        "chunks": row["chunk_cnt"],
                        "documents": row["doc_cnt"],
                    }
                    for row in chunk_emb_rows
                ],
                "broken_internal_links": broken_links,
                "telemetry_events": telemetry_count,
            }

    def get_catalog_snapshot(self) -> CatalogSnapshot:
        """按连接复用目录。先读失效标记，跨进程并发提交最多导致下一次多读一次。"""
        with self._lock:
            revision = self._conn.execute(
                "SELECT value FROM index_meta WHERE key = 'catalog_revision'"
            ).fetchone()[0]
            if self._catalog_cache is None or self._catalog_cache[0] != revision:
                rows = self._conn.execute(
                    "SELECT doc_kind, rel_path, category, title FROM documents WHERE doc_kind != 'meta'"
                )
                self._catalog_cache = (revision, CatalogSnapshot.from_rows(rows))
            return self._catalog_cache[1]

    def get_metadata_overview(
        self, *, max_titles_per_category: int = MAX_CATEGORY_TITLES
    ) -> dict[str, dict[str, object]]:
        """按经验分类返回数量和有界标题样例。"""
        return {
            name: {"count": len(titles), "sample_titles": titles[:max(1, max_titles_per_category)]}
            for name, titles in self.get_catalog_snapshot().categories.items()
        }

    def get_template_overview(self, *, max_titles: int = MAX_TEMPLATE_TITLES) -> dict[str, object]:
        """从同一份目录快照生成模板概览。"""
        snapshot = self.get_catalog_snapshot()
        return {
            "count": len(snapshot.templates),
            "sample_titles": snapshot.templates[:max(1, max_titles)],
            "by_category": dict(snapshot.template_counts),
        }
