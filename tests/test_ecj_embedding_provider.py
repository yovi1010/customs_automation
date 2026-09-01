"""ECJ local search must embed through the shared provider abstraction."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from customs_assistant.classification.ecj_local_search import ECJCase, ECJLocalSearch
from customs_assistant.core.embedding_providers import DisabledEmbeddingProvider


@pytest.mark.asyncio
async def test_ecj_embeddings_use_provider_and_truncate() -> None:
    """Query embeddings must not construct a raw OpenAI HTTP client."""

    searcher = ECJLocalSearch()
    provider = MagicMock()
    provider.embed_texts = AsyncMock(return_value=[[0.1, 0.2, 0.3]])
    with (
        patch(
            "customs_assistant.classification.ecj_local_search.get_embedding_provider",
            return_value=provider,
        ),
        patch("customs_assistant.classification.ecj_local_search.httpx.AsyncClient") as client,
    ):
        vector = await searcher._get_embedding("hello customs")
        await searcher._get_embedding("x" * 9000)

    client.assert_not_called()
    assert vector == [0.1, 0.2, 0.3]
    first_call = provider.embed_texts.await_args_list[0].args[0][0]
    second_call = provider.embed_texts.await_args_list[1].args[0][0]
    assert first_call == "hello customs"
    assert len(second_call) == 8000


@pytest.mark.asyncio
async def test_disabled_embedding_provider_falls_back_to_keyword_search() -> None:
    """Disabled embeddings should keyword-search and mark retrieval not-checked."""

    searcher = ECJLocalSearch()
    searcher._loaded = True
    searcher._cases = [
        ECJCase(
            celex="62020CJ0001",
            title="Classification of frozen beef cuts",
            date="2021-01-01",
            subject_matter=[],
            summary="The Court considered tariff classification of frozen beef.",
            full_text_url="https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:62020CJ0001",
        )
    ]
    searcher._embeddings = np.array([[1.0, 0.0, 0.0]])
    with patch(
        "customs_assistant.classification.ecj_local_search.get_embedding_provider",
        return_value=DisabledEmbeddingProvider("text-embedding-3-small"),
    ):
        results = await searcher.search("frozen beef classification", top_k=5, min_similarity=0.01)

    assert searcher.embedding_not_checked is True
    assert results
    assert results[0]["celex"] == "62020CJ0001"
