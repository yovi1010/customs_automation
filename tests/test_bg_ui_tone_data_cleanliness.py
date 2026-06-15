"""Regression coverage for Bulgarian UI tone and strict data cleanliness."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat import fasthtml_routes as chat_routes
from app.pages.chat.fasthtml_routes import (
    ChatMessage,
    ClassificationState,
    OriginState,
    ValuationState,
    _draft_valuation_rows,
    _humanize_valuation_panel_item,
    valuation_prefill_from_source_text,
)
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.localization import prompt_response_instruction
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    OriginFlowResult,
    OriginSubStage,
    PendingValuationDocuments,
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


def test_bg_draft_valuation_rows_show_non_preferential_duty_totals() -> None:
    """Draft valuation ledger should show duty rate and estimated duty in amber."""

    set_lang("bg")
    rows = _draft_valuation_rows(
        {
            "base_price": 10000,
            "currency": "EUR",
            "invoice_total_payable": 10624,
            "invoice_date": "2026-06-12",
            "incoterm": "CIF",
            "incoterm_named_place": "Varna",
            "quantity": 5,
            "unit": "бройки",
            "detected_additions": {
                "transport_to_border": 500,
                "insurance": 124,
            },
            "is_related_party": False,
        },
        {
            "customs_value": 10624,
            "finality": "requires_review",
            "duty_rate": 2.7,
            "duty_amount": 286.848,
            "landed_cost_confidence": {
                "rate_choice": {
                    "selected_basis": "mfn",
                    "preferential_claimed": False,
                },
            },
        },
    )

    row_map = {label: (value, state) for label, value, state in rows}

    assert row_map["Непреференциална митническа ставка"] == ("2.70%", "pending")
    assert row_map["Прогнозно мито"] == ("€286.85", "pending")


def test_bg_draft_valuation_rows_label_preferential_duty_rate() -> None:
    """Preferential rate choices should be explicit in the draft valuation ledger."""

    set_lang("bg")
    rows = _draft_valuation_rows(
        {"base_price": 10000, "currency": "EUR"},
        {
            "customs_value": 10000,
            "finality": "requires_review",
            "duty_rate": 0,
            "duty_amount": 0,
            "landed_cost_confidence": {
                "rate_choice": {
                    "selected_basis": "preferential",
                    "preferential_claimed": True,
                },
            },
        },
    )

    row_map = {label: (value, state) for label, value, state in rows}

    assert row_map["Преференциална митническа ставка"] == ("0.00%", "pending")
    assert row_map["Прогнозно мито"] == ("€0.00", "pending")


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


def test_valuation_free_text_extraction_is_field_scoped_for_bg_and_en() -> None:
    """Chat Valuation should extract multilingual broker shorthand without cross-field pollution."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=None,
        currency=None,
        invoice_date=None,
        incoterm=None,
        missing_fields=[
            "invoice value",
            "freight",
            "insurance",
            "incoterm_named_place",
            "quantity",
            "unit",
            "commercial level",
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )
    examples = [
        (
            "Сума 10,000 евро. Транспорт - 500 евро, Застраховка - 250 евро, "
            "Incoterm - CIF, Пристанище - Бургас, Дата на фактура - 12/06/2026. "
            "Единици - бройка, Продажба - на едро.",
            "бройка",
            "wholesale",
        ),
        (
            "Invoice value EUR 10,000. Freight 500 EUR. Insurance 250 EUR. "
            "Incoterm CIF, destination port Burgas, invoice date 12/06/2026, "
            "unit pieces, wholesale sale.",
            "pcs",
            "wholesale",
        ),
    ]

    for message, expected_unit, expected_level in examples:
        updated, changed_fields = handler._merge_invoice_analysis_correction(analysis, message)

        assert updated.base_price == 10000.0
        assert updated.invoice_total_payable == 10750.0
        assert updated.invoice_total_includes_tax is False
        assert updated.currency == "EUR"
        assert updated.detected_additions["transport_to_border"] == 500.0
        assert updated.detected_additions["insurance"] == 250.0
        assert updated.incoterm == "CIF"
        assert updated.incoterm_named_place == "Burgas"
        assert updated.invoice_date == "2026-06-12"
        assert updated.unit == expected_unit
        assert updated.commercial_level == expected_level
        assert "invoice_value" in changed_fields
        assert "freight" in changed_fields
        assert "insurance" in changed_fields
        assert "incoterm_named_place" in changed_fields


def test_valuation_quantity_and_unit_replies_do_not_pollute_incoterm_place() -> None:
    """Quantity/unit follow-ups must not overwrite the Incoterm named place."""

    handler = _conversation_handler()

    assert handler._parse_quantity_and_unit("Количество на стоките - 10 батерии.") == (10.0, "батерии")
    assert handler._parse_quantity_and_unit("Quantity is 10 batteries.") == (10.0, "batteries")
    assert handler._parse_quantity_and_unit("Unit is pieces.") == (None, "pcs")
    assert handler._parse_quantity_and_unit("Количество на стоките - брой") == (None, "бройки")
    assert handler._parse_incoterm_named_place("Количество на стоките - брой", "CIF") is None
    assert handler._parse_incoterm_named_place("Unit is pieces.", "CIF") is None


@pytest.mark.asyncio
async def test_initial_valuation_turn_merges_deterministic_free_text_facts() -> None:
    """The first valuation turn should repair missed LLM facts before rendering the ledger."""

    handler = _conversation_handler()
    handler.valuation_service.analyze_invoice = AsyncMock(
        return_value=InvoiceAnalysis(
            base_price=None,
            currency=None,
            invoice_date=None,
            incoterm=None,
            detected_additions={},
            missing_fields=[
                "invoice value",
                "freight",
                "insurance",
                "incoterm_named_place",
                "quantity",
            ],
            confidence=ConfidenceLevel.MEDIUM,
        )
    )
    handler.valuation_service.generate_clarification_question = AsyncMock(
        return_value="Какво е количеството на стоките?"
    )
    session = SessionState(
        session_id="initial-valuation-merge",
        language="bg",
        stage=SessionStage.VALUATION,
        item=Item(
            description="Литиево-йонна батерия",
            taric_code="8507600018",
            country_of_origin="JP",
            language="bg",
        ),
    )

    await handler.handle_valuation(
        session,
        (
            "Сума 10,000 евро. Транспорт - 500 евро, Застраховка - 250 евро, "
            "Incoterm - CIF, Пристанище - Бургас, Дата на фактура - 12/06/2026. "
            "Единици - бройка, Продажба - на едро."
        ),
    )

    assert session.invoice_analysis is not None
    assert session.invoice_analysis.base_price == 10000.0
    assert session.invoice_analysis.invoice_total_payable == 10750.0
    assert session.invoice_analysis.detected_additions["transport_to_border"] == 500.0
    assert session.invoice_analysis.detected_additions["insurance"] == 250.0
    assert session.invoice_analysis.incoterm == "CIF"
    assert session.invoice_analysis.incoterm_named_place == "Burgas"
    assert session.invoice_analysis.unit == "бройка"
    assert session.invoice_analysis.missing_fields == ["quantity"]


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


def test_valuation_sources_show_origin_and_duty_basis_in_bg() -> None:
    """Duty source copy should explain origin and rate basis, not only show 0%."""

    set_lang("bg")
    valuation_html = to_xml(
        ValuationState(
            {
                "item": {"taric_code": "8507600018"},
                "valuation": {
                    "transaction_value": 10750,
                    "currency": "EUR",
                    "customs_value": 10750,
                    "valuation_method": "Method A - Transaction Value",
                    "finality": "final",
                    "duty_rate": 0,
                    "duty_amount": 0,
                    "landed_cost_confidence": {
                        "calculation_confidence": "medium",
                        "duty_rate_source": {
                            "source_type": "taric_service",
                            "source_name": "EU TARIC duty lookup",
                            "taric_code": "8507600018",
                            "origin_country": "JP",
                            "duty_rate": 0,
                            "duty_rate_unit": "percent",
                            "evidence_status": "present",
                        },
                        "rate_choice": {
                            "selected_basis": "preferential",
                            "preferential_claimed": True,
                        },
                    },
                },
            },
            include_header=False,
        )
    )

    assert "Произход: JP" in valuation_html
    assert "Източник: EU TARIC справка за мито" in valuation_html
    assert "Основа: преференциална ставка" in valuation_html


def test_bg_origin_panel_prunes_diagnostics_fake_citations_and_undetermined_loop() -> None:
    """Origin panel should show only user-facing evidence, not backend diagnostics."""

    set_lang("bg")
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "status": "likely_qualifies",
                    "confidence": "medium",
                    "explanation": "Preferential origin is supported.",
                    "warnings": [
                        "Origin vector retrieval disabled for this corpus; exact rules and FTS treaty text were used."
                    ],
                    "proof_of_origin": {
                        "accepted_proofs": ["Origin Declaration", "Statement on Invoice"],
                    },
                    "direct_transport": {"status": "present"},
                    "citations": [
                        {
                            "title": "Internal status",
                            "source": "Agreement",
                            "text": "present",
                        }
                    ],
                    "non_preferential_result": {
                        "origin_country_name": "Undetermined",
                        "confidence": "low",
                        "explanation": (
                            "Provide the final manufacturing country and the operations performed there "
                            "before relying on a non-preferential origin decision."
                        ),
                        "annex_22_01_warning": "Annex 22-01 list rules apply.",
                        "manual_review_required": True,
                        "non_preferential_certificate_may_be_required": True,
                        "certificate_warning": "Annex 22-02 certificate may be required.",
                    },
                    "evidence_checklist": {
                        "checklist_items": [
                            {
                                "label": "Критерий за изцяло получени стоки",
                                "status": "satisfied",
                                "evidence_status": "present",
                                "evidence_summary": "Wholly obtained status: True.",
                            },
                            {
                                "label": "Проверка за недостатъчни операции",
                                "status": "not_applicable",
                                "evidence_status": "not_applicable",
                                "evidence_summary": "No manufacturing notes supplied.",
                            },
                            {
                                "label": "Доказателство за произход",
                                "status": "review_required",
                                "evidence_status": "needs_review",
                                "evidence_summary": "Proof of origin supplied: origin_declaration.",
                            },
                            {
                                "label": "Директен транспорт / неманипулация",
                                "status": "review_required",
                                "evidence_status": "needs_review",
                                "evidence_summary": "Direct transport/non-alteration confirmed.",
                            },
                        ]
                    },
                }
            },
            include_header=False,
        )
    )

    assert "Диагностика на произхода" not in html
    assert "Origin vector retrieval" not in html
    assert "Legal citations" not in html
    assert "Internal status" not in html
    assert "Неопределено" not in html
    assert "Provide the final manufacturing country" not in html
    assert "Нужен е преглед по списъчните правила на Приложение 22-01" in html
    assert "Може да е нужен сертификат по Приложение 22-02" in html
    assert "Списък с доказателства за произход" in html
    assert "Изцяло получени: Да." in html
    assert "Доказателство за произход е декларирано" in html
    assert "Директният транспорт/неманипулацията са потвърдени" in html
    assert "Декларирано" in html
    assert html.count("Декларирано") >= 3
    assert "Неприложимо" not in html
    assert "Wholly obtained status" not in html
    assert "No manufacturing notes supplied" not in html


def test_bg_valuation_panel_localizes_quantity_and_uses_neutral_final_value() -> None:
    """Valuation panel should not leak English field keys or warning colors for final values."""

    set_lang("bg")
    pending_html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "transaction_value": 10000,
                    "currency": "EUR",
                    "customs_value": 10750,
                    "valuation_method": "Method A - Transaction Value",
                    "finality": "requires_input",
                    "missing_information": ["Quantity", "unit"],
                }
            },
            include_header=False,
        )
    )

    assert "Quantity" not in pending_html
    assert "количество" in pending_html
    assert "мерна единица" in pending_html

    final_html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "transaction_value": 10750,
                    "currency": "EUR",
                    "customs_value": 10750,
                    "valuation_method": "Method A - Transaction Value",
                    "finality": "final",
                    "duty_rate": 0,
                    "duty_amount": 0,
                }
            },
            include_header=False,
        )
    )

    assert "text-slate-900" in final_html
    assert "text-blue-600" not in final_html
    assert "vibe-duty-summary-metric-right" in final_html
    assert "Митническа ставка" in final_html
    assert "Прогнозно мито" in final_html


def test_bg_valuation_chat_renders_structured_input_form_for_missing_facts() -> None:
    """Valuation chat should offer structured inputs when core facts are missing."""

    set_lang("bg")
    html = to_xml(
        ChatMessage(
            {
                "id": 101,
                "role": "assistant",
                "content": "Попълнете липсващите данни за митническата стойност.",
                "module": "valuation",
                "data": json.dumps(
                    {
                        "stage": "valuation",
                        "invoice_analysis": {
                            "base_price": 10000,
                            "currency": "EUR",
                            "detected_additions": {
                                "transport_to_border": 500,
                                "insurance": 250,
                            },
                            "missing_fields": ["Incoterm", "quantity", "unit"],
                        },
                    }
                ),
            }
        )
    )

    assert "Детайли за доставката" in html
    assert "Условие на доставка (Incoterm)" in html
    assert "Стойност по фактура" in html
    assert "Транспорт до границата на ЕС" in html
    assert "Застраховка" in html
    assert "Количество" in html
    assert "Мерна единица" in html
    assert "vibeSubmitValuationForm" in html
    assert "value=\"10000\"" in html
    assert "value=\"500\"" in html
    assert "value=\"250\"" in html


def test_bg_valuation_rich_form_phrase_updates_quantity_unit_and_commercial_level() -> None:
    """The rich-form summary text should bind every submitted field back to facts."""

    handler = _conversation_handler()
    analysis = InvoiceAnalysis(
        base_price=10000,
        currency="EUR",
        invoice_date="2026-06-12",
        incoterm="CIF",
        incoterm_named_place="Burgas",
        detected_additions={"transport_to_border": 500, "insurance": 250},
        missing_fields=["Quantity", "unit", "commercial level"],
        confidence=ConfidenceLevel.MEDIUM,
    )

    updated, changed = handler._merge_invoice_analysis_correction(
        analysis,
        (
            "Количество: 5. Мерна единица: брой. Продажба: на едро."
        ),
    )

    assert updated.quantity == 5
    assert updated.unit == "бройки"
    assert updated.commercial_level == "wholesale"
    assert "quantity" in changed
    assert "unit" in changed
    assert "commercial_level" in changed
    assert updated.missing_fields == []
    assert handler._format_valuation_changed_fields(["commercial_level"], "bg") == "търговското ниво"

    english_analysis = analysis.model_copy(
        update={
            "quantity": None,
            "unit": None,
            "commercial_level": None,
            "missing_fields": ["quantity", "unit", "commercial level"],
        }
    )
    updated_en, changed_en = handler._merge_invoice_analysis_correction(
        english_analysis,
        "Quantity: 5. Unit: pieces. Sale level: wholesale.",
    )

    assert updated_en.quantity == 5
    assert updated_en.unit == "pcs"
    assert updated_en.commercial_level == "wholesale"
    assert {"quantity", "unit", "commercial_level"}.issubset(set(changed_en))
    assert updated_en.missing_fields == []


def test_bg_valuation_panel_localizes_missing_items_cascade_and_audit_labels() -> None:
    """Valuation panels should not leak backend English labels in Bulgarian."""

    set_lang("bg")
    draft_html = to_xml(
        ValuationState(
            {
                "invoice_analysis": {
                    "base_price": 10000,
                    "currency": "EUR",
                    "missing_fields": ["Total Invoice Value", "Invoice Date", "Quantity"],
                }
            },
            include_header=False,
        )
    )
    assert "Total Invoice Value" not in draft_html
    assert "Invoice Date" not in draft_html
    assert "Quantity" not in draft_html
    assert "стойност по фактурата" in draft_html
    assert "дата на фактурата" in draft_html
    assert "количество" in draft_html
    assert "vibe-draft-missing-single" not in draft_html

    final_html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "customs_value": 10750,
                    "currency": "EUR",
                    "valuation_method": "Method A - Transaction Value",
                    "finality": "final",
                    "duty_rate": 0,
                    "duty_amount": 0,
                    "breakdown": {
                        "steps": [
                            {
                                "label": "Invoice value (transaction price)",
                                "category": "base",
                                "eur_amount": 10000,
                            },
                            {
                                "label": "Transport to EU border (Art. 71§1(e))",
                                "category": "addition",
                                "eur_amount": 500,
                            },
                            {
                                "label": "Insurance (Art. 71§1(e))",
                                "category": "addition",
                                "eur_amount": 250,
                            },
                            {
                                "label": "Customs value (Art. 70 UCC)",
                                "category": "subtotal",
                                "eur_amount": 10750,
                            },
                        ]
                    },
                    "cascade_review": {
                        "methods": [
                            {
                                "method_code": "A",
                                "method_name": "Transaction Value",
                                "status": "selected",
                                "article": "UCC Article 70",
                            },
                            {
                                "method_code": "B",
                                "method_name": "Identical Goods",
                                "status": "skipped",
                                "article": "UCC Article 74(2)(a)",
                            },
                        ],
                    },
                }
            },
            include_header=False,
        )
    )

    assert "Transport to EU border" not in final_html
    assert "Insurance (Art." not in final_html
    assert "UCC Article" not in final_html
    assert "Транспорт до границата на ЕС" in final_html
    assert "Застраховка" in final_html
    assert "МКС чл. 70" in final_html
    assert "МКС чл. 74(2)(a)" in final_html


def test_bg_classification_chat_card_uses_final_taric_description() -> None:
    """The left chat card should not fall back to broad chapter text."""

    set_lang("bg")
    html = to_xml(
        ChatMessage(
            {
                "id": 102,
                "role": "assistant",
                "content": "Класификацията е завършена.",
                "module": "classification",
                "data": json.dumps(
                    {
                        "stage": "classification",
                        "classification": {
                            "taric_code": "8507600018",
                            "taric_code_formatted": "8507.60.00.18",
                            "description": (
                                "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ, ЕЛЕКТРОМАТЕРИАЛИ "
                                "И ТЕХНИТЕ ЧАСТИ"
                            ),
                            "confidence": "high",
                        },
                    }
                ),
            }
        )
    )

    assert "Блок от литиевойонни полимерни акумулатори" in html
    assert "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ" not in html


def test_bg_valuation_prompt_renders_light_form_without_invoice_analysis() -> None:
    """A manual Valuation prompt should expose the compact form even before extraction."""

    set_lang("bg")
    html = to_xml(
        ChatMessage(
            {
                "id": 103,
                "role": "assistant",
                "content": (
                    "Не виждам качени документи, които мога да използвам за "
                    "митническата стойност. Можете да въведете стойност по фактура, "
                    "транспорт, застраховка и Incoterm."
                ),
                "module": "valuation",
                "data": json.dumps({"stage": "valuation"}),
            }
        )
    )

    assert "Детайли за доставката" in html
    assert "Изчисли митническа стойност" in html
    assert "vibeSubmitValuationForm" in html


def test_bg_vehicle_hierarchy_displays_titles_for_used_car_codes() -> None:
    """Bulgarian hierarchy should not hide titles for common vehicle nodes."""

    set_lang("bg")
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8703229000",
                    "taric_code_formatted": "8703.22.90.00",
                    "description": "Used",
                    "confidence": "high",
                }
            },
            include_header=False,
        )
    )

    assert "Глава 87" in html
    assert "Автомобили, трактори, мотоциклети" in html
    assert "Позиция 87.03" in html
    assert "Автомобили и други моторни превозни средства" in html
    assert "Подпозиция 8703.22" in html
    assert "над 1 000 cm3" in html
    assert "КН код 8703.22.90" in html
    assert "Употребявани" in html


def test_bg_vehicle_hierarchy_uses_overrides_without_hierarchy_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Known Bulgarian hierarchy labels should render when fixture data is absent."""

    set_lang("bg")
    monkeypatch.setattr(chat_routes, "_hierarchy_data", [])
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8703229000",
                    "taric_code_formatted": "8703.22.90.00",
                    "description": "Used",
                    "confidence": "high",
                }
            },
            include_header=False,
        )
    )

    assert "Автомобили, трактори, мотоциклети" in html
    assert "Автомобили и други моторни превозни средства" in html
    assert "над 1 000 cm3" in html


def test_valuation_light_form_prefills_from_pending_invoice_text() -> None:
    """Recognized invoice text should seed the light form without a real analysis."""

    set_lang("bg")
    prefill = valuation_prefill_from_source_text(
        """
        --- inv_1.pdf ---
        Commercial Invoice
        Invoice Date: 12/06/2026
        Total amount: EUR 10000
        Incoterm: CIF Burgas
        Freight: 500 EUR
        Insurance: 250 EUR
        """
    )
    html = to_xml(
        ChatMessage(
            {
                "id": 105,
                "role": "assistant",
                "content": (
                    "Вече качихте `inv_1.pdf`. Разпознах търговска фактура. "
                    "За митническата стойност са полезни допълнителни данни."
                ),
                "module": "valuation",
                "data": json.dumps(
                    {
                        "stage": "valuation",
                        "valuation_prefill": prefill,
                    }
                ),
            }
        )
    )

    assert prefill["base_price"] == "10000"
    assert prefill["currency"] == "EUR"
    assert prefill["invoice_date"] == "2026-06-12"
    assert prefill["incoterm"] == "CIF"
    assert prefill["incoterm_named_place"] == "Burgas"
    assert prefill["detected_additions"] == {
        "transport_to_border": 500.0,
        "insurance": 250.0,
    }
    assert "value=\"10000\"" in html
    assert "value=\"2026-06-12\"" in html
    assert "value=\"Burgas\"" in html
    assert "value=\"500.0\"" in html
    assert "value=\"250.0\"" in html
    assert "value=\"CIF\" selected" in html
    assert "Разпознах търговска фактура" not in html
    assert "Моля, попълнете липсващата информация във формата по-долу." in html
    assert "vibe-rich-form-help-icon" in html


def test_valuation_sale_for_export_prompt_does_not_render_invoice_form() -> None:
    """Completed invoice facts should not re-open the form for Method A blockers."""

    set_lang("bg")
    handler = _conversation_handler()
    prompt = handler._valuation_structural_prompt(
        ValueError(
            "REQUIRES_MORE_INFO: Confirm that the transaction is a sale for export "
            "to the EU before filing Method A."
        ),
        "bg",
    )
    html = to_xml(
        ChatMessage(
            {
                "id": 7,
                "role": "assistant",
                "content": prompt,
                "module": "valuation",
                "data": json.dumps(
                    {
                        "stage": "valuation",
                        "needs_input": True,
                        "input_prompt": prompt,
                        "invoice_analysis": {
                            "base_price": 10000,
                            "currency": "EUR",
                            "invoice_date": "2026-06-12",
                            "incoterm": "CIF",
                            "incoterm_named_place": "Varna",
                            "quantity": 5,
                            "unit": "бройки",
                            "detected_additions": {
                                "transport_to_border": 500,
                                "insurance": 123,
                            },
                            "missing_fields": [],
                            "confidence": "medium",
                        },
                    }
                ),
            }
        )
    )

    assert "sale for export" not in prompt
    assert "продажба за износ към ЕС" in prompt
    assert "vibe-valuation-rich-form" not in html
    assert "За да изчисля финалната митническа стойност" not in html


def test_bg_method_a_optional_blockers_are_localized_and_explained() -> None:
    """Method A optional fact blockers should not leak English into Bulgarian chat."""

    handler = _conversation_handler()
    raw_blocker = (
        "Confirm whether buyer disposition/use restrictions exist before filing Method A. "
        "Confirm whether sale conditions with indeterminable value are present before filing Method A. "
        "Confirm whether resale proceeds accrue to the seller before filing Method A."
    )
    prompt = handler._valuation_structural_prompt(ValueError(raw_blocker), "bg")

    assert "Confirm whether" not in prompt
    assert "buyer disposition" not in prompt
    assert "indeterminable value" not in prompt
    assert "resale proceeds" not in prompt
    assert "Метод A" in prompt
    assert "ограничения" in prompt

    session = SessionState(
        session_id="bg-method-a-ledger",
        stage=SessionStage.VALUATION,
        language="bg",
        item=Item(
            description="Литиево-йонни батерии",
            taric_code="8507600018",
            country_of_origin="JP",
        ),
        invoice_analysis=InvoiceAnalysis(
            base_price=10000,
            currency="EUR",
            invoice_date="2026-06-12",
            incoterm="CIF",
            incoterm_named_place="Varna",
            quantity=10,
            unit="бройки",
            commercial_level="wholesale",
            detected_additions={"transport_to_border": 500, "insurance": 124},
            confidence=ConfidenceLevel.HIGH,
        ),
    )
    ledger = handler._valuation_fact_ledger_response(
        session,
        prompt,
        blockers=[
            raw_blocker,
            "buyer_restrictions_present",
            "indeterminable_conditions_present",
            "resale_proceeds",
            "confirmed duty rate is required before landed cost is final",
        ],
    )

    assert "Confirm whether" not in ledger
    assert "buyer_restrictions_present" not in ledger
    assert "indeterminable_conditions_present" not in ledger
    assert "resale_proceeds" not in ledger
    assert "confirmed duty rate" not in ledger
    assert "ограничения за използване или препродажба" in ledger
    assert "условия на сделката без определима стойност" in ledger
    assert "приходи от последваща препродажба" in ledger
    assert "митническа ставка" in ledger


def test_chat_autoscroll_targets_latest_message_not_old_form() -> None:
    """Typing after an earlier form should not scroll back to that form."""

    route_source = Path("app/pages/chat/fasthtml_routes.py").read_text(encoding="utf-8")

    assert "var target = chatArea.lastElementChild;" in route_source
    assert "querySelectorAll('.vibe-rich-chat-component')" not in route_source


def test_bg_origin_completion_is_localized_and_has_handoff_actions() -> None:
    """A completed Bulgarian Origin consultation should not append English engine text."""

    session = SessionState(
        session_id="bg-origin-complete",
        language="bg",
        stage=SessionStage.ORIGIN,
        classification=ClassificationResult(
            taric_code="8507600018",
            taric_code_formatted="8507.60.00.18",
            description="Литиево-йонни акумулатори",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Fixture",
        ),
        item=Item(
            description="Литиево-йонна батерия",
            taric_code="8507600018",
            country_of_origin="JP",
            language="bg",
        ),
    )
    session.conversation_context.source_country = "Япония"
    result = OriginFlowResult(
        status="preferential",
        trade_direction="import",
        agreement="EU-Japan Economic Partnership Agreement",
        explanation=(
            "Proof of origin is available under EU-Japan Economic Partnership Agreement "
            "and goods travelled directly from Japan. Preferential tariff treatment applies."
        ),
    )

    response = _conversation_handler().origin_conversation._map_result_to_response(
        session,
        result,
    )

    assert response.stage == SessionStage.VALUATION
    assert "Proof of origin is available" not in response.message
    assert "Налично е доказателство за произход" in response.message
    assert [action.label for action in response.suggested_actions] == [
        "Продължи към митническа стойност",
        "Нова сесия",
    ]
    assert response.suggested_actions[0].target_tab == "valuation"


def test_bg_non_qualifying_origin_completion_offers_documents_and_new_session() -> None:
    """A negative terminal Origin outcome should offer documents, not valuation first."""

    session = SessionState(
        session_id="bg-origin-negative",
        language="bg",
        stage=SessionStage.ORIGIN,
    )
    result = OriginFlowResult(
        status="non_preferential",
        trade_direction="import",
        agreement="EU-Japan Economic Partnership Agreement",
        explanation="Provide the final manufacturing country before relying on origin.",
    )

    response = _conversation_handler().origin_conversation._map_result_to_response(
        session,
        result,
    )

    assert [action.label for action in response.suggested_actions] == [
        "Добави документи",
        "Нова сесия",
    ]
    assert response.suggested_actions[0].id == "try_another_upload"


def test_suggested_new_session_action_clears_session_from_chip() -> None:
    """The New session quick reply should call the clear-session helper."""

    html = to_xml(
        ChatMessage(
            {
                "id": 104,
                "role": "assistant",
                "content": "Готово.",
                "module": "origin",
                "data": json.dumps(
                    {
                        "stage": "origin",
                        "suggested_actions": [
                            {
                                "id": "start_new_session",
                                "label": "Нова сесия",
                                "target_tab": "classification",
                                "message": "Започни нова сесия",
                            }
                        ],
                    }
                ),
            },
            show_suggested_actions=True,
        )
    )

    assert "vibeStartNewSession()" in html
    assert "vibeSendSuggestedAction" not in html


def test_bg_valuation_mismatch_warning_uses_concise_classified_goods() -> None:
    """Mismatch warnings should not repeat inherited hierarchy descriptions."""

    handler = _conversation_handler()
    session = SessionState(
        session_id="bg-mismatch",
        language="bg",
        stage=SessionStage.VALUATION,
        classification=ClassificationResult(
            taric_code="8507600018",
            taric_code_formatted="8507.60.00.18",
            description=(
                "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ, ЕЛЕКТРОМАТЕРИАЛИ И ТЕХНИТЕ ЧАСТИ; "
                "Електрически акумулатори; Литиево-йонни"
            ),
            confidence=ConfidenceLevel.HIGH,
            reasoning="Fixture",
        ),
        item=Item(
            description="Литиево-йонна батерия",
            taric_code="8507600018",
            language="bg",
        ),
    )
    pending = PendingValuationDocuments(
        filenames=["inv_1.pdf"],
        goods_descriptions=["Ford Fusion 2017 Accidented Vehicle for Export"],
    )

    mismatch = handler._valuation_document_mismatch(session, pending)

    assert mismatch is not None
    response = handler._valuation_document_mismatch_response(session, pending, mismatch)
    assert "Литиево-йонна батерия" in response.message
    assert "ЕЛЕКТРИЧЕСКИ МАШИНИ" not in response.message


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
