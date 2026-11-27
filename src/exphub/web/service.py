"""Pure synchronous service layer backing the ExpHub lightweight local Web dashboard."""

from __future__ import annotations

from dataclasses import asdict
import subprocess
import sys
from pathlib import Path
from typing import Any

from exphub.adapters import create_default_registry
from exphub.core.classification import find_stale_classifications, load_classification_manifest
from exphub.core.config import (
    ExpHubConfig,
    LintConfig,
    LintRuleOverride,
    default_config_path,
    detect_repository_layout,
    normalize_path,
    save_config,
)
from exphub.core.embedder import NoneEmbedder
from exphub.core.guidance import (
    GuidanceRule,
    collect_compiled_guidance,
    init_guidance_book,
    load_guidance_book,
    remove_guidance_rule,
    save_guidance_book,
    toggle_guidance_rule,
    upsert_guidance_rule,
)
from exphub.core.indexer import (
    apply_document_classifications,
    ensure_index_populated,
    reindex_repository,
)
from exphub.core.linter import resolve_rule_plan, run_lint
from exphub.core.parser import inspect_document_classification, is_navigation_file
from exphub.core.search import DEFAULT_SEARCH_KINDS, HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.core.telemetry import summarize_telemetry
from exphub.core.watcher import RepoWatcher, sync_repository_if_dirty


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
        start_watcher: bool = True,
    ) -> None:
        self.config = config
        self.store = store
        self.config_path = config_path or default_config_path()
        self.exphub_command = exphub_command
        # Sync both missing/empty index.db AND any offline edits/moves made while client was closed
        sync_repository_if_dirty(self.config, self.store, last_fingerprint=None)
        self.search_engine = HybridSearchEngine(config, store)
        self._watcher = RepoWatcher(
            get_config=lambda: self.config,
            run_cold_sync=self._run_watcher_cold_sync,
        )
        if start_watcher and self.config.watcher.enabled:
            self._watcher.start()

    def _run_watcher_cold_sync(self):
        if not self.config.repo_path.strip():
            return None
        return reindex_repository(
            self.config,
            self.store,
            embedder=NoneEmbedder(),
            force=False,
        )

    def get_watcher_status(self) -> dict[str, Any]:
        return self._watcher.get_status()

    def close(self) -> None:
        self._watcher.stop()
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
        repo_path_str = self.config.repo_path.strip()
        repo_exists = bool(repo_path_str and Path(repo_path_str).expanduser().is_dir())
        return {
            "repo_path": self.config.repo_path,
            "repo_exists": repo_exists,
            "db_path": str(self.store.db_path),
            "schema_profile": self.config.schema_profile,
            "lint_preset": self.config.lint.preset,
            "embedder_mode": self.config.embedder.mode,
            "embedder_loaded": self.search_engine.embedder.is_loaded,
            "unclassified_count": self.store.get_unclassified_count(),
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
        doc_kind: str | None = None,
    ) -> dict[str, Any]:
        cleaned_kind = (doc_kind or "").strip().lower()
        if cleaned_kind == "index":
            cleaned_kind = "meta"
        if all_kinds or cleaned_kind == "all":
            doc_kinds: tuple[str, ...] | None = None
        elif cleaned_kind in ("experience", "template", "meta", "unclassified"):
            doc_kinds = (cleaned_kind,)
        else:
            doc_kinds = DEFAULT_SEARCH_KINDS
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

    def reveal_file(self, doc_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        """Reveal a repository file in the OS file explorer with strict repo-containment checks."""
        if not self.config.repo_path.strip():
            raise ValueError("repo_path is not configured.")
        repo_root = self.config.resolved_repo_path()
        candidate = (repo_root / doc_id).resolve()
        if not candidate.is_relative_to(repo_root):
            raise ValueError("Access denied: target path escapes the configured repository.")
        if not candidate.exists():
            raise FileNotFoundError(f"File not found: {doc_id}")

        if not dry_run:
            if sys.platform == "win32":
                # Passing "/select," and the path as separate args ensures paths with spaces/CJK work cleanly.
                subprocess.Popen(["explorer.exe", "/select,", str(candidate)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(candidate)])
            else:
                subprocess.Popen(["xdg-open", str(candidate.parent)])

        return {
            "revealed": True,
            "doc_id": doc_id,
            "path": str(candidate),
            "parent": str(candidate.parent),
        }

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

    def get_config(self) -> dict[str, Any]:
        """Return current ExpHubConfig together with live runtime and vector-cache metadata."""
        embedder = self.search_engine.embedder
        cached_vectors = 0
        if embedder.is_enabled:
            cached_vectors = len(
                self.store.list_embeddings(embedder.provider, embedder.model_name, doc_kinds=None)
            )
        repo_path_str = self.config.repo_path.strip()
        repo_exists = bool(repo_path_str and Path(repo_path_str).expanduser().exists())
        return {
            "config_path": str(self.config_path),
            "guidance_path_resolved": str(self.config.resolved_guidance_path()),
            "repo_exists": repo_exists,
            "embedder_loaded": embedder.is_loaded,
            "embedder_provider": embedder.provider,
            "embedder_model": embedder.model_name,
            "cached_vectors": cached_vectors,
            "total_documents": int(self.store.get_stats().get("total_documents", 0)),
            "api_key_present": bool(self.config.embedder.api.resolve_api_key()),
            "config": self.config.model_dump(),
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist to config.toml, and hot-reload the search engine in place."""
        merged = self.config.model_dump()

        for scalar_key in ("repo_path", "db_path", "guidance_path", "schema_profile", "experience_root", "template_root"):
            if scalar_key in patch and patch[scalar_key] is not None:
                merged[scalar_key] = str(patch[scalar_key]).strip()

        for bool_key in ("experience_categories_enabled", "template_categories_enabled"):
            if bool_key in patch and patch[bool_key] is not None:
                merged[bool_key] = bool(patch[bool_key])

        for list_key in ("experience_dirs", "template_dirs", "meta_files", "ignored_dirs"):
            if list_key in patch and patch[list_key] is not None:
                raw_val = patch[list_key]
                if isinstance(raw_val, str):
                    items = [s.strip().replace("\\", "/").strip("/") or "." for s in raw_val.split(",") if s.strip()]
                    if list_key in ("meta_files", "ignored_dirs"):
                        items = [s.strip() for s in raw_val.split(",") if s.strip()]
                else:
                    items = [str(s).strip() for s in raw_val if str(s).strip()]
                if items or list_key in ("experience_dirs", "template_dirs", "meta_files"):
                    merged[list_key] = items

        if isinstance(patch.get("embedder"), dict):
            emb_patch = patch["embedder"]
            emb_cur = dict(merged["embedder"])
            if "mode" in emb_patch:
                emb_cur["mode"] = str(emb_patch["mode"]).strip()
            if "fallback_to_fts" in emb_patch:
                emb_cur["fallback_to_fts"] = bool(emb_patch["fallback_to_fts"])
            if isinstance(emb_patch.get("local"), dict):
                local_cur = dict(emb_cur["local"])
                for k in ("model_name", "cache_dir"):
                    if k in emb_patch["local"]:
                        v = emb_patch["local"][k]
                        local_cur[k] = (str(v).strip() or None) if k == "cache_dir" else str(v).strip()
                if "idle_ttl_seconds" in emb_patch["local"]:
                    local_cur["idle_ttl_seconds"] = int(emb_patch["local"]["idle_ttl_seconds"])
                emb_cur["local"] = local_cur
            if isinstance(emb_patch.get("api"), dict):
                api_cur = dict(emb_cur["api"])
                for k in ("base_url", "model", "api_key_env"):
                    if k in emb_patch["api"]:
                        api_cur[k] = str(emb_patch["api"][k]).strip()
                if "timeout_seconds" in emb_patch["api"]:
                    api_cur["timeout_seconds"] = float(emb_patch["api"]["timeout_seconds"])
                emb_cur["api"] = api_cur
            merged["embedder"] = emb_cur

        if isinstance(patch.get("lint"), dict):
            lint_patch = patch["lint"]
            lint_cur = dict(merged["lint"])
            if "preset" in lint_patch:
                lint_cur["preset"] = str(lint_patch["preset"]).strip()
            if isinstance(lint_patch.get("overrides"), dict):
                lint_cur["overrides"] = lint_patch["overrides"]
            merged["lint"] = lint_cur

        if isinstance(patch.get("watcher"), dict):
            w_patch = patch["watcher"]
            w_cur = dict(merged.get("watcher") or {})
            if "enabled" in w_patch:
                w_cur["enabled"] = bool(w_patch["enabled"])
            if "poll_interval_seconds" in w_patch:
                w_cur["poll_interval_seconds"] = float(w_patch["poll_interval_seconds"])
            if "debounce_seconds" in w_patch:
                w_cur["debounce_seconds"] = float(w_patch["debounce_seconds"])
            merged["watcher"] = w_cur

        prev_layout = (
            self.config.repo_path,
            self.config.clean_experience_root(),
            self.config.clean_template_root(),
            self.config.experience_categories_enabled,
            self.config.template_categories_enabled,
            tuple(self.config.experience_dirs),
            tuple(self.config.template_dirs),
            tuple(self.config.meta_files),
            self.config.schema_profile,
        )
        new_config = ExpHubConfig.model_validate(merged)
        save_config(new_config, self.config_path)

        old_engine = self.search_engine
        self.config = new_config
        if new_config.resolved_db_path() != self.store.db_path:
            old_engine.close()
            self.store.close()
            self.store = ExpHubStore(new_config.resolved_db_path())
        else:
            old_engine.close()
        self.search_engine = HybridSearchEngine(self.config, self.store)

        new_layout = (
            new_config.repo_path,
            new_config.clean_experience_root(),
            new_config.clean_template_root(),
            new_config.experience_categories_enabled,
            new_config.template_categories_enabled,
            tuple(new_config.experience_dirs),
            tuple(new_config.template_dirs),
            tuple(new_config.meta_files),
            new_config.schema_profile,
        )
        if new_layout != prev_layout and new_config.repo_path.strip():
            repo_root = new_config.resolved_repo_path()
            if repo_root.exists() and repo_root.is_dir():
                reindex_repository(new_config, self.store, embedder=NoneEmbedder())

        if self.config.watcher.enabled:
            if self._watcher.is_running:
                self._watcher.reset_baseline()
            else:
                self._watcher.start()
        else:
            self._watcher.stop()

        payload = self.get_config()
        payload["saved"] = True
        payload["needs_vector_reindex"] = (
            self.config.embedder.mode != "none"
            and payload["total_documents"] > 0
            and payload["cached_vectors"] < payload["total_documents"]
        )
        return payload

    def unload_embedder(self) -> dict[str, Any]:
        """Immediately release local ONNX weights from memory without changing config.toml."""
        unloaded = self.search_engine.embedder.unload()
        return {
            "unloaded": unloaded,
            "embedder_loaded": self.search_engine.embedder.is_loaded,
            "embedder_mode": self.config.embedder.mode,
        }

    def probe_repository(self, repo_path: str) -> dict[str, Any]:
        """Inspect a candidate local directory and suggest canonical roots or auxiliary dirs without saving."""
        resolved_repo = normalize_path(repo_path)
        if not resolved_repo.exists() or not resolved_repo.is_dir():
            raise ValueError(f"目标目录不存在或不是文件夹：{resolved_repo}")
        detected = detect_repository_layout(resolved_repo)
        subfolders = sorted(
            p.name for p in resolved_repo.iterdir() if p.is_dir() and not p.name.startswith(".")
        )
        return {
            "repo_path": str(resolved_repo),
            "subfolders": subfolders,
            "detected": {
                "schema_profile": detected.schema_profile,
                "lint_preset": detected.lint_preset,
                "experience_root": detected.experience_root,
                "template_root": detected.template_root,
                "experience_dirs": detected.experience_dirs,
                "template_dirs": detected.template_dirs,
                "meta_files": detected.meta_files,
                "reason": detected.reason,
            },
        }

    @staticmethod
    def _clean_optional_dirs(raw_dirs: list[str] | str | None) -> list[str] | None:
        if raw_dirs is None:
            return None
        if isinstance(raw_dirs, str):
            parts = [s.strip() for s in raw_dirs.split(",") if s.strip()]
        else:
            parts = [str(s).strip() for s in raw_dirs if str(s).strip()]
        if not parts:
            return []
        cleaned: list[str] = []
        for part in parts:
            norm = part.replace("\\", "/").strip("/")
            cleaned.append(norm or ".")
        return cleaned

    def onboard_repository(
        self,
        repo_path: str,
        *,
        embedder_mode: str = "none",
        experience_root: str | None = None,
        template_root: str | None = None,
        experience_dirs: list[str] | str | None = None,
        template_dirs: list[str] | str | None = None,
        experience_categories_enabled: bool | None = None,
        template_categories_enabled: bool | None = None,
        use_form_dirs: bool = False,
    ) -> dict[str, Any]:
        """Auto-detect (or apply explicit user-configured) layout, persist config.toml, and build initial index."""
        resolved_repo = normalize_path(repo_path)
        if not resolved_repo.exists() or not resolved_repo.is_dir():
            raise ValueError(f"目标目录不存在或不是文件夹：{resolved_repo}")

        detected = detect_repository_layout(resolved_repo)
        chosen_exp_dirs = self._clean_optional_dirs(experience_dirs)
        chosen_tpl_dirs = self._clean_optional_dirs(template_dirs)

        if use_form_dirs:
            effective_exp_root = (experience_root or "").strip()
            effective_tpl_root = (template_root or "").strip()
            effective_exp_dirs = [] if effective_exp_root else (chosen_exp_dirs or [])
            effective_tpl_dirs = [] if effective_tpl_root else (chosen_tpl_dirs or [])
        else:
            if experience_root is not None:
                effective_exp_root = experience_root.strip()
                effective_exp_dirs = [] if effective_exp_root else (chosen_exp_dirs or [])
            elif chosen_exp_dirs is not None:
                effective_exp_root = ""
                effective_exp_dirs = chosen_exp_dirs
            else:
                effective_exp_root = detected.experience_root
                effective_exp_dirs = detected.experience_dirs

            if template_root is not None:
                effective_tpl_root = template_root.strip()
                effective_tpl_dirs = [] if effective_tpl_root else (chosen_tpl_dirs or [])
            elif chosen_tpl_dirs is not None:
                effective_tpl_root = ""
                effective_tpl_dirs = chosen_tpl_dirs
            else:
                effective_tpl_root = detected.template_root
                effective_tpl_dirs = detected.template_dirs

        exp_cat_on = True if experience_categories_enabled is None else bool(experience_categories_enabled)
        tpl_cat_on = True if template_categories_enabled is None else bool(template_categories_enabled)

        embedder_cfg = self.config.embedder.model_copy(update={"mode": embedder_mode})
        new_config = ExpHubConfig.model_validate(
            {
                "repo_path": str(resolved_repo),
                "db_path": str(self.store.db_path),
                "guidance_path": "",
                "schema_profile": detected.schema_profile,
                "experience_root": effective_exp_root,
                "template_root": effective_tpl_root,
                "experience_categories_enabled": exp_cat_on,
                "template_categories_enabled": tpl_cat_on,
                "experience_dirs": effective_exp_dirs,
                "template_dirs": effective_tpl_dirs,
                "meta_files": detected.meta_files,
                "ignored_dirs": list(self.config.ignored_dirs),
                "embedder": embedder_cfg.model_dump(),
                "lint": LintConfig(preset=detected.lint_preset).model_dump(),
                "watcher": self.config.watcher.model_dump(),
            }
        )
        save_config(new_config, self.config_path)

        old_engine = self.search_engine
        self.config = new_config
        old_engine.close()
        self.search_engine = HybridSearchEngine(self.config, self.store)

        reindex_res = reindex_repository(
            self.config,
            self.store,
            embedder=self.search_engine.embedder,
            force=True,
        )
        self._watcher.reset_baseline()
        return {
            "initialized": True,
            "detected": {
                "schema_profile": detected.schema_profile,
                "lint_preset": detected.lint_preset,
                "experience_root": new_config.clean_experience_root(),
                "template_root": new_config.clean_template_root(),
                "experience_categories_enabled": new_config.effective_experience_categories_enabled(),
                "template_categories_enabled": new_config.effective_template_categories_enabled(),
                "experience_dirs": new_config.experience_dirs,
                "template_dirs": new_config.template_dirs,
                "meta_files": detected.meta_files,
                "reason": detected.reason,
            },
            "unclassified_count": self.store.get_unclassified_count(),
            "reindex": asdict(reindex_res),
            "config": self.get_config(),
        }

    def update_lint_config(
        self,
        *,
        preset: str | None = None,
        rule_id: str | None = None,
        enabled: bool | None = None,
        severity: str | None = None,
    ) -> dict[str, Any]:
        """Update lint preset or toggle/re-grade an individual lint rule and persist to config.toml."""
        lint_cfg = self.config.lint.model_copy(deep=True)
        if preset is not None:
            lint_cfg = lint_cfg.model_copy(update={"preset": preset})

        if rule_id:
            matched_custom = False
            updated_custom = []
            for cr in lint_cfg.custom_rules:
                if cr.id == rule_id:
                    matched_custom = True
                    updates: dict[str, Any] = {}
                    if enabled is not None:
                        updates["enabled"] = bool(enabled)
                    if severity is not None:
                        updates["severity"] = severity
                    updated_custom.append(cr.model_copy(update=updates))
                else:
                    updated_custom.append(cr)
            if matched_custom:
                lint_cfg = lint_cfg.model_copy(update={"custom_rules": updated_custom})
            else:
                overrides = dict(lint_cfg.overrides)
                current = overrides.get(rule_id) or LintRuleOverride()
                updates = {}
                if enabled is not None:
                    updates["enabled"] = bool(enabled)
                if severity is not None:
                    updates["severity"] = severity
                overrides[rule_id] = current.model_copy(update=updates)
                lint_cfg = lint_cfg.model_copy(update={"overrides": overrides})

        new_config = ExpHubConfig.model_validate(
            {**self.config.model_dump(), "lint": lint_cfg.model_dump()}
        )
        save_config(new_config, self.config_path)
        self.config = new_config
        return {
            "saved": True,
            "rules": self.get_rules(),
            "lint": self.get_lint(reindex_first=False),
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
                    edge_kind = (
                        "hierarchy"
                        if (src_doc.doc_kind == "meta" and is_navigation_file(src_doc.rel_path))
                        else "cross_ref"
                    )
                    edges.append({"source": pair[0], "target": pair[1], "kind": edge_kind})
                    out_deg[pair[0]] += 1
                    in_deg[pair[1]] += 1

        def _compute_tier(doc_kind: str, rel_path: str) -> int:
            if doc_kind == "meta":
                return 1 if ("/" in rel_path and is_navigation_file(rel_path)) else 0
            if doc_kind == "experience":
                return 2
            if doc_kind == "template":
                return 3
            return 4  # unclassified

        # Display exact filenames for all graph nodes; fall back to full relative path on collisions
        name_counts: dict[str, int] = {}
        for doc in docs:
            base = doc.rel_path.rsplit("/", 1)[-1].lower()
            name_counts[base] = name_counts.get(base, 0) + 1

        def _node_label(rel_path: str) -> str:
            base = rel_path.rsplit("/", 1)[-1]
            return rel_path if name_counts.get(base.lower(), 0) > 1 else base

        nodes = [
            {
                "id": doc.doc_id,
                "label": _node_label(doc.rel_path),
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

        return {
            "nodes": nodes,
            "edges": edges,
            "experience_categories_enabled": self.config.effective_experience_categories_enabled(),
            "template_categories_enabled": self.config.effective_template_categories_enabled(),
        }

    def get_classifications(self) -> dict[str, Any]:
        """Return all indexed documents with effective classification, source, and stale manifest entries."""
        docs = self.store.list_documents()
        repo_path_str = self.config.repo_path.strip()
        repo_exists = bool(repo_path_str and Path(repo_path_str).expanduser().is_dir())
        overrides = load_classification_manifest(self.config.resolved_repo_path()) if repo_exists else {}
        stale = find_stale_classifications(overrides, (d.rel_path for d in docs))

        counts_by_kind = {"experience": 0, "template": 0, "meta": 0, "unclassified": 0}
        counts_by_source = {
            "canonical_root": 0,
            "frontmatter": 0,
            "manifest": 0,
            "convention": 0,
            "unclassified": 0,
        }
        items: list[dict[str, Any]] = []

        for doc in docs:
            _, _, source, fm_kind = inspect_document_classification(
                doc.rel_path,
                self.config,
                doc.content,
                overrides,
            )
            override = overrides.get(doc.rel_path)
            counts_by_kind[doc.doc_kind] = counts_by_kind.get(doc.doc_kind, 0) + 1
            counts_by_source[source] = counts_by_source.get(source, 0) + 1
            items.append(
                {
                    "doc_id": doc.doc_id,
                    "rel_path": doc.rel_path,
                    "title": doc.title,
                    "doc_kind": doc.doc_kind,
                    "category": doc.category,
                    "classification_source": source,
                    "locked_by_root": source == "canonical_root",
                    "frontmatter_kind": fm_kind,
                    "has_manifest_override": override is not None,
                    "manifest_note": override.note if override is not None else "",
                    "summary": doc.summary[:160],
                }
            )

        # Sort unclassified first for immediate triage, then alphabetically by path
        items.sort(key=lambda it: (0 if it["doc_kind"] == "unclassified" else 1, it["rel_path"]))

        return {
            "repo_path": self.config.repo_path,
            "manifest_path": str(self.config.resolved_classification_path()) if repo_exists else "",
            "experience_root": self.config.clean_experience_root(),
            "template_root": self.config.clean_template_root(),
            "experience_categories_enabled": self.config.effective_experience_categories_enabled(),
            "template_categories_enabled": self.config.effective_template_categories_enabled(),
            "experience_dirs": list(self.config.experience_dirs),
            "template_dirs": list(self.config.template_dirs),
            "meta_files": list(self.config.meta_files),
            "total_documents": len(docs),
            "counts_by_kind": counts_by_kind,
            "counts_by_source": counts_by_source,
            "documents": items,
            "stale_entries": [
                {
                    "doc_id": s.doc_id,
                    "kind": s.kind,
                    "category": s.category or "",
                    "note": s.note,
                }
                for s in stale
            ],
        }

    def update_classifications(
        self,
        *,
        items: list[dict[str, Any]] | None = None,
        remove_doc_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist classification updates to `.exphub/classification.toml` and flush into SQLite."""
        result = apply_document_classifications(
            self.config,
            self.store,
            items=items,
            remove_doc_ids=remove_doc_ids,
        )
        self._watcher.reset_baseline()
        result["classifications"] = self.get_classifications()
        return result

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
        self._watcher.reset_baseline()
        return asdict(res)

    def _guidance_feedback_map(self) -> dict[str, dict[str, int]]:
        with self.store._lock:
            rows = self.store._conn.execute(
                """
                SELECT doc_id, outcome, COUNT(*) AS cnt
                FROM telemetry_events
                WHERE event_type = 'feedback' AND doc_id IS NOT NULL AND outcome IS NOT NULL
                GROUP BY doc_id, outcome
                """
            ).fetchall()
        result: dict[str, dict[str, int]] = {}
        for row in rows:
            doc_id = str(row["doc_id"])
            result.setdefault(doc_id, {})[str(row["outcome"])] = int(row["cnt"])
        return result

    def get_guidance(self) -> dict[str, Any]:
        g_path = self.config.resolved_guidance_path()
        exists = g_path.exists()
        book = load_guidance_book(g_path)
        fb_map = self._guidance_feedback_map()
        rules_payload = []
        for rule in sorted(book.rules, key=lambda r: (r.priority, r.id)):
            d = rule.model_dump()
            d["feedback"] = fb_map.get(rule.id, {})
            rules_payload.append(d)
        return {
            "guidance_path": str(g_path),
            "exists": exists,
            "settings": book.settings.model_dump(),
            "rules": rules_payload,
        }

    def init_guidance(self, *, force: bool = False) -> dict[str, Any]:
        g_path = self.config.resolved_guidance_path()
        _, created = init_guidance_book(g_path, force=force)
        self._watcher.reset_baseline()
        payload = self.get_guidance()
        payload["created"] = created
        return payload

    def upsert_guidance(self, raw_rule: dict[str, Any]) -> dict[str, Any]:
        g_path = self.config.resolved_guidance_path()
        rule = GuidanceRule.model_validate(raw_rule)
        book = load_guidance_book(g_path)
        updated = upsert_guidance_rule(book, rule)
        save_guidance_book(updated, g_path)
        self._watcher.reset_baseline()
        return self.get_guidance()

    def toggle_guidance(
        self,
        *,
        rule_id: str | None = None,
        enabled: bool | None = None,
        include_builtin_workflow: bool | None = None,
    ) -> dict[str, Any]:
        g_path = self.config.resolved_guidance_path()
        book = load_guidance_book(g_path)
        if include_builtin_workflow is not None:
            book = book.model_copy(
                update={
                    "settings": book.settings.model_copy(
                        update={"include_builtin_workflow": bool(include_builtin_workflow)}
                    )
                }
            )
        if rule_id:
            book, _ = toggle_guidance_rule(book, rule_id, enabled=enabled)
        save_guidance_book(book, g_path)
        self._watcher.reset_baseline()
        return self.get_guidance()

    def delete_guidance(self, rule_id: str) -> dict[str, Any]:
        g_path = self.config.resolved_guidance_path()
        book = load_guidance_book(g_path)
        updated, removed = remove_guidance_rule(book, rule_id)
        if removed:
            save_guidance_book(updated, g_path)
            self._watcher.reset_baseline()
        payload = self.get_guidance()
        payload["removed"] = removed
        return payload

    def _resolve_sync_dir(self, adapter_name: str, project_dir: str | None, scope: str) -> Path:
        if scope == "user":
            if adapter_name == "codex":
                return (Path.home() / ".codex").resolve()
            if adapter_name == "antigravity":
                return (Path.home() / ".gemini" / "config").resolve()
            return Path.home().resolve()
        if project_dir and project_dir.strip():
            return normalize_path(project_dir.strip())
        return self.config.resolved_repo_path() if self.config.repo_path else Path.cwd()

    def get_sync_preview(
        self,
        *,
        project_dir: str | None = None,
        scope: str = "project",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Return ready-to-copy MCP configs and live compiled rule previews from guidance.toml."""
        registry = create_default_registry()
        g_path = self.config.resolved_guidance_path()
        book = load_guidance_book(g_path)
        guidance_items = collect_compiled_guidance(book, tags=tags)
        base_args = ["serve-mcp", "--config", str(self.config_path)]

        adapters_payload: list[dict[str, Any]] = []
        for name in registry.list_names():
            adapter = registry.get(name)
            target_dir = self._resolve_sync_dir(adapter.name, project_dir, scope)
            compiled = adapter.compile_rules(guidance_items, target_dir)
            adapters_payload.append(
                {
                    "name": adapter.name,
                    "target_dir": str(target_dir),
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
            "guidance_path": str(g_path),
            "guidance_exists": g_path.exists(),
            "repo_path": self.config.repo_path,
            "db_path": str(self.store.db_path),
            "schema_profile": self.config.schema_profile,
            "lint_preset": self.config.lint.preset,
            "embedder_mode": self.config.embedder.mode,
            "embedder_loaded": self.search_engine.embedder.is_loaded,
            "scope": scope,
            "active_guidance_count": len(guidance_items),
            "adapters": adapters_payload,
        }

    def apply_sync(
        self,
        *,
        harnesses: list[str] | None = None,
        project_dir: str | None = None,
        scope: str = "project",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Idempotently write compiled managed guidance blocks to disk for selected harnesses."""
        registry = create_default_registry()
        available = registry.list_names()
        selected = available if not harnesses or "all" in harnesses else [h for h in harnesses if h in available]
        if not selected:
            raise ValueError(f"No valid harness adapters selected. Available: {', '.join(available)}")

        book = load_guidance_book(self.config.resolved_guidance_path())
        guidance_items = collect_compiled_guidance(book, tags=tags)
        written: list[dict[str, str]] = []

        for name in selected:
            adapter = registry.get(name)
            target_dir = self._resolve_sync_dir(adapter.name, project_dir, scope)
            for gen in adapter.compile_rules(guidance_items, target_dir):
                gen.target_path.parent.mkdir(parents=True, exist_ok=True)
                gen.target_path.write_text(gen.content, encoding="utf-8")
                written.append(
                    {
                        "harness": adapter.name,
                        "target_path": str(gen.target_path),
                        "description": gen.description,
                    }
                )

        return {"applied": True, "scope": scope, "written_files": written}
