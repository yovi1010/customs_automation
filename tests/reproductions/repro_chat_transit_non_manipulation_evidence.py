"""Reproduce chat transit handling before non-manipulation evidence collection."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.conversation import OriginConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    OriginFlowResult,
    OriginSubStage,
    SessionStage,
    SessionState,
)


def _classification() -> ClassificationResult:
    """Return a minimal classification for chat Origin tests."""

    return ClassificationResult(
        taric_code="6403911110",
        taric_code_formatted="6403.91.11.10",
        description="Leather footwear",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test classification.",
    )


def _origin_session() -> SessionState:
    """Return a Bulgarian import Origin session at the transport question."""

    session = SessionState(session_id="chat-transit-evidence", stage=SessionStage.ORIGIN)
    session.language = "bg"
    session.classification = _classification()
    session.origin_substage = OriginSubStage.ASK_DIRECT_TRANSPORT
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Япония"
    session.conversation_context.target_market = "Япония"
    session.conversation_context.trade_agreement = "EU-Japan EPA"
    session.conversation_context.proof_of_origin_available = True
    session.conversation_context.proof_of_origin_type = "statement_on_origin"
    return session


@pytest.mark.asyncio
async def test_transit_answer_asks_for_non_manipulation_evidence_first() -> None:
    """Transit is not the same as missing non-manipulation evidence."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="direct_transport_or_non_manipulation",
            next_question="Предоставете доказателство за неманипулация за транзитния маршрут.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()

    response = await handler.handle_turn(session, "Не, през транзит")

    engine.determine_origin.assert_awaited_once()
    assert session.conversation_context.direct_transport is False
    assert session.origin_substage == OriginSubStage.ASK_DIRECT_TRANSPORT
    assert response.origin is None
    assert response.needs_input is True
    assert "доказателство за неманипулация" in (response.input_prompt or "").casefold()
    assert "коносамент" in (response.input_prompt or "").casefold()
    assert "митнически контрол" in (response.input_prompt or "").casefold()
    assert "липса на доказателство" not in response.message.casefold()
    assert response.pending_question_summary == "Потвърдете доказателство за неманипулация при транзит."


@pytest.mark.asyncio
async def test_unuploaded_non_manipulation_claim_is_review_required_evidence() -> None:
    """A user-only claim can support advisory origin but stays review-required."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            explanation="Proof of origin and non-manipulation evidence are available.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()
    session.conversation_context.direct_transport = False

    response = await handler.handle_turn(
        session,
        "Имам удостоверение за неманипулация, но не мога да го намеря сега.",
    )

    evidence = session.conversation_context.origin_evidence.direct_transport
    assert evidence is not None
    assert evidence.status == "needs_review"
    assert session.conversation_context.origin_evidence.review_required is True
    assert "not uploaded" in evidence.notes.casefold()
    assert response.origin is not None
    assert response.origin.status == "likely_qualifies"
    assert "не е качен" in response.message.casefold()


@pytest.mark.asyncio
async def test_english_not_uploaded_claim_is_not_parsed_as_denial() -> None:
    """A positive unuploaded evidence claim remains review-required evidence."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            explanation="Proof and transport evidence are available.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()
    session.language = "en"
    session.conversation_context.direct_transport = False

    response = await handler.handle_turn(
        session,
        "I have non-manipulation evidence but it is not uploaded.",
    )

    evidence = session.conversation_context.origin_evidence.direct_transport
    assert evidence is not None
    assert evidence.status == "needs_review"
    assert session.conversation_context.direct_transport is False
    assert response.origin is not None
    assert response.origin.status == "likely_qualifies"
    assert "not uploaded" in response.message.casefold()


@pytest.mark.asyncio
async def test_generic_certificate_claim_after_prompt_is_evidence() -> None:
    """The evidence prompt context lets users refer to "the certificate" generically."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            explanation="Proof and transport evidence are available.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()
    session.language = "en"
    session.conversation_context.direct_transport = False

    await handler.handle_turn(session, "I have the certificate but cannot find it now.")

    evidence = session.conversation_context.origin_evidence.direct_transport
    assert evidence is not None
    assert evidence.status == "needs_review"
    assert session.conversation_context.direct_transport is False


@pytest.mark.asyncio
async def test_bare_no_at_evidence_prompt_offers_non_preferential_resolution() -> None:
    """After the evidence prompt, a bare "No" means no non-manipulation proof."""

    handler = OriginConversationHandler(MagicMock())
    session = _origin_session()
    session.language = "en"
    session.conversation_context.direct_transport = False

    response = await handler.handle_turn(session, "No")

    assert response.needs_input is True
    assert response.origin is not None
    assert response.origin.status == "likely_does_not_qualify"
    assert "lack of non-manipulation evidence" in response.origin.explanation


@pytest.mark.asyncio
async def test_direct_route_with_bill_of_lading_stays_direct_transport() -> None:
    """A direct route plus bill of lading must not be reclassified as transit."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            explanation="Proof and direct transport are available.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()
    session.language = "en"

    await handler.handle_turn(
        session,
        "The goods travelled directly from Japan to the EU under a bill of lading.",
    )

    assert session.conversation_context.direct_transport is True


@pytest.mark.asyncio
async def test_proof_type_prompt_after_transit_evidence_does_not_loop() -> None:
    """A proof-type blocker after transit evidence must stay in the proof stage."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        side_effect=[
            OriginFlowResult(
                status="requires_more_info",
                trade_direction="import",
                agreement="EU-Japan EPA",
                next_field="proof_of_origin_type",
                next_question=(
                    "Какво доказателство за произход имате за преференциалната претенция?"
                ),
                accepted_proofs=[
                    "origin_declaration",
                    "statement_on_invoice",
                    "importers_knowledge",
                ],
            ),
            OriginFlowResult(
                status="preferential",
                trade_direction="import",
                agreement="EU-Japan EPA",
                accepted_proofs=[
                    "origin_declaration",
                    "statement_on_invoice",
                    "importers_knowledge",
                ],
                explanation="Proof and transport evidence are available.",
            ),
        ]
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()
    session.conversation_context.proof_of_origin_type = None
    session.conversation_context.direct_transport = False

    prompt_response = await handler.handle_turn(
        session,
        "Имам удостоверение или декларация за неманипулация от транзитната държава.",
    )

    assert session.origin_substage == OriginSubStage.ASK_PROOF
    assert "Допустимите видове" in (prompt_response.input_prompt or "")
    assert "EUR.1" not in (prompt_response.input_prompt or "")

    final_response = await handler.handle_turn(session, "Имам декларация за произход")

    assert session.conversation_context.proof_of_origin_type == "origin_declaration"
    assert final_response.origin is not None
    assert final_response.origin.status == "likely_qualifies"
    assert "Какво доказателство за произход имате" not in final_response.message


@pytest.mark.asyncio
async def test_importers_knowledge_after_proof_type_prompt_is_consumed() -> None:
    """A bare importer-knowledge answer is a proof type when the prompt asks for proof."""

    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="EU-Japan EPA",
            accepted_proofs=[
                "origin_declaration",
                "statement_on_invoice",
                "importers_knowledge",
            ],
            explanation="Proof and transport evidence are available.",
        )
    )
    handler = OriginConversationHandler(engine)
    session = _origin_session()
    session.origin_substage = OriginSubStage.ASK_PROOF
    session.conversation_context.proof_of_origin_type = None
    session.conversation_context.direct_transport = False
    session.conversation_context.origin_evidence.direct_transport = (
        handler._transport_evidence_from_text(
            "Имам удостоверение за неманипулация.",
            non_manipulation_prompted=True,
        )
    )

    response = await handler.handle_turn(session, "Знание на вносителя")

    assert session.conversation_context.proof_of_origin_type == "importers_knowledge"
    assert response.origin is not None
    assert response.origin.status == "likely_qualifies"
