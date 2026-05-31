"""Tests for shared origin and valuation finality services."""

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.core.models import (
    ConfidenceLevel,
    Item,
    NonPreferentialResult,
    OriginEvidence,
    OriginEvidenceBundle,
    OriginFlowResult,
    OriginRequest,
    OriginResult,
    ReviewerOverride,
    ValuationInput,
    ValuationResult,
)
from customs_assistant.core.services import OriginService, ValuationService


class PreferentialTransitEngine:
    """Origin engine returning a raw preferential result."""

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return a raw preferential result.

        Args:
            request: Origin request under test.

        Returns:
            Preferential origin flow result without service finality.

        Raises:
            None.
        """

        return OriginFlowResult(
            status="preferential",
            trade_direction=request.trade_direction,
            accepted_proofs=["EUR.1"],
            explanation="Raw engine considered the rule satisfied.",
            decision_id="origin-decision-1",
        )


class LlmOnlyPreferentialEngine:
    """Origin engine returning an LLM-only preferential PSR result."""

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return an LLM-only preferential flow result.

        Args:
            request: Origin request under test.

        Returns:
            Preferential flow result whose PSR decision came only from an LLM.

        Raises:
            None.
        """

        origin_result = OriginResult(
            hs_code=request.hs_code,
            agreement="EU-UK Trade and Cooperation Agreement",
            status="likely_qualifies",
            confidence=ConfidenceLevel.HIGH,
            explanation="LLM says the PSR is met.",
            legal_basis=["llm_only_preferential_psr"],
            decision_id="llm-origin-decision-1",
        )
        return OriginFlowResult(
            status="preferential",
            trade_direction=request.trade_direction,
            accepted_proofs=["EUR.1"],
            origin_result=origin_result,
            explanation="Raw engine considered the rule satisfied.",
            decision_id="llm-origin-decision-1",
        )


class AnnexReviewEngine:
    """Origin engine returning a non-preferential Annex 22-01 review result."""

    async def determine_origin(self, request: OriginRequest) -> OriginFlowResult:
        """Return a flow result with an Annex 22-01 list-rule blocker.

        Args:
            request: Origin request under test.

        Returns:
            Non-preferential flow result with manual review required.

        Raises:
            None.
        """

        return OriginFlowResult(
            status="non_preferential",
            trade_direction=request.trade_direction,
            explanation="No preference claimed.",
            non_preferential_result=NonPreferentialResult(
                origin_country="CN",
                origin_country_name="China",
                rule_applied="Art. 60",
                processing_assessment="Chapter requires list-rule review.",
                is_substantial=False,
                confidence="medium",
                explanation="Annex 22-01 list rules apply.",
                art_61_check="",
                annex_22_01_check="applicable_list_rule_required",
                annex_22_01_warning="Annex 22-01 list rules apply to this chapter.",
                manual_review_required=True,
                decision_id="non-pref-annex-decision-1",
            ),
        )


class FinalValuationEngine:
    """Valuation engine returning a raw final-looking result."""

    def __init__(self) -> None:
        self.called = False

    async def calculate(
        self,
        input_data: ValuationInput,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Return a final-looking valuation result.

        Args:
            input_data: Valuation input under test.
            item_info: Item under test.
            strict_missing_data: Whether strict missing data mode is active.

        Returns:
            Valuation result that should be overridden by service blockers.

        Raises:
            None.
        """

        self.called = True
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency=input_data.currency,
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            notes=[],
        )


@pytest.mark.asyncio
async def test_origin_service_blocks_preference_without_direct_transport() -> None:
    """Preferential raw output is not final without direct-transport evidence."""

    result = await OriginService(PreferentialTransitEngine()).determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="620342",
            partner_country="Norway",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=False,
        )
    )

    assert result.finality == "requires_input"
    assert result.preference_eligible is None
    assert "direct_transport_or_non_manipulation" in result.required_evidence


@pytest.mark.asyncio
async def test_origin_service_accepts_non_manipulation_evidence_for_transit() -> None:
    """Present non-manipulation evidence satisfies the import transport gate."""

    result = await OriginService(PreferentialTransitEngine()).determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="620342",
            partner_country="Norway",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=False,
            evidence=OriginEvidenceBundle(
                direct_transport=OriginEvidence(
                    evidence_type="non_alteration",
                    status="present",
                    value="Customs control certificate confirms non-manipulation during transit.",
                    document_reference="transport-cert:12",
                )
            ),
        )
    )

    assert result.finality == "final"
    assert result.preference_eligible is True
    assert result.required_evidence == []
    assert result.blocking_reasons == []


@pytest.mark.asyncio
async def test_origin_reviewer_override_finalises_direct_transport_blocker() -> None:
    """Closed-list origin override removes only the matching transport blocker."""

    service = OriginService(PreferentialTransitEngine())
    result = await service.determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="620342",
            partner_country="Norway",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=False,
        )
    )

    overridden = service.apply_reviewer_override(
        result,
        ReviewerOverride(
            override_id="ovr-origin-1",
            reviewer_identity="origin.lead@example.test",
            scope="direct_transport_non_manipulation_evidence",
            justification="Reviewer confirmed non-manipulation evidence in the transport file.",
            evidence_references=["bill-of-lading:12"],
            original_decision_id="origin-decision-1",
        ),
    )

    assert overridden.finality == "final"
    assert overridden.preference_eligible is True
    assert overridden.status == "preferential"
    assert overridden.override_applied is True
    assert overridden.required_evidence == []


@pytest.mark.asyncio
async def test_origin_service_caps_and_blocks_llm_only_preferential_psr() -> None:
    """LLM-only preferential PSR decisions are review-required, not final."""

    result = await OriginService(LlmOnlyPreferentialEngine()).determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="620342",
            partner_country="United Kingdom",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=True,
        )
    )

    assert result.finality == "requires_review"
    assert result.preference_eligible is None
    assert "LLM-only preferential PSR" in result.blocking_reasons[0]
    assert result.origin_result is not None
    assert result.origin_result.confidence == ConfidenceLevel.MEDIUM
    assert result.origin_result.qualifies_preferential is None


@pytest.mark.asyncio
async def test_origin_reviewer_override_finalises_llm_only_psr_blocker() -> None:
    """Closed-list override can finalise an LLM-only PSR review blocker."""

    service = OriginService(LlmOnlyPreferentialEngine())
    result = await service.determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="620342",
            partner_country="United Kingdom",
            proof_of_origin_available=True,
            proof_of_origin_type="EUR.1",
            direct_transport=True,
        )
    )

    overridden = service.apply_reviewer_override(
        result,
        ReviewerOverride(
            override_id="ovr-origin-llm",
            reviewer_identity="origin.lead@example.test",
            scope="llm_only_preferential_psr",
            justification="Reviewer checked the PSR against the agreement text.",
            evidence_references=["legal-review:psr-6203"],
            original_decision_id="llm-origin-decision-1",
        ),
    )

    assert overridden.finality == "final"
    assert overridden.preference_eligible is True
    assert overridden.override_applied is True
    assert overridden.blocking_reasons == []


@pytest.mark.asyncio
async def test_origin_service_treats_annex_22_01_as_hard_review() -> None:
    """Annex 22-01 list-rule-required is a structured review blocker."""

    result = await OriginService(AnnexReviewEngine()).determine_origin(
        OriginRequest(
            trade_direction="import",
            hs_code="620342",
            partner_country="China",
        )
    )

    assert result.finality == "requires_review"
    assert result.preference_eligible is False
    assert any("Annex 22-01" in blocker for blocker in result.blocking_reasons)
    assert result.decision_id == "non-pref-annex-decision-1"


@pytest.mark.asyncio
async def test_valuation_service_blocks_unjustified_related_party() -> None:
    """Related-party Method A cannot be final without price justification."""

    engine = FinalValuationEngine()
    result = await ValuationService(engine).calculate(
        ValuationInput(
            base_price=Decimal("100"),
            currency="EUR",
            invoice_date=date(2026, 5, 26),
            buyer_seller_related=True,
            relationship_justified=False,
        ),
        Item(description="Test item", taric_code="8471300000", country_of_origin="CN"),
    )

    assert engine.called is False
    assert result.finality == "requires_input"
    assert "related_party_justification" in result.missing_information


@pytest.mark.asyncio
async def test_valuation_service_zeroes_duty_for_final_preference() -> None:
    """Final preferential origin does not block on a missing MFN duty rate."""

    engine = FinalValuationEngine()
    result = await ValuationService(engine).calculate(
        ValuationInput(
            base_price=Decimal("100"),
            currency="EUR",
            invoice_date=date(2026, 5, 26),
        ),
        Item(
            description="Preferential goods",
            taric_code="8471300000",
            country_of_origin="GB",
            preference_eligible=True,
        ),
    )

    assert engine.called is True
    assert result.finality == "final"
    assert result.duty_rate == Decimal("0")
    assert result.duty_amount == Decimal("0")
    assert "duty_rate" not in result.missing_information


def test_valuation_service_ignores_duty_lookup_blocker_for_final_preference() -> None:
    """Preferential duty finality is not blocked by an unnecessary MFN lookup note."""

    result = ValuationResult(
        transaction_value=Decimal("100"),
        currency="EUR",
        customs_value=Decimal("100"),
        valuation_method="Method A - Transaction Value",
        confidence=ConfidenceLevel.HIGH,
        notes=[
            "BLOCKED: TARIC duty lookup returned no result. Cannot produce a compliant landed cost without a confirmed duty rate."
        ],
    )

    final = ValuationService().apply_finality(
        result,
        ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date(2026, 5, 26)),
        Item(
            description="Preferential goods",
            taric_code="8471300000",
            country_of_origin="GB",
            preference_eligible=True,
        ),
    )

    assert final.finality == "final"
    assert final.duty_rate == Decimal("0")
    assert final.duty_amount == Decimal("0")
    assert final.calculation_blockers == []
    assert "duty_rate" not in final.missing_information


@pytest.mark.asyncio
async def test_valuation_service_blocks_missing_country_of_origin() -> None:
    """Country of origin is surfaced as a structured service blocker."""

    engine = FinalValuationEngine()
    result = await ValuationService(engine).calculate(
        ValuationInput(
            base_price=Decimal("100"),
            currency="EUR",
            invoice_date=date(2026, 5, 26),
        ),
        Item(description="Missing origin goods", taric_code="8471300000"),
    )

    assert engine.called is False
    assert result.finality == "requires_input"
    assert "country_of_origin" in result.missing_information
    assert any("country of origin" in blocker for blocker in result.calculation_blockers)


def test_valuation_reviewer_override_finalises_ddp_reverse_input_review() -> None:
    """Valuation override is limited to DDP reverse-input review blockers."""

    result = ValuationResult(
        transaction_value=Decimal("1200"),
        currency="EUR",
        customs_value=Decimal("1200"),
        valuation_method="Method A - Transaction Value",
        confidence=ConfidenceLevel.LOW,
        notes=[],
        finality="requires_input",
        missing_information=["ddp_price_includes_import_vat"],
        review_required=True,
        calculation_blockers=["DDP term requires EU duty/tax deduction review."],
        decision_id="valuation-decision-1",
    )

    overridden = ValuationService().apply_reviewer_override(
        result,
        ReviewerOverride(
            override_id="ovr-val-1",
            reviewer_identity="valuation.lead@example.test",
            scope="ddp_pending_reverse_inputs",
            justification="Reviewer confirmed import VAT and duty are not included in the invoice price.",
            evidence_references=["contract:ddp-pricing-clause"],
            original_decision_id="valuation-decision-1",
        ),
    )

    assert overridden.finality == "final"
    assert overridden.review_required is False
    assert overridden.calculation_blockers == []
    assert overridden.missing_information == []
    assert overridden.override_applied is True


def test_valuation_reviewer_override_rejects_wrong_decision_id() -> None:
    """Reviewer overrides are one-shot to the recorded decision id."""

    result = ValuationResult(
        transaction_value=Decimal("1200"),
        currency="EUR",
        customs_value=Decimal("1200"),
        valuation_method="Method A - Transaction Value",
        confidence=ConfidenceLevel.LOW,
        notes=[],
        finality="requires_input",
        missing_information=["ddp_price_includes_import_vat"],
        review_required=True,
        calculation_blockers=["DDP term requires EU duty/tax deduction review."],
        decision_id="valuation-decision-1",
    )

    with pytest.raises(ValueError, match="original_decision_id"):
        ValuationService().apply_reviewer_override(
            result,
            ReviewerOverride(
                override_id="ovr-val-wrong",
                reviewer_identity="valuation.lead@example.test",
                scope="ddp_pending_reverse_inputs",
                justification="Wrong decision id should be rejected.",
                original_decision_id="other-decision",
            ),
        )


def test_valuation_reviewer_override_rejects_structural_blockers() -> None:
    """Reviewer overrides cannot bypass structural valuation inputs."""

    result = ValuationResult(
        transaction_value=Decimal("100"),
        currency="EUR",
        customs_value=Decimal("100"),
        valuation_method="Requires More Information",
        confidence=ConfidenceLevel.LOW,
        notes=[],
        finality="requires_input",
        missing_information=["invoice_date"],
        review_required=True,
        calculation_blockers=["invoice date is required"],
    )

    with pytest.raises(ValueError, match="structural valuation blockers"):
        ValuationService().apply_reviewer_override(
            result,
            ReviewerOverride(
                override_id="ovr-val-2",
                reviewer_identity="valuation.lead@example.test",
                scope="ddp_pending_reverse_inputs",
                justification="Attempted override should be rejected.",
            ),
        )
