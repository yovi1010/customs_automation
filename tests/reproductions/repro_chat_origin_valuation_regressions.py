"""Reproduce chat Origin/Valuation UX regressions from Bulgarian workflow screenshots."""

from unittest.mock import MagicMock

from customs_assistant.core.conversation import ConversationHandler, OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    ConversationContext,
    InvoiceAnalysis,
    Item,
    OriginEvidenceBundle,
    OriginEvidenceDraft,
    OriginFlowResult,
    OriginResult,
    PendingOriginEvidence,
    SessionStage,
    SessionState,
)


def _classified_session(language: str = "bg") -> SessionState:
    """Return a session with a usable classification for chat handlers."""

    return SessionState(
        session_id="repro-chat-origin-valuation",
        language=language,
        stage=SessionStage.ORIGIN,
        classification=ClassificationResult(
            taric_code="8507600015",
            taric_code_formatted="8507.60.00.15",
            description="Lithium-ion accumulators",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Fixture classification.",
        ),
        item=Item(
            description="Lithium-ion accumulators",
            taric_code="8507600015",
        ),
        conversation_context=ConversationContext(
            trade_direction="import",
            source_country="Япония",
            target_market="Япония",
            proof_of_origin_available=True,
        ),
    )


def test_bg_direct_transport_prompt_does_not_leak_english_engine_copy() -> None:
    """A Bulgarian session should not display an English direct-transport question."""

    handler = OriginConversationHandler(MagicMock())
    session = _classified_session()
    result = OriginFlowResult(
        status="requires_more_info",
        trade_direction="import",
        next_field="direct_transport",
        next_question=(
            "Did the goods travel directly from Япония to the EU? Direct transport "
            "(or transhipment without entering customs) is required for preferential origin to apply."
        ),
    )

    response = handler._handle_requires_more_info(session, result)

    assert response.input_prompt is not None
    assert "Did the goods travel directly" not in response.input_prompt
    assert "директ" in response.input_prompt.casefold()


def test_failed_origin_evidence_offer_includes_ignore_shortcut() -> None:
    """Unusable uploaded evidence should offer a clickable ignore action."""

    handler = OriginConversationHandler(MagicMock())
    session = _classified_session()
    session.pending_origin_evidence = PendingOriginEvidence(
        draft=OriginEvidenceDraft(
            filenames=["faktura.png"],
            summary_lines=["No structured origin facts were confidently extracted."],
        ),
        evidence=OriginEvidenceBundle(review_required=True),
        source_text="",
    )

    response = handler._build_origin_evidence_confirmation(session)

    action_ids = {action.id for action in response.suggested_actions}
    assert "ignore_origin_evidence" in action_ids


def test_valuation_asks_to_confirm_origin_country_from_origin_context() -> None:
    """Valuation should reuse Origin's country candidate instead of asking from scratch."""

    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )
    session = _classified_session()
    session.stage = SessionStage.VALUATION
    session.item.country_of_origin = None
    session.origin = OriginResult(
        hs_code="850760",
        agreement="EU-Japan Economic Partnership Agreement",
        status="requires_more_info",
        confidence=ConfidenceLevel.LOW,
        explanation="Preference is conditional on missing evidence.",
        non_preferential_result=None,
    )
    session.invoice_analysis = InvoiceAnalysis(
        base_price=1000,
        currency="EUR",
        invoice_date="2026-05-26",
        incoterm="DAP",
        confidence=ConfidenceLevel.HIGH,
    )

    response = handler._ask_for_origin(session)

    assert response.input_prompt is not None
    assert "Япония" in response.input_prompt
    assert "използвам" in response.input_prompt.casefold()
