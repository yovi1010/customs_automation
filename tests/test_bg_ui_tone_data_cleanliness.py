"""Regression coverage for Bulgarian UI tone and strict data cleanliness."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import (
    OriginState,
    ValuationState,
    _draft_valuation_rows,
    _humanize_valuation_panel_item,
)
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.localization import prompt_response_instruction
from customs_assistant.core.models import (
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    OriginSubStage,
    SessionStage,
    SessionState,
    ValuationSubStage,
)
from customs_assistant.valuation.method_common import normalize_country_of_origin
from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.valuation.prompts import INVOICE_ANALYSIS_PROMPT, MISSING_DATA_EXTRACTION_PROMPT


def _conversation_handler() -> ConversationHandler:
    """Return a conversation handler with mocked collaborators."""

    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )


def test_bg_prompt_instructions_enforce_tone_and_schema_cleanliness() -> None:
    """Bulgarian prompts should forbid English and dirty structured fields."""

    language_instruction = prompt_response_instruction("bg")

    assert "Never respond in English" in language_instruction
    assert "Do NOT expose internal technical routing" in language_instruction
    assert "specificity score -10.00" in language_instruction
    assert "No Conversational Data" in MISSING_DATA_EXTRACTION_PROMPT
    assert '"incoterm": "CIF - Какви данни липсват?"' in MISSING_DATA_EXTRACTION_PROMPT
    assert INVOICE_ANALYSIS_PROMPT.format(invoice_text="Invoice text")


def test_draft_valuation_rows_strip_conversational_incoterm_place() -> None:
    """Incoterm rows must not append questions or conversational text."""

    set_lang("bg")
    rows = _draft_valuation_rows(
        {
            "base_price": 9100,
            "currency": "CAD",
            "invoice_date": "2019-06-11",
            "incoterm": "CIF",
            "incoterm_named_place": "Какви данни липсват?",
        },
        {},
    )

    values = "\n".join(value for _, value, _ in rows)

    assert "CIF - Какви данни липсват?" not in values
    assert "CIF" in values


def test_valuation_bare_country_reply_is_not_incoterm_named_place() -> None:
    """A compact country reply should satisfy origin, not pollute Incoterm data."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=9100,
        currency="CAD",
        invoice_date="2019-06-11",
        incoterm="CIF",
        missing_fields=["country_of_origin"],
        confidence=ConfidenceLevel.HIGH,
    )

    updated, changed_fields = handler._merge_invoice_analysis_correction(analysis, "В Канада")

    assert changed_fields == []
    assert updated.incoterm_named_place is None
    assert handler._parse_incoterm_named_place("CIF Burgas", "CIF") == "Burgas"

    session = SessionState(
        session_id="valuation-country-reply",
        language="bg",
        stage=SessionStage.VALUATION,
        valuation_substage=ValuationSubStage.ASK_ORIGIN_COUNTRY,
        item=Item(description="Литиево-йонна батерия", taric_code="8507600015", language="bg"),
        invoice_analysis=analysis,
    )

    assert handler._apply_valuation_country_reply(session, "В Канада") is True
    assert session.item is not None
    assert session.item.country_of_origin == "CA"
    assert handler._parse_bare_country_reply("The goods are from China") == "China"


def test_valuation_country_normalization_uses_multilingual_country_aliases() -> None:
    """Duty lookup normalization should understand the same aliases as core country parsing."""

    assert normalize_country_of_origin("Канада") == "CA"
    assert normalize_country_of_origin("Япония") == "JP"
    assert normalize_country_of_origin("Canada") == "CA"


def test_bg_right_panel_maps_origin_and_valuation_fallback_copy() -> None:
    """Right-panel degraded states should render Bulgarian broker-facing labels."""

    set_lang("bg")
    origin_html = to_xml(
        OriginState(
            {
                "origin": {
                    "status": "requires_more_info",
                    "missing_information": ["bill of materials with component origin and value breakdown"],
                    "warnings": [
                        "Preference claim is unsupported without the missing origin evidence.; "
                        "Use MFN/non-preferential treatment for valuation unless evidence is later supplied."
                    ],
                }
            },
            include_header=False,
        )
    )

    assert "Missing information" not in origin_html
    assert "Origin diagnostics" not in origin_html
    assert "Preference claim is unsupported" not in origin_html
    assert "Липсваща информация" in origin_html

    valuation_html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "transaction_value": 6086.14,
                    "currency": "EUR",
                    "customs_value": 6086.14,
                    "valuation_method": "Method A - Transaction Value",
                    "finality": "requires_input",
                    "missing_information": ["duty_rate"],
                    "calculation_blockers": [
                        "TARIC duty lookup returned no result. Cannot produce a compliant landed cost without a confirmed duty rate."
                    ],
                }
            },
            include_header=False,
        )
    )

    assert "TARIC duty lookup returned no result" not in valuation_html
    assert "Method A - Transaction Value" not in valuation_html
    assert "Метод A - стойност на сделката" in valuation_html
    assert "Окончателна митническа стойност" not in valuation_html
    assert "Изчислена митническа стойност" in valuation_html
    assert "консултативно" in valuation_html
    assert "text-amber-700" in valuation_html
    assert _humanize_valuation_panel_item("duty_rate") == "митническа ставка"


def test_origin_no_more_info_uses_terminal_non_preferential_state() -> None:
    """Moving from Origin to Valuation should not leave Origin pending."""

    session = SessionState(
        session_id="bg-terminal-origin",
        language="bg",
        stage=SessionStage.ORIGIN,
        item=Item(
            description="Литиево-йонна батерия",
            taric_code="8507600015",
            country_of_origin="JP",
            language="bg",
        ),
    )
    session.conversation_context.trade_agreement = "EU-Japan Economic Partnership Agreement"
    session.conversation_context.source_country = "Япония"

    response = _conversation_handler().origin_conversation._complete_without_more_origin_info(
        session,
        OriginSubStage.ASK_BOM,
    )

    assert response.stage == SessionStage.VALUATION
    assert session.origin is not None
    assert session.origin.status == "likely_does_not_qualify"
    assert session.origin.finality == "requires_review"
    assert session.origin.preference_eligible is False
    assert "Пристъпваме към оценка на митническата стойност" in response.message
    assert "I will move on to valuation" not in response.message


@pytest.mark.asyncio
async def test_valuation_invoice_analysis_sanitizes_dirty_structured_fields() -> None:
    """LLM extraction values should be cleaned before entering InvoiceAnalysis."""

    orchestrator = ValuationOrchestrator()
    orchestrator._llm_provider = MagicMock()
    orchestrator._llm_provider.generate_json = AsyncMock(
        return_value={
            "base_price": 9100,
            "net_goods_value": None,
            "tax_vat_amount": 0,
            "invoice_total_payable": 9100,
            "invoice_total_includes_tax": False,
            "currency": "CAD - please confirm",
            "invoice_date": "2019-06-11",
            "incoterm": "CIF - Какви данни липсват?",
            "incoterm_named_place": "Какви данни липсват?",
            "quantity": 4,
            "unit": "vehicles",
            "commercial_level": None,
            "detected_additions": {},
            "detected_deductions": {},
            "is_related_party": False,
            "missing_fields": [],
        }
    )

    analysis = await orchestrator.analyze_invoice("Invoice", language="bg")

    assert analysis.confidence is ConfidenceLevel.HIGH
    assert analysis.currency == "CAD"
    assert analysis.incoterm == "CIF"
    assert analysis.incoterm_named_place is None
