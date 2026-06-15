"""Tests for MVP-207: Valuation conditions (assists, royalties, related-party).

Validates that:
- Assists with non-zero value are recorded and added to Additions.
- Unrelated royalties are excluded from Additions.
- Unjustified related party blocks Method A.
- Handler yes/no parsing handles compound responses.
- Condition audit trail uses Pydantic ValuationCondition models.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import (
    AssistantResponse,
    ConfidenceLevel,
    ConversationContext,
    InvoiceAnalysis,
    Item,
    SessionStage,
    SessionState,
    ValuationCondition,
    ValuationResult,
    ValuationSubStage,
)
from customs_assistant.valuation.conditions import (
    ASSISTS_QUESTION,
    RELATED_PARTY_QUESTION,
    ROYALTIES_QUESTION,
)
from customs_assistant.valuation.models import Additions


class TestValuationConditionModel:
    def test_assists_condition_created(self) -> None:
        cond = ValuationCondition(
            condition_type="assists",
            applies=True,
            value=Decimal("5000"),
            note="Buyer-supplied tooling for production",
        )
        assert cond.condition_type == "assists"
        assert cond.applies is True
        assert cond.value == Decimal("5000")

    def test_royalties_condition_created(self) -> None:
        cond = ValuationCondition(
            condition_type="royalties",
            applies=True,
            value=Decimal("1200"),
            note="Licence fee condition of sale",
        )
        assert cond.condition_type == "royalties"
        assert cond.value == Decimal("1200")

    def test_related_party_not_related(self) -> None:
        cond = ValuationCondition(
            condition_type="related_party",
            applies=False,
            note="Buyer and seller are independent",
        )
        assert cond.applies is False
        assert cond.value is None

    def test_related_party_related_unjustified(self) -> None:
        cond = ValuationCondition(
            condition_type="related_party",
            applies=True,
            note="Related party: cannot confirm price acceptability. Method A blocked.",
        )
        assert cond.applies is True


class TestAssistsWithToolingAdded:
    def test_assists_with_tooling_added(self) -> None:
        """When assists apply with a non-zero value, it must be added
        under Additions.assists."""
        additions = Additions(assists=Decimal("5000"))
        assert additions.assists == Decimal("5000")
        assert additions.transport_to_border == Decimal("0")
        total = (
            additions.transport_to_border
            + additions.insurance
            + additions.loading_charges
            + additions.commissions
            + additions.brokerage_fees
            + additions.selling_commissions
            + additions.packaging
            + additions.assists
            + additions.royalties
            + additions.resale_proceeds
        )
        assert total == Decimal("5000")

    def test_assists_zero_when_not_applicable(self) -> None:
        """When assists don't apply, the value should be 0."""
        additions = Additions()
        assert additions.assists == Decimal("0")


class TestRoyaltyUnrelatedExcluded:
    def test_royalty_unrelated_excluded(self) -> None:
        """Royalties that are NOT a condition of sale should NOT be added
        to Additions.royalties."""
        condition = ValuationCondition(
            condition_type="royalties",
            applies=False,
            note="Royalties are not a condition of sale — excluded from customs value",
        )
        assert condition.applies is False
        # The caller should not add to Additions.royalties when applies=False
        additions = Additions()
        assert additions.royalties == Decimal("0")

    def test_royalty_condition_of_sale_added(self) -> None:
        """Royalties that ARE a condition of sale should be added."""
        additions = Additions(royalties=Decimal("1200"))
        assert additions.royalties == Decimal("1200")


class TestRelatedPartyUnjustifiedBlocksMethodA:
    def test_related_party_unjustified_blocks_method_a(self) -> None:
        """When buyer and seller are related AND the relationship
        affects the price, Method A is not applicable."""
        ctx = ConversationContext(
            related_party=True,
            related_party_justified=False,
        )
        assert ctx.related_party is True
        assert ctx.related_party_justified is False
        # Caller should set ValuationInput.buyer_seller_related=True
        # and ValuationInput.relationship_justified=False

    def test_related_party_justified_allows_method_a(self) -> None:
        """When buyer and seller are related but the price is
        acceptable, Method A may still apply."""
        ctx = ConversationContext(
            related_party=True,
            related_party_justified=True,
        )
        assert ctx.related_party is True
        assert ctx.related_party_justified is True

    def test_not_related_party_allows_method_a(self) -> None:
        """When buyer and seller are NOT related, Method A applies."""
        ctx = ConversationContext(related_party=False)
        assert ctx.related_party is False
        assert ctx.related_party_justified is None


class TestValuationSubStages:
    def test_assists_check_substage_exists(self) -> None:
        assert ValuationSubStage.ASK_ASSISTS_CHECK.value == "ask_assists_check"

    def test_royalties_check_substage_exists(self) -> None:
        assert ValuationSubStage.ASK_ROYALTIES_CHECK.value == "ask_royalties_check"

    def test_related_party_check_substage_exists(self) -> None:
        assert ValuationSubStage.ASK_RELATED_PARTY_CHECK.value == "ask_related_party_check"


class TestPromptContent:
    def test_assists_question_references_article(self) -> None:
        assert "71(1)(b)" in ASSISTS_QUESTION

    def test_royalties_question_references_article(self) -> None:
        assert "71(1)(c)" in ROYALTIES_QUESTION

    def test_related_party_question_references_article(self) -> None:
        assert "Art. 70(3)" in RELATED_PARTY_QUESTION or "70(3)" in RELATED_PARTY_QUESTION


# ============================================================================
# Handler Logic Tests (MVP-207 review fixes)
# ============================================================================


def _make_handler() -> ConversationHandler:
    """Create a ConversationHandler with mocked dependencies."""
    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )


def _make_session() -> SessionState:
    """Create a SessionState with item and classification set."""
    return SessionState(
        session_id="test-session",
        stage=SessionStage.VALUATION,
        item=Item(
            description="Test product",
            taric_code="8471300000",
            country_of_origin="CN",
        ),
        invoice_analysis=InvoiceAnalysis(
            base_price=1000,
            currency="EUR",
            invoice_date="2026-05-26",
            incoterm="DAP",
            confidence=ConfidenceLevel.HIGH,
        ),
        conversation_context=ConversationContext(),
    )


class TestHandlerYesNoParsing:
    """Tests that all three handlers correctly parse compound responses."""

    def test_assists_yes_with_value(self) -> None:
        """'yes, 5000 EUR' should be detected as affirmative."""
        handler = _make_handler()
        session = _make_session()
        session.valuation_substage = ValuationSubStage.ASK_ASSISTS_CHECK

        resp = handler._handle_assists_check(session, "yes, 5000 EUR")

        assert session.conversation_context.assists_applies is True
        assert session.conversation_context.assists_value == Decimal("5000")
        assert session.valuation_substage == ValuationSubStage.ASK_ROYALTIES_CHECK
        assert resp.needs_input is True
        assert resp.input_prompt == ROYALTIES_QUESTION

    @pytest.mark.asyncio
    async def test_sale_for_export_bg_yes_recalculates(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A Bulgarian yes should store sale-for-export and resume calculation."""

        handler = _make_handler()
        session = _make_session()
        session.valuation_substage = ValuationSubStage.ASK_SALE_FOR_EXPORT

        async def fake_run_calculation(
            current_session: SessionState,
            val_input: object | None = None,
        ) -> AssistantResponse:
            assert current_session.conversation_context.sale_for_export_to_eu_confirmed is True
            assert val_input is not None
            assert getattr(val_input, "method_a_eligibility").sale_for_export_to_eu_confirmed is True
            return AssistantResponse(stage=SessionStage.VALUATION, message="calculated")

        monkeypatch.setattr(handler, "_run_valuation_calculation", fake_run_calculation)

        response = await handler._handle_sale_for_export_check(session, "Да")

        assert session.valuation_substage is None
        assert response.message == "calculated"

    def test_assists_bulgarian_yes_with_value_returns_bulgarian_royalties_prompt(self) -> None:
        """'да, 5000 EUR' should be affirmative and keep the next question localized."""

        handler = _make_handler()
        session = _make_session()
        session.language = "bg"
        session.item.language = "bg"

        resp = handler._handle_assists_check(session, "да, 5000 EUR")

        assert session.conversation_context.assists_applies is True
        assert session.conversation_context.assists_value == Decimal("5000")
        assert "Има ли роялти" in (resp.input_prompt or "")
        assert "Are there any royalties" not in (resp.input_prompt or "")

    def test_assists_yes_compound_lowercase(self) -> None:
        """'yes 3500 eur' with lowercase and no comma."""
        handler = _make_handler()
        session = _make_session()

        handler._handle_assists_check(session, "yes 3500 eur")

        assert session.conversation_context.assists_applies is True
        assert session.conversation_context.assists_value == Decimal("3500")

    def test_assists_no(self) -> None:
        """'no' should be treated as negative."""
        handler = _make_handler()
        session = _make_session()

        handler._handle_assists_check(session, "no")

        assert session.conversation_context.assists_applies is False
        assert session.conversation_context.assists_value == Decimal("0")

    def test_initial_assists_question_uses_bulgarian_language(self) -> None:
        """Starting the condition checkpoint should respect Bulgarian sessions."""

        handler = _make_handler()
        session = _make_session()
        session.language = "bg"
        session.item.language = "bg"

        resp = handler._ask_assists_check(session)

        assert "Предоставил ли е купувачът" in (resp.input_prompt or "")
        assert "Did the buyer provide" not in (resp.input_prompt or "")

    def test_royalties_yes_with_value(self) -> None:
        """'yes, 1200 EUR' should be detected as affirmative for royalties."""
        handler = _make_handler()
        session = _make_session()

        handler._handle_royalties_check(session, "yes, 1200 EUR")

        assert session.conversation_context.royalties_applies is True
        assert session.conversation_context.royalties_value == Decimal("1200")
        assert session.valuation_substage == ValuationSubStage.ASK_RELATED_PARTY_CHECK

    def test_royalties_no(self) -> None:
        """'no' should be negative for royalties."""
        handler = _make_handler()
        session = _make_session()

        handler._handle_royalties_check(session, "no")

        assert session.conversation_context.royalties_applies is False
        assert session.conversation_context.royalties_value == Decimal("0")

    @pytest.mark.asyncio
    async def test_related_party_yes_with_justification(self) -> None:
        """'yes' with justification keywords should set justified=True."""
        handler = _make_handler()
        session = _make_session()
        session.valuation_substage = ValuationSubStage.ASK_RELATED_PARTY_CHECK
        # Mock the orchestrator to avoid actual calculation
        handler.valuation_orchestrator.calculate = AsyncMock(return_value=ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
        ))
        handler.response_formatter.build_final_response = MagicMock(
            return_value=MagicMock()
        )

        await handler._handle_related_party_check(
            session, "yes, transfer pricing study available"
        )

        assert session.conversation_context.related_party is True
        assert session.conversation_context.related_party_justified is True

    @pytest.mark.asyncio
    async def test_related_party_yes_without_justification(self) -> None:
        """'yes' without justification keywords should set justified=False."""
        handler = _make_handler()
        session = _make_session()
        handler.valuation_orchestrator.calculate = AsyncMock(return_value=ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
        ))
        handler.response_formatter.build_final_response = MagicMock(
            return_value=MagicMock()
        )

        await handler._handle_related_party_check(session, "yes")

        assert session.conversation_context.related_party is True
        assert session.conversation_context.related_party_justified is False

    @pytest.mark.asyncio
    async def test_related_party_no(self) -> None:
        """'no' should set related_party=False, justified=None."""
        handler = _make_handler()
        session = _make_session()
        handler.valuation_orchestrator.calculate = AsyncMock(return_value=ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
        ))
        handler.response_formatter.build_final_response = MagicMock(
            return_value=MagicMock()
        )

        await handler._handle_related_party_check(session, "no")

        assert session.conversation_context.related_party is False
        assert session.conversation_context.related_party_justified is None


class TestBuildValInputWithConditions:
    """Tests that _build_val_input_with_conditions correctly injects data."""

    def test_assists_injected(self) -> None:
        """Assists value from context should populate additions.assists."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.assists_applies = True
        session.conversation_context.assists_value = Decimal("2500")

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.additions.assists == Decimal("2500")

    def test_royalties_injected(self) -> None:
        """Royalties value from context should populate additions.royalties."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.royalties_applies = True
        session.conversation_context.royalties_value = Decimal("800")

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.additions.royalties == Decimal("800")

    def test_related_party_blocks_method_a(self) -> None:
        """Related with unjustified → buyer_seller_related=True, relationship_justified=False."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.related_party = True
        session.conversation_context.related_party_justified = False

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.buyer_seller_related is True
        assert val_input.relationship_justified is False

    def test_not_related_allows_method_a(self) -> None:
        """Not related → buyer_seller_related=False, relationship_justified=False."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.related_party = False

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.buyer_seller_related is False
        assert val_input.relationship_justified is False

    def test_justified_related_allows_method_a(self) -> None:
        """Related but justified → relationship_justified=True."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.related_party = True
        session.conversation_context.related_party_justified = True

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.buyer_seller_related is True
        assert val_input.relationship_justified is True

    def test_sale_for_export_confirmation_injected(self) -> None:
        """Sale-for-export confirmation should populate Method A eligibility facts."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.sale_for_export_to_eu_confirmed = True

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.method_a_eligibility is not None
        assert val_input.method_a_eligibility.sale_for_export_to_eu_confirmed is True

    def test_import_workflow_injects_sale_for_export_confirmation(self) -> None:
        """Import workflow context should satisfy Method A sale-for-export."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.trade_direction = "import"

        val_input = handler._build_val_input_with_conditions(session)

        assert session.conversation_context.sale_for_export_to_eu_confirmed is True
        assert val_input.method_a_eligibility is not None
        assert val_input.method_a_eligibility.sale_for_export_to_eu_confirmed is True

    def test_no_assists_or_royalties_does_not_crash(self) -> None:
        """When no conditions are set, method should return clean ValuationInput."""
        handler = _make_handler()
        session = _make_session()

        val_input = handler._build_val_input_with_conditions(session)

        assert val_input.additions.assists == Decimal("0")
        assert val_input.additions.royalties == Decimal("0")


class TestPopulateConditionAudit:
    """Tests that _populate_condition_audit records proper ValuationCondition entries."""

    def test_all_three_conditions_recorded(self) -> None:
        """All three conditions should appear in the result."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.assists_applies = True
        session.conversation_context.assists_value = Decimal("1000")
        session.conversation_context.royalties_applies = False
        session.conversation_context.related_party = True
        session.conversation_context.related_party_justified = True

        result = ValuationResult(
            transaction_value=Decimal("5000"),
            currency="EUR",
            customs_value=Decimal("6000"),
        )
        handler._populate_condition_audit(result, session)

        assert len(result.valuation_conditions) == 3
        types = {c.condition_type for c in result.valuation_conditions}
        assert types == {"assists", "royalties", "related_party"}

    def test_assists_condition_has_value(self) -> None:
        """Assists condition should include the value."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.assists_applies = True
        session.conversation_context.assists_value = Decimal("750")

        result = ValuationResult(
            transaction_value=Decimal("5000"),
            currency="EUR",
            customs_value=Decimal("5750"),
        )
        handler._populate_condition_audit(result, session)

        assists = next(c for c in result.valuation_conditions if c.condition_type == "assists")
        assert assists.applies is True
        assert assists.value == Decimal("750")

    def test_no_conditions_empty_list(self) -> None:
        """When no conditions checked, valuation_conditions should stay empty."""
        handler = _make_handler()
        session = _make_session()

        result = ValuationResult(
            transaction_value=Decimal("5000"),
            currency="EUR",
            customs_value=Decimal("5000"),
        )
        handler._populate_condition_audit(result, session)

        assert result.valuation_conditions == []

    def test_related_party_unjustified_note(self) -> None:
        """Unjustified related party should mention Method A blocked."""
        handler = _make_handler()
        session = _make_session()
        session.conversation_context.related_party = True
        session.conversation_context.related_party_justified = False

        result = ValuationResult(
            transaction_value=Decimal("5000"),
            currency="EUR",
            customs_value=Decimal("5000"),
        )
        handler._populate_condition_audit(result, session)

        rp = next(c for c in result.valuation_conditions if c.condition_type == "related_party")
        assert "NOT justified" in rp.note
        assert "Method A blocked" in rp.note
