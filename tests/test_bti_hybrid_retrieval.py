"""Tests for hybrid BTI retrieval with deterministic compliance gates."""

from __future__ import annotations

import csv
import asyncio
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification import bti_vector_index as builder
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.config import EmbeddingProvider, get_config, set_config
from customs_assistant.core.embedding_providers import EmbeddingProviderError
from customs_assistant.core.models import Item
from tests.reproductions.repro_bti_hybrid_retrieval import (
    _assert_hybrid_retrieval,
    _assert_ui_hides_scores,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


class BuildFakeEmbeddingProvider:
    """Deterministic embedding provider for builder tests."""

    provider = EmbeddingProvider.OPENAI
    model = "fake-builder-embedding"

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed texts without external API calls.

        Args:
            texts: Text values to embed.

        Returns:
            Stable fake vectors.
        """

        return [[float(len(text)), float(index + 1)] for index, text in enumerate(texts)]


class BuildFakeCollection:
    """Minimal Chroma collection test double for BTI indexing."""

    def __init__(self, index_path: Path) -> None:
        self.index_path = index_path
        self.ids: list[str] = []
        self.metadatas: list[dict[str, builder.ChromaMetadataValue]] = []

    def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, builder.ChromaMetadataValue]],
    ) -> None:
        """Record upsert payloads and write a deterministic index file.

        Args:
            ids: Chroma document IDs.
            embeddings: Embedding vectors.
            documents: Stored documents.
            metadatas: Chroma metadata payloads.
        """

        assert len(ids) == len(embeddings) == len(documents) == len(metadatas)
        self.ids.extend(ids)
        self.metadatas.extend(metadatas)
        payload = {"ids": self.ids, "metadatas": self.metadatas}
        (self.index_path / "fake_bti_chroma_payload.json").write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


class BuildFakeClient:
    """Minimal Chroma persistent client test double."""

    instances: list[BuildFakeClient] = []

    def __init__(self, path: str) -> None:
        self.index_path = Path(path)
        self.collection = BuildFakeCollection(self.index_path)
        self.collection_name: str | None = None
        BuildFakeClient.instances.append(self)

    def get_or_create_collection(
        self,
        name: str,
        metadata: dict[str, str],
    ) -> BuildFakeCollection:
        """Return the fake collection.

        Args:
            name: Requested collection name.
            metadata: Collection metadata.

        Returns:
            Fake collection instance.
        """

        assert metadata["hnsw:space"] == "cosine"
        self.collection_name = name
        return self.collection


def _install_builder_fake_chroma(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_module = ModuleType("chromadb")
    fake_module.PersistentClient = BuildFakeClient
    monkeypatch.setitem(sys.modules, "chromadb", fake_module)


def _bare_vector_engine(index_path: Path) -> BTISearchEngine:
    engine = BTISearchEngine.__new__(BTISearchEngine)
    engine.vector_retrieval_enabled = True
    engine.vector_index_path = index_path
    engine.vector_collection_name = "fixture_bti"
    engine.vector_diagnostics = []
    return engine


def _write_builder_csv(csv_dir: Path) -> None:
    headers = [
        "BTI_REFERENCE",
        "ISSUING_COUNTRY",
        "START_DATE_OF_VALIDITY",
        "END_DATE_OF_VALIDITY",
        "NOMENCLATURE_CODE",
        "CLASSIFICATION_JUSTIFICATION",
        "STATUS",
        "INVALIDATION_REASON",
        "INVALIDATION_JUSTIFICATION",
        "LANGUAGE",
        "PLACE_OF_ISSUE",
        "DATE_OF _ISSUE",
        "NAME_AND_ADDRESS",
        "DESCRIPTION_OF_GOODS",
        "KEYWORDS",
    ]
    rows = [
        [
            "ACTIVE-BTI",
            "DE",
            "2026-01-01",
            "",
            "85076000",
            "Classified as accumulators.",
            "VALID",
            "",
            "",
            "EN",
            "Berlin",
            "2026-01-10",
            "",
            "Rechargeable accumulator module.",
            "accumulator module",
        ],
        [
            "OLD-BTI",
            "DE",
            "2024-01-01",
            "2025-01-01",
            "85076000",
            "Outdated BTI.",
            "OUTDATED",
            "",
            "",
            "EN",
            "Berlin",
            "2024-01-10",
            "",
            "Old accumulator.",
            "accumulator",
        ],
    ]
    with (csv_dir / "bti.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)


def test_hybrid_bti_retrieval_merges_vector_candidates_and_rejects_weak_matches() -> None:
    """Hybrid retrieval deduplicates BTI references and gates vector-only noise."""

    _assert_hybrid_retrieval()


def test_chat_ui_does_not_render_internal_bti_retrieval_scores() -> None:
    """Chat evidence cards keep BTI retrieval scores out of user-facing HTML."""

    _assert_ui_hides_scores()


@pytest.mark.asyncio
async def test_preclassification_bti_retrieval_runs_product_search_off_active_loop() -> None:
    """Async classification retrieval should not hit the sync vector active-loop skip."""

    class LoopProbeBTI:
        corpus_version = "probe"

        def __init__(self) -> None:
            self.called = False
            self.vector_diagnostics = []

        def search_by_product_candidates(self, *_args, **_kwargs):
            self.called = True
            with pytest.raises(RuntimeError):
                asyncio.get_running_loop()
            return []

    class EmptyECJ:
        corpus_version = "ecj"

        async def search_pre_classification(self, **_kwargs):
            return []

    bti = LoopProbeBTI()
    classifier = TARICClassifier.__new__(TARICClassifier)
    classifier.context_engine = type(
        "ContextProbe",
        (),
        {"identify_likely_chapters": lambda self, _description: ["85"]},
    )()
    classifier.bti_search = bti
    classifier.ecj_search = EmptyECJ()

    evidence, _query_hash, _corpus_version, diagnostics = await classifier._retrieve_pre_classification_evidence(
        Item(description="lithium battery pack"),
        "",
    )

    assert evidence == []
    assert diagnostics == []
    assert bti.called is True


def test_missing_bti_vector_index_records_structured_diagnostic(tmp_path: Path) -> None:
    """A configured but missing vector sidecar remains non-fatal and visible."""

    previous_config = get_config()
    set_config(previous_config.model_copy(update={"embedding_provider": EmbeddingProvider.OPENAI}))
    try:
        engine = _bare_vector_engine(tmp_path / "missing-index")
        candidates = engine._search_vector_candidates_sync(
            "lithium battery pack",
            material=None,
            intended_use=None,
            importer_eori=None,
            limit=3,
            only_valid=True,
        )
    finally:
        set_config(previous_config)

    assert candidates == []
    assert engine.vector_diagnostics[-1]["code"] == "missing_vector_index"


@pytest.mark.asyncio
async def test_embedding_failure_records_structured_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Embedding provider failures are reported without aborting retrieval."""

    class FailingProvider:
        async def embed_texts(self, _texts: Sequence[str]) -> list[list[float]]:
            raise EmbeddingProviderError("embedding unavailable")

    fake_module = ModuleType("chromadb")
    fake_module.PersistentClient = BuildFakeClient
    monkeypatch.setitem(sys.modules, "chromadb", fake_module)
    monkeypatch.setattr(
        "customs_assistant.classification.bti_search.get_embedding_provider",
        lambda: FailingProvider(),
    )
    index_path = tmp_path / "bti-chroma"
    index_path.mkdir()
    engine = _bare_vector_engine(index_path)

    candidates = await engine._search_vector_candidates(
        "lithium battery pack",
        material=None,
        intended_use=None,
        importer_eori=None,
        limit=3,
        only_valid=True,
    )

    assert candidates == []
    assert engine.vector_diagnostics[-1]["code"] == "embedding_provider_error"


@pytest.mark.asyncio
async def test_chroma_failure_records_structured_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chroma sidecar failures are reported without aborting retrieval."""

    class WorkingProvider:
        async def embed_texts(self, _texts: Sequence[str]) -> list[list[float]]:
            return [[0.1, 0.2]]

    class FailingClient:
        def __init__(self, path: str) -> None:
            self.path = path

        def get_collection(self, name: str) -> object:
            raise RuntimeError("collection unavailable")

    fake_module = ModuleType("chromadb")
    fake_module.PersistentClient = FailingClient
    monkeypatch.setitem(sys.modules, "chromadb", fake_module)
    monkeypatch.setattr(
        "customs_assistant.classification.bti_search.get_embedding_provider",
        lambda: WorkingProvider(),
    )
    index_path = tmp_path / "bti-chroma"
    index_path.mkdir()
    engine = _bare_vector_engine(index_path)

    candidates = await engine._search_vector_candidates(
        "lithium battery pack",
        material=None,
        intended_use=None,
        importer_eori=None,
        limit=3,
        only_valid=True,
    )

    assert candidates == []
    assert engine.vector_diagnostics[-1]["code"] == "chroma_unavailable"


@pytest.mark.asyncio
async def test_build_bti_vector_index_indexes_only_active_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BTI sidecar builder indexes active EBTI rows and writes provenance metadata."""

    BuildFakeClient.instances.clear()
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    _write_builder_csv(csv_dir)
    db_path = tmp_path / "bti.duckdb"
    db = BTIDatabase(str(db_path))
    try:
        db.load_csvs(str(csv_dir))
    finally:
        db.close()

    _install_builder_fake_chroma(monkeypatch)
    monkeypatch.setattr(
        builder,
        "get_embedding_provider",
        lambda **_: BuildFakeEmbeddingProvider(),
    )

    result = await builder.build_bti_vector_index(
        db_path,
        tmp_path / "bti-chroma",
        batch_size=1,
        collection_name="fixture_bti",
    )

    assert result.record_count == 1
    assert result.embedding_provider == EmbeddingProvider.OPENAI.value
    assert result.embedding_model == "fake-builder-embedding"
    assert BuildFakeClient.instances[0].collection_name == "fixture_bti"
    assert BuildFakeClient.instances[0].collection.ids == ["ACTIVE-BTI"]
    manifest = json.loads(
        (Path(result.index_path) / builder.BTI_VECTOR_INDEX_MANIFEST).read_text(
            encoding="utf-8"
        )
    )
    assert manifest["record_count"] == 1
    assert manifest["collection_name"] == "fixture_bti"
