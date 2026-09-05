"""
MVP-201: TARIC last-2 digits via SOAP enumeration.

Tests that after LLM produces an 8-digit code, the classifier resolves
the final 2 digits by enumerating declarable 10-digit children.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.duty_service import TaricDutyService
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
)


def _make_result(
    taric_code: str,
    confidence: ConfidenceLevel = ConfidenceLevel.HIGH,
    description: str = "Test product",
    needs_clarification: bool = False,
) -> ClassificationResult:
    """Helper to create a ClassificationResult with sane defaults."""
    formatted = (
        f"{taric_code[:4]}.{taric_code[4:6]}."
        f"{taric_code[6:8]}.{taric_code[8:10]}"
    )
    return ClassificationResult(
        taric_code=taric_code,
        taric_code_formatted=formatted,
        description=description,
        confidence=confidence,
        reasoning="Test",
        needs_clarification=needs_clarification,
    )


@pytest.fixture
def classifier() -> TARICClassifier:
    """Classifier with mocked LLM and duty service."""
    with patch(
        "customs_assistant.classification.classifier.ContextEngine"
    ), patch(
        "customs_assistant.classification.classifier.BTISearchEngine"
    ), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ), patch(
        "customs_assistant.classification.classifier.get_llm_provider"
    ) as mock_llm, patch(
        "customs_assistant.classification.classifier.get_classification_config"
    ), patch(
        "customs_assistant.classification.classifier.TaricDutyService"
    ) as mock_duty_cls:
        mock_duty_instance = AsyncMock()
        mock_duty_cls.return_value = mock_duty_instance
        mock_llm.return_value = AsyncMock()
        clf = TARICClassifier()
        clf.duty_service = mock_duty_instance
        return clf


@pytest.fixture
def item_8528_72() -> Item:
    """Flat-screen TV in heading 8528.72."""
    return Item(
        description="Flat-screen TV with built-in tuner, 55 inch",
        country_of_origin="CN",
    )


@pytest.mark.asyncio
async def test_8528_72_resolves_specific_child(classifier, item_8528_72):
    """
    When an 8-digit code 85287200 has multiple 10-digit children,
    the LLM should disambiguate to the exact child (e.g. 8528720010
    for TVs with a tuner).
    """
    children = [
        ("8528720010", "Reception apparatus for television, colour, with tuner"),
        ("8528720090", "Reception apparatus for television, colour, without tuner"),
    ]
    classifier.duty_service.get_valid_children = AsyncMock(return_value=children)

    initial = _make_result("8528720000", description="Flat-screen TV")

    disambiguation_response = json.dumps({
        "selected_code": "8528720010",
        "reasoning": "The product has a built-in tuner",
    })
    classifier.llm.generate = AsyncMock(return_value=disambiguation_response)

    result = await classifier._resolve_additional_digits(item_8528_72, initial)

    assert result.taric_code == "8528720010"
    assert result.taric_code_formatted == "8528.72.00.10"
    assert "tuner" in result.description.lower() or result.description != "Flat-screen TV"


@pytest.mark.asyncio
async def test_no_children_pads_with_00(classifier):
    """
    When an 8-digit code has no 10-digit children, it is already a leaf
    at 8 digits and the suffix '00' should be kept.
    """
    classifier.duty_service.get_valid_children = AsyncMock(return_value=[])

    item = Item(description="Some product")
    initial = _make_result("3302100000", description="Product X")

    result = await classifier._resolve_additional_digits(item, initial)

    assert result.taric_code == "3302100000"
    assert result.taric_code_formatted == "3302.10.00.00"


@pytest.mark.asyncio
async def test_multiple_children_returns_choices(classifier, item_8528_72):
    """
    When the LLM disambiguation also cannot pick a single child,
    the result should contain all candidates as alternatives with
    MEDIUM confidence, letting the user choose.
    """
    children = [
        ("8528720010", "TV with tuner"),
        ("8528720090", "TV without tuner"),
        ("8528720050", "TV with DVB decoder"),
    ]
    classifier.duty_service.get_valid_children = AsyncMock(return_value=children)

    # LLM returns null selected_code → cannot disambiguate
    classifier.llm.generate = AsyncMock(
        return_value=json.dumps({"selected_code": None, "reasoning": "Ambiguous"})
    )

    initial = _make_result("8528720000", description="Flat-screen TV")

    result = await classifier._resolve_additional_digits(item_8528_72, initial)

    assert result.confidence == ConfidenceLevel.MEDIUM
    assert len(result.alternatives) == 2  # children[1:] as alternatives
    alt_codes = [a.code for a in result.alternatives]
    assert "8528720090" in alt_codes
    assert "8528720050" in alt_codes


@pytest.mark.asyncio
async def test_single_child_used_directly(classifier, item_8528_72):
    """
    When only one 10-digit child exists, it should be used automatically
    without LLM disambiguation.
    """
    children = [
        ("8528720010", "Reception apparatus for television, colour"),
    ]
    classifier.duty_service.get_valid_children = AsyncMock(return_value=children)

    initial = _make_result("8528720000", description="Flat-screen TV")

    # LLM should NOT be called for single-child case
    classifier.llm.generate = AsyncMock(side_effect=AssertionError("LLM should not be called"))

    result = await classifier._resolve_additional_digits(item_8528_72, initial)

    assert result.taric_code == "8528720010"
    assert result.taric_code_formatted == "8528.72.00.10"


@pytest.mark.asyncio
async def test_children_cached_within_session(classifier, item_8528_72):
    """
    Second call for the same 8-digit prefix should use cache and not
    hit the duty service again.
    """
    children = [
        ("8528720010", "TV with tuner"),
    ]
    call_count = 0

    async def mock_get_valid_children(prefix, max_results=10, language=None):
        nonlocal call_count
        call_count += 1
        return children

    classifier.duty_service.get_valid_children = AsyncMock(side_effect=mock_get_valid_children)

    initial = _make_result("8528720000")

    result1 = await classifier._resolve_additional_digits(item_8528_72, initial)
    assert call_count == 1

    result2 = await classifier._resolve_additional_digits(item_8528_72, initial)
    assert call_count == 1  # No second SOAP hit


@pytest.mark.asyncio
async def test_no_resolve_if_already_10_digit_non_zero(classifier):
    """
    Codes that do NOT end in '00' should not trigger additional digit
    resolution (the hook is inside classify(), which checks endswith('00')).
    This test validates the method can handle a non-00 code gracefully.
    """
    children = [("8528720010", "TV with tuner")]
    classifier.duty_service.get_valid_children = AsyncMock(return_value=children)

    item = Item(description="Some product")
    # Even if called with a non-00 code, it should still work correctly
    initial = _make_result("8528720010", description="TV with tuner")

    result = await classifier._resolve_additional_digits(item, initial)

    # The 8-digit prefix is 8528720, which has children
    # Since 8528720010 is in the children list, LLM would be called
    # But the method should still return a valid result
    assert result.taric_code is not None


@pytest.mark.asyncio
async def test_no_children_surfaces_taric_declarability_degraded_state(
    classifier,
    item_8528_72,
) -> None:
    """A TARIC outage must not be collapsed into a confirmed non-declarable code."""

    if not hasattr(TaricDutyService, "check_declarable_status"):
        pytest.xfail(
            "AUDIT-V3-001 structured declarability status API is not implemented yet."
        )

    classifier.duty_service.get_valid_children = AsyncMock(return_value=[])
    classifier.duty_service.check_declarable_status = AsyncMock(
        return_value=SimpleNamespace(
            status="taric_degraded",
            is_declarable=None,
            warning_code="taric_degraded",
            warning_message="TARIC declarability check is temporarily unavailable.",
            degraded=True,
        )
    )
    classifier.duty_service.check_declarable = AsyncMock(return_value=False)

    initial = _make_result("8528720000", description="Flat-screen TV")

    result = await classifier._resolve_additional_digits(item_8528_72, initial)

    classifier.duty_service.check_declarable_status.assert_awaited_once_with("8528720000")
    assert result.taric_code == "8528720000"
    assert result.requires_final_confirmation is True
    assert result.debug_metadata["fallback_reason"] == "taric_declarability_degraded"
    assert result.debug_metadata["declarability_status"] == "taric_degraded"
    assert result.debug_metadata["declarability_warning_code"] == "taric_degraded"


@pytest.mark.asyncio
async def test_initial_leaf_kept_when_declarability_degraded(classifier) -> None:
    """A TARIC timeout must not treat a 10-digit leaf as not declarable."""

    classifier.duty_service.check_declarable_status = AsyncMock(
        return_value=SimpleNamespace(
            status="taric_degraded",
            is_declarable=None,
            warning_code="taric_degraded",
            warning_message="TARIC declarability check is temporarily unavailable.",
            degraded=True,
        )
    )
    classifier.duty_service.check_declarable = AsyncMock(return_value=False)
    classifier._validate_and_refine = AsyncMock()

    initial = _make_result("3901209000", description="HDPE granules")
    result, refined = await classifier._confirm_or_refine_initial_declarable_code(
        Item(description="HDPE granules"),
        initial,
        "context",
    )

    classifier.duty_service.check_declarable_status.assert_awaited_once_with("3901209000")
    classifier._validate_and_refine.assert_not_awaited()
    assert refined is False
    assert result.taric_code == "3901209000"
    assert result.requires_final_confirmation is True
    assert result.debug_metadata["fallback_reason"] == "taric_declarability_degraded"
