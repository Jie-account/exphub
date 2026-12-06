"""Local ONNX embedder with lazy loading and idle TTL memory reclamation."""

from __future__ import annotations

import gc
import threading
import time
from typing import Any, Callable, Sequence

from exphub.core.config import LocalEmbedderConfig
from exphub.core.embedder.base import Embedder, EmbedderError


def _default_fastembed_factory(config: LocalEmbedderConfig) -> Any:
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise EmbedderError(
            "Local embedder requires optional dependency `fastembed`. "
            "Install it via `uv sync --extra local`."
        ) from exc

    kwargs: dict[str, Any] = {"model_name": config.model_name}
    if config.cache_dir:
        kwargs["cache_dir"] = config.cache_dir
    return TextEmbedding(**kwargs)


class LocalOnnxEmbedder(Embedder):
    """CPU-friendly local ONNX embedder with lazy load & automatic idle unloading.

    Design goals:
    - Cold paths (lint, sync, detail read, UI stats) never instantiate the model.
    - Hot paths (reindex changes, semantic search) load the model lazily on demand.
    - After `idle_ttl_seconds` of inactivity, the model reference is dropped and
      `gc.collect()` is triggered to reclaim RAM (~200-400 MB for small ONNX models).
    """

    def __init__(
        self,
        config: LocalEmbedderConfig,
        *,
        model_factory: Callable[[LocalEmbedderConfig], Any] | None = None,
    ) -> None:
        self._config = config
        self._model_factory = model_factory or _default_fastembed_factory
        self._lock = threading.RLock()
        self._model: Any | None = None
        self._timer: threading.Timer | None = None
        self._last_used_at: float | None = None
        self._load_count: int = 0
        self._unload_count: int = 0
        # 供下游检索缓存订阅模型卸载事件，实现闲置释放时同步清空内存矩阵
        self._unload_listeners: list[Callable[[], None]] = []

    def register_unload_listener(self, callback: Callable[[], None]) -> None:
        """注册模型卸载回调（幂等去重）。"""
        with self._lock:
            if callback not in self._unload_listeners:
                self._unload_listeners.append(callback)

    def unregister_unload_listener(self, callback: Callable[[], None]) -> None:
        """注销已注册的模型卸载回调。"""
        with self._lock:
            self._unload_listeners = [cb for cb in self._unload_listeners if cb != callback]

    @property
    def provider(self) -> str:
        return "local"

    @property
    def model_name(self) -> str:
        return self._config.model_name

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._model is not None

    @property
    def load_count(self) -> int:
        with self._lock:
            return self._load_count

    @property
    def unload_count(self) -> int:
        with self._lock:
            return self._unload_count

    @property
    def last_used_at(self) -> float | None:
        with self._lock:
            return self._last_used_at

    def _cancel_timer_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule_idle_unload_locked(self) -> None:
        self._cancel_timer_locked()
        ttl = float(self._config.idle_ttl_seconds)
        timer = threading.Timer(ttl, self._on_idle_timeout)
        timer.daemon = True
        timer.start()
        self._timer = timer

    def _on_idle_timeout(self) -> None:
        with self._lock:
            if self._model is None or self._last_used_at is None:
                return
            elapsed = time.monotonic() - self._last_used_at
            if elapsed + 1e-6 < float(self._config.idle_ttl_seconds):
                remaining = max(0.05, float(self._config.idle_ttl_seconds) - elapsed)
                timer = threading.Timer(remaining, self._on_idle_timeout)
                timer.daemon = True
                timer.start()
                self._timer = timer
                return
            self._unload_locked()

    def _ensure_loaded_locked(self) -> Any:
        if self._model is None:
            try:
                self._model = self._model_factory(self._config)
            except EmbedderError:
                raise
            except Exception as exc:
                raise EmbedderError(f"Failed to load local ONNX model '{self._config.model_name}': {exc}") from exc
            self._load_count += 1
        self._last_used_at = time.monotonic()
        self._schedule_idle_unload_locked()
        return self._model

    def _unload_locked(self) -> bool:
        self._cancel_timer_locked()
        if self._model is None:
            return False
        self._model = None
        self._unload_count += 1
        for callback in list(self._unload_listeners):
            try:
                callback()
            except Exception:
                pass
        gc.collect()
        return True

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        with self._lock:
            model = self._ensure_loaded_locked()
            try:
                raw_vectors = list(model.embed(list(texts)))
            except Exception as exc:
                raise EmbedderError(f"Local ONNX embedding inference failed: {exc}") from exc
            self._last_used_at = time.monotonic()
            self._schedule_idle_unload_locked()
            return [
                [float(x) for x in (vec.tolist() if hasattr(vec, "tolist") else vec)]
                for vec in raw_vectors
            ]

    def unload(self) -> bool:
        with self._lock:
            return self._unload_locked()
