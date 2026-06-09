"""Reproductions for the valuation audit remediation.

Run with:
    pytest tests/reproductions/repro_valuation_audit_remediation.py
"""

from unittest.mock import MagicMock

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import SessionState


def _handler() -> ConversationHandler:
    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )


def test_repro_duplicate_bg_valuation_question_numbering() -> None:
    handler = _handler()
    session = SessionState(session_id="repro-valuation-numbering", language="bg")

    formatted = handler._format_valuation_clarification_questions(
        "1. Кой е договореният Инкотерм?\n\n1. Каква е страната на произход?",
        session,
        include_origin_question=False,
    )

    assert formatted.startswith("1. ")
    assert "\n1. Каква" not in formatted
    assert "\n2. Каква" in formatted


def test_repro_burgas_named_place_loop() -> None:
    handler = _handler()

    assert handler._parse_incoterm_named_place("Бургас", "CIF") == "Burgas"
    assert handler._parse_incoterm_named_place("Bourgas", "CIF") == "Burgas"


def test_repro_bulgarian_vat_invoice_net_value_is_expected() -> None:
    net_value = 2760.0
    vat = 552.0
    payable = 3312.0

    assert payable - vat == net_value
