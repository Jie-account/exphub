"""No-op embedder for pure SQLite FTS5 keyword mode."""

from __future__ import annotations

from typing import Sequence

from exphub.core.embedder.base import Embedder, EmbedderError


class NoneEmbedder(Embedder):
    """Disabled embedder; keeps zero extra RAM and runs pure FTS5 search."""

    @property
    def provider(self) -> str:
        return "none"

    @property
    def model_name(self) -> str:
        return "none"

    @property
    def is_enabled(self) -> bool:
        return False

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbedderError("Embedder mode is 'none'; vector embedding is disabled.")
