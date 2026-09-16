"""Tests for hybrid BTI retrieval with deterministic compliance gates."""

from __future__ import annotations

import asyncio
import csv
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

from customs_assistant.batch.export import generate_csv
from customs_assistant.batch.filing_readiness import evaluate_batch_line_filing_readiness
from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.classification import bti_vector_index as builder
from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.config import EmbeddingProvider, get_config, set_config
from customs_assistant.core.embedding_providers import EmbeddingProviderError
from customs_assistant.core.models import (
    BTIDecision,
    BTIRetrievalResult,
    ClassificationResult,
    ConfidenceLevel,
    Item,
    PreClassificationEvidence,
)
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


def _active_bti(
    reference: str,
    code: str,
    description: str,
    *,
    keywords: str | None = None,
) -> BTIDecision:
    """Return an active persuasive BTI decision for retrieval-tier tests."""

    return BTIDecision(
        bti_reference=reference,
        issuing_country="DE",
        nomenclature_code=code,
        description_of_goods=description,
        classification_justification="GIR 1 and GIR 6.",
        keywords=keywords,
        status="VALID",
        language="EN",
    )


def _merge_probe_engine() -> BTISearchEngine:
    """Return a BTI search engine shell for pure merge/ranking tests."""

    engine = BTISearchEngine.__new__(BTISearchEngine)
    engine.vector_diagnostics = []
    return engine


def test_hybrid_bti_retrieval_merges_vector_candidates_and_rejects_weak_matches() -> None:
    """Hybrid retrieval deduplicates BTI references and gates vector-only noise."""

    _assert_hybrid_retrieval()


def test_chat_ui_does_not_render_internal_bti_retrieval_scores() -> None:
    """Chat evidence cards keep BTI retrieval scores out of user-facing HTML."""

    _assert_ui_hides_scores()


def test_vector_only_high_semantic_same_heading_is_strong_semantic_evidence() -> None:
    """High-score vector-only same-heading BTI should carry a strong semantic tier."""

    engine = _merge_probe_engine()
    semantic_candidate = BTIRetrievalResult(
        decision=_active_bti(
            "SEMANTIC-STRONG",
            "85076000",
            "Portable power storage unit for electronic devices.",
        ),
        retrieval_channels=["vector"],
        semantic_score=0.99,
        retrieval_metadata={
            "retrieval_channels": ["vector"],
            "semantic_score": 0.99,
        },
    )

    merged = engine._merge_retrieval_candidates(
        [],
        [semantic_candidate],
        terms=["lithium", "battery", "pack"],
        chapter_hints=["8507"],
        country=None,
        language="en",
        limit=3,
    )

    assert len(merged) == 1
    assert merged[0].gate_outcome == "warning_grade_semantic"
    assert merged[0].retrieval_metadata["semantic_evidence_tier"] == "strong_semantic"
    assert "strong semantic" in merged[0].relevance_reason.casefold()


def test_strong_semantic_comparable_evidence_ranks_above_weak_keyword_false_positive() -> None:
    """Strong semantic comparable evidence should outrank weak keyword coincidences."""

    engine = _merge_probe_engine()
    weak_keyword = BTIRetrievalResult(
        decision=_active_bti(
            "WEAK-KEYWORD",
            "85079080",
            "Battery pack retail label and packaging insert.",
            keywords="battery pack label",
        ),
        retrieval_channels=["keyword"],
        keyword_score=2.0,
        matched_terms=["battery", "pack"],
        retrieval_metadata={"retrieval_channels": ["keyword"], "keyword_score": 2.0},
    )
    strong_semantic = BTIRetrievalResult(
        decision=_active_bti(
            "SEMANTIC-COMPARABLE",
            "85076000",
            "Portable power storage unit for electronic devices.",
        ),
        retrieval_channels=["vector"],
        semantic_score=0.99,
        retrieval_metadata={"retrieval_channels": ["vector"], "semantic_score": 0.99},
    )

    merged = engine._merge_retrieval_candidates(
        [weak_keyword],
        [strong_semantic],
        terms=["lithium", "battery", "pack"],
        chapter_hints=["8507"],
        country=None,
        language="en",
        limit=3,
    )

    assert [candidate.decision.bti_reference for candidate in merged][:2] == [
        "SEMANTIC-COMPARABLE",
        "WEAK-KEYWORD",
    ]


def test_semantic_only_warning_evidence_cannot_leave_classification_confidence_high() -> None:
    """Semantic-only BTI support should require review before high confidence is final."""

    semantic_decision = _active_bti(
        "SEMANTIC-ONLY",
        "85076000",
        "Portable power storage unit for electronic devices.",
    )
    evidence = PreClassificationEvidence(
        candidate_code="85076000",
        source_type="bti",
        source_reference="SEMANTIC-ONLY",
        jurisdiction="EU Binding Tariff Information",
        product_similarity_summary=(
            "Semantic vector retrieval found comparable same-heading evidence; "
            "lexical overlap is weak."
        ),
        product_overlap_terms=[],
        product_overlap_score=0.0,
        legal_status="persuasive_only",
        reason_may_apply="Semantic comparable evidence may support review.",
        reason_may_not_apply="Confirm objective product characteristics before relying on it.",
        match_quality="chapter_hint",
        normalized_candidate_code="85076000",
        bti_decision=semantic_decision,
        retrieval_metadata={
            "retrieval_channels": ["vector"],
            "gate_outcome": "warning_grade_semantic",
            "semantic_evidence_tier": "strong_semantic",
        },
    )
    result = ClassificationResult(
        taric_code="8507600090",
        taric_code_formatted="8507.60.00.90",
        description="Lithium-ion accumulators",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Selected based on semantic BTI support.",
        confidence_reasoning="Semantic BTI support found.",
        pre_classification_evidence=[evidence],
    )
    classifier = TARICClassifier.__new__(TARICClassifier)

    classifier._apply_precedent_selection_warning(result, language="en")

    assert result.confidence != ConfidenceLevel.HIGH
    assert result.requires_final_confirmation is True
    assert any(
        warning.warning_type == "semantic_bti_review"
        for warning in result.classification_warnings
    )


def test_batch_semantic_only_bti_support_requires_reviewer_confirmation_before_filing() -> None:
    """Batch filing readiness must not treat semantic-only BTI support as final."""

    item = ProcessedLineItem(
        line_number=1,
        description="Lithium-ion battery pack",
        taric_code="8507600090",
        taric_description="Lithium-ion accumulators",
        classification_candidate_confirmed=True,
        classification_confidence=ConfidenceLevel.HIGH,
        origin_country="JP",
        preference_eligible=False,
        origin_flow_status="non_preferential",
        invoice_value=1000.0,
        currency="EUR",
        customs_value=1000.0,
        duty_rate=0.0,
        duty_amount=0.0,
        valuation_method_used="Method A - Transaction Value",
        valuation_confidence=ConfidenceLevel.HIGH,
    )
    object.__setattr__(item, "origin_finality", "final")
    object.__setattr__(item, "valuation_finality", "final")
    object.__setattr__(item, "classification_semantic_bti_tier", "strong_semantic")
    object.__setattr__(item, "classification_semantic_bti_confirmed", False)

    readiness = evaluate_batch_line_filing_readiness(item)

    assert readiness.declaration_ready is False
    assert any(
        blocker.field_key == "classification.semantic_bti_confirmation"
        for blocker in readiness.blockers
    )


def test_semantic_bti_scores_are_not_displayed_in_prompt_or_export_text() -> None:
    """Internal keyword and semantic scores must stay out of user-facing text."""

    candidate = BTIRetrievalResult(
        decision=_active_bti(
            "SEMANTIC-DISPLAY",
            "85076000",
            "Portable power storage unit for electronic devices.",
        ),
        retrieval_channels=["vector"],
        semantic_score=0.98765,
        keyword_score=4.2,
        retrieval_metadata={
            "retrieval_channels": ["vector"],
            "semantic_score": 0.98765,
            "keyword_score": 4.2,
            "product_overlap_score": 0.0,
            "gate_outcome": "warning_grade_semantic",
        },
        gate_outcome="warning_grade_semantic",
    )
    evidence = TARICClassifier._bti_candidate_to_pre_evidence(
        candidate,
        Item(description="lithium battery pack"),
        chapter_hints=["8507"],
    )
    classifier = TARICClassifier.__new__(TARICClassifier)
    evidence_block = classifier._format_pre_classification_evidence_block([evidence])
    export_text = generate_csv(
        [
            ProcessedLineItem(
                line_number=1,
                description="Lithium-ion battery pack",
                taric_code="8507600090",
                taric_description="Lithium-ion accumulators",
                classification_reasoning=evidence_block,
                confidence_reasoning=evidence.reason_may_not_apply,
                classification_confidence=ConfidenceLevel.MEDIUM,
            )
        ]
    )
    display_text = f"{evidence_block}\n{export_text}".casefold()

    assert "semantic_score" not in display_text
    assert "keyword_score" not in display_text
    assert "product_overlap_score" not in display_text
    assert "retrieval score" not in display_text
    assert "0.98765" not in display_text
    assert "4.2" not in display_text


@pytest.mark.asyncio
async def test_async_bti_product_candidate_api_does_not_record_active_loop_skip(
    tmp_path: Path,
) -> None:
    """Public async BTI product search should be safe inside an active event loop."""

    engine = _bare_vector_engine(tmp_path / "bti-chroma")
    engine.vector_index_path.mkdir()

    def keyword_candidates(*_args, **_kwargs):
        return []

    async def vector_candidates(*_args, **_kwargs):
        return []

    engine._search_by_product_keyword_candidates = keyword_candidates
    engine._search_vector_candidates = vector_candidates

    search_async = getattr(engine, "search_by_product_candidates_async", None)
    assert callable(search_async)

    candidates = await search_async(
        "lithium battery pack",
        material=None,
        intended_use=None,
        chapter_hints=["85"],
        country=None,
        language="en",
        importer_eori=None,
        limit=3,
        only_valid=True,
    )

    assert candidates == []
    assert all(
        diagnostic["code"] != "active_event_loop_skip"
        for diagnostic in engine.vector_diagnostics
    )


@pytest.mark.asyncio
async def test_preclassification_bti_retrieval_prefers_async_candidate_api() -> None:
    """Classifier should prefer async BTI candidate retrieval when available."""

    class AsyncPreferredBTI:
        corpus_version = "async-preferred"

        def __init__(self) -> None:
            self.async_called = False
            self.sync_called = False
            self.product_called = False
            self.vector_diagnostics = []

        async def search_by_product_candidates_async(self, *_args, **_kwargs):
            self.async_called = True
            return []

        def search_by_product_candidates(self, *_args, **_kwargs):
            self.sync_called = True
            return []

        def search_by_product(self, *_args, **_kwargs):
            self.product_called = True
            return []

    class EmptyECJ:
        corpus_version = "ecj"

        async def search_pre_classification(self, **_kwargs):
            return []

    bti = AsyncPreferredBTI()
    classifier = TARICClassifier.__new__(TARICClassifier)
    classifier.context_engine = type(
        "ContextProbe",
        (),
        {"identify_likely_chapters": lambda self, _description: ["85"]},
    )()
    classifier.bti_search = bti
    classifier.ecj_search = EmptyECJ()

    evidence, _query_hash, _corpus_version, diagnostics, failed_sources = await classifier._retrieve_pre_classification_evidence(
        Item(description="lithium battery pack"),
        "",
    )

    assert evidence == []
    assert diagnostics == []
    assert failed_sources == []
    assert bti.async_called is True
    assert bti.sync_called is False
    assert bti.product_called is False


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

    evidence, _query_hash, _corpus_version, diagnostics, failed_sources = await classifier._retrieve_pre_classification_evidence(
        Item(description="lithium battery pack"),
        "",
    )

    assert evidence == []
    assert diagnostics == []
    assert failed_sources == []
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
