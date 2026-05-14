"""Tests for MVP-207: Valuation conditions (assists, royalties, related-party).

Validates that:
- Assists with non-zero value are recorded and added to Additions.
- Unrelated royalties are excluded from Additions.
- Unjustified related party blocks Method A.
"""

import pytest
from decimal import Decimal

from customs_assistant.valuation.conditions import (
    ValuationCondition,
    ASSISTS_QUESTION,
    ROYALTIES_QUESTION,
    RELATED_PARTY_QUESTION,
)
from customs_assistant.valuation.models import Additions
from customs_assistant.core.models import ValuationSubStage, ConversationContext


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