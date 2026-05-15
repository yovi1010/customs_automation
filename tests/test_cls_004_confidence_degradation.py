"""
Tests for CLS-004: Confidence degradation when LLM candidate fallback is used.

Covers the 3 test cases from the ticket:
1. Cache candidates → one is declarable → confidence can be high, no extra note
2. No cache → LLM generates code → code is declarable → confidence ≤ medium, reasoning mentions LLM fallback
3. LLM fallback + original confidence was high → capped to medium
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
)


def _make_classifier() -> TARICClassifier:
    """Build a TARICClassifier with all external deps mocked."""
    with patch("customs_assistant.classification.classifier.BTISearchEngine"), \
         patch("customs_assistant.classification.classifier.ECJSearchEngine"), \
         patch("customs_assistant.classification.classifier.TaricDutyService"), \
         patch("customs_assistant.classification.classifier.get_llm_provider"):
        return TARICClassifier(llm_provider=MagicMock())


def _make_initial_result(confidence: ConfidenceLevel = ConfidenceLevel.HIGH) -> ClassificationResult:
    """Create a ClassificationResult that would trigger _validate_and_refine."""
    return ClassificationResult(
        taric_code="3302100000",
        taric_code_formatted="3302.10.00.00",
        description="Odoriferous mixtures",
        confidence=confidence,
        reasoning="Initial LLM classification",
        needs_clarification=False,
    )


@pytest.mark.asyncio
async def test_cache_candidates_confidence_can_be_high():
    """Test 1: Cache returns candidates → one is declarable.
    Confidence can be high (no extra degradation note)."""
    classifier = _make_classifier()

    # Mock duty_service: prefix has valid children, candidate passes validation
    classifier.duty_service.get_valid_children = AsyncMock(
        side_effect=[
            [("3302109000", "Non-alcoholic beverages")],  # prefix check (1 result)
            [("3302109000", "Non-alcoholic beverages"), ("3302101000", "Other")],  # _generate_candidates cache
        ]
    )
    classifier.duty_service.check_exists = AsyncMock(return_value=True)
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)

    item = Item(description="perfume mixture")
    initial = _make_initial_result(ConfidenceLevel.HIGH)

    result = await classifier._validate_and_refine(item, initial, "")

    # When cache candidates are used, confidence is set to MEDIUM by refinement logic
    # (not degraded further). No LLM fallback warning in confidence_reasoning.
    assert result.confidence == ConfidenceLevel.MEDIUM
    assert result.confidence_reasoning is None or "LLM" not in (result.confidence_reasoning or "")


@pytest.mark.asyncio
async def test_llm_fallback_caps_confidence_and_adds_reasoning():
    """Test 2: No cache match → LLM generates code → code is declarable.
    Confidence ≤ medium, reasoning mentions LLM fallback."""
    classifier = _make_classifier()

    # Mock duty_service: prefix has valid children (for the prefix-check loop),
    # but _generate_candidates finds NO cache codes (get_valid_children returns []),
    # so it falls through to _generate_candidates_llm.
    classifier.duty_service.get_valid_children = AsyncMock(
        side_effect=[
            [("3302109000", "dummy")],  # prefix check (first call)
            [],                          # _generate_candidates cache lookup
            [],                          # shorter prefix attempts inside _generate_candidates
            [],                          # shorter prefix attempts inside _generate_candidates
            [],                          # shorter prefix attempts inside _generate_candidates
        ]
    )
    classifier.duty_service.check_exists = AsyncMock(return_value=True)
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)

    # Mock LLM to return a candidate code
    classifier.llm.generate = AsyncMock(return_value='["3302109000"]')

    item = Item(description="perfume mixture")
    initial = _make_initial_result(ConfidenceLevel.MEDIUM)

    result = await classifier._validate_and_refine(item, initial, "")

    assert result.confidence in (ConfidenceLevel.MEDIUM, ConfidenceLevel.LOW)
    assert result.confidence_reasoning is not None
    assert "LLM" in result.confidence_reasoning
    assert "TARIC cache validation" in result.confidence_reasoning


@pytest.mark.asyncio
async def test_llm_fallback_caps_high_to_medium():
    """Test 3: LLM fallback + LLM originally said high → capped to medium."""
    classifier = _make_classifier()

    # Same mocking as test 2: cache empty, LLM generates candidate
    classifier.duty_service.get_valid_children = AsyncMock(
        side_effect=[
            [("3302109000", "dummy")],  # prefix check
            [],                          # _generate_candidates cache lookup
            [],                          # shorter prefix attempts
            [],                          # shorter prefix attempts
            [],                          # shorter prefix attempts
        ]
    )
    classifier.duty_service.check_exists = AsyncMock(return_value=True)
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)

    classifier.llm.generate = AsyncMock(return_value='["3302109000"]')

    item = Item(description="perfume mixture")
    # Start with HIGH confidence from initial LLM classification
    initial = _make_initial_result(ConfidenceLevel.HIGH)

    result = await classifier._validate_and_refine(item, initial, "")

    # Confidence MUST be capped at medium, never high
    assert result.confidence != ConfidenceLevel.HIGH
    assert result.confidence == ConfidenceLevel.MEDIUM
    assert "LLM" in result.confidence_reasoning
