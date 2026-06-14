"""Reproduce chat-flow audit regressions from 2026-06-14 screenshots.

Run:
    python tests/reproductions/repro_chat_audit_20260614.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from app.i18n import set_lang  # noqa: E402
from app.pages.chat import fasthtml_routes as routes  # noqa: E402
from customs_assistant.core.conversation import ConversationHandler  # noqa: E402
from customs_assistant.core.fact_builders import ValuationCanonicalFacts  # noqa: E402
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis, Item, SessionState  # noqa: E402


def test_classification_panel_uses_final_leaf_text_only() -> None:
    """Classification panel should not display inherited parent text as final text."""

    try:
        set_lang("bg")
        html = to_xml(
            routes.ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600018",
                        "taric_code_formatted": "8507.60.00.18",
                        "description": (
                            "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ, ЕЛЕКТРОМАТЕРИАЛИ "
                            "И ТЕХНИТЕ ЧАСТИ"
                        ),
                        "confidence": "high",
                        "reasoning": "Класифицирано по описание на продукта.",
                        "alternatives": [
                            {
                                "code": "8507600010",
                                "description": (
                                    "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ: "
                                    "Литиево-йонни акумулатори: За гражданската авиация"
                                ),
                                "reason_rejected": (
                                    "Rejected: A more specific category was selected for this product."
                                ),
                            }
                        ],
                    }
                },
                include_header=False,
            )
        )
    finally:
        set_lang("en")

    assert "Блок от литиевойонни полимерни акумулатори" in html
    assert "електроенергия от позиция 8703" in html
    assert "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ" not in html
    assert "гражданската авиация" in html
    assert "<details" not in html


def test_origin_non_preferential_companion_is_localized() -> None:
    """Origin panel should label non-preferential output as a separate companion check."""

    try:
        set_lang("bg")
        html = to_xml(
            routes._render_non_preferential_result(
                {
                    "origin_country_name": "Undetermined",
                    "origin_country": "undetermined",
                    "confidence": "low",
                    "rule_applied": "Art. 60 pre-check",
                    "explanation": "Missing final manufacturing location.",
                    "manual_review_required": True,
                    "annex_22_01_warning": "Annex 22-01 list-rule review required.",
                }
            )
        )
    finally:
        set_lang("en")

    assert "Непреференциална съпътстваща проверка" in html
    assert "Non-preferential origin" not in html
    assert "не отменя преференциалния статус" in html


def test_chat_valuation_does_not_default_transport_to_cpt() -> None:
    """Transport cost without an explicit Incoterm should not silently become CPT."""

    analysis = InvoiceAnalysis(
        base_price=10000,
        currency="EUR",
        invoice_date="2026-06-14",
        detected_additions={"transport_to_border": 250.0, "insurance": 500.0},
        confidence=ConfidenceLevel.MEDIUM,
    )

    val_input = ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    assert val_input.incoterm is None
    assert val_input.freight_to_eu_border is not None
    assert val_input.insurance_cost is not None


def test_bg_valuation_missing_facts_are_parsed_from_hyphenated_reply() -> None:
    """Bulgarian hyphenated missing-fact replies should update structured facts."""

    handler = ConversationHandler(
        classifier=object(),
        ecj_search=object(),
        origin_engine=object(),
        valuation_orchestrator=object(),
        context_extractor=object(),
        response_formatter=object(),
    )
    session = SessionState(
        session_id="audit-bg-missing-facts",
        language="bg",
        item=Item(description="Battery", taric_code="8507600018", language="bg"),
    )
    message = (
        "Дата на фактурата - 14/06/2026, Количество - 10 бройки, "
        "Продажба на прекупвач, Държава на произход - Япония"
    )

    assert handler._apply_valuation_country_hint(session, message) is True
    assert session.item is not None
    assert session.item.country_of_origin == "JP"

    analysis = InvoiceAnalysis(
        base_price=10000,
        currency="EUR",
        missing_fields=["invoice_date", "quantity", "unit", "commercial_level"],
        confidence=ConfidenceLevel.MEDIUM,
    )
    updated, changed = handler._merge_invoice_analysis_correction(analysis, message)

    assert updated.invoice_date == "2026-06-14"
    assert updated.quantity == 10
    assert updated.unit == "бройки"
    assert updated.commercial_level == "distributor"
    assert set(changed) >= {"invoice_date", "quantity", "unit", "commercial_level"}


def main() -> None:
    """Run all reproduction assertions."""

    test_classification_panel_uses_final_leaf_text_only()
    test_origin_non_preferential_companion_is_localized()
    test_chat_valuation_does_not_default_transport_to_cpt()
    test_bg_valuation_missing_facts_are_parsed_from_hyphenated_reply()


if __name__ == "__main__":
    main()
