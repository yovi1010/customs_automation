"""Tests for OriginEngine regulatory content wiring."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.config import CustomsConfig, LLMProvider, ModelConfig, reset_config, set_config
from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.repository import ContentBundleNotFoundError
from customs_assistant.origin.engine import OriginEngine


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
