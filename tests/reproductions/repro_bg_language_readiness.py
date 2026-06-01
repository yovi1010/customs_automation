"""Reproduce Bulgarian degraded-state localization gaps.

Run from the repository root:
    python tests/reproductions/repro_bg_language_readiness.py
"""

# ruff: noqa: E402, RUF001

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ClassificationTurnIntent,
    ConfidenceLevel,
    SessionState,
)
from customs_assistant.origin.non_preferential_lite import determine_non_preferential_origin
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


def reproduce_classifier_bulgarian_regex_fallback() -> None:
    """Malformed Bulgarian LLM text should still parse Bulgarian labels."""

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine"),
        patch("customs_assistant.classification.classifier.ECJSearchEngine"),
    ):
        classifier = TARICClassifier(llm_provider=MagicMock())

    result = classifier._parse_response(
        "TARIC код: 9403601000\nОписание: Дървена маса\nОбосновка: основен материал дърво",
        language="bg",
    )

    assert result.taric_code == "9403601000"
    assert result.description == "Дървена маса"


def reproduce_bulgarian_deterministic_followup() -> None:
    """Chat follow-up fallback should not switch a Bulgarian session to English."""

    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )
    session = SessionState(
        session_id="repro-bg",
        language="bg",
        classification=ClassificationResult(
            taric_code="9403601000",
            taric_code_formatted="9403.60.10.00",
            description="Дървена маса",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Класифицира се като дървена мебел.",
        ),
    )
    response = handler._deterministic_classification_followup(
        session,
        "Защо?",
        ClassificationTurnIntent(turn_type="result_question"),
        [],
    )

    assert "Текущият резултат" in response
    assert "The current result" not in response


async def reproduce_valuation_and_origin_failure_fallbacks() -> None:
    """Valuation and origin exception fallbacks should honor language='bg'."""

    llm_provider = MagicMock()
    llm_provider.generate_json = AsyncMock(side_effect=RuntimeError("provider down"))
    orchestrator = ValuationOrchestrator(llm_provider=llm_provider)

    analysis = await orchestrator.analyze_invoice("Фактура", language="bg")
    assert analysis.missing_fields == ["Анализът на фактурата е неуспешен"]

    provider = MagicMock()
    provider.generate = AsyncMock(side_effect=RuntimeError("provider down"))
    with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=provider):
        result = await determine_non_preferential_origin(
            product_description="Дървена маса",
            hs_code="9403",
            manufacturing_description="Производство в България",
            language="bg",
        )

    assert "не можа да бъде определен" in result.explanation
    assert "could not be determined" not in result.explanation


def main() -> None:
    """Run all reproduction checks."""

    reproduce_classifier_bulgarian_regex_fallback()
    reproduce_bulgarian_deterministic_followup()
    asyncio.run(reproduce_valuation_and_origin_failure_fallbacks())


if __name__ == "__main__":
    main()
