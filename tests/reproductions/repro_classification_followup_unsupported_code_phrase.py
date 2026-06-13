"""Reproduce unsupported code replacement leaking into Bulgarian code grammar."""

from unittest.mock import MagicMock

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    SessionState,
)


def test_bg_unsupported_comparison_code_replacement_is_not_formatted_as_code() -> None:
    """Unsupported comparison code should not become a fake code in chat copy."""

    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )
    session = SessionState(
        session_id="repro-bg-unsupported-code-copy",
        language="bg",
        classification=ClassificationResult(
            taric_code="8703329000",
            taric_code_formatted="8703.32.90.00",
            description="Употребяван автомобил с дизелов двигател над 1500 cm3",
            confidence=ConfidenceLevel.MEDIUM,
            reasoning="Класирането е въз основа на вида двигател и обема.",
        ),
    )

    draft = (
        "Кодът `8703.23.90.00` не е приложим за Вашия случай, тъй като той се "
        "отнася за превозни средства с бензинов двигател. Класирането в код "
        "`8703.32.90.00` е правилно според записаните факти."
    )

    answer, stripped = handler._validate_classification_followup_answer(
        session,
        draft,
        [],
        referenced_codes=["8703239000"],
    )

    assert stripped == 0
    assert "Кодът `Нямам авторитетни данни" not in answer
    assert "`Нямам авторитетни данни" not in answer
    assert "`8703.23.90.00`" in answer
    assert "`8703.32.90.00`" in answer
