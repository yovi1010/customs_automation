"""Async embedding provider abstraction for optional vector indexes."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

import httpx

from customs_assistant.core.config import EmbeddingProvider, get_config

if TYPE_CHECKING:
    from collections.abc import Sequence
    from openai import AsyncOpenAI


class EmbeddingProviderError(RuntimeError):
    """Raised when embeddings are requested but cannot be generated."""


class BaseEmbeddingProvider(ABC):
    """Common async interface for embedding providers.

    Args:
        model: Embedding model identifier.
        provider: Embedding provider family.
    """

    def __init__(self, model: str, provider: EmbeddingProvider) -> None:
        self.model = model
        self.provider = provider

    @abstractmethod
    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of texts.

        Args:
            texts: Text values to embed.

        Returns:
            Embedding vectors in the same order.
        """


class OpenAIEmbeddingProvider(BaseEmbeddingProvider):
    """OpenAI embeddings implementation."""

    def __init__(self, model: str) -> None:
        super().__init__(model, EmbeddingProvider.OPENAI)
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate OpenAI embeddings.

        Args:
            texts: Text values to embed.

        Returns:
            Embedding vectors in the same order.
        """

        if not texts:
            return []
        response = await self._client.embeddings.create(
            model=self.model,
            input=list(texts),
        )
        return [list(item.embedding) for item in response.data]


class OllamaEmbeddingProvider(BaseEmbeddingProvider):
    """Ollama embedding implementation for local or Ollama-cloud-compatible hosts."""

    def __init__(self, model: str, base_url: str) -> None:
        super().__init__(model, EmbeddingProvider.OLLAMA)
        self.base_url = base_url.rstrip("/")

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate embeddings through Ollama's embeddings endpoint.

        Args:
            texts: Text values to embed.

        Returns:
            Embedding vectors in the same order.
        """

        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=60.0) as client:
            for text in texts:
                response = await client.post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self.model, "prompt": text},
                )
                response.raise_for_status()
                payload = response.json()
                embedding = payload.get("embedding")
                if not isinstance(embedding, list):
                    raise EmbeddingProviderError("Ollama did not return an embedding list")
                vectors.append([float(value) for value in embedding])
        return vectors


class DisabledEmbeddingProvider(BaseEmbeddingProvider):
    """Embedding provider used when vector indexing is intentionally disabled."""

    def __init__(self, model: str) -> None:
        super().__init__(model, EmbeddingProvider.DISABLED)

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Reject embedding requests with a clear configuration error.

        Args:
            texts: Text values to embed.

        Raises:
            EmbeddingProviderError: Always raised because embeddings are disabled.
        """

        raise EmbeddingProviderError(
            "Embeddings are disabled. Set CUSTOMS_EMBEDDING_PROVIDER to openai "
            "or ollama to build optional vector indexes."
        )


def get_embedding_provider(
    provider: EmbeddingProvider | str | None = None,
    model: str | None = None,
    ollama_base_url: str | None = None,
) -> BaseEmbeddingProvider:
    """Return the configured async embedding provider.

    Args:
        provider: Optional provider override. Defaults to global config.
        model: Optional model override. Defaults to global config.
        ollama_base_url: Optional Ollama host override. Defaults to global config.

    Returns:
        Configured embedding provider. The default is a disabled provider.
    """

    config = get_config()
    selected_provider = (
        EmbeddingProvider(provider)
        if provider is not None
        else config.embedding_provider
    )
    selected_model = model or config.embedding_model
    selected_ollama_base_url = ollama_base_url or config.ollama_base_url
    if selected_provider == EmbeddingProvider.OPENAI:
        return OpenAIEmbeddingProvider(selected_model)
    if selected_provider == EmbeddingProvider.OLLAMA:
        return OllamaEmbeddingProvider(selected_model, selected_ollama_base_url)
    return DisabledEmbeddingProvider(selected_model)
