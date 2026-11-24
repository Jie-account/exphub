"""Factory and exports for ExpHub embedders."""

from __future__ import annotations

from exphub.core.config import EmbedderConfig
from exphub.core.embedder.api_embedder import ApiEmbedder
from exphub.core.embedder.base import Embedder, EmbedderError
from exphub.core.embedder.local_embedder import LocalOnnxEmbedder
from exphub.core.embedder.none_embedder import NoneEmbedder

__all__ = [
    "ApiEmbedder",
    "Embedder",
    "EmbedderError",
    "LocalOnnxEmbedder",
    "NoneEmbedder",
    "create_embedder",
]


def create_embedder(config: EmbedderConfig) -> Embedder:
    """Instantiate the configured embedder without eagerly loading model weights."""
    if config.mode == "none":
        return NoneEmbedder()
    if config.mode == "local":
        return LocalOnnxEmbedder(config.local)
    if config.mode == "api":
        return ApiEmbedder(config.api)
    raise ValueError(f"Unsupported embedder mode: {config.mode}")
