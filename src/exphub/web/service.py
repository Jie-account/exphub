"""Pure synchronous service layer backing the ExpHub lightweight local Web dashboard."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from exphub.adapters import create_default_registry
from exphub.core.classification import find_stale_classifications, load_classification_manifest
from exphub.core.config import (
    INDEX_FIELDS,
    CustomLintRuleConfig,
    ExpHubConfig,
    LintConfig,
    LintRuleOverride,
    default_config_path,
    default_repo_config_path,
    detect_repository_layout,
    load_config,
    load_repo_config_raw,
    normalize_path,
    onboarding_ignore_rules,
    save_config,
    stored_ignore_rules,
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
from exphub.core.ignore import IGNORE_KEYS, walk_markdown
from exphub.core.indexer import (
    apply_document_classifications,
    reindex_repository,
)
from exphub.core.linter import list_removed_builtin_rules, resolve_rule_plan, run_lint
from exphub.core.linter.builtin_rules import default_builtin_rules
from exphub.core.parser import inspect_document_classification, is_navigation_file, read_markdown_text
from exphub.core.search import DEFAULT_SEARCH_KINDS, HybridSearchEngine
from exphub.core.store import ExpHubStore
from exphub.core.telemetry import summarize_telemetry
from exphub.core.templates import (
    get_builtin_entry_template,
    get_builtin_workflow_hint,
    render_entry_template,
    reset_custom_entry_template,
    reset_custom_workflow_hint,
    save_custom_entry_template,
    save_custom_workflow_hint,
)
from exphub.core.watcher import RepoWatcher, sync_repository_if_dirty


def _editor_etag(path: str, exists: bool, mode: str, content: str) -> str:
    """用同一份编辑快照标识目标和版本，两个文件各自独立检查。"""
    snapshot = json.dumps([Path(path).as_posix(), exists, mode, content], ensure_ascii=False)
    return '"' + hashlib.sha256(snapshot.encode("utf-8")).hexdigest() + '"'


def _ignore_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """兼容配置接口原有的逗号分隔目录名。路径数组保留文件名内的逗号。"""
    rules = {key: patch[key] for key in IGNORE_KEYS if key in patch}
    if isinstance(rules.get("ignored_dirs"), str):
        rules["ignored_dirs"] = [s.strip() for s in rules["ignored_dirs"].split(",") if s.strip()]
    return rules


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
        self._index_refresh_pending = False
        # Sync both missing/empty index.db AND any offline edits/moves made while client was closed
        sync_repository_if_dirty(self.config, self.store, last_fingerprint=None)
        self.search_engine = HybridSearchEngine(config, store)
        self._watcher = RepoWatcher(
            get_config=lambda: self.config,
            run_cold_sync=self._run_watcher_cold_sync,
            on_repo_config_change=self._reload_from_disk_config,
        )
        if start_watcher and self.config.watcher.enabled:
            self._watcher.start()

    def _reload_from_disk_config(self) -> None:
        if self.config_path.exists():
            self.config = load_config(self.config_path)
        else:
            # 通过内存配置直接启动时，本机配置文件可能尚未生成。
            raw = load_repo_config_raw(self.config.resolved_repo_path())
            self.config = ExpHubConfig.model_validate({
                **self.config.model_dump(exclude=set(IGNORE_KEYS)), **stored_ignore_rules(raw),
            })
        self.search_engine.close()
        self.search_engine = HybridSearchEngine(self.config, self.store)

    def _repo_config_status(self) -> tuple[bool, str]:
        repo_str = self.config.repo_path.strip()
        if not repo_str:
            return False, ""
        repo_root = self.config.resolved_repo_path()
        if not repo_root.exists() or not repo_root.is_dir():
            return False, ""
        cfg_file = default_repo_config_path(repo_root)
        return cfg_file.exists(), str(cfg_file)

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
        repo_cfg_active, repo_cfg_path = self._repo_config_status()
        return {
            "repo_path": self.config.repo_path,
            "repo_exists": repo_exists,
            "repo_config_active": repo_cfg_active,
            "repo_config_path": repo_cfg_path,
            "db_path": str(self.store.db_path),
            "embedder_mode": self.config.embedder.mode,
            "embedder_loaded": self.search_engine.embedder.is_loaded,
            "unclassified_count": self.store.get_unclassified_count(),
            "stats": stats,
            "lint_summary": {
                "passed": lint_report.passed,
                "active_rule_count": lint_report.active_rule_count,
                "total_rule_count": lint_report.total_rule_count,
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
        payload = asdict(doc)
        linked_docs = self.store.list_linked_documents(doc.doc_id)
        if linked_docs:
            payload["linked_documents"] = linked_docs
        return payload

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

    def open_config_folder(self, scope: str, *, dry_run: bool = False) -> dict[str, Any]:
        """Open the machine-level (`config.toml`) or project-level (`<repo>/.exphub/`) directory in OS explorer."""
        clean_scope = scope.strip().lower()
        if clean_scope == "machine":
            cfg_file = self.config_path.resolve()
            if cfg_file.exists():
                target = cfg_file
                select_file = True
                folder = cfg_file.parent
            elif cfg_file.parent.exists():
                target = cfg_file.parent
                select_file = False
                folder = cfg_file.parent
            else:
                raise FileNotFoundError(f"本机配置目录尚未创建：{cfg_file.parent}")
        elif clean_scope == "project":
            if not self.config.repo_path.strip():
                raise ValueError("尚未配置经验库目录 (repo_path)。")
            repo_root = self.config.resolved_repo_path()
            if not repo_root.exists() or not repo_root.is_dir():
                raise FileNotFoundError(f"经验库目录不存在：{repo_root}")
            repo_cfg = default_repo_config_path(repo_root)
            if repo_cfg.exists():
                target = repo_cfg
                select_file = True
                folder = repo_cfg.parent
            elif repo_cfg.parent.exists():
                target = repo_cfg.parent
                select_file = False
                folder = repo_cfg.parent
            else:
                target = repo_root
                select_file = False
                folder = repo_root
        elif clean_scope in ("entry_template", "workflow_hint"):
            if not self.config.repo_path.strip():
                raise ValueError("尚未配置经验库目录 (repo_path)。")
            repo_root = self.config.resolved_repo_path()
            if not repo_root.exists() or not repo_root.is_dir():
                raise FileNotFoundError(f"经验库目录不存在：{repo_root}")
            target_file = (
                self.config.resolved_entry_template_path()
                if clean_scope == "entry_template"
                else self.config.resolved_workflow_hint_path()
            )
            if target_file.exists():
                target = target_file
                select_file = True
                folder = target_file.parent
            elif target_file.parent.exists():
                target = target_file.parent
                select_file = False
                folder = target_file.parent
            else:
                target = repo_root
                select_file = False
                folder = repo_root
        else:
            raise ValueError(
                f"不支持的配置作用域：{scope!r}（仅支持 'machine'、'project'、'entry_template' 或 'workflow_hint'）。"
            )

        if not dry_run:
            if sys.platform == "win32":
                if select_file:
                    subprocess.Popen(["explorer.exe", "/select,", str(target)])
                else:
                    subprocess.Popen(["explorer.exe", str(folder)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(target)] if select_file else ["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])

        return {
            "opened": True,
            "scope": clean_scope,
            "path": str(target),
            "folder": str(folder),
            "selected_file": select_file,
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
            "active_rule_count": report.active_rule_count,
            "total_rule_count": report.total_rule_count,
            "total_documents_checked": report.total_documents_checked,
            "error_count": report.error_count,
            "warning_count": report.warning_count,
            "info_count": report.info_count,
            "latency_ms": report.latency_ms,
            "skipped_rules": report.skipped_rules,
            "findings": [asdict(f) for f in report.findings],
        }

    def get_rules(self) -> dict[str, Any]:
        from exphub.core.linter.engine import list_engine_rule_kinds

        specs, _ = resolve_rule_plan(self.config)
        repo_cfg_active, repo_cfg_path = self._repo_config_status()
        removed_builtin = list_removed_builtin_rules(self.config)
        return {
            "preset": self.config.lint.preset,
            "active_rule_count": sum(1 for s in specs if s.enabled),
            "total_rule_count": len(specs),
            "repo_config_active": repo_cfg_active,
            "repo_config_path": repo_cfg_path,
            "removed_builtin_rules": removed_builtin,
            "engine_kinds": list_engine_rule_kinds(self.config),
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
        repo_cfg_active, repo_cfg_path = self._repo_config_status()
        return {
            "config_path": str(self.config_path),
            "repo_config_active": repo_cfg_active,
            "repo_config_path": repo_cfg_path,
            "guidance_path_resolved": str(self.config.resolved_guidance_path()),
            "repo_exists": repo_exists,
            "embedder_loaded": embedder.is_loaded,
            "embedder_provider": embedder.provider,
            "embedder_model": embedder.model_name,
            "cached_vectors": cached_vectors,
            "total_documents": int(self.store.get_stats().get("total_documents", 0)),
            "api_key_present": bool(self.config.embedder.api.resolve_api_key()),
            "default_ignore_rules": ExpHubConfig().model_dump(include=set(IGNORE_KEYS)),
            "config": self.config.model_dump(),
        }

    def _check_ignore_base(self, patch: dict[str, Any]) -> None:
        """抽屉打开后若其他入口改过规则，避免用旧列表覆盖；已保存的重试除外。"""
        if "ignore_base" not in patch:
            return
        current = self.config.model_dump(include={"repo_path", *IGNORE_KEYS})
        if patch["ignore_base"] == current:
            return
        if self._index_refresh_pending and _ignore_patch(patch) == _ignore_patch(current):
            return
        raise ValueError("仓库或忽略规则已变更，请关闭窗口并重新打开「管理忽略规则」。")

    def preview_ignore(self, patch: dict[str, Any]) -> dict[str, Any]:
        """只读比较两种扫描范围，按现有分类优先级统计待分类数量。"""
        self._check_ignore_base(patch)
        current = self.config
        root = current.resolved_repo_path()
        if not root.is_dir():
            raise ValueError("请先接入有效的经验库目录。")
        candidate = ExpHubConfig.model_validate({**current.model_dump(), **_ignore_patch(patch)})
        before_mtimes = {
            path: entry.stat(follow_symlinks=False).st_mtime for path, entry in walk_markdown(root, current)
        }
        before = set(before_mtimes)
        after = {path for path, _ in walk_markdown(root, candidate)}
        overrides = load_classification_manifest(root)
        # 只复用未修改文档的分类。恢复、外部编辑和新增文件按当前正文预判。
        indexed = self.store.get_document_index_state()
        indexed_mtimes = self.store.get_document_mtimes()
        unclassified: set[str] = set()
        for path in before | after:
            if path in before and path in indexed and indexed_mtimes.get(path) == before_mtimes[path]:
                kind = indexed[path][1]
            else:
                kind, _, _, _ = inspect_document_classification(
                    path, current, read_markdown_text(root / path), overrides
                )
            if kind == "unclassified":
                unclassified.add(path)
        excluded = sorted(before - after)
        restored = sorted(after - before)
        return {
            "rules": candidate.model_dump(include=set(IGNORE_KEYS)),
            "excluded_count": len(excluded),
            "restored_count": len(restored),
            "excluded_paths": excluded,
            "restored_paths": restored,
            "document_count_before": len(before),
            "document_count_after": len(after),
            "unclassified_count_before": len(before & unclassified),
            "unclassified_count_after": len(after & unclassified),
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist to config.toml (and optional repo.toml), and hot-reload in place."""
        self._check_ignore_base(patch)
        merged = self.config.model_dump()

        for scalar_key in ("repo_path", "db_path", "guidance_path", "experience_root", "template_root"):
            if scalar_key in patch and patch[scalar_key] is not None:
                merged[scalar_key] = str(patch[scalar_key]).strip()

        for bool_key in ("experience_categories_enabled", "template_categories_enabled"):
            if bool_key in patch and patch[bool_key] is not None:
                merged[bool_key] = bool(patch[bool_key])

        # 切换仓库时继承目标仓库的规则，新仓库使用内置默认值。
        if merged["repo_path"] and (
            not self.config.repo_path or normalize_path(merged["repo_path"]) != self.config.resolved_repo_path()
        ):
            target_rules = load_repo_config_raw(normalize_path(merged["repo_path"]))
            for key in IGNORE_KEYS:
                merged.pop(key)
            merged.update(stored_ignore_rules(target_rules))
        merged.update(_ignore_patch(patch))

        for list_key in ("experience_dirs", "template_dirs", "meta_files"):
            if list_key in patch and patch[list_key] is not None:
                raw_val = patch[list_key]
                if isinstance(raw_val, str):
                    items = [s.strip().replace("\\", "/").strip("/") or "." for s in raw_val.split(",") if s.strip()]
                    if list_key == "meta_files":
                        items = [s.strip() for s in raw_val.split(",") if s.strip()]
                else:
                    items = [str(s).strip() for s in raw_val if str(s).strip()]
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

        new_config = ExpHubConfig.model_validate(merged)
        if any(k in patch for k in IGNORE_KEYS) and not new_config.resolved_repo_path().is_dir():
            raise ValueError("请先接入有效的经验库目录。")
        layout_changed = self.config.model_dump(include=INDEX_FIELDS) != new_config.model_dump(include=INDEX_FIELDS)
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

        if (layout_changed or self._index_refresh_pending) and new_config.repo_path.strip():
            repo_root = new_config.resolved_repo_path()
            if repo_root.is_dir():
                # 已落盘后若索引失败，再次提交相同规则也要重试。
                self._index_refresh_pending = True
                try:
                    reindex_repository(new_config, self.store, embedder=NoneEmbedder())
                except Exception as exc:
                    raise RuntimeError(f"配置已保存，索引刷新失败，请重试。{exc}") from exc
                self._index_refresh_pending = False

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
        """Inspect a candidate local directory and suggest canonical roots or load `.exphub/repo.toml`."""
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
            "has_repo_config": detected.has_repo_config,
            "detected": {
                "has_repo_config": detected.has_repo_config,
                "active_lint_rules": detected.active_lint_rules,
                "experience_root": detected.experience_root,
                "template_root": detected.template_root,
                "experience_categories_enabled": detected.experience_categories_enabled,
                "template_categories_enabled": detected.template_categories_enabled,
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
        watcher_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Connect a repository (auto-inheriting `<repo>/.exphub/repo.toml` if present) and build initial index."""
        resolved_repo = normalize_path(repo_path)
        if not resolved_repo.exists() or not resolved_repo.is_dir():
            raise ValueError(f"目标目录不存在或不是文件夹：{resolved_repo}")

        detected = detect_repository_layout(resolved_repo)
        existing_repo_raw = load_repo_config_raw(resolved_repo)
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

        exp_cat_on = (
            detected.experience_categories_enabled
            if experience_categories_enabled is None
            else bool(experience_categories_enabled)
        )
        tpl_cat_on = (
            detected.template_categories_enabled
            if template_categories_enabled is None
            else bool(template_categories_enabled)
        )

        # Preserve portable repo lint config when cloning a repo that already ships `.exphub/repo.toml`;
        # otherwise start clean with all built-in lint rules OFF (`preset="none"`).
        if existing_repo_raw is not None and isinstance(existing_repo_raw.get("lint"), dict):
            initial_lint = LintConfig.model_validate(existing_repo_raw["lint"])
        else:
            initial_lint = LintConfig()

        embedder_cfg = self.config.embedder.model_copy(update={"mode": embedder_mode})
        watcher_cfg = (
            self.config.watcher.model_copy(update={"enabled": bool(watcher_enabled)})
            if watcher_enabled is not None
            else self.config.watcher
        )
        new_config = ExpHubConfig.model_validate(
            {
                "repo_path": str(resolved_repo),
                "db_path": str(self.store.db_path),
                "guidance_path": "",
                "experience_root": effective_exp_root,
                "template_root": effective_tpl_root,
                "experience_categories_enabled": exp_cat_on,
                "template_categories_enabled": tpl_cat_on,
                "experience_dirs": effective_exp_dirs,
                "template_dirs": effective_tpl_dirs,
                "meta_files": detected.meta_files,
                **onboarding_ignore_rules(resolved_repo, existing_repo_raw, self.config_path),
                "embedder": embedder_cfg.model_dump(),
                "lint": initial_lint.model_dump(),
                "watcher": watcher_cfg.model_dump(),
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
        if self.config.watcher.enabled:
            if self._watcher.is_running:
                self._watcher.reset_baseline()
            else:
                self._watcher.start()
        else:
            self._watcher.stop()
        return {
            "initialized": True,
            "detected": {
                "has_repo_config": detected.has_repo_config,
                "active_lint_rules": detected.active_lint_rules,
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
        description: str | None = None,
        threshold: float | None = None,
    ) -> dict[str, Any]:
        """Toggle or edit an individual lint rule and persist directly to `<repo>/.exphub/repo.toml`."""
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
                    if description is not None:
                        updates["message"] = str(description).strip()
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
                if description is not None:
                    updates["description"] = str(description).strip() or None
                if threshold is not None:
                    updates["threshold"] = float(threshold)
                next_override = current.model_copy(update=updates)
                if (
                    lint_cfg.preset == "none"
                    and next_override.enabled is not True
                    and next_override.severity is None
                    and next_override.threshold is None
                    and next_override.description is None
                ):
                    overrides.pop(rule_id, None)
                else:
                    overrides[rule_id] = next_override
                lint_cfg = lint_cfg.model_copy(update={"overrides": overrides})

        new_config = ExpHubConfig.model_validate(
            {**self.config.model_dump(), "lint": lint_cfg.model_dump()}
        )
        save_config(new_config, self.config_path)
        self.config = new_config
        self._watcher.reset_baseline()
        return {
            "saved": True,
            "rules": self.get_rules(),
            "lint": self.get_lint(reindex_first=False),
        }

    def upsert_custom_lint_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create or update a declarative custom lint rule and persist to `<repo>/.exphub/repo.toml`."""
        rule_id = str(payload.get("id", "")).strip()
        if not rule_id:
            raise ValueError("检测项 ID 不能为空。")
        applies_raw = payload.get("applies_to")
        if isinstance(applies_raw, str):
            applies_to = [s.strip() for s in applies_raw.split(",") if s.strip()]
        elif isinstance(applies_raw, list):
            applies_to = [str(s).strip() for s in applies_raw if str(s).strip()]
        else:
            applies_to = ["experience"]

        custom = CustomLintRuleConfig.model_validate(
            {
                "id": rule_id,
                "severity": str(payload.get("severity", "warning")).strip() or "warning",
                "enabled": bool(payload.get("enabled", True)),
                "applies_to": applies_to or ["experience"],
                "kind": str(payload.get("kind", "forbidden_regex")).strip(),
                "pattern": str(payload.get("pattern", "")).strip(),
                "message": str(payload.get("message", "")).strip(),
            }
        )
        if not custom.pattern:
            raise ValueError("匹配模式 / 字段名 (pattern) 不能为空。")
        if not custom.message:
            raise ValueError("提示说明 (message) 不能为空。")

        lint_cfg = self.config.lint.model_copy(deep=True)
        existing_custom = list(lint_cfg.custom_rules)
        replaced = False
        for i, cr in enumerate(existing_custom):
            if cr.id == custom.id:
                existing_custom[i] = custom
                replaced = True
                break
        if not replaced:
            existing_custom.append(custom)

        lint_cfg = lint_cfg.model_copy(update={"custom_rules": existing_custom})
        new_config = ExpHubConfig.model_validate(
            {**self.config.model_dump(), "lint": lint_cfg.model_dump()}
        )
        save_config(new_config, self.config_path)
        self.config = new_config
        self._watcher.reset_baseline()
        return {
            "saved": True,
            "rules": self.get_rules(),
            "lint": self.get_lint(reindex_first=False),
        }

    def save_lint_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Unified create/edit endpoint for any lint rule (declarative or engine-backed) driven by `kind`."""
        from exphub.core.linter.builtin_rules import all_builtin_rules
        from exphub.core.linter.engine import DECLARATIVE_RULE_KINDS

        kind = str(payload.get("kind", "")).strip()
        if not kind:
            raise ValueError("请选择检查方式 (kind)。")

        severity = str(payload.get("severity", "warning")).strip() or "warning"
        desc = str(payload.get("description") if payload.get("description") is not None else payload.get("message", "")).strip()
        enabled_raw = payload.get("enabled")

        all_rules = all_builtin_rules()
        engine_by_kind = {r.rule_kind: r for r in all_rules if r.rule_kind not in DECLARATIVE_RULE_KINDS}
        builtin_by_id = {r.rule_id: r for r in all_rules}

        lint_cfg = self.config.lint.model_copy(deep=True)

        if kind in engine_by_kind:
            base_rule = engine_by_kind[kind]
            target_id = base_rule.rule_id
            removed = [r for r in lint_cfg.removed_rules if r != target_id]
            overrides = dict(lint_cfg.overrides)
            current = overrides.get(target_id) or LintRuleOverride()
            updates: dict[str, Any] = {
                "enabled": bool(enabled_raw) if enabled_raw is not None else (current.enabled if current.enabled is not None else True),
                "severity": severity,
                "description": desc if (desc and desc != base_rule.description) else None,
            }
            if base_rule.default_threshold is not None and payload.get("threshold") is not None:
                updates["threshold"] = float(payload["threshold"])
            overrides[target_id] = current.model_copy(update=updates)
            lint_cfg = lint_cfg.model_copy(update={"overrides": overrides, "removed_rules": removed})
            saved_id = target_id
        elif kind in DECLARATIVE_RULE_KINDS:
            rule_id = str(payload.get("id") or payload.get("rule_id") or "").strip()
            if not rule_id:
                raise ValueError("检测项 ID 不能为空。")
            pattern = str(payload.get("pattern", "")).strip()
            if not pattern:
                raise ValueError("匹配模式 / 字段名不能为空。")
            if not desc:
                raise ValueError("规则说明 / 违规提示不能为空。")

            applies_raw = payload.get("applies_to")
            if isinstance(applies_raw, str):
                applies_to = [s.strip() for s in applies_raw.split(",") if s.strip()]
            elif isinstance(applies_raw, list):
                applies_to = [str(s).strip() for s in applies_raw if str(s).strip()]
            else:
                applies_to = ["experience"]
            applies_to = applies_to or ["experience"]

            if rule_id in builtin_by_id and builtin_by_id[rule_id].rule_kind in DECLARATIVE_RULE_KINDS:
                base_rule = builtin_by_id[rule_id]
                removed = [r for r in lint_cfg.removed_rules if r != rule_id]
                overrides = dict(lint_cfg.overrides)
                current = overrides.get(rule_id) or LintRuleOverride()
                same_as_default = (
                    kind == base_rule.rule_kind
                    and pattern == base_rule.default_pattern
                    and applies_to == list(base_rule.default_applies_to)
                )
                updates = {
                    "enabled": bool(enabled_raw) if enabled_raw is not None else (current.enabled if current.enabled is not None else True),
                    "severity": severity,
                    "description": desc if desc != base_rule.description else None,
                    "kind": None if same_as_default else kind,
                    "pattern": None if same_as_default else pattern,
                    "applies_to": None if same_as_default else applies_to,
                }
                overrides[rule_id] = current.model_copy(update=updates)
                custom_remaining = [cr for cr in lint_cfg.custom_rules if cr.id != rule_id]
                lint_cfg = lint_cfg.model_copy(
                    update={"overrides": overrides, "removed_rules": removed, "custom_rules": custom_remaining}
                )
            else:
                custom = CustomLintRuleConfig.model_validate(
                    {
                        "id": rule_id,
                        "severity": severity,
                        "enabled": bool(enabled_raw) if enabled_raw is not None else True,
                        "applies_to": applies_to,
                        "kind": kind,
                        "pattern": pattern,
                        "message": desc,
                    }
                )
                existing_custom = list(lint_cfg.custom_rules)
                replaced = False
                for i, cr in enumerate(existing_custom):
                    if cr.id == custom.id:
                        existing_custom[i] = custom
                        replaced = True
                        break
                if not replaced:
                    existing_custom.append(custom)
                lint_cfg = lint_cfg.model_copy(update={"custom_rules": existing_custom})
            saved_id = rule_id
        else:
            raise ValueError(f"不支持的检查方式：{kind}")

        new_config = ExpHubConfig.model_validate(
            {**self.config.model_dump(), "lint": lint_cfg.model_dump()}
        )
        save_config(new_config, self.config_path)
        self.config = new_config
        self._watcher.reset_baseline()
        return {
            "saved": True,
            "rule_id": saved_id,
            "rules": self.get_rules(),
            "lint": self.get_lint(reindex_first=False),
        }

    def delete_lint_rule(self, rule_id: str) -> dict[str, Any]:
        """Delete a custom rule physically, or delete/hide a built-in rule from this repository."""
        clean_id = rule_id.strip()
        if not clean_id:
            raise ValueError("rule_id is required.")

        lint_cfg = self.config.lint.model_copy(deep=True)
        custom_remaining = [cr for cr in lint_cfg.custom_rules if cr.id != clean_id]
        if len(custom_remaining) < len(lint_cfg.custom_rules):
            lint_cfg = lint_cfg.model_copy(update={"custom_rules": custom_remaining})
        else:
            overrides = dict(lint_cfg.overrides)
            overrides.pop(clean_id, None)
            removed = list(lint_cfg.removed_rules)
            default_ids = {r.rule_id for r in default_builtin_rules()}
            if clean_id in default_ids and clean_id not in removed:
                removed.append(clean_id)
            lint_cfg = lint_cfg.model_copy(
                update={
                    "overrides": overrides,
                    "removed_rules": sorted(set(removed)),
                }
            )

        new_config = ExpHubConfig.model_validate(
            {**self.config.model_dump(), "lint": lint_cfg.model_dump()}
        )
        save_config(new_config, self.config_path)
        self.config = new_config
        self._watcher.reset_baseline()
        return {
            "deleted": True,
            "rule_id": clean_id,
            "rules": self.get_rules(),
            "lint": self.get_lint(reindex_first=False),
        }

    def restore_removed_lint_rules(self, *, rule_id: str | None = None) -> dict[str, Any]:
        """Restore one or all previously deleted built-in rules (restored in OFF state)."""
        lint_cfg = self.config.lint.model_copy(deep=True)
        if rule_id and rule_id.strip():
            target = rule_id.strip()
            removed = [r for r in lint_cfg.removed_rules if r != target]
        else:
            removed = []
        lint_cfg = lint_cfg.model_copy(update={"removed_rules": removed})
        new_config = ExpHubConfig.model_validate(
            {**self.config.model_dump(), "lint": lint_cfg.model_dump()}
        )
        save_config(new_config, self.config_path)
        self.config = new_config
        self._watcher.reset_baseline()
        return {
            "restored": True,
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
        stale = find_stale_classifications(
            overrides, (d.rel_path for d in docs), repo_root=self.config.resolved_repo_path()
        ) if overrides else []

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

    def prune_telemetry(self, keep_recent: int) -> dict[str, Any]:
        """手动清理调用记录，仅保留最近 keep_recent 条并返回最新总览快照。"""
        result = self.store.prune_telemetry(keep_recent)
        return {
            "pruned": True,
            **result,
            "overview": self.get_overview(),
        }

    def get_entry_template(self) -> dict[str, Any]:
        """读取当前生效的经验条目模板、维护指引、内置默认值及配套的 MCP 返回上下文。"""
        guidance = render_entry_template(self.config)
        payload = guidance.as_dict()
        repo_path_str = self.config.repo_path.strip()
        repo_exists = bool(repo_path_str and Path(repo_path_str).expanduser().is_dir())
        custom_file_exists = False
        custom_workflow_hint_exists = False
        if repo_exists:
            custom_file = self.config.resolved_entry_template_path()
            custom_file_exists = custom_file.exists() and custom_file.is_file()
            custom_wf_file = self.config.resolved_workflow_hint_path()
            custom_workflow_hint_exists = custom_wf_file.exists() and custom_wf_file.is_file()
        return {
            **payload,
            "mcp_payload": payload,
            "builtin_template_markdown": get_builtin_entry_template(),
            "builtin_workflow_hint": get_builtin_workflow_hint(self.config),
            "custom_workflow_hint": guidance.custom_workflow_hint,
            "custom_file_exists": custom_file_exists,
            "custom_workflow_hint_exists": custom_workflow_hint_exists,
            "template_etag": _editor_etag(
                guidance.custom_template_path, custom_file_exists, guidance.template_source, guidance.template_markdown
            ),
            "workflow_etag": _editor_etag(
                guidance.custom_workflow_hint_path, custom_workflow_hint_exists,
                guidance.workflow_hint_mode, guidance.custom_workflow_hint,
            ),
            "repo_exists": repo_exists,
            "repo_path": self.config.resolved_repo_path().as_posix() if repo_path_str else "",
        }

    def save_entry_template(self, template_markdown: str) -> dict[str, Any]:
        """将自定义经验条目模板保存至 `<repo>/.exphub/entry-template.md` 并重置监听基线。"""
        saved_path = save_custom_entry_template(self.config, template_markdown)
        self._watcher.reset_baseline()
        result = self.get_entry_template()
        result["saved"] = True
        result["saved_path"] = str(saved_path)
        return result

    def reset_entry_template(self) -> dict[str, Any]:
        """删除仓库自定义模板 `<repo>/.exphub/entry-template.md` 以恢复系统内置默认模板。"""
        target_path, removed = reset_custom_entry_template(self.config)
        if removed:
            self._watcher.reset_baseline()
        result = self.get_entry_template()
        result["reset"] = True
        result["removed"] = removed
        result["removed_path"] = str(target_path)
        return result

    def save_workflow_hint(self, workflow_hint: str, *, mode: str = "replace") -> dict[str, Any]:
        """将自定义维护指引保存至 `<repo>/.exphub/workflow-hint.md` 并重置监听基线。"""
        saved_path = save_custom_workflow_hint(self.config, workflow_hint, mode=mode)
        self._watcher.reset_baseline()
        result = self.get_entry_template()
        result["saved"] = True
        result["saved_path"] = str(saved_path)
        return result

    def reset_workflow_hint(self) -> dict[str, Any]:
        """删除仓库自定义维护指引 `<repo>/.exphub/workflow-hint.md` 以恢复内置默认指引。"""
        target_path, removed = reset_custom_workflow_hint(self.config)
        if removed:
            self._watcher.reset_baseline()
        result = self.get_entry_template()
        result["reset"] = True
        result["removed"] = removed
        result["removed_path"] = str(target_path)
        return result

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

        repo_cfg_active, repo_cfg_path = self._repo_config_status()
        return {
            "config_path": str(self.config_path),
            "repo_config_active": repo_cfg_active,
            "repo_config_path": repo_cfg_path,
            "guidance_path": str(g_path),
            "guidance_exists": g_path.exists(),
            "repo_path": self.config.repo_path,
            "db_path": str(self.store.db_path),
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
