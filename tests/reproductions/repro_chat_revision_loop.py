"""Reproduce chat decision revisions that must override stale workflow state."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    OriginFlowResult,
    OriginResult,
    OriginSubStage,
    RevisionIntent,
    SessionStage,
    SessionState,
    ValuationResult,
)
from customs_assistant.core.response_formatter import ResponseFormatter
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.valuation.models import ValuationInput


def _run(coro):
    """Run an async coroutine for reproduction-style tests."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _classification(code: str = "8523801000", desc: str = "Unrecorded") -> ClassificationResult:
    """Return a minimal classification result."""
    return ClassificationResult(
        taric_code=code,
        taric_code_formatted=f"{code[:4]}.{code[4:6]}.{code[6:8]}.{code[8:10]}",
        description=desc,
        confidence=ConfidenceLevel.HIGH,
        reasoning="Deterministic test result.",
    )


def _origin() -> OriginResult:
    """Return a minimal origin result."""
    return OriginResult(
        hs_code="852380",
        agreement="CETA",
        status="likely_qualifies",
        confidence=ConfidenceLevel.HIGH,
        explanation="Test origin result.",
    )


def _valuation(amount: Decimal = Decimal("1000")) -> ValuationResult:
    """Return a minimal valuation result."""
    return ValuationResult(
        transaction_value=amount,
        currency="EUR",
        customs_value=amount,
        duty_rate=Decimal("5"),
        duty_amount=amount * Decimal("0.05"),
        total_landed_cost=amount * Decimal("1.05"),
    )


def test_revision_intent_model_is_available_and_typed() -> None:
    """The shared core model should describe the three revision turn types."""
    correction = RevisionIntent(
        turn_type="factual_correction",
        domain="valuation",
        corrected_fields=["invoice_value", "currency"],
        facts=["invoice value is 5000 USD"],
    )

    assert correction.turn_type == "factual_correction"
    assert correction.domain == "valuation"
    assert correction.corrected_fields == ["invoice_value", "currency"]


@pytest.mark.asyncio
async def test_active_classification_tab_routes_back_and_confirms_downstream_invalidation() -> None:
    """Classification tab revisions should pause before clearing downstream state."""
    assistant = CustomsAssistant()
    session_id = assistant.create_session()
    session = assistant.get_session(session_id)
    assert session is not None
    session.stage = SessionStage.VALUATION
    session.item = Item(description="Empty vinyl records.", taric_code="8523801000")
    session.classification = _classification()
    session.origin = _origin()
    session.valuation = _valuation()

    revised = _classification("8523809000", "Other recorded media")
    with patch.object(assistant.classifier, "classify", new_callable=AsyncMock) as classify:
        classify.return_value = revised
        with patch.object(assistant.ecj_search, "search", new_callable=AsyncMock) as ecj:
            ecj.return_value = []
            response = await assistant.process_message(
                session_id,
                "not empty but recorded with music",
                active_tab="classification",
            )

    assert response.stage == SessionStage.CLASSIFICATION
    assert response.classification is not None
    assert response.classification.taric_code == "8523801000"
    assert response.has_new_result is False
    assert session.origin is not None
    assert session.valuation is not None
    assert session.pending_classification_revision is not None
    classify.assert_not_awaited()

    with patch.object(assistant.classifier, "classify", new_callable=AsyncMock) as classify:
        classify.return_value = revised
        with patch.object(assistant.ecj_search, "search", new_callable=AsyncMock) as ecj:
            ecj.return_value = []
            confirmed = await assistant.process_message(
                session_id,
                "continue_revision",
                active_tab="classification",
            )

    assert confirmed.stage == SessionStage.CLASSIFICATION
    assert confirmed.classification is not None
    assert confirmed.classification.taric_code == "8523809000"
    assert session.origin is None
    assert session.valuation is None
    assert classify.await_count == 1


@pytest.mark.asyncio
async def test_disagreement_only_classification_does_not_repeat_complete_result() -> None:
    """A bare challenge should ask for the missing fact instead of reusing the same result."""
    classifier = MagicMock()
    classifier.classify = AsyncMock()
    handler = ConversationHandler(
        classifier=classifier,
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=ResponseFormatter(),
    )
    session = SessionState(session_id="challenge", stage=SessionStage.CLASSIFICATION)
    session.item = Item(description="Empty vinyl records.", taric_code="8523801000")
    session.classification = _classification()

    response = await handler.handle_classification(session, "wrong code, try again")

    assert response.has_new_result is False
    assert response.needs_input is True
    assert "Classification Needs Review" in response.message
    assert "Classification Result" not in response.message
    classifier.classify.assert_not_awaited()


@pytest.mark.asyncio
async def test_origin_correction_updates_assumption_and_clears_valuation() -> None:
    """Origin factual corrections should update context and invalidate valuation."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock(
        return_value=OriginFlowResult(
            status="requires_more_info",
            trade_direction="import",
            agreement="EU-Japan EPA",
            next_field="proof_of_origin_available",
            next_question="Do you hold proof of origin?",
        )
    )
    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=engine,
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=ResponseFormatter(),
    )
    session = SessionState(session_id="origin-revision", stage=SessionStage.ORIGIN)
    session.item = Item(description="Recorded vinyl", taric_code="8523809000")
    session.classification = _classification("8523809000", "Other")
    session.origin = _origin()
    session.valuation = _valuation()
    session.origin_substage = OriginSubStage.DETERMINE
    session.conversation_context.trade_direction = "import"
    session.conversation_context.source_country = "Canada"

    response = await handler.handle_origin(session, "Actually the source country is Japan.")

    assert session.conversation_context.source_country == "Japan"
    assert session.valuation is None
    assert response.stage == SessionStage.ORIGIN
    request = engine.determine_origin.await_args.args[0]
    assert request.partner_country == "Japan"


@pytest.mark.asyncio
async def test_valuation_correction_merges_invoice_facts_and_recalculates() -> None:
    """Valuation corrections should update invoice analysis instead of reusing stale values."""
    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(return_value=_valuation(Decimal("5000")))
    orchestrator._try_parse_date = lambda value: date.fromisoformat(value)

    def _create_input(analysis: InvoiceAnalysis) -> ValuationInput:
        return ValuationInput(
            base_price=Decimal(str(analysis.base_price)),
            currency=str(analysis.currency),
            invoice_date=date.fromisoformat(str(analysis.invoice_date)),
            incoterm=analysis.incoterm,
        )

    orchestrator._create_valuation_input.side_effect = _create_input
    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=orchestrator,
        context_extractor=MagicMock(),
        response_formatter=ResponseFormatter(),
    )
    session = SessionState(session_id="valuation-revision", stage=SessionStage.VALUATION)
    session.item = Item(description="Widget", taric_code="8471300000", country_of_origin="CN")
    session.classification = _classification("8471300000", "Portable computers")
    session.invoice_analysis = InvoiceAnalysis(
        base_price=1000.0,
        currency="EUR",
        invoice_date="2024-01-15",
        incoterm="CIF",
        confidence=ConfidenceLevel.HIGH,
    )
    session.valuation = _valuation(Decimal("1000"))

    response = await handler.handle_valuation(
        session,
        "Actually the invoice is 5000 USD not EUR.",
    )

    assert session.invoice_analysis.base_price == 5000.0
    assert session.invoice_analysis.currency == "USD"
    assert response.valuation is not None
    assert response.valuation.customs_value == Decimal("5000")
    assert "Valuation Revised" in response.message
    val_input = orchestrator.calculate.await_args.args[0]
    assert val_input.base_price == Decimal("5000")
    assert val_input.currency == "USD"
