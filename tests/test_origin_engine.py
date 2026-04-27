"""Tests for OriginEngine.query() short-circuit on UNKNOWN/empty country inputs."""

import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from customs_assistant.origin.engine import OriginEngine, _has_country_signal
from customs_assistant.core.models import OriginResult, ConfidenceLevel


# ---------------------------------------------------------------------------
# _has_country_signal unit tests
# ---------------------------------------------------------------------------


class TestHasCountrySignal:
    def test_unknown_only_returns_false(self):
        assert _has_country_signal("Importing from UNKNOWN") is False

    def test_unknown_with_auto_detect_returns_false(self):
        assert _has_country_signal("Importing from UNKNOWN under auto-detect") is False

    def test_real_country_returns_true(self):
        assert _has_country_signal("Importing from Japan") is True

    def test_country_with_agreement_returns_true(self):
        assert _has_country_signal("Can beef from the UK qualify under EU-UK TCA?") is True

    def test_empty_string_returns_false(self):
        assert _has_country_signal("") is False

    def test_generic_tokens_only_returns_false(self):
        assert _has_country_signal("import from country for preferential treatment") is False


# ---------------------------------------------------------------------------
# OriginEngine.query() short-circuit integration tests
# ---------------------------------------------------------------------------


@pytest.fixture
def engine():
    """OriginEngine with all LLM deps mocked."""
    mock_llm = AsyncMock()
    with patch("customs_assistant.origin.engine.get_origin_config") as mock_config, \
         patch("customs_assistant.origin.engine.get_llm_provider", return_value=mock_llm):
        mock_config.return_value.provider.value = "mock"
        mock_config.return_value.model = "mock"
        yield OriginEngine(db_path=":memory:", chroma_path=":memory:"), mock_llm


@pytest.mark.asyncio
async def test_unknown_country_short_circuits_no_llm(engine):
    """query() with UNKNOWN country must not invoke the LLM."""
    eng, mock_llm = engine
    result = await eng.query(
        hs_code="8471",
        question="Importing from UNKNOWN under auto-detect",
    )
    mock_llm.generate.assert_not_called()
    assert result.status == "requires_more_info"
    assert result.confidence == ConfidenceLevel.LOW


@pytest.mark.asyncio
async def test_unknown_country_returns_clear_message(engine):
    """Short-circuit returns an explanation that tells the user what's wrong."""
    eng, _ = engine
    result = await eng.query(
        hs_code="8471",
        question="Importing from UNKNOWN",
    )
    assert "Insufficient information" in result.explanation
    assert "country of origin" in result.explanation


@pytest.mark.asyncio
async def test_valid_country_still_calls_llm(engine):
    """Regression: query() with a real country must still invoke the LLM."""
    eng, mock_llm = engine
    mock_llm.generate.return_value = (
        '```json\n{"qualifies": null, "confidence": "low", '
        '"explanation": "test", "conditions": []}```'
    )
    result = await eng.query(
        hs_code="8471",
        question="Importing from Japan under EU-Japan EPA",
    )
    mock_llm.generate.assert_called_once()


@pytest.mark.asyncio
async def test_valid_country_returns_origin_result(engine):
    """Regression: query() with a real country returns an OriginResult."""
    eng, mock_llm = engine
    mock_llm.generate.return_value = (
        '```json\n{"qualifies": null, "confidence": "low", '
        '"explanation": "test", "conditions": []}```'
    )
    result = await eng.query(
        hs_code="020230",
        question="Can beef from the UK qualify under EU-UK TCA?",
    )
    assert isinstance(result, OriginResult)
