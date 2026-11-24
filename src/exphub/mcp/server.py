"""MCPServer (MCP SDK v2) exposing progressive-disclosure experience retrieval tools."""

from __future__ import annotations

import atexit
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from exphub.core.config import ExpHubConfig, load_config
from exphub.core.embedder import Embedder, create_embedder
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore


class ExpHubRuntime:
    """Holds reusable SQLite store and lazy embedder across an MCP server session."""

    def __init__(
        self,
        config: ExpHubConfig,
        *,
        embedder: Embedder | None = None,
    ) -> None:
        self.config = config
        self.store = ExpHubStore(config.resolved_db_path())
        self.embedder = embedder or create_embedder(config.embedder)
        self.search_engine = HybridSearchEngine(config, self.store, embedder=self.embedder)

    def close(self) -> None:
        self.embedder.close()
        self.store.close()


def build_mcp_server(
    config: ExpHubConfig | None = None,
    *,
    config_path: Path | None = None,
    embedder: Embedder | None = None,
) -> tuple[MCPServer, ExpHubRuntime]:
    """Build and wire an MCPServer instance with ExpHub's progressive-disclosure tools."""
    resolved_config = config or load_config(config_path)
    runtime = ExpHubRuntime(resolved_config, embedder=embedder)

    mcp = MCPServer(
        name="exphub",
        instructions=(
            "ExpHub provides progressive-disclosure access to the user's local Git + Markdown "
            "experience repository. Always call `search_experiences` first to inspect lightweight "
            "summary cards, then call `get_experience_detail` only for entries you actually need."
        ),
    )

    @mcp.tool()
    def search_experiences(
        query: str,
        category: str | None = None,
        tags: list[str] | None = None,
        include_all_kinds: bool = False,
        top_k: int = 5,
        harness: str = "mcp",
    ) -> dict[str, Any]:
        """Search the local experience base and return progressive-disclosure summary cards.

        Use this first instead of reading README trees manually. Full document text is omitted
        to preserve context window; call `get_experience_detail` on selected entry IDs.
        """
        doc_kinds = None if include_all_kinds else ("experience",)
        response = runtime.search_engine.search(
            query,
            top_k=max(1, min(top_k, 20)),
            doc_kinds=doc_kinds,
            category=category,
            tags=tags,
            harness=harness,
        )
        return {
            "query": response.query,
            "mode_used": response.mode_used,
            "fallback_reason": response.fallback_reason,
            "latency_ms": response.latency_ms,
            "hits": [asdict(hit) for hit in response.hits],
        }

    @mcp.tool()
    def get_experience_detail(entry_id: str, harness: str = "mcp") -> dict[str, Any]:
        """Expand the full Markdown content of a specific experience entry by doc_id/rel_path."""
        doc = runtime.store.get_document(entry_id)
        if doc is None:
            return {"found": False, "entry_id": entry_id, "error": "Experience entry not found."}

        runtime.store.record_telemetry(
            harness=harness,
            event_type="detail_read",
            doc_id=doc.doc_id,
            outcome="found",
        )
        return {
            "found": True,
            "doc_id": doc.doc_id,
            "rel_path": doc.rel_path,
            "title": doc.title,
            "doc_kind": doc.doc_kind,
            "category": doc.category,
            "verification_status": doc.verification_status,
            "source_line": doc.source_line,
            "tags": doc.tags,
            "content": doc.content,
        }

    @mcp.tool()
    def record_feedback(
        entry_id: str,
        outcome: str,
        harness: str = "mcp",
        note: str = "",
    ) -> dict[str, Any]:
        """Record usage feedback for an experience/guidance item.

        Recommended outcomes: 'adopted', 'helpful', 'not_applicable', 'needs_revision', 'rule_ignored'.
        """
        runtime.store.record_telemetry(
            harness=harness,
            event_type="feedback",
            doc_id=entry_id,
            outcome=outcome,
            note=note or None,
        )
        return {"recorded": True, "entry_id": entry_id, "outcome": outcome, "harness": harness}

    @mcp.tool()
    def get_index_status() -> dict[str, Any]:
        """Inspect ExpHub index counts, embedder configuration, and local model load state."""
        stats = runtime.store.get_stats()
        return {
            "repo_path": runtime.config.repo_path,
            "db_path": str(runtime.store.db_path),
            "embedder_mode": runtime.embedder.provider,
            "embedder_model": runtime.embedder.model_name,
            "embedder_loaded": runtime.embedder.is_loaded,
            "stats": stats,
        }

    return mcp, runtime


def run_mcp_server(
    *,
    config_path: Path | None = None,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8765,
) -> None:
    """Run the ExpHub MCPServer over stdio or streamable-http."""
    mcp, runtime = build_mcp_server(config_path=config_path)
    atexit.register(runtime.close)
    try:
        if transport == "stdio":
            mcp.run(transport="stdio")
        else:
            mcp.run(transport=transport, host=host, port=port)  # type: ignore[arg-type]
    finally:
        runtime.close()
