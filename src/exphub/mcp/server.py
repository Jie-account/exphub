"""MCPServer (MCP SDK v2) exposing progressive-disclosure experience retrieval tools."""

from __future__ import annotations

import atexit
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from exphub.core.config import ExpHubConfig, load_config
from exphub.core.embedder import Embedder, create_embedder
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore


def resolve_default_harness(explicit: str | None = None) -> str:
    """Resolve the default harness name for telemetry attribution."""
    if explicit and explicit.strip():
        return explicit.strip()
    env_val = os.environ.get("EXPHUB_DEFAULT_HARNESS", "").strip()
    return env_val or "mcp"


def build_dynamic_instructions(
    store: ExpHubStore,
    *,
    max_titles_per_category: int = 6,
) -> str:
    """Build compact, metadata-aware MCP handshake instructions from SQLite.

    Injecting the live category catalog and representative titles lets agents
    recognize relevant troubleshooting, environment, workflow, and design topics
    proactively—before falling back to generic advice or web search—while keeping
    token footprint bounded even as the experience base grows.
    """
    overview = store.get_metadata_overview(max_titles_per_category=max_titles_per_category)
    total_experiences = sum(int(info["count"]) for info in overview.values())

    lines = [
        "ExpHub indexes the user's verified personal experience base (Git + Markdown).",
        "PROACTIVE USAGE RULE: Before giving generic troubleshooting advice, running web searches, "
        "or designing workflows/architecture in any domain covered below, ALWAYS call "
        "`search_experiences` first to check for the user's verified local fixes and conventions.",
        "PROGRESSIVE DISCLOSURE: Start with `search_experiences` (summary cards only), call "
        "`get_experience_detail` ONLY for genuinely relevant entries, and call `record_feedback` "
        "when an entry is adopted or found outdated.",
    ]

    if total_experiences == 0:
        lines.append("Current experience index: empty (ask the user to run `exphub reindex`).")
    else:
        lines.append(f"Current personal experience metadata ({total_experiences} entries):")
        for category, info in overview.items():
            count = int(info["count"])
            sample_titles = list(info["sample_titles"])  # type: ignore[arg-type]
            suffix = " ..." if count > len(sample_titles) else ""
            joined = " | ".join(sample_titles)
            lines.append(f"- {category} ({count}): {joined}{suffix}")

    return "\n".join(lines)


class ExpHubRuntime:
    """Holds reusable SQLite store and lazy embedder across an MCP server session."""

    def __init__(
        self,
        config: ExpHubConfig,
        *,
        embedder: Embedder | None = None,
        default_harness: str | None = None,
    ) -> None:
        self.config = config
        self.default_harness = resolve_default_harness(default_harness)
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
    default_harness: str | None = None,
) -> tuple[MCPServer, ExpHubRuntime]:
    """Build and wire an MCPServer instance with metadata-aware instructions and tools."""
    resolved_config = config or load_config(config_path)
    runtime = ExpHubRuntime(
        resolved_config,
        embedder=embedder,
        default_harness=default_harness,
    )
    dynamic_instructions = build_dynamic_instructions(runtime.store)

    mcp = MCPServer(
        name="exphub",
        instructions=dynamic_instructions,
    )

    @mcp.tool()
    def search_experiences(
        query: str,
        category: str | None = None,
        tags: list[str] | None = None,
        include_all_kinds: bool = False,
        top_k: int = 5,
        harness: str | None = None,
    ) -> dict[str, Any]:
        """Proactively search the user's verified local experience base and return summary cards.

        Call this FIRST whenever troubleshooting OS/build/environment errors, checking workflow
        or documentation conventions, verifying experiments, or making design trade-offs—before
        giving generic advice or searching the web. Full Markdown bodies are omitted to save
        context; call `get_experience_detail` ONLY on entries whose summary matches the task.
        """
        doc_kinds = None if include_all_kinds else ("experience",)
        effective_harness = (harness or "").strip() or runtime.default_harness
        response = runtime.search_engine.search(
            query,
            top_k=max(1, min(top_k, 20)),
            doc_kinds=doc_kinds,
            category=category,
            tags=tags,
            harness=effective_harness,
        )
        return {
            "query": response.query,
            "mode_used": response.mode_used,
            "fallback_reason": response.fallback_reason,
            "latency_ms": response.latency_ms,
            "hits": [asdict(hit) for hit in response.hits],
        }

    @mcp.tool()
    def get_experience_detail(entry_id: str, harness: str | None = None) -> dict[str, Any]:
        """Expand the full Markdown content of a specific experience entry by doc_id/rel_path."""
        doc = runtime.store.get_document(entry_id)
        if doc is None:
            return {"found": False, "entry_id": entry_id, "error": "Experience entry not found."}

        effective_harness = (harness or "").strip() or runtime.default_harness
        runtime.store.record_telemetry(
            harness=effective_harness,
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
        harness: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Record usage feedback for an experience/guidance item.

        Recommended outcomes: 'adopted', 'helpful', 'not_applicable', 'needs_revision', 'rule_ignored'.
        """
        effective_harness = (harness or "").strip() or runtime.default_harness
        runtime.store.record_telemetry(
            harness=effective_harness,
            event_type="feedback",
            doc_id=entry_id,
            outcome=outcome,
            note=note or None,
        )
        return {
            "recorded": True,
            "entry_id": entry_id,
            "outcome": outcome,
            "harness": effective_harness,
        }

    @mcp.tool()
    def get_index_status() -> dict[str, Any]:
        """Inspect ExpHub index counts, metadata categories, embedder state, and default harness."""
        stats = runtime.store.get_stats()
        return {
            "repo_path": runtime.config.repo_path,
            "db_path": str(runtime.store.db_path),
            "default_harness": runtime.default_harness,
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
    default_harness: str | None = None,
) -> None:
    """Run the ExpHub MCPServer over stdio or streamable-http."""
    mcp, runtime = build_mcp_server(
        config_path=config_path,
        default_harness=default_harness,
    )
    atexit.register(runtime.close)
    try:
        if transport == "stdio":
            mcp.run(transport="stdio")
        else:
            mcp.run(transport=transport, host=host, port=port)  # type: ignore[arg-type]
    finally:
        runtime.close()
