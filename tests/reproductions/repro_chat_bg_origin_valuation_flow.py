"""Reproduce Bulgarian Origin/Valuation chat regressions from screenshot workflow.

Run:
    python tests/reproductions/repro_chat_bg_origin_valuation_flow.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fasthtml.core import to_xml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.i18n import set_lang  # noqa: E402
from app.pages.chat.fasthtml_routes import ChatMessage, ValuationState  # noqa: E402
from customs_assistant.core.conversation import ConversationHandler, OriginConversationHandler  # noqa: E402
from customs_assistant.core.models import (  # noqa: E402
    ClassificationResult,
    ConfidenceLevel,
    ConversationContext,
    InvoiceAnalysis,
    Item,
    OriginFlowResult,
    OriginResult,
    OriginSubStage,
    SessionStage,
    SessionState,
    SuggestedAction,
    ValuationResult,
    ValuationSubStage,
)


def _run(coro):
    """Run an async coroutine for script-style reproduction."""

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _classification() -> ClassificationResult:
    """Return a stable battery classification."""

    return ClassificationResult(
        taric_code="8507600015",
        taric_code_formatted="8507.60.00.15",
        description="Lithium-ion accumulators",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Fixture classification.",
    )


def _conversation_handler(orchestrator: MagicMock | None = None) -> ConversationHandler:
    """Return a chat handler with mocked services."""

    def _final_response(session: SessionState, *_args, **_kwargs) -> object:
        return SimpleNamespace(
            stage=SessionStage.COMPLETE,
            message="Final valuation.",
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=session.valuation,
            needs_input=False,
        )

    return ConversationHandler(
        classifier=SimpleNamespace(),
        ecj_search=SimpleNamespace(),
        origin_engine=SimpleNamespace(),
        valuation_orchestrator=orchestrator or MagicMock(),
        context_extractor=SimpleNamespace(extract_context=lambda *_args, **_kwargs: None),
        response_formatter=SimpleNamespace(build_final_response=_final_response),
    )


def test_manual_origin_proof_reply_is_not_saved_as_bom() -> None:
    """Formal proof blockers should parse stated proof documents, not repeat."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="direct_transport_required",
            trade_direction="import",
            agreement="EU-Japan Economic Partnership Agreement",
            next_field="direct_transport",
            next_question="Пътуваха ли стоките директно от Япония до ЕС?",
        )
    )
    handler = OriginConversationHandler(engine)
    session = SessionState(
        session_id="bg-origin-proof",
        language="bg",
        stage=SessionStage.ORIGIN,
        origin_substage=OriginSubStage.ASK_PROOF,
        classification=_classification(),
        item=Item(description="Lithium-ion accumulators", taric_code="8507600015"),
    )
    session.conversation_context = ConversationContext(
        trade_direction="import",
        source_country="Япония",
        target_market="Япония",
    )

    response = handler._handle_requires_more_info(
        session,
        OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Japan Economic Partnership Agreement",
            next_field="proof_or_licence_present",
            next_question="Посочете формалното доказателство за произход.",
        ),
    )
    assert session.origin_substage == OriginSubStage.ASK_PROOF
    assert "доказателство" in (response.input_prompt or "").casefold()

    response = _run(
        handler.handle_turn(
            session,
            "Разполагам с REX номер и декларация за произход.",
        )
    )

    request = engine.determine_origin.await_args.args[0]
    assert request.proof_of_origin_available is True
    assert request.proof_of_origin_type == "origin_declaration"
    assert session.conversation_context.bill_of_materials is None
    assert "формалното доказателство" not in (response.input_prompt or "").casefold()


def test_bg_valuation_origin_context_confirmation_copy_and_actions() -> None:
    """Valuation should ask to confirm the Origin-module country candidate."""

    handler = _conversation_handler()
    session = SessionState(
        session_id="bg-origin-context",
        language="bg",
        stage=SessionStage.VALUATION,
        classification=_classification(),
        item=Item(description="Lithium-ion accumulators", taric_code="8507600015"),
        origin=OriginResult(
            hs_code="850760",
            agreement="EU-Japan Economic Partnership Agreement",
            status="requires_more_info",
            confidence=ConfidenceLevel.LOW,
            explanation="Advisory origin is still conditional.",
        ),
    )
    session.conversation_context.source_country = "Япония"
    session.invoice_analysis = InvoiceAnalysis(
        base_price=9100,
        currency="CAD",
        invoice_date="2019-06-11",
        incoterm="CIF",
        confidence=ConfidenceLevel.HIGH,
    )

    response = handler._ask_for_origin(session)

    assert "В анализа за произход" in (response.input_prompt or "")
    assert "Япония" in (response.input_prompt or "")
    assert [action.label for action in response.suggested_actions] == [
        "Потвърди",
        "Друга държава",
    ]


def test_bg_country_hint_does_not_leak_into_incoterm_place() -> None:
    """Bulgarian country-of-origin replies should update country, not Incoterm."""

    orchestrator = MagicMock()
    orchestrator._create_valuation_input.return_value = None
    orchestrator._try_parse_date.return_value = None
    orchestrator.calculate = AsyncMock(
        return_value=ValuationResult(
            transaction_value=Decimal("9100"),
            customs_value=Decimal("9100"),
            currency="CAD",
            valuation_method="Transaction Value (Article 70)",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=Decimal("9100"),
            confidence=ConfidenceLevel.HIGH,
        )
    )
    session = SessionState(
        session_id="bg-country-hint",
        language="bg",
        stage=SessionStage.VALUATION,
        classification=_classification(),
        item=Item(description="Lithium-ion accumulators", taric_code="8507600015"),
        invoice_analysis=InvoiceAnalysis(
            base_price=9100,
            currency="CAD",
            invoice_date="2019-06-11",
            incoterm="CIF",
            missing_fields=["Country of origin"],
            confidence=ConfidenceLevel.HIGH,
        ),
    )

    response = _run(
        _conversation_handler(orchestrator).handle_valuation(
            session,
            "Държавата на произход е Япония.",
        )
    )

    assert response.valuation is not None
    assert session.item is not None
    assert session.item.country_of_origin == "Япония"
    assert session.invoice_analysis is not None
    assert session.invoice_analysis.incoterm_named_place is None
    val_input = orchestrator.calculate.await_args.args[0]
    assert val_input.incoterm == "CIF"


def test_bg_pending_valuation_panel_hides_noise_and_simplifies_missing_info() -> None:
    """Pending Valuation panel should hide empty audit and collapse cascade."""

    set_lang("bg")
    html = to_xml(
        ValuationState(
            {
                "invoice_analysis": {
                    "base_price": 9100,
                    "currency": "CAD",
                    "invoice_date": "2019-06-11",
                    "incoterm": "CIF",
                    "incoterm_named_place": "Държавата на произход е Япония",
                    "missing_fields": ["country_of_origin"],
                },
                "valuation": {
                    "transaction_value": 9100,
                    "currency": "CAD",
                    "customs_value": 0,
                    "valuation_method": "Requires More Information",
                    "finality": "requires_input",
                    "missing_information": ["country_of_origin"],
                    "calculation_blockers": ["country_of_origin is missing"],
                    "cascade_review": {
                        "methods": [
                            {
                                "method_code": "B",
                                "method_name": "Identical Goods",
                                "status": "not_applicable",
                                "article": "UCC Article 74(2)(a)",
                                "fallback_reason": (
                                    "REQUIRES_MORE_INFO: country_of_origin is required before Method B can search."
                                ),
                            }
                        ],
                    },
                },
            },
            include_header=False,
        )
    )

    assert "CIF - Държавата" not in html
    assert "CIF" in html
    assert "Липсващи данни:" in html
    assert "vibe-draft-missing-chip" not in html
    assert "Одитна следа" not in html
    assert "Няма записани стъпки" not in html
    assert "aria-expanded=\"false\"" in html
    assert "REQUIRES_MORE_INFO" not in html
    assert "country_of_origin" not in html


def test_valuation_upload_action_opens_file_picker() -> None:
    """Upload-more quick replies should open the existing upload control."""

    html = to_xml(
        ChatMessage(
            {
                "id": 7,
                "role": "assistant",
                "content": "Качете още документи.",
                "data": json.dumps({
                    "stage": "valuation",
                    "suggested_actions": [
                        SuggestedAction(
                            id="valuation_upload_more",
                            label="Ще кача още документи",
                            target_tab="valuation",
                            message="Ще кача още документи за митническа стойност",
                        ).model_dump()
                    ],
                }),
            },
            show_suggested_actions=True,
        )
    )

    assert "vibeOpenUploadForTab" in html
    assert "vibeSendSuggestedAction" not in html


def main() -> None:
    """Run all reproduction assertions."""

    test_manual_origin_proof_reply_is_not_saved_as_bom()
    test_bg_valuation_origin_context_confirmation_copy_and_actions()
    test_bg_country_hint_does_not_leak_into_incoterm_place()
    test_bg_pending_valuation_panel_hides_noise_and_simplifies_missing_info()
    test_valuation_upload_action_opens_file_picker()


if __name__ == "__main__":
    main()
