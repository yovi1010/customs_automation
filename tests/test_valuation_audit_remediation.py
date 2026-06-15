from decimal import Decimal
from unittest.mock import MagicMock

import pytest

from app.pages.chat import fasthtml_routes as chat_routes
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis, SessionState


def _handler() -> ConversationHandler:
    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )


def test_bg_valuation_clarification_numbering_is_app_controlled() -> None:
    """LLM duplicate numbering should be replaced by sequential app numbering."""

    handler = _handler()
    session = SessionState(session_id="valuation-numbering", language="bg")

    question = (
        "За да мога да определя точната митническа стойност:\n"
        "1. Кой е договореният Инкотерм?\n\n"
        "1. Каква е страната на произход?"
    )

    formatted = handler._format_valuation_clarification_questions(
        question,
        session,
        include_origin_question=True,
    )

    assert formatted.count("1.") == 1
    assert formatted.count("2.") == 1
    assert formatted.count("3.") == 1


def test_bare_burgas_answers_satisfy_incoterm_named_place() -> None:
    """Short Bulgarian/English place answers should parse after a CIF prompt."""

    handler = _handler()

    assert handler._parse_incoterm_named_place("Бургас", "CIF") == "Burgas"
    assert handler._parse_incoterm_named_place("в Бургас", "CIF") == "Burgas"
    assert handler._parse_incoterm_named_place("Bourgas", "CIF") == "Burgas"
    assert handler._parse_incoterm_named_place("Варна", "CIF") == "Varna"


def test_bg_valuation_cost_blocker_is_localized() -> None:
    """Strict freight and insurance blockers should not leak English in Bulgarian."""

    handler = _handler()

    prompt = handler._valuation_structural_prompt(
        ValueError(
            "BLOCKED: The valuation flow still needs explicit freight cost to the EU border "
            "and insurance cost. Please provide these details before we calculate the customs value."
        ),
        "bg",
    )

    assert "freight cost to the EU border" not in prompt
    assert "insurance cost" not in prompt
    assert "customs value" not in prompt
    assert "транспорт до границата на ЕС" in prompt
    assert "застраховката" in prompt


def test_chat_draft_panel_displays_vat_aware_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chat draft should show VAT-exclusive commercial value separately."""

    monkeypatch.setattr(chat_routes, "get_lang", lambda: "bg")
    analysis = InvoiceAnalysis(
        base_price=2760.0,
        net_goods_value=2760.0,
        tax_vat_amount=552.0,
        invoice_total_payable=3312.0,
        invoice_total_includes_tax=True,
        currency="BGN",
        invoice_date="2017-02-26",
        confidence=ConfidenceLevel.MEDIUM,
    )

    rows = chat_routes._draft_valuation_rows(
        analysis,
        {
            "customs_value": Decimal("0"),
            "finality": "requires_input",
        },
    )
    labels = [label for label, _value, _state in rows]
    values = [value for _label, value, _state in rows]

    assert "Нетна търговска стойност (без ДДС)" in labels
    assert "ДДС / данък" in labels
    assert "Сума за плащане по фактура" in labels
    assert "2,760.00 BGN" in values
    assert "552.00 BGN" in values
    assert "3,312.00 BGN" in values
