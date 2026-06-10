"""CA-P1 classification correctness regression tests."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.classification.classifier import (
    CLASSIFICATION_PROMPT_TEMPLATE,
    CLASSIFICATION_SYSTEM_PROMPT,
    TARICClassifier,
)
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
)


def _classifier() -> TARICClassifier:
    with patch("customs_assistant.classification.classifier.BTISearchEngine"), patch(
        "customs_assistant.classification.classifier.ECJSearchEngine"
    ):
        return TARICClassifier(llm_provider=MagicMock())


def _result(code: str, description: str = "Test product") -> ClassificationResult:
    return ClassificationResult(
        taric_code=code,
        taric_code_formatted=TARICClassifier._format_code(code),
        description=description,
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="GIR 1 candidate requires validation.",
    )


def test_score_specificity_ranks_specific_description_above_other() -> None:
    classifier = _classifier()

    specific = classifier._score_specificity(
        "8528720010",
        "Reception apparatus for television, colour, with built-in tuner",
    )
    residual = classifier._score_specificity(
        "8528720090",
        "Other reception apparatus for television",
    )

    assert specific > residual


@pytest.mark.parametrize(
    "generic_description",
    [
        "Autres articles",
        "Sonstige Waren",
        "Други изделия",
        "Altri apparecchi",
        "Otros aparatos",
    ],
)
def test_score_specificity_penalizes_multilingual_generic_terms(generic_description: str) -> None:
    classifier = _classifier()

    generic = classifier._score_specificity("9403999090", generic_description)
    specific = classifier._score_specificity("9403991010", "Wooden table tops, lacquered")

    assert specific > generic


def test_parse_response_keeps_short_code_unpadded() -> None:
    classifier = _classifier()

    result = classifier._parse_response(
        json.dumps(
            {
                "taric_code": "330210",
                "description": "Mixtures of odoriferous substances",
                "confidence": "medium",
                "reasoning": "HS 3302 applies, CN refinement still needed.",
                "alternatives": [],
                "legal_notes_used": [],
                "needs_clarification": False,
            }
        )
    )

    assert result.taric_code == "330210"
    assert result.taric_code_formatted == "3302.10"
    assert result.debug_metadata["extracted_code_length"] == 6


@pytest.mark.asyncio
async def test_six_digit_response_triggers_refinement_not_blind_padding() -> None:
    classifier = _classifier()
    classifier.duty_service.get_valid_children = AsyncMock(return_value=[("3302101000", "Food preparations")])
    classifier.duty_service.check_exists = AsyncMock(return_value=True)
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)
    classifier._generate_candidates = AsyncMock(return_value=([("3302101000", "Food preparations")], False))

    result = await classifier._validate_and_refine(
        Item(description="vanilla flavour mixture for food manufacturing"),
        _result("330210", "Odoriferous mixtures"),
        "context",
    )

    assert result.taric_code == "3302101000"
    assert result.taric_code != "3302100000"
    assert result.debug_metadata["fallback_reason"] == "refined_from_invalid_or_incomplete_code"


@pytest.mark.asyncio
async def test_wrong_non_zero_suffix_checks_children_when_ambiguous() -> None:
    classifier = _classifier()
    classifier.duty_service.get_valid_children = AsyncMock(
        side_effect=[
            [],
            [
                ("8528720090", "Other reception apparatus for television"),
                ("8528720010", "Reception apparatus for television, with built-in tuner"),
            ],
        ]
    )
    classifier.duty_service.check_exists = AsyncMock(return_value=True)
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)
    classifier._generate_candidates = AsyncMock(
        return_value=(
            [
                ("8528720010", "Reception apparatus for television, with built-in tuner"),
                ("8528720090", "Other reception apparatus for television"),
            ],
            False,
        )
    )

    result = await classifier._validate_and_refine(
        Item(description="55 inch television with built-in tuner"),
        _result("8528720099", "Television"),
        "context",
    )

    assert result.taric_code == "8528720010"
    assert any(alternative.code == "8528720090" for alternative in result.alternatives)


@pytest.mark.asyncio
async def test_existing_valid_zero_suffix_without_children_remains_accepted() -> None:
    classifier = _classifier()
    classifier.duty_service.get_valid_children = AsyncMock(return_value=[])
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)

    result = await classifier._resolve_additional_digits(
        Item(description="validated leaf product"),
        _result("3302100000", "Mixtures of odoriferous substances"),
    )

    assert result.taric_code == "3302100000"
    assert result.taric_code_formatted == "3302.10.00.00"


def test_gir_3b_prompt_snapshot_contains_expanded_factor_language() -> None:
    prompt_text = f"{CLASSIFICATION_SYSTEM_PROMPT}\n{CLASSIFICATION_PROMPT_TEMPLATE}".lower()

    for phrase in [
        "function of each component",
        "marketing/presentation",
        "end-use",
        "consumer perception",
        "value, weight, quantity",
        "why gir 1 did not resolve",
        "gir_rule_applied",
        "essential_character_factors",
        "missing_classification_attributes",
        "strict json array",
        "engine capacity (cc)",
        "fuel type",
    ]:
        assert phrase in prompt_text


@pytest.mark.parametrize(
    ("description", "accepted", "rejected"),
    [
        ("Christmas retail set with candle, ceramic holder, and ribbon", "9505109000", "6912002990"),
        ("Printer sold with starter ink cartridge bundle", "8443321000", "3215907000"),
        ("Flat-pack wardrobe with screws and assembly hardware", "9403500000", "7318150000"),
        ("Composite textile and plastic phone pouch", "4202929890", "6307909899"),
        ("Hand tool set with fitted carrying case", "8206000000", "4202125000"),
    ],
)
def test_composite_golden_response_carries_gir_3b_factor_analysis(
    description: str,
    accepted: str,
    rejected: str,
) -> None:
    classifier = _classifier()

    result = classifier._parse_response(
        json.dumps(
            {
                "taric_code": accepted,
                "description": description,
                "confidence": "medium",
                "confidence_reasoning": "Composite article requires essential-character review.",
                "missing_classification_attributes": [
                    "principal component value",
                    "principal component weight",
                ],
                "reasoning": (
                    "GIR 1 and legal notes were checked but no single heading covers "
                    "the full retail set. GIR 3(b) applies after comparing plausible headings."
                ),
                "gir_rule_applied": "GIR 3(b)",
                "essential_character_factors": [
                    "function: main component provides the principal use",
                    "marketing/presentation: sold as one retail set",
                    "end-use: consumer uses the set together",
                    "consumer perception: perceived as the accepted article",
                    "value/weight/quantity/role: accepted component predominates",
                ],
                "alternatives": [
                    {
                        "code": rejected,
                        "description": "Rejected plausible heading",
                        "reason_rejected": "Rejected after essential-character comparison.",
                    }
                ],
                "legal_notes_used": ["GIR 1", "GIR 3(b)"],
                "needs_clarification": False,
            }
        )
    )

    assert result.gir_rule_applied == "GIR 3(b)"
    assert len(result.essential_character_factors) >= 5
    assert result.missing_classification_attributes == [
        "principal component value",
        "principal component weight",
    ]
    assert result.alternatives[0].code == rejected
    assert "GIR 1" in result.reasoning
