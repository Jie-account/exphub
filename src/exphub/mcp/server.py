"""MCPServer (MCP SDK v2) exposing progressive-disclosure retrieval, templates, and dynamic lint."""

from __future__ import annotations

import atexit
import inspect
import os
from collections.abc import Callable
from dataclasses import asdict
from functools import wraps
from pathlib import Path
from typing import Any, Literal

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from exphub import __version__
from exphub.core.catalog import MAX_CATEGORY_TITLES
from exphub.core.classification import find_stale_classifications, load_classification_manifest, normalize_doc_id
from exphub.core.config import INDEX_FIELDS, ExpHubConfig, default_config_path, default_repo_config_path, load_config
from exphub.core.draft import validate_draft as check_draft
from exphub.core.embedder import Embedder, create_embedder
from exphub.core.indexer import apply_document_classifications, reindex_repository
from exphub.core.linter import resolve_rule_plan, run_lint
from exphub.core.parser import extract_headings, inspect_document_classification
from exphub.core.search import DEFAULT_SEARCH_KINDS, HybridSearchEngine
from exphub.core.similarity import find_similar_experiences as compare_experiences
from exphub.core.store import ExpHubStore, normalize_harness
from exphub.core.templates import entry_template_as_dict
from exphub.core.watcher import RepoFingerprint, sync_repository_if_dirty
from exphub.core.workflow import maintenance_entry


def resolve_default_harness(explicit: str | None = None) -> str:
    """解析遥测默认归属端标识并规范化为小写。"""
    if explicit and explicit.strip():
        return normalize_harness(explicit, default="mcp")
    env_val = os.environ.get("EXPHUB_DEFAULT_HARNESS", "").strip()
    return normalize_harness(env_val, default="mcp")


def build_dynamic_instructions(
    store: ExpHubStore,
    *,
    max_titles_per_category: int = MAX_CATEGORY_TITLES,
) -> str:
    """Build compact, metadata-aware MCP handshake instructions from SQLite."""
    snapshot = store.get_catalog_snapshot()
    lines = [
        "ExpHub indexes the user's verified personal experience base and reusable templates (Git + Markdown).",
        "PROACTIVE USAGE RULE: Before giving generic troubleshooting advice, running web searches, "
        "creating project scaffolds/templates, or designing workflows/architecture in a relevant domain, "
        "ALWAYS call `search_experiences` first to check for the user's verified local fixes, conventions, and templates.",
        "PROGRESSIVE DISCLOSURE: Start with `search_experiences` (summary cards only), call "
        "`get_document_detail` ONLY for genuinely relevant entries/templates (and follow exact "
        "`doc_id` values in `linked_documents` when an entry references templates or related docs), "
        "and call `record_feedback` when an entry is adopted or found outdated.",
        "CURATION WORKFLOW: " + maintenance_entry(),
        "CATALOG SYNC: Pass the latest catalog_version known in your context to every ExpHub tool. "
        "If you have no valid catalog, omit catalog_version to receive a fresh copy. "
        "When catalog_changed=true, replace the previous catalog with the returned catalog and "
        "use the new catalog_version on subsequent calls. The catalog is a sample of available topics. "
        "Still search proactively for relevant tasks, including topics not shown here.",
        snapshot.format_instructions(max_titles_per_category),
    ]
    return "\n".join(lines)


class ExpHubRuntime:
    """Holds reusable SQLite store and lazy embedder across an MCP server session.

    When initialized from a `config.toml` file, automatically detects file mtime changes
    so edits made in the Desktop Client (e.g., switching `none` <-> `local` or toggling
    lint rules) take effect live on the next MCP tool call without restarting the harness.
    """

    def __init__(
        self,
        config: ExpHubConfig,
        *,
        config_path: Path | None = None,
        embedder: Embedder | None = None,
        default_harness: str | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path.expanduser().resolve() if config_path is not None else None
        self._config_mtime_sig: tuple[int | None, int | None] = self._read_config_mtime_sig()
        self._custom_embedder = embedder is not None
        self._layout_changed = False
        self._last_fingerprint: RepoFingerprint | None = None
        self.default_harness = resolve_default_harness(default_harness)
        self.store = ExpHubStore(config.resolved_db_path())
        # Sync both empty DB and any offline disk moves/edits before building handshake instructions
        _, self._last_fingerprint = sync_repository_if_dirty(config, self.store, last_fingerprint=None)
        self.embedder = embedder or create_embedder(config.embedder)
        self.search_engine = HybridSearchEngine(config, self.store, embedder=self.embedder)

    def _read_config_mtime_sig(self) -> tuple[int | None, int | None]:
        local_mtime: int | None = None
        repo_mtime: int | None = None
        if self.config_path is not None:
            try:
                local_mtime = self.config_path.stat().st_mtime_ns
            except OSError:
                local_mtime = None
        if self.config.repo_path.strip():
            try:
                repo_cfg = default_repo_config_path(self.config.resolved_repo_path())
                if repo_cfg.exists():
                    repo_mtime = repo_cfg.stat().st_mtime_ns
            except OSError:
                repo_mtime = None
        return (local_mtime, repo_mtime)

    def reload_if_changed(self) -> bool:
        """Hot-reload `config.toml` or `<repo>/.exphub/repo.toml` when either mtime changes (< 0.05 ms)."""
        if self.config_path is None:
            return False
        current_sig = self._read_config_mtime_sig()
        if current_sig == self._config_mtime_sig:
            return False
        try:
            new_config = load_config(self.config_path)
        except Exception:
            return False

        self._layout_changed |= self.config.model_dump(include=INDEX_FIELDS) != new_config.model_dump(include=INDEX_FIELDS)
        self.config = new_config
        self._config_mtime_sig = self._read_config_mtime_sig()
        self._last_fingerprint = None
        embedder_changed = (not self._custom_embedder) and (
            new_config.embedder.mode != self.embedder.provider
            or (new_config.embedder.mode == "local" and new_config.embedder.local.model_name != self.embedder.model_name)
            or (new_config.embedder.mode == "api" and new_config.embedder.api.model != self.embedder.model_name)
        )
        db_changed = new_config.resolved_db_path() != self.store.db_path

        if db_changed:
            self.store.close()
            self.store = ExpHubStore(new_config.resolved_db_path())
        if embedder_changed:
            self.embedder.close()
            self.embedder = create_embedder(new_config.embedder)

        self.search_engine.close()
        self.search_engine = HybridSearchEngine(self.config, self.store, embedder=self.embedder)
        return True

    def ensure_fresh(self) -> bool:
        """Fast on-demand disk check (~1-2 ms) refreshing metadata/FTS5/links without loading ONNX."""
        res, fp = sync_repository_if_dirty(
            self.config,
            self.store,
            last_fingerprint=self._last_fingerprint,
            layout_changed=self._layout_changed,
        )
        self._layout_changed = False
        self._last_fingerprint = fp
        return res is not None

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
    effective_cfg_path = (config_path or default_config_path()) if config is None else None
    resolved_config = config or load_config(config_path)
    runtime = ExpHubRuntime(
        resolved_config,
        config_path=effective_cfg_path,
        embedder=embedder,
        default_harness=default_harness,
    )

    async def refresh_instructions(ctx: ServerRequestContext, call_next: CallNext) -> HandlerResult:
        """长驻服务每次握手或发现时提供当前目录，保留 SDK 的协议协商结果。"""
        result = await call_next(ctx)
        if ctx.method in ("initialize", "server/discover") and isinstance(result, dict):
            runtime.reload_if_changed()
            runtime.ensure_fresh()
            result["instructions"] = build_dynamic_instructions(runtime.store)
        return result

    mcp = MCPServer(
        name="exphub",
        instructions=build_dynamic_instructions(runtime.store),
        middleware=[refresh_instructions],
    )

    def catalog_tool(*, annotations: ToolAnnotations, handles_refresh: bool = False):
        """统一注册同步工具，执行后比较目录版本。Lint 自行刷新以免二次扫描。"""
        def register(fn: Callable[..., dict[str, Any]]):
            @wraps(fn)
            def invoke(*args: Any, catalog_version: str | None = None, **kwargs: Any) -> dict[str, Any]:
                runtime.reload_if_changed()
                if not handles_refresh:
                    runtime.ensure_fresh()
                result = fn(*args, **kwargs)
                snapshot = runtime.store.get_catalog_snapshot()
                result.update(snapshot.tool_fields(catalog_version, include_catalog=kwargs.get("include_catalog", False)))
                return result

            # SDK 通过 inspect.signature 生成参数模型，同时保留原有注解和工具说明。
            signature = inspect.signature(fn, eval_str=True)
            version = inspect.Parameter(
                "catalog_version", inspect.Parameter.KEYWORD_ONLY, annotation=str | None, default=None
            )
            invoke.__signature__ = signature.replace(parameters=[*signature.parameters.values(), version])
            return mcp.tool(annotations=annotations)(invoke)

        return register

    _READ_ONLY_LOCAL = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    # 草稿工具默认本地执行，显式授权后可使用仓库配置的远程向量服务。
    _DRAFT_READ = _READ_ONLY_LOCAL.model_copy(update={"open_world_hint": True})
    _FEEDBACK_WRITE = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )
    _CLASSIFY_WRITE = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )

    @catalog_tool(annotations=_READ_ONLY_LOCAL)
    def search_experiences(
        query: str,
        category: str | None = None,
        tags: list[str] | None = None,
        doc_kinds: list[Literal["experience", "template", "meta", "unclassified"]] | None = None,
        include_all_kinds: bool = False,
        top_k: int = 5,
        harness: str | None = None,
    ) -> dict[str, Any]:
        """Proactively search the user's verified local experiences and reusable templates.

        Call this FIRST whenever troubleshooting OS/build/environment errors, creating project
        scaffolds/templates, checking workflow or documentation conventions, or making design
        trade-offs—before giving generic advice or searching the web. Defaults to searching
        `experience`, `template`, and `unclassified` docs (with curated experiences prioritized).
        Full Markdown bodies are omitted to save context; call `get_document_detail(doc_id=...)`
        ONLY on matching hits.
        """
        if include_all_kinds:
            resolved_kinds: tuple[str, ...] | None = None
        elif doc_kinds:
            resolved_kinds = tuple(doc_kinds)
        else:
            resolved_kinds = DEFAULT_SEARCH_KINDS
        effective_harness = normalize_harness(harness, default=runtime.default_harness)
        response = runtime.search_engine.search(
            query,
            top_k=max(1, min(top_k, 20)),
            doc_kinds=resolved_kinds,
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

    @catalog_tool(annotations=_READ_ONLY_LOCAL)
    def list_documents(
        doc_kind: Literal["experience", "template", "meta", "unclassified"] | None = None,
        category: str | None = None,
        include_outline: bool = True,
        limit: int = 50,
    ) -> dict[str, Any]:
        """List indexed repository documents without requiring a search query.

        Ideal for auditing unclassified documents (`doc_kind="unclassified"`) or listing all
        templates/meta docs. Returns compact summaries and H1/H2 outlines for progressive
        disclosure so you can propose classifications without reading every file in full.
        """
        overrides = (
            load_classification_manifest(runtime.config.resolved_repo_path())
            if runtime.config.repo_path.strip() and runtime.config.resolved_repo_path().exists()
            else {}
        )
        docs = runtime.store.list_documents(
            doc_kinds=(doc_kind,) if doc_kind else None,
            category=category,
        )
        bounded_limit = max(1, min(limit, 200))
        sliced = docs[:bounded_limit]
        items: list[dict[str, Any]] = []
        for doc in sliced:
            _, _, source, fm_kind = inspect_document_classification(
                doc.rel_path,
                runtime.config,
                doc.content,
                overrides,
            )
            entry: dict[str, Any] = {
                "doc_id": doc.doc_id,
                "rel_path": doc.rel_path,
                "title": doc.title,
                "doc_kind": doc.doc_kind,
                "classification_source": source,
                "frontmatter_kind": fm_kind,
                "category": doc.category,
                "summary": doc.summary[:240],
                "line_count": len(doc.content.splitlines()),
            }
            if include_outline:
                entry["headings"] = extract_headings(doc.content)
            items.append(entry)

        return {
            "total_matched": len(docs),
            "returned": len(items),
            "experience_root": runtime.config.clean_experience_root(),
            "template_root": runtime.config.clean_template_root(),
            "experience_categories_enabled": runtime.config.effective_experience_categories_enabled(),
            "template_categories_enabled": runtime.config.effective_template_categories_enabled(),
            "experience_dirs": list(runtime.config.experience_dirs),
            "template_dirs": list(runtime.config.template_dirs),
            "meta_files": list(runtime.config.meta_files),
            "documents": items,
        }

    @catalog_tool(annotations=_CLASSIFY_WRITE)
    def classify_documents(
        items: list[dict[str, Any]] | None = None,
        remove_doc_ids: list[str] | None = None,
        harness: str | None = None,
    ) -> dict[str, Any]:
        """Persist document kind assignments to `.exphub/classification.toml` and flush into SQLite.

        Each entry in `items` should contain:
        - `doc_id`: repository-relative POSIX path (e.g. `notes/docker.md`)
        - `kind`: one of `experience`, `template`, or `meta`
        - `note` (optional): concise rationale for the assignment

        Note: If `experience_root` (or `template_root`) is configured, documents inside it are
        locked to that kind (except README/index), and files outside it cannot be tagged as that
        kind—move them into the canonical root instead. Pass `remove_doc_ids` to remove overrides
        or prune stale paths. Always confirm proposed classifications with the user first.
        """
        effective_harness = normalize_harness(harness, default=runtime.default_harness)
        result = apply_document_classifications(
            runtime.config,
            runtime.store,
            items=items,
            remove_doc_ids=remove_doc_ids,
        )
        runtime._last_fingerprint = None
        runtime.store.record_telemetry(
            harness=effective_harness,
            event_type="classify",
            outcome=f"updated={result['updated_count']},removed={result['removed_count']}",
        )
        return result

    @catalog_tool(annotations=_READ_ONLY_LOCAL)
    def get_document_detail(
        doc_id: str,
        harness: str | None = None,
        include_backlinks: bool = False,
        include_content: bool = True,
        backlink_limit: int = 20,
    ) -> dict[str, Any]:
        """Expand the full Markdown content of any indexed document (experience, reusable template, or meta) by exact `doc_id`.

        Returns raw Markdown `content` plus structured `linked_documents` (when the document has valid
        internal Markdown links), providing exact `doc_id` values so you can fetch referenced templates
        or related experiences via follow-up `get_document_detail(doc_id=...)` calls without manual
        relative-path calculation. Set include_backlinks=True to see which documents reference this
        entry (1–100 sources). Set include_content=False to omit the Markdown body.
        """
        doc_id = normalize_doc_id(doc_id)
        doc = runtime.store.get_document(doc_id)
        if doc is None:
            return {"found": False, "doc_id": doc_id, "error": "Document not found."}

        effective_harness = normalize_harness(harness, default=runtime.default_harness)
        runtime.store.record_telemetry(
            harness=effective_harness,
            event_type="detail_read",
            doc_id=doc.doc_id,
            outcome="found",
        )
        payload: dict[str, Any] = {
            "found": True,
            "doc_id": doc.doc_id,
            "rel_path": doc.rel_path,
            "title": doc.title,
            "doc_kind": doc.doc_kind,
            "category": doc.category,
            "verification_status": doc.verification_status,
            "source_line": doc.source_line,
            "tags": doc.tags,
        }
        if include_content:
            payload["content"] = doc.content
        if include_backlinks:
            total, sources = runtime.store.list_backlinks(doc.doc_id, limit=max(1, min(backlink_limit, 100)))
            payload.update(backlinks=sources, backlink_count=total, backlinks_truncated=len(sources) < total)
        linked_docs = runtime.store.list_linked_documents(doc.doc_id)
        if linked_docs:
            payload["linked_documents"] = linked_docs
        return payload

    @catalog_tool(annotations=_READ_ONLY_LOCAL)
    def get_entry_template() -> dict[str, Any]:
        """Get the current maintenance workflow, Markdown template and active lint rules.

        Call before proposing an archive or maintaining this repository. Follow `workflow_hint`
        as returned. It already reflects the repository's chosen workflow mode.
        """
        return entry_template_as_dict(runtime.config)

    @catalog_tool(annotations=_DRAFT_READ)
    def find_similar_experiences(
        title: str | None = None,
        summary: str | None = None,
        content: str | None = None,
        exclude_doc_id: str | None = None,
        top_k: int = 5,
        allow_remote_embedding: bool = False,
    ) -> dict[str, Any]:
        """Compare a proposed title/summary or Markdown content with indexed experiences before archiving.

        Supply exclude_doc_id when revising an existing entry. Returns up to 20 candidates with
        exact, lexical, semantic and section evidence. No draft is saved. In API mode only enable
        allow_remote_embedding after explicit permission to send this draft to the configured provider.
        """
        return compare_experiences(
            runtime.config, runtime.store, runtime.embedder, title=title, summary=summary, content=content,
            exclude_doc_id=exclude_doc_id, top_k=top_k, allow_remote_embedding=allow_remote_embedding,
        )

    @catalog_tool(annotations=_DRAFT_READ)
    def validate_draft(
        target_path: str,
        content: str,
        operation: Literal["create", "update"] = "create",
        check_duplicates: bool = True,
        allow_remote_embedding: bool = False,
    ) -> dict[str, Any]:
        """Preview classification, links, active lint rules and similarity for Markdown without saving.

        Use a repository-relative target_path and the full proposed content. Use operation="update"
        to replace an existing document in memory. Remote embedding requires explicit user permission.
        After an approved edit, still run lint_experience_base on the saved repository.
        """
        return check_draft(
            runtime.config, runtime.store, runtime.embedder, target_path=target_path, content=content,
            operation=operation, check_duplicates=check_duplicates, allow_remote_embedding=allow_remote_embedding,
        )

    @catalog_tool(annotations=_READ_ONLY_LOCAL, handles_refresh=True)
    def lint_experience_base(
        target_path: str | None = None,
        reindex_first: bool = True,
        harness: str | None = None,
    ) -> dict[str, Any]:
        """Validate the experience repository against all user-enabled lint rules.

        Runs an incremental reindex by default so newly created/edited Markdown files are
        checked immediately. Returns structured errors, warnings, info notes, and skipped rules.
        """
        effective_harness = normalize_harness(harness, default=runtime.default_harness)
        if reindex_first and runtime.config.repo_path:
            reindex_repository(runtime.config, runtime.store, embedder=runtime.embedder)
        else:
            runtime.ensure_fresh()

        report = run_lint(runtime.config, runtime.store, target_path=target_path)
        runtime.store.record_telemetry(
            harness=effective_harness,
            event_type="lint",
            doc_id=target_path,
            outcome=(
                "disabled"
                if report.active_rule_count == 0
                else ("passed" if report.passed else f"errors={report.error_count}")
            ),
            latency_ms=report.latency_ms,
        )
        return report.as_dict()

    @catalog_tool(annotations=_FEEDBACK_WRITE)
    def record_feedback(
        entry_id: str,
        outcome: str,
        harness: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Record usage feedback for an experience/guidance item.

        Recommended outcomes: 'adopted', 'helpful', 'not_applicable', 'needs_revision', 'rule_ignored'.
        """
        effective_harness = normalize_harness(harness, default=runtime.default_harness)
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

    @catalog_tool(annotations=_READ_ONLY_LOCAL)
    def get_index_status(*, include_catalog: bool = False) -> dict[str, Any]:
        """Inspect index counts, embedder state and default harness.

        Set include_catalog=True to return the latest catalog even when catalog_version matches.
        """
        stats = runtime.store.get_stats()
        specs, _ = resolve_rule_plan(runtime.config)
        active_rules_cnt = sum(1 for s in specs if s.enabled)
        stale_count = 0
        repo_cfg_active = False
        repo_cfg_path = ""
        if runtime.config.repo_path.strip():
            repo_root = runtime.config.resolved_repo_path()
            if repo_root.exists():
                cfg_file = default_repo_config_path(repo_root)
                repo_cfg_active = cfg_file.exists()
                repo_cfg_path = str(cfg_file)
                overrides = load_classification_manifest(repo_root)
                if overrides:
                    existing = {d.rel_path for d in runtime.store.list_documents()}
                    stale_count = len(find_stale_classifications(overrides, existing, repo_root=repo_root))
        return {
            "server_version": __version__,
            "repo_path": runtime.config.repo_path,
            "repo_config_active": repo_cfg_active,
            "repo_config_path": repo_cfg_path,
            "db_path": str(runtime.store.db_path),
            "lint_preset": runtime.config.lint.preset,
            "active_lint_rules": active_rules_cnt,
            "total_lint_rules": len(specs),
            "experience_root": runtime.config.clean_experience_root(),
            "template_root": runtime.config.clean_template_root(),
            "experience_categories_enabled": runtime.config.effective_experience_categories_enabled(),
            "template_categories_enabled": runtime.config.effective_template_categories_enabled(),
            "default_harness": runtime.default_harness,
            "embedder_mode": runtime.embedder.provider,
            "embedder_model": runtime.embedder.model_name,
            "embedder_loaded": runtime.embedder.is_loaded,
            "unclassified_count": runtime.store.get_unclassified_count(),
            "stale_classification_count": stale_count,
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
