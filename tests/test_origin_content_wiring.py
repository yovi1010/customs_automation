"""Tests for OriginEngine regulatory content wiring."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.config import CustomsConfig, LLMProvider, ModelConfig, reset_config, set_config
from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.repository import ContentBundleNotFoundError
from customs_assistant.origin.engine import OriginEngine

SAMPLE_TREATY_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "silver"
    / "fixtures"
    / "origin_treaty_sample.json"
)


@pytest.fixture(autouse=True)
def _reset_config():
    reset_config()
    yield
    reset_config()


def _mock_origin_llm():
    mock_llm = AsyncMock()
    mock_llm.generate.return_value = (
        '```json\n{"qualifies": null, "confidence": "low", '
        '"explanation": "test", "conditions": []}```'
    )
    return mock_llm


def _mock_config() -> ModelConfig:
    return ModelConfig(
        provider=LLMProvider.MOCK,
        model="mock",
        temperature=0.0,
        max_tokens=128,
    )


def test_origin_engine_default_uses_packaged_content_bundle(tmp_path):
    """OriginEngine() resolves the configured content bundle without env vars."""
    data_dir = tmp_path / "data"
    build_content_bundle(
        output_dir=data_dir / "regulatory_content",
        legacy_data_dir=tmp_path / "empty-data",
        corpus_version="test-corpus",
    )
    set_config(
        CustomsConfig(
            data_path=str(data_dir),
            origin=_mock_config(),
        )
    )

    with patch(
        "customs_assistant.origin.engine.get_llm_provider",
        return_value=_mock_origin_llm(),
    ):
        engine = OriginEngine()

    assert engine.content_repo is not None
    assert engine._content_manifest_version == "test-corpus"


def test_origin_engine_missing_content_bundle_raises_clear_error(tmp_path):
    """Missing default bundle raises a startup/config error."""
    set_config(
        CustomsConfig(
            data_path=str(tmp_path / "missing-data"),
            origin=_mock_config(),
        )
    )

    with pytest.raises(ContentBundleNotFoundError, match="Regulatory content bundle"):
        OriginEngine()


def test_origin_engine_legacy_memory_db_still_supports_fixtures():
    """Explicit legacy db_path keeps old origin unit fixtures working."""
    with patch(
        "customs_assistant.origin.engine.get_llm_provider",
        return_value=_mock_origin_llm(),
    ):
        engine = OriginEngine(db_path=":memory:", chroma_path=":memory:")

    assert engine.content_repo is None
    assert engine.db.execute("SELECT COUNT(*) FROM hs_rules").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_origin_engine_hybrid_retriever_uses_content_chunks(tmp_path):
    """OriginEngine retrieves supporting origin context from FTS content chunks."""
    data_dir = tmp_path / "data"
    treaty_dir = data_dir / "origin_treaties"
    treaty_dir.mkdir(parents=True)
    (treaty_dir / "agreements.json").write_text(
        SAMPLE_TREATY_FIXTURE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    build_content_bundle(
        output_dir=data_dir / "regulatory_content",
        legacy_data_dir=data_dir,
        corpus_version="hybrid-test-corpus",
    )
    set_config(
        CustomsConfig(
            data_path=str(data_dir),
            origin=_mock_config(),
        )
    )

    with patch(
        "customs_assistant.origin.engine.get_llm_provider",
        return_value=_mock_origin_llm(),
    ):
        engine = OriginEngine()

    rules = engine._query_hs_rules("620130", "fixture_eu_example")
    articles = await engine._query_articles(
        "What proof and direct transport evidence is required?",
        "fixture_eu_example",
    )

    assert rules
    assert rules[0].hs_range == "ex 620120-620190"
    assert articles
    assert any("transport" in article.excerpt.lower() for article in articles)


@pytest.mark.asyncio
async def test_origin_hybrid_retriever_warns_when_vector_index_missing(tmp_path):
    """Missing optional vector indexes do not block exact/FTS retrieval."""
    data_dir = tmp_path / "data"
    treaty_dir = data_dir / "origin_treaties"
    treaty_dir.mkdir(parents=True)
    (treaty_dir / "agreements.json").write_text(
        SAMPLE_TREATY_FIXTURE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    _, manifest_path = build_content_bundle(
        output_dir=data_dir / "regulatory_content",
        legacy_data_dir=data_dir,
        corpus_version="hybrid-vector-test",
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["origin_vector_index_path"] = str(tmp_path / "missing-chroma")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    set_config(
        CustomsConfig(
            data_path=str(data_dir),
            origin=_mock_config(),
        )
    )

    with patch(
        "customs_assistant.origin.engine.get_llm_provider",
        return_value=_mock_origin_llm(),
    ):
        engine = OriginEngine()

    articles = await engine._query_articles(
        "What proof of origin is required?",
        "fixture_eu_example",
    )

    assert articles
    assert engine._hybrid_retriever is not None
    assert any("vector index" in warning for warning in engine._hybrid_retriever.diagnostics)


def test_origin_engine_resolves_relative_vector_diagnostic_path(tmp_path: Path) -> None:
    """Relative vector-index diagnostics are resolved beside manifest.json."""
    data_dir = tmp_path / "data"
    _, manifest_path = build_content_bundle(
        output_dir=data_dir / "regulatory_content",
        legacy_data_dir=data_dir,
        corpus_version="relative-vector-diagnostic-test",
    )
    (manifest_path.parent / "origin-chroma").mkdir()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["origin_vector_index_path"] = "origin-chroma"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    set_config(
        CustomsConfig(
            data_path=str(data_dir),
            origin=_mock_config(),
        )
    )

    with patch(
        "customs_assistant.origin.engine.get_llm_provider",
        return_value=_mock_origin_llm(),
    ):
        engine = OriginEngine()

    assert engine._origin_vector_diagnostic() is None


@pytest.mark.asyncio
async def test_origin_query_surfaces_corpus_coverage_and_vector_disabled(tmp_path):
    """Origin query results carry corpus status and vector-disabled diagnostics."""
    data_dir = tmp_path / "data"
    treaty_dir = data_dir / "origin_treaties"
    treaty_dir.mkdir(parents=True)
    (treaty_dir / "agreements.json").write_text(
        SAMPLE_TREATY_FIXTURE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    build_content_bundle(
        output_dir=data_dir / "regulatory_content",
        legacy_data_dir=data_dir,
        corpus_version="coverage-vector-disabled-test",
    )
    set_config(
        CustomsConfig(
            data_path=str(data_dir),
            origin=_mock_config(),
        )
    )

    mock_llm = AsyncMock()
    mock_llm.generate.return_value = (
        '```json\n{"status": "requires_more_info", '
        '"missing_information": ["BOM values"], '
        '"analysis_steps": {"wholly_obtained_check": "", '
        '"insufficient_operations_check": "", "psr_check": "", '
        '"tolerance_check": ""}, "confidence": "low", '
        '"explanation": "Need BOM values.", "conditions": []}```'
    )
    with patch(
        "customs_assistant.origin.engine.get_llm_provider",
        return_value=mock_llm,
    ):
        engine = OriginEngine()

    result = await engine.query(
        "620130",
        "fixture_eu_example",
    )

    assert result.agreement_coverage is not None
    assert result.agreement_coverage.status == "full"
    assert result.agreement_coverage.content_manifest_version == (
        "coverage-vector-disabled-test"
    )
    assert any("Authoritative origin corpus" in warning for warning in result.warnings)
    assert any("vector retrieval disabled" in warning for warning in result.warnings)
