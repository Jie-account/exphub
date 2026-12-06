"""Zero-dependency repository change detection, on-demand sync, and debounced watcher.

Design goals:
- Pure standard library (`os.scandir` + `threading`): no extra runtime dependencies, resilient on Windows.
- Cold-path only: syncs metadata, FTS5, and link validity via `NoneEmbedder()` (0 MB ONNX load).
- Debounced background thread for the Desktop/Web UI; instant on-demand dirty check for MCP calls.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from exphub.core.classification import default_classification_path
from exphub.core.config import ExpHubConfig, default_repo_config_path
from exphub.core.embedder import NoneEmbedder
from exphub.core.indexer import ReindexResult, reindex_repository
from exphub.core.store import ExpHubStore


@dataclass(frozen=True)
class RepoFingerprint:
    """Lightweight stat-only snapshot of repository Markdown files and `.exphub` manifests."""

    md_files: dict[str, tuple[int, int]]
    classification_sig: tuple[int, int] | None
    guidance_sig: tuple[int, int] | None
    repo_config_sig: tuple[int, int] | None = None
    # 仓库自定义经验条目模板 (.exphub/entry-template.md) 与写入指引 (.exphub/workflow-hint.md) 的 mtime/size 指纹
    entry_template_sig: tuple[int, int] | None = None
    workflow_hint_sig: tuple[int, int] | None = None


def _stat_file(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def capture_repo_fingerprint(repo_root: Path, config: ExpHubConfig) -> RepoFingerprint:
    """Walk `repo_root` using `os.scandir` without reading file contents (~1-2 ms for 100s of files)."""
    ignored = set(config.ignored_dirs)
    resolved_root = repo_root.resolve()
    md_files: dict[str, tuple[int, int]] = {}

    def _walk(current_dir: Path, rel_prefix: str) -> None:
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name in ignored:
                                continue
                            next_prefix = f"{rel_prefix}/{name}" if rel_prefix else name
                            _walk(Path(entry.path), next_prefix)
                        elif entry.is_file(follow_symlinks=False) and name.lower().endswith(".md"):
                            st = entry.stat(follow_symlinks=False)
                            rel_path = f"{rel_prefix}/{name}" if rel_prefix else name
                            md_files[rel_path] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        # Skip transient editor swap/temp files mid-rename safely
                        continue
        except OSError:
            return

    if resolved_root.exists() and resolved_root.is_dir():
        _walk(resolved_root, "")

    cls_sig = _stat_file(default_classification_path(resolved_root))
    guidance_sig = _stat_file(config.resolved_guidance_path()) if config.repo_path.strip() else None
    repo_cfg_sig = _stat_file(default_repo_config_path(resolved_root))
    entry_tpl_sig = _stat_file(resolved_root / ".exphub" / "entry-template.md")
    workflow_hint_sig = _stat_file(resolved_root / ".exphub" / "workflow-hint.md")
    return RepoFingerprint(
        md_files=md_files,
        classification_sig=cls_sig,
        guidance_sig=guidance_sig,
        repo_config_sig=repo_cfg_sig,
        entry_template_sig=entry_tpl_sig,
        workflow_hint_sig=workflow_hint_sig,
    )


def _fingerprint_differs_from_store(fp: RepoFingerprint, store: ExpHubStore) -> bool:
    """Fast check comparing disk mtimes (and classification.toml) against SQLite."""
    db_mtimes = store.get_document_mtimes()
    if set(fp.md_files.keys()) != set(db_mtimes.keys()):
        return True
    for rel_path, (mtime_ns, _) in fp.md_files.items():
        disk_mtime = mtime_ns / 1_000_000_000.0
        if abs(disk_mtime - db_mtimes[rel_path]) > 1e-3:
            return True
    if fp.classification_sig is not None:
        try:
            db_mtime_ns = store.db_path.stat().st_mtime_ns
            if fp.classification_sig[0] > db_mtime_ns:
                return True
        except OSError:
            return True
    return False


def sync_repository_if_dirty(
    config: ExpHubConfig,
    store: ExpHubStore,
    *,
    last_fingerprint: RepoFingerprint | None = None,
) -> tuple[ReindexResult | None, RepoFingerprint | None]:
    """Perform a fast cold-path incremental sync only when `.md` files or classification manifest changed."""
    if not config.repo_path.strip():
        return None, None
    repo_root = config.resolved_repo_path()
    if not repo_root.exists() or not repo_root.is_dir():
        return None, None

    current = capture_repo_fingerprint(repo_root, config)
    if last_fingerprint is not None:
        is_dirty = (
            current.md_files != last_fingerprint.md_files
            or current.classification_sig != last_fingerprint.classification_sig
        )
    else:
        # Cold first check: compare disk against SQLite mtimes (also catches classification.toml if present)
        is_dirty = _fingerprint_differs_from_store(current, store)

    if not is_dirty:
        return None, current

    result = reindex_repository(config, store, embedder=NoneEmbedder(), force=False)
    return result, current


class RepoWatcher:
    """Single debounced background watcher thread for the Desktop/Web client."""

    def __init__(
        self,
        get_config: Callable[[], ExpHubConfig],
        run_cold_sync: Callable[[], ReindexResult | None],
        on_repo_config_change: Callable[[], None] | None = None,
    ) -> None:
        self._get_config = get_config
        self._run_cold_sync = run_cold_sync
        self._on_repo_config_change = on_repo_config_change
        self._state_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._baseline: RepoFingerprint | None = None
        self._pending_fp: RepoFingerprint | None = None
        self._pending_since: float = 0.0
        self._sync_revision: int = 0
        self._last_change: dict[str, Any] | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def reset_baseline(self) -> None:
        """Align baseline with current disk state so internal UI actions don't trigger external alerts."""
        cfg = self._get_config()
        fp: RepoFingerprint | None = None
        if cfg.repo_path.strip():
            repo_root = cfg.resolved_repo_path()
            if repo_root.exists() and repo_root.is_dir():
                fp = capture_repo_fingerprint(repo_root, cfg)
        with self._state_lock:
            self._baseline = fp
            self._pending_fp = None
            self._pending_since = 0.0

    def start(self) -> None:
        with self._state_lock:
            if self.is_running:
                return
            self.reset_baseline()
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="exphub-repo-watcher",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._state_lock:
            self._thread = None
            self._pending_fp = None

    def get_status(self) -> dict[str, Any]:
        cfg = self._get_config()
        with self._state_lock:
            return {
                "watcher_enabled": bool(cfg.watcher.enabled),
                "watcher_running": self.is_running,
                "sync_revision": self._sync_revision,
                "last_external_change": dict(self._last_change) if self._last_change else None,
            }

    def poll_once(self, *, now: float | None = None) -> bool:
        """Execute one poll/debounce tick (exposed for deterministic unit testing)."""
        cfg = self._get_config()
        if not cfg.watcher.enabled or not cfg.repo_path.strip():
            return False
        repo_root = cfg.resolved_repo_path()
        if not repo_root.exists() or not repo_root.is_dir():
            return False

        current = capture_repo_fingerprint(repo_root, cfg)
        now_ts = time.monotonic() if now is None else now

        with self._state_lock:
            if self._baseline is None:
                self._baseline = current
                return False

            if current == self._baseline:
                self._pending_fp = None
                return False

            if self._pending_fp != current:
                self._pending_fp = current
                self._pending_since = now_ts
                return False

            if now_ts - self._pending_since < cfg.watcher.debounce_seconds:
                return False

            prev_baseline = self._baseline
            self._baseline = current
            self._pending_fp = None

        md_or_cls_changed = (
            current.md_files != prev_baseline.md_files
            or current.classification_sig != prev_baseline.classification_sig
        )
        guidance_changed = current.guidance_sig != prev_baseline.guidance_sig
        repo_config_changed = current.repo_config_sig != prev_baseline.repo_config_sig
        entry_template_changed = current.entry_template_sig != prev_baseline.entry_template_sig
        workflow_hint_changed = current.workflow_hint_sig != prev_baseline.workflow_hint_sig

        added = 0
        updated = 0
        removed = 0
        if repo_config_changed and self._on_repo_config_change is not None:
            try:
                self._on_repo_config_change()
            except Exception:
                with self._state_lock:
                    self._baseline = prev_baseline
                return False

        if md_or_cls_changed or repo_config_changed:
            try:
                res = self._run_cold_sync()
                if res is not None:
                    added = res.added
                    updated = res.updated
                    removed = res.removed
            except Exception:
                # Never crash background watcher thread on transient FS/SQLite errors; retry next tick
                with self._state_lock:
                    self._baseline = prev_baseline
                return False

        if (
            added > 0
            or updated > 0
            or removed > 0
            or guidance_changed
            or repo_config_changed
            or entry_template_changed
            or workflow_hint_changed
        ):
            with self._state_lock:
                self._sync_revision += 1
                self._last_change = {
                    "revision": self._sync_revision,
                    "timestamp": datetime.now().strftime("%H:%M:%S"),
                    "added": added,
                    "updated": updated,
                    "removed": removed,
                    "guidance_changed": guidance_changed,
                    "repo_config_changed": repo_config_changed,
                    "entry_template_changed": entry_template_changed,
                    "workflow_hint_changed": workflow_hint_changed,
                }
            return True
        return False

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = self._get_config()
            interval = max(0.2, float(cfg.watcher.poll_interval_seconds))
            if self._stop_event.wait(timeout=interval):
                break
            self.poll_once()
