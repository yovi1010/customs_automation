"""Async embedding provider abstraction for optional vector indexes."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Sequence

import httpx
from openai import AsyncOpenAI

from customs_assistant.core.config import EmbeddingProvider, get_config


class EmbeddingProviderError(RuntimeError):
    """Raised when embeddings are requested but cannot be generated."""


class BaseEmbeddingProvider(ABC):
    """Common async interface for embedding providers.

    Args:
        model: Embedding model identifier.
    """

    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of texts.

        Args:
            texts: Text values to embed.

        Returns:
            Embedding vectors in the same order.
        """


class DisabledEmbeddingProvider(BaseEmbeddingProvider):
    """Embedding provider used when vector indexing is intentionally disabled."""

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


class OpenAIEmbeddingProvider(BaseEmbeddingProvider):
    """OpenAI embeddings implementation."""

    def __init__(self, model: str) -> None:
        super().__init__(model)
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
        super().__init__(model)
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


def get_embedding_provider() -> BaseEmbeddingProvider:
    """Return the configured async embedding provider.

    Returns:
        Configured embedding provider. The default is a disabled provider.
    """

    config = get_config()
    if config.embedding_provider == EmbeddingProvider.OPENAI:
        return OpenAIEmbeddingProvider(config.embedding_model)
    if config.embedding_provider == EmbeddingProvider.OLLAMA:
        return OllamaEmbeddingProvider(config.embedding_model, config.ollama_base_url)
    return DisabledEmbeddingProvider(config.embedding_model)
