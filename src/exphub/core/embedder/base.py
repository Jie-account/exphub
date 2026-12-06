"""Abstract Embedder interface for pluggable semantic search backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, Sequence


class EmbedderError(RuntimeError):
    """Raised when an embedding backend is unavailable or fails."""


class Embedder(ABC):
    """Unified interface for none / local ONNX / remote API embedding backends."""

    @property
    @abstractmethod
    def provider(self) -> str:
        """Short provider identifier: 'none', 'local', or 'api'."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Model name used for cache keying in SQLite."""

    @property
    def is_enabled(self) -> bool:
        return True

    @property
    def is_loaded(self) -> bool:
        return False

    @abstractmethod
    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch of document texts into float vectors."""

    def embed_query(self, query: str) -> list[float]:
        """Embed a single search query."""
        vectors = self.embed_texts([query])
        if not vectors:
            raise EmbedderError("Embedder returned empty vector for query.")
        return vectors[0]

    def register_unload_listener(self, callback: Callable[[], None]) -> None:
        """注册模型卸载回调（子类按需覆写，默认空实现以保持 SPI 向后兼容）。"""
        _ = callback

    def unregister_unload_listener(self, callback: Callable[[], None]) -> None:
        """注销模型卸载回调。"""
        _ = callback

    def unload(self) -> bool:
        """Release any in-memory model resources. Returns True if something was unloaded."""
        return False

    def close(self) -> None:
        """Clean up timers, HTTP clients, and in-memory resources."""
        self.unload()
