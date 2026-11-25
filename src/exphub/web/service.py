"""Pure synchronous service layer backing the ExpHub lightweight local Web dashboard."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from exphub.adapters import create_default_registry, default_exphub_guidance
from exphub.core.config import ExpHubConfig, default_config_path
from exphub.core.indexer import reindex_repository
from exphub.core.linter import resolve_rule_plan, run_lint
from exphub.core.search import HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.core.telemetry import summarize_telemetry


class DashboardService:
    """Cold-path friendly service powering the local Web dashboard & desktop client API.

    Note: Overview, lint, rules, document view, sync preview, and graph endpoints NEVER load
    local ONNX embedding weights; only live semantic search uses the lazy embedder.
    """

    def __init__(
        self,
        config: ExpHubConfig,
        store: ExpHubStore,
        *,
        config_path: Path | None = None,
        exphub_command: str = "exphub",
    ) -> None:
        self.config = config
        self.store = store
        self.config_path = config_path or default_config_path()
        self.exphub_command = exphub_command
        self.search_engine = HybridSearchEngine(config, store)

    def close(self) -> None:
        self.search_engine.close()

    def get_overview(
        self,
        *,
        days: int | None = None,
        harness: str | None = None,
    ) -> dict[str, Any]:
        stats = self.store.get_stats()
        telemetry = summarize_telemetry(self.store, days=days, harness=harness)
        lint_report = run_lint(self.config, self.store)
        return {
            "repo_path": self.config.repo_path,
            "db_path": str(self.store.db_path),
            "schema_profile": self.config.schema_profile,
            "lint_preset": self.config.lint.preset,
            "embedder_mode": self.config.embedder.mode,
            "embedder_loaded": self.search_engine.embedder.is_loaded,
            "stats": stats,
            "lint_summary": {
                "passed": lint_report.passed,
                "error_count": lint_report.error_count,
                "warning_count": lint_report.warning_count,
                "info_count": lint_report.info_count,
                "latency_ms": lint_report.latency_ms,
            },
            "telemetry": telemetry.to_dict(),
        }

    def search(
        self,
        query: str,
        *,
        top_k: int = 8,
        category: str | None = None,
        all_kinds: bool = False,
    ) -> dict[str, Any]:
        doc_kinds = None if all_kinds else ("experience",)
        resp = self.search_engine.search(
            query,
            top_k=max(1, min(top_k, 20)),
            doc_kinds=doc_kinds,
            category=category or None,
            harness="web",
        )
        return {
            "query": resp.query,
            "mode_used": resp.mode_used,
            "fallback_reason": resp.fallback_reason,
            "latency_ms": resp.latency_ms,
            "hits": [asdict(hit) for hit in resp.hits],
        }

    def get_document(self, entry_id: str) -> dict[str, Any] | None:
        doc = self.store.get_document(entry_id)
        if doc is None:
            return None
        return asdict(doc)

    def get_lint(self, *, reindex_first: bool = False) -> dict[str, Any]:
        reindex_info: dict[str, Any] | None = None
        if reindex_first and self.config.repo_path:
            res = reindex_repository(
                self.config,
                self.store,
                embedder=self.search_engine.embedder,
            )
            reindex_info = asdict(res)
        report = run_lint(self.config, self.store)
        return {
            "reindex": reindex_info,
            "passed": report.passed,
            "preset": report.preset,
            "total_documents_checked": report.total_documents_checked,
            "error_count": report.error_count,
            "warning_count": report.warning_count,
            "info_count": report.info_count,
            "latency_ms": report.latency_ms,
            "skipped_rules": report.skipped_rules,
            "findings": [asdict(f) for f in report.findings],
        }

    def get_rules(self) -> dict[str, Any]:
        specs, _ = resolve_rule_plan(self.config)
        return {
            "preset": self.config.lint.preset,
            "rules": [asdict(s) for s in specs],
        }

    def get_graph(self) -> dict[str, Any]:
        docs = self.store.list_documents()
        links = self.store.list_links()
        doc_map = {d.doc_id: d for d in docs}

        # Precompute interaction heat per doc for node emphasis
        telemetry = summarize_telemetry(self.store, top_n=len(docs) + 1)
        heat_map = {item.doc_id: item.total_interactions for item in telemetry.top_entries}

        edges: list[dict[str, Any]] = []
        seen_edges: set[tuple[str, str]] = set()
        in_deg: dict[str, int] = {d.doc_id: 0 for d in docs}
        out_deg: dict[str, int] = {d.doc_id: 0 for d in docs}

        for lnk in links:
            if (
                lnk.target_kind == "internal"
                and lnk.is_valid
                and lnk.resolved_rel_path
                and lnk.resolved_rel_path in doc_map
                and lnk.source_doc_id in doc_map
                and lnk.source_doc_id != lnk.resolved_rel_path
            ):
                pair = (lnk.source_doc_id, lnk.resolved_rel_path)
                if pair not in seen_edges:
                    seen_edges.add(pair)
                    src_doc = doc_map[pair[0]]
                    edge_kind = "hierarchy" if src_doc.doc_kind == "index" else "cross_ref"
                    edges.append({"source": pair[0], "target": pair[1], "kind": edge_kind})
                    out_deg[pair[0]] += 1
                    in_deg[pair[1]] += 1

        def _compute_tier(doc_kind: str, rel_path: str) -> int:
            if doc_kind == "meta":
                return 0
            if doc_kind == "index":
                return 0 if "/" not in rel_path else 1
            if doc_kind == "experience":
                return 2
            return 3  # template

        nodes = [
            {
                "id": doc.doc_id,
                "label": doc.title,
                "kind": doc.doc_kind,
                "tier": _compute_tier(doc.doc_kind, doc.rel_path),
                "category": doc.category,
                "status": doc.verification_status,
                "heat": heat_map.get(doc.doc_id, 0),
                "in_degree": in_deg.get(doc.doc_id, 0),
                "out_degree": out_deg.get(doc.doc_id, 0),
            }
            for doc in docs
        ]

        return {"nodes": nodes, "edges": edges}

    def submit_feedback(
        self,
        *,
        entry_id: str,
        outcome: str,
        note: str = "",
        harness: str = "web",
    ) -> dict[str, Any]:
        self.store.record_telemetry(
            harness=harness,
            event_type="feedback",
            doc_id=entry_id,
            outcome=outcome,
            note=note or None,
        )
        return {"recorded": True, "entry_id": entry_id, "outcome": outcome, "harness": harness}

    def reindex(self, *, force: bool = False) -> dict[str, Any]:
        res = reindex_repository(
            self.config,
            self.store,
            embedder=self.search_engine.embedder,
            force=force,
        )
        return asdict(res)

    def get_sync_preview(self) -> dict[str, Any]:
        """Return ready-to-copy MCP configs and compiled rule previews for all registered harnesses."""
        registry = create_default_registry()
        guidance = default_exphub_guidance()
        base_args = ["serve-mcp", "--config", str(self.config_path)]
        repo_dir = self.config.resolved_repo_path() if self.config.repo_path else Path.cwd()

        adapters_payload: list[dict[str, Any]] = []
        for name in registry.list_names():
            adapter = registry.get(name)
            compiled = adapter.compile_rules(guidance, repo_dir)
            adapters_payload.append(
                {
                    "name": adapter.name,
                    "mcp_config_text": adapter.format_mcp_config(self.exphub_command, base_args),
                    "compiled_files": [
                        {
                            "target_path": str(gen.target_path),
                            "description": gen.description,
                            "content": gen.content,
                        }
                        for gen in compiled
                    ],
                }
            )

        return {
            "config_path": str(self.config_path),
            "repo_path": self.config.repo_path,
            "db_path": str(self.store.db_path),
            "schema_profile": self.config.schema_profile,
            "lint_preset": self.config.lint.preset,
            "embedder_mode": self.config.embedder.mode,
            "embedder_loaded": self.search_engine.embedder.is_loaded,
            "adapters": adapters_payload,
        }
