"""Reproduce follow-up chat audit regressions from 2026-06-14 screenshots.

Run:
    python tests/reproductions/repro_chat_audit_followup_20260614.py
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
from customs_assistant.core.models import (  # noqa: E402
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    OriginResult,
    SessionState,
)


def test_bg_classification_surface_does_not_show_english_fallbacks() -> None:
    """Bulgarian classification UI must not fall back to English hierarchy/reasoning."""

    try:
        set_lang("bg")
        html = to_xml(
            routes.ClassificationState(
                {
                    "classification": {
                        "taric_code": "6109100010",
                        "taric_code_formatted": "6109.10.00.10",
                        "description": "Тениски от памук",
                        "confidence": "medium",
                        "reasoning": (
                            "The classification is based on the description 'cotton T-shirt'. "
                            "The material is cotton."
                        ),
                        "alternatives": [
                            {
                                "code": "6109902000",
                                "description": (
                                    "T-shirts, singlets and other vests, knitted or crocheted, "
                                    "of other textile materials"
                                ),
                                "reason_rejected": (
                                    "Rejected: The product is explicitly described as cotton, "
                                    "making 6109.10 more specific than the residual category 6109.90."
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

    assert "The classification is based" not in html
    assert "Articles of apparel" not in html
    assert "T-shirts, singlets" not in html
    assert "The product is explicitly described" not in html
    assert "Отхвърлен:" in html


def test_bg_taric_8507600018_uses_complete_leaf_text() -> None:
    """TARIC 8507.60.00.18 should display the complete final-code text."""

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
                    }
                },
                include_header=False,
            )
        )
    finally:
        set_lang("en")

    assert "Блок от литиевойонни полимерни акумулатори" in html
    assert "с 6 модула с 90 клетки или повече" in html
    assert "електроенергия от позиция 8703" in html
    assert "ЕЛЕКТРИЧЕСКИ МАШИНИ И АПАРАТИ" not in html


def test_short_alternative_definition_is_not_duplicated() -> None:
    """View-more should only render when the preview text is truncated."""

    try:
        set_lang("bg")
        html = to_xml(
            routes.ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600018",
                        "taric_code_formatted": "8507.60.00.18",
                        "description": "Блок от литиевойонни полимерни акумулатори",
                        "confidence": "medium",
                        "reasoning": "Класифицирано по описание на продукта.",
                        "alternatives": [
                            {
                                "code": "8507600010",
                                "description": "Предназначени за гражданската авиация",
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

    assert html.count("Предназначени за гражданската авиация") == 1
    assert "Виж повече" not in html


def test_long_alternative_definition_uses_single_toggle_block() -> None:
    """Long alternatives should not render truncated and full text at once."""

    description = (
        "Номинален капацитет 8,8 Ah или повече, но не повече от 18 Ah, "
        "- Номинално напрежение 36 V или повече, но не повече от 48 V, "
        "- Мощност 300 Wh или повече, но не повече от 648 Wh За използване "
        "в производството на електрически велосипеди"
    )
    try:
        set_lang("bg")
        html = to_xml(
            routes.ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600018",
                        "taric_code_formatted": "8507.60.00.18",
                        "description": "Блок от литиевойонни полимерни акумулатори",
                        "confidence": "medium",
                        "reasoning": "Класифицирано по описание на продукта.",
                        "alternatives": [
                            {
                                "code": "8507600015",
                                "description": description,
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

    assert html.count("Номинален капацитет 8,8 Ah") == 1
    assert "<details" not in html
    assert "vibe-read-more-text is-clamped" in html
    assert "Виж повече" in html
    assert "Виж по-малко" in html
    assert "vibeToggleReadMore(this)" in html


def test_read_more_component_assets_are_stateful() -> None:
    """Read-more assets should support a strict collapsed/expanded toggle."""

    routes_source = (ROOT / "app" / "pages" / "chat" / "fasthtml_routes.py").read_text(encoding="utf-8")
    css_source = (ROOT / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "function vibeToggleReadMore(btn)" in routes_source
    assert "bi-chevron-down" in routes_source
    assert "bi-chevron-up" in routes_source
    assert ".vibe-read-more-text.is-clamped" in css_source
    assert ".vibe-read-more.is-expanded .vibe-read-more-text.is-clamped" in css_source
    assert "-webkit-line-clamp: 3" in css_source


def test_bg_origin_surface_localizes_standard_evidence_copy() -> None:
    """Bulgarian Origin panel should localize standard proof/transport copy."""

    try:
        set_lang("bg")
        html = to_xml(
            routes.OriginState(
                {
                    "origin": {
                        "status": "likely_qualifies",
                        "explanation": (
                            "Proof of origin is available under EU-Japan Economic Partnership "
                            "Agreement and goods travelled directly from Japan. Preferential "
                            "tariff treatment applies. Likely qualifies, provided the "
                            "statement/origin declaration is valid, the exporter identifier "
                            "is valid where required, and origin records are retained."
                        ),
                        "proof_of_origin": {
                            "accepted_proofs": ["origin_declaration", "statement_on_invoice"],
                        },
                        "direct_transport": True,
                        "direct_transport_note": "Direct transport was confirmed by the user.",
                        "warnings": [
                            (
                                "Authoritative origin corpus: EU-Japan Economic Partnership "
                                "Agreement corpus production-local-20260520 includes agreement "
                                "articles, product-specific rules, and core origin rules."
                            )
                        ],
                    }
                },
                include_header=False,
            )
        )
    finally:
        set_lang("en")

    assert "Proof of origin is available" not in html
    assert "Direct transport was confirmed" not in html
    assert "Authoritative origin corpus" not in html
    assert "Доказателство за произход" in html
    assert "Директният транспорт е потвърден" in html


def test_valuation_reuses_origin_country_and_parses_manual_costs() -> None:
    """Valuation should reuse Origin country and parse BG freight/insurance facts."""

    handler = ConversationHandler(
        classifier=object(),
        ecj_search=object(),
        origin_engine=object(),
        valuation_orchestrator=object(),
        context_extractor=object(),
        response_formatter=object(),
    )
    session = SessionState(
        session_id="audit-followup-valuation",
        language="bg",
        item=Item(description="Battery", taric_code="8507600018", language="bg"),
        origin=OriginResult(
            hs_code="8507600018",
            agreement="EU-Japan Economic Partnership Agreement",
            status="likely_qualifies",
            confidence=ConfidenceLevel.MEDIUM,
            explanation="Likely qualifies from Japan.",
        ),
    )
    session.conversation_context.source_country = "Япония"

    handler._ensure_valuation_item(session)

    assert session.item is not None
    assert session.item.country_of_origin == "JP"

    analysis = InvoiceAnalysis(
        base_price=None,
        currency=None,
        invoice_date="2026-06-13",
        missing_fields=["country_of_origin", "quantity", "unit", "commercial_level"],
        confidence=ConfidenceLevel.MEDIUM,
    )
    message = (
        "Стойност на фактурата е 10,000 евро. Транспорт - 500 евро. "
        "Застраховка - 250 ЕВРО, Incoterm - CIF. "
        "Мерна единица - бройка.\nЯпония"
    )
    updated, changed = handler._merge_invoice_analysis_correction(analysis, message)

    assert updated.base_price == 10000
    assert updated.currency == "EUR"
    assert updated.detected_additions["transport_to_border"] == 500
    assert updated.detected_additions["insurance"] == 250
    assert "freight" in changed
    assert "insurance" in changed

    session.invoice_analysis = updated
    session.item.country_of_origin = None
    assert handler._apply_valuation_country_hint(session, "държава на произход: Мерна единица - бройка.\nЯпония")
    assert session.item.country_of_origin == "JP"
    handler._sync_invoice_analysis_missing_fields(session)
    assert "country_of_origin" not in session.invoice_analysis.missing_fields


def main() -> None:
    """Run all reproduction assertions."""

    test_bg_classification_surface_does_not_show_english_fallbacks()
    test_bg_taric_8507600018_uses_complete_leaf_text()
    test_short_alternative_definition_is_not_duplicated()
    test_long_alternative_definition_uses_single_toggle_block()
    test_read_more_component_assets_are_stateful()
    test_bg_origin_surface_localizes_standard_evidence_copy()
    test_valuation_reuses_origin_country_and_parses_manual_costs()


if __name__ == "__main__":
    main()
