"""OpenAI-compatible remote Embedding API backend."""

from __future__ import annotations

from typing import Sequence

import httpx

from exphub.core.config import ApiEmbedderConfig
from exphub.core.embedder.base import Embedder, EmbedderError


class ApiEmbedder(Embedder):
    """Remote embedding backend using any OpenAI-compatible `/embeddings` endpoint."""

    def __init__(self, config: ApiEmbedderConfig) -> None:
        self._config = config
        self._client: httpx.Client | None = None

    @property
    def provider(self) -> str:
        return "api"

    @property
    def model_name(self) -> str:
        return self._config.model

    @property
    def is_loaded(self) -> bool:
        return self._client is not None

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._config.timeout_seconds)
        return self._client

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []

        api_key = self._config.resolve_api_key()
        if not api_key:
            raise EmbedderError(
                f"Embedding API key missing. Set environment variable `{self._config.api_key_env}` "
                "or `OPENAI_API_KEY`."
            )

        url = self._config.base_url.rstrip("/") + "/embeddings"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._config.model,
            "input": list(texts),
        }

        try:
            response = self._get_client().post(url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            raise EmbedderError(f"Embedding API request failed ({url}): {exc}") from exc

        data = body.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise EmbedderError("Embedding API returned unexpected response shape.")

        ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
        return [[float(x) for x in item["embedding"]] for item in ordered]

    def unload(self) -> bool:
        if self._client is None:
            return False
        self._client.close()
        self._client = None
        return True
