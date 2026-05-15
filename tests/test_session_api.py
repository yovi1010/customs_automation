"""Tests for CustomsAssistant session API: query_origin and deprecation shim."""

import warnings
from unittest.mock import AsyncMock

import pytest

from customs_assistant.core.models import ConfidenceLevel, OriginResult
from customs_assistant.core.session import CustomsAssistant


@pytest.fixture
def assistant():
    """CustomsAssistant with origin_engine.query mocked."""
    assist = CustomsAssistant()
    assist.origin_engine.query = AsyncMock(return_value=OriginResult(
        hs_code="020230",
        agreement="EU-UK TCA",
        status="likely_qualifies",
        explanation="Product meets CTH rule.",
        confidence=ConfidenceLevel.HIGH,
    ))
    return assist


@pytest.mark.asyncio
async def test_query_origin_returns_origin_result(assistant):
    """Verify CustomsAssistant.query_origin() returns an OriginResult."""
    result = await assistant.query_origin(
        hs_code="020230",
        question="Can beef from the UK qualify?",
    )
    assert isinstance(result, OriginResult)
    assert result.status == "likely_qualifies"
    assert result.agreement == "EU-UK TCA"


@pytest.mark.asyncio
async def test_query_origin_calls_engine_query(assistant):
    """Verify query_origin delegates to OriginEngine.query(), not determine_origin()."""
    await assistant.query_origin(
        hs_code="020230",
        question="Can beef from the UK qualify?",
    )
    assistant.origin_engine.query.assert_called_once_with(
        "020230",
        "Can beef from the UK qualify?",
        language="en",
    )


@pytest.mark.asyncio
async def test_deprecated_determine_origin_emits_warning(assistant):
    """Verify calling the old name emits a DeprecationWarning."""
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        result = await assistant.determine_origin(
            hs_code="020230",
            question="Can beef from the UK qualify?",
        )
        assert len(w) == 1
        assert issubclass(w[0].category, DeprecationWarning)
        assert "determine_origin() is deprecated" in str(w[0].message)


@pytest.mark.asyncio
async def test_deprecated_determine_origin_still_works(assistant):
    """Verify the deprecated shim still returns the correct result."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        result = await assistant.determine_origin(
            hs_code="020230",
            question="Can beef from the UK qualify?",
        )
    assert isinstance(result, OriginResult)
    assert result.status == "likely_qualifies"
