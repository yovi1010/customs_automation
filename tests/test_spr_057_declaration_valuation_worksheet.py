"""Tests for SPR-057 declaration valuation and duty worksheets."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_valuation import declaration_valuation_input_from_lines
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.duty_expression import DutyExpression, DutyType
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ValuationResult
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationChargeDecision,
    DeclarationValuationLineInput,
    DeclarationValuationReviewerOverride,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)
from customs_assistant.valuation.models import Additions, Deductions
from customs_assistant.valuation.orchestrator import ValuationOrchestrator


class FixedCurrencyService:
    """Deterministic async currency service for worksheet tests."""

    async def get_rate(self, currency: str, invoice_date: date) -> Decimal:
        """Return a fixed ECB-style currency rate.

        Args:
            currency: Source currency.
            invoice_date: Invoice date.

        Returns:
            Fixed exchange rate.
        """

        if currency == "USD":
            return Decimal("1.1")
        return Decimal("1")

    async def to_eur(self, amount: Decimal, currency: str, invoice_date: date) -> Decimal:
        """Convert an amount to EUR.

        Args:
            amount: Source amount.
            currency: Source currency.
            invoice_date: Invoice date.

        Returns:
            Converted EUR amount.
        """

        rate = await self.get_rate(currency, invoice_date)
        return amount / rate


class EmptyHistoricalRepository:
    """Historical-goods repository fake that never returns fallback records."""

    async def find_identical(self, criteria: object) -> object | None:
        """Return no identical goods match.

        Args:
            criteria: Historical search criteria.

        Returns:
            None.
        """

        return None

    async def find_similar(self, criteria: object) -> object | None:
        """Return no similar goods match.

        Args:
            criteria: Historical search criteria.

        Returns:
            None.
        """

        return None


class FixedDutyService:
    """Duty service fake returning a configured duty result."""

    def __init__(self, result: DutyResult) -> None:
        """Initialize the fake duty service.

        Args:
            result: Duty result returned for every lookup.
        """

        self.result = result

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
    ) -> DutyResult:
        """Return the configured duty result.

        Args:
            taric_code: TARIC code.
            origin_country: Origin country.

        Returns:
            Configured duty result.
        """

        return self.result


def _orchestrator(duty_result: DutyResult) -> ValuationOrchestrator:
    return ValuationOrchestrator(
        calculator=ValuationCalculator(currency_service=FixedCurrencyService()),
        historical_repo=EmptyHistoricalRepository(),
        duty_service=FixedDutyService(duty_result),
        llm_provider=object(),
    )


@pytest.mark.asyncio
async def test_worksheet_allocates_shipment_adjustments_and_reuses_cascade_review() -> None:
    """Shipment valuation costs are allocated per line and surfaced with cascade review."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057",
                invoice_date=date(2026, 5, 20),
                currency="USD",
                incoterm="FOB",
                freight_to_eu_border=Decimal("220.00"),
                freight_internal_eu=Decimal("55.00"),
                freight_split_detected=True,
                insurance_cost=Decimal("22.00"),
                additions=Additions(
                    commissions=Decimal("33.00"),
                    assists=Decimal("110.00"),
                    royalties=Decimal("44.00"),
                ),
                deductions=Deductions(buying_commissions=Decimal("11.00")),
                buyer_seller_related=True,
                relationship_justified=True,
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Laptop computer",
                    invoice_value=Decimal("1100.00"),
                    quantity=Decimal("10"),
                    unit="pcs",
                    taric_code="8471300000",
                    origin_country="US",
                ),
                DeclarationValuationLineInput(
                    line_id="decl-line-002",
                    description="Docking station",
                    invoice_value=Decimal("1100.00"),
                    quantity=Decimal("10"),
                    unit="pcs",
                    taric_code="8473300000",
                    origin_country="US",
                ),
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=4.0)),
    )

    first_line = worksheet.lines[0]

    assert worksheet.total_customs_value_eur == Decimal("2330.00")
    assert first_line.valuation_result.customs_value == Decimal("1165.000")
    assert first_line.currency_conversion.exchange_rate == Decimal("1.1")
    assert first_line.cascade_review.selected_method_code == "A"
    assert first_line.cascade_review.related_party.status == "present"
    assert first_line.duty.duty_amount == Decimal("46.60")
    assert first_line.duty.status == "calculated"
    assert any(
        adjustment.key == "transport_to_border" and adjustment.amount == Decimal("110.00")
        for adjustment in first_line.additions
    )
    assert any(
        adjustment.key == "insurance" and adjustment.amount == Decimal("11.00") for adjustment in first_line.additions
    )
    assert any(
        adjustment.key == "assists" and adjustment.amount == Decimal("55.00") for adjustment in first_line.additions
    )
    assert any(
        adjustment.key == "royalties" and adjustment.amount == Decimal("22.00") for adjustment in first_line.additions
    )
    assert any(
        adjustment.key == "transport_internal_eu" and adjustment.amount == Decimal("27.50")
        for adjustment in first_line.deductions
    )
    assert "customs value EUR 2330.00" in worksheet.summary


@pytest.mark.asyncio
async def test_worksheet_apportionment_reconciles_component_totals() -> None:
    """CA-P1-017: Shipment-level components reconcile exactly across lines."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-reconcile",
                invoice_date=date(2026, 5, 20),
                currency="EUR",
                additions=Additions(
                    transport_to_border=Decimal("100.00"),
                    insurance=Decimal("17.00"),
                    loading_charges=Decimal("9.99"),
                    brokerage_fees=Decimal("3.33"),
                    assists=Decimal("12.34"),
                ),
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id=f"decl-line-{index}",
                    description="Component",
                    invoice_value=Decimal("1.00"),
                )
                for index in range(3)
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=0.0)),
    )

    for field_name, expected in {
        "transport_to_border": Decimal("100.00"),
        "insurance": Decimal("17.00"),
        "loading_charges": Decimal("9.99"),
        "brokerage_fees": Decimal("3.33"),
        "assists": Decimal("12.34"),
    }.items():
        total = sum(getattr(line.valuation_input.additions, field_name) for line in worksheet.lines)
        assert total == expected
    assert all(
        any("largest-remainder" in warning for warning in line.valuation_input.warnings) for line in worksheet.lines
    )


@pytest.mark.asyncio
async def test_worksheet_applies_reviewer_overrides_and_specific_duty_override() -> None:
    """Reviewer overrides update valuation inputs and unblock manual specific-duty amount."""

    specific_duty = DutyExpression(
        duty_type=DutyType.SPECIFIC,
        specific_amount=Decimal("203.3"),
        specific_currency="EUR",
        specific_unit="100 kg",
        raw_text="203.3 EUR/100 kg",
    )
    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-specific",
                invoice_date=date(2026, 5, 20),
                currency="EUR",
                buyer_seller_related=True,
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Steel fasteners",
                    invoice_value=Decimal("1000.00"),
                    quantity=Decimal("200"),
                    unit="kg",
                    taric_code="7318150000",
                    origin_country="CN",
                )
            ],
            reviewer_overrides=[
                DeclarationValuationReviewerOverride(
                    override_id="ovr-related",
                    scope="shipment",
                    field_path="relationship_justified",
                    value=True,
                    reason="Transfer pricing study confirmed by reviewer.",
                    reviewer="customs-reviewer",
                ),
                DeclarationValuationReviewerOverride(
                    override_id="ovr-assist",
                    scope="line",
                    line_id="decl-line-001",
                    field_path="additions.assists",
                    value="55.00",
                    reason="Buyer-supplied tooling allocated to this line.",
                    reviewer="customs-reviewer",
                ),
                DeclarationValuationReviewerOverride(
                    override_id="ovr-duty",
                    scope="line",
                    line_id="decl-line-001",
                    field_path="duty_amount_override",
                    value="25.00",
                    reason="Reviewer calculated specific duty from net mass.",
                    reviewer="customs-reviewer",
                ),
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=-1.0, duty_expression=specific_duty)),
    )

    line = worksheet.lines[0]

    assert worksheet.shipment.relationship_justified is True
    assert line.valuation_input.additions.assists == Decimal("55.00")
    assert line.cascade_review.related_party.status == "present"
    assert line.duty.status == "calculated"
    assert line.duty.overridden is True
    assert line.duty.duty_amount == Decimal("25.00")
    assert line.duty.duty_expression_text == "203.3 EUR/100 kg"
    assert not any(action.action_id.endswith("manual_duty_required") for action in line.review_actions)
    assert {override.override_id for override in line.reviewer_overrides} == {"ovr-assist", "ovr-duty"}


@pytest.mark.asyncio
async def test_shipment_overrides_refresh_charge_ledger() -> None:
    """Shipment overrides keep operational and superseded charges auditable."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-charge-overrides",
                invoice_date=date(2026, 5, 20),
                currency="EUR",
                incoterm="CIF",
                incoterm_named_place="Varna",
                freight_to_eu_border=Decimal("100.00"),
                insurance_cost=Decimal("10.00"),
                charge_decisions=[
                    DeclarationValuationChargeDecision(
                        charge_id="freight-to-border",
                        section_key="cif_included_charges",
                        label="Freight to the EU border",
                        amount=Decimal("100.00"),
                        currency="EUR",
                        source_document="freight.pdf",
                        source_field="valuation.freight_amount",
                        decision="already_included",
                        reason="CIF price includes border freight.",
                        legal_category="UCC Article 71(1)(e)(i)",
                    ),
                    DeclarationValuationChargeDecision(
                        charge_id="insurance-to-border",
                        section_key="cif_included_charges",
                        label="Insurance to the EU border",
                        amount=Decimal("10.00"),
                        currency="EUR",
                        source_document="insurance.pdf",
                        source_field="valuation.insurance_amount",
                        decision="already_included",
                        reason="CIF price includes insurance.",
                        legal_category="UCC Article 71(1)(e)(i)",
                    ),
                ],
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Override example",
                    invoice_value=Decimal("1000.00"),
                    taric_code="8471300000",
                    origin_country="US",
                )
            ],
            reviewer_overrides=[
                DeclarationValuationReviewerOverride(
                    override_id="ovr-incoterm",
                    scope="shipment",
                    field_path="incoterm",
                    value="EXW",
                    reason="Reviewer confirmed ex-works terms.",
                ),
                DeclarationValuationReviewerOverride(
                    override_id="ovr-freight",
                    scope="shipment",
                    field_path="freight_to_eu_border",
                    value="220.00",
                    reason="Reviewer confirmed freight invoice total.",
                ),
                DeclarationValuationReviewerOverride(
                    override_id="ovr-currency",
                    scope="shipment",
                    field_path="currency",
                    value="USD",
                    reason="Reviewer confirmed transaction currency.",
                ),
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=0.0)),
    )

    charges = [
        charge
        for section in worksheet.charge_sections
        for charge in section.charges
    ]
    override_charge = next(
        charge
        for charge in charges
        if charge.source_document == "reviewer_override:ovr-freight"
    )
    assert worksheet.shipment.incoterm == "EXW"
    assert worksheet.shipment.freight_to_eu_border == Decimal("220.00")
    assert override_charge.section_key == "freight"
    assert override_charge.amount == Decimal("220.00")
    assert override_charge.currency == "USD"
    assert override_charge.decision == "include"
    original_freight = next(
        charge for charge in charges if charge.source_document == "freight.pdf"
    )
    assert original_freight.decision == "review_required"
    assert original_freight.review_required is True
    assert "superseded" in original_freight.reason.casefold()
    insurance = next(
        charge for charge in charges if charge.source_document == "insurance.pdf"
    )
    assert insurance.section_key == "insurance"
    assert insurance.decision == "include"
    assert insurance.review_required is True
    assert not any(section.charges for section in worksheet.charge_sections if section.section_key == "cif_included_charges")


@pytest.mark.asyncio
async def test_internal_eu_freight_override_refreshes_deduction_ledger() -> None:
    """Post-entry freight overrides remain explicit and source-auditable."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-internal-freight-override",
                invoice_date=date(2026, 5, 20),
                currency="EUR",
                charge_decisions=[
                    DeclarationValuationChargeDecision(
                        charge_id="support-charge-original-internal-freight",
                        section_key="post_import_transport",
                        label="Post-import transport",
                        amount=Decimal("20.00"),
                        currency="EUR",
                        source_document="transport.pdf",
                        source_field="valuation.post_import_transport",
                        decision="exclude",
                        reason="Source amount evidenced after EU entry.",
                        legal_category="UCC Article 72(a)",
                    )
                ],
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Internal freight override",
                    invoice_value=Decimal("1000.00"),
                    taric_code="8471300000",
                    origin_country="US",
                )
            ],
            reviewer_overrides=[
                DeclarationValuationReviewerOverride(
                    override_id="ovr-internal-freight",
                    scope="shipment",
                    field_path="freight_internal_eu",
                    value="55.00",
                    reason="Reviewer confirmed post-entry transport amount.",
                )
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=0.0)),
    )

    charges = [
        charge
        for section in worksheet.charge_sections
        for charge in section.charges
        if charge.section_key == "post_import_transport"
    ]
    override_charge = next(
        charge
        for charge in charges
        if charge.source_document == "reviewer_override:ovr-internal-freight"
    )
    original_charge = next(
        charge for charge in charges if charge.source_document == "transport.pdf"
    )
    assert worksheet.lines[0].valuation_input.freight_internal_eu == Decimal("55.00")
    assert override_charge.amount == Decimal("55.00")
    assert override_charge.decision == "exclude"
    assert override_charge.legal_category == "UCC Article 72(a)"
    assert override_charge.review_required is True
    assert override_charge.customs_value_decision == "exclude"
    assert override_charge.customs_value_review_required is False
    assert override_charge.import_vat_decision == "review_required"
    assert override_charge.import_vat_review_required is True
    assert original_charge.decision == "review_required"
    assert original_charge.review_required is True
    assert "superseded" in original_charge.reason.casefold()


@pytest.mark.asyncio
async def test_incoterm_only_override_keeps_unallocated_charges_for_review() -> None:
    """Incoterm changes cannot include border charges absent from calculation."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-incoterm-only",
                invoice_date=date(2026, 5, 20),
                currency="EUR",
                incoterm="CIF",
                incoterm_named_place="Varna",
                charge_decisions=[
                    DeclarationValuationChargeDecision(
                        charge_id="freight-to-border",
                        section_key="cif_included_charges",
                        label="Freight to the EU border",
                        amount=Decimal("100.00"),
                        currency="EUR",
                        source_document="freight.pdf",
                        source_field="valuation.freight_amount",
                        decision="already_included",
                        reason="CIF price includes border freight.",
                        legal_category="UCC Article 71(1)(e)(i)",
                    ),
                    DeclarationValuationChargeDecision(
                        charge_id="insurance-to-border",
                        section_key="cif_included_charges",
                        label="Insurance to the EU border",
                        amount=Decimal("10.00"),
                        currency="EUR",
                        source_document="insurance.pdf",
                        source_field="valuation.insurance_amount",
                        decision="already_included",
                        reason="CIF price includes insurance.",
                        legal_category="UCC Article 71(1)(e)(i)",
                    ),
                ],
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Incoterm-only override",
                    invoice_value=Decimal("1000.00"),
                    taric_code="8471300000",
                    origin_country="US",
                )
            ],
            reviewer_overrides=[
                DeclarationValuationReviewerOverride(
                    override_id="ovr-incoterm-only",
                    scope="shipment",
                    field_path="incoterm",
                    value="EXW",
                    reason="Reviewer confirmed ex-works terms.",
                )
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=0.0)),
    )

    charges = [
        charge
        for section in worksheet.charge_sections
        for charge in section.charges
        if charge.charge_id in {"freight-to-border", "insurance-to-border"}
    ]
    assert worksheet.shipment.freight_to_eu_border is None
    assert worksheet.shipment.insurance_cost is None
    assert {charge.decision for charge in charges} == {"review_required"}
    assert all(charge.review_required for charge in charges)
    assert all("not allocated" in charge.reason.casefold() for charge in charges)


@pytest.mark.asyncio
async def test_incoterm_override_flags_allocated_charges_under_included_terms() -> None:
    """Included terms cannot hide border charges still added to valuation."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-included-with-allocations",
                invoice_date=date(2026, 5, 20),
                currency="EUR",
                incoterm="EXW",
                incoterm_named_place="Varna",
                freight_to_eu_border=Decimal("100.00"),
                insurance_cost=Decimal("10.00"),
                charge_decisions=[
                    DeclarationValuationChargeDecision(
                        charge_id="freight-to-border",
                        section_key="freight",
                        label="Freight to the EU border",
                        amount=Decimal("100.00"),
                        currency="EUR",
                        source_document="freight.pdf",
                        source_field="valuation.freight_amount",
                        decision="include",
                        reason="EXW price excludes border freight.",
                        legal_category="UCC Article 71(1)(e)(i)",
                    ),
                    DeclarationValuationChargeDecision(
                        charge_id="insurance-to-border",
                        section_key="insurance",
                        label="Insurance to the EU border",
                        amount=Decimal("10.00"),
                        currency="EUR",
                        source_document="insurance.pdf",
                        source_field="valuation.insurance_amount",
                        decision="include",
                        reason="EXW price excludes insurance.",
                        legal_category="UCC Article 71(1)(e)(i)",
                    ),
                ],
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Allocated charge after Incoterm override",
                    invoice_value=Decimal("1000.00"),
                    taric_code="8471300000",
                    origin_country="US",
                )
            ],
            reviewer_overrides=[
                DeclarationValuationReviewerOverride(
                    override_id="ovr-included-incoterm",
                    scope="shipment",
                    field_path="incoterm",
                    value="CIF",
                    reason="Reviewer confirmed CIF terms.",
                )
            ],
        ),
        orchestrator=_orchestrator(DutyResult(rate=0.0)),
    )

    charges = [
        charge
        for section in worksheet.charge_sections
        for charge in section.charges
        if charge.charge_id in {"freight-to-border", "insurance-to-border"}
    ]
    assert worksheet.lines[0].valuation_input.freight_to_eu_border == Decimal("100.00")
    assert worksheet.lines[0].valuation_input.insurance_cost == Decimal("10.00")
    assert {charge.section_key for charge in charges} == {"freight", "insurance"}
    assert {charge.decision for charge in charges} == {"review_required"}
    assert all(charge.review_required for charge in charges)
    assert all("remains allocated" in charge.reason.casefold() for charge in charges)


@pytest.mark.asyncio
async def test_worksheet_blocks_missing_currency_without_defaulting_to_eur() -> None:
    """Declaration valuation cannot silently default missing invoice currency to EUR."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="decl-057-missing-currency",
                invoice_date=date(2026, 5, 20),
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Missing currency goods",
                    invoice_value=Decimal("1000.00"),
                    taric_code="8471300000",
                    origin_country="GB",
                )
            ],
        )
    )

    line = worksheet.lines[0]

    assert line.valuation_input.currency == ""
    assert line.valuation_result.finality == "requires_input"
    assert "currency" in line.valuation_result.missing_information
    assert line.can_approve is False


def test_declaration_valuation_adapter_maps_normalized_lines() -> None:
    """Normalized declaration lines convert into worksheet valuation inputs."""

    worksheet_input = declaration_valuation_input_from_lines(
        [
            NormalizedDeclarationLine(
                line_id="decl-line-001",
                source_line_id="goods-001",
                description="Citrus fruit",
                quantity=100,
                unit="kg",
                value="1.850,00 EUR",
                currency="EUR",
                origin_country="MA",
                hs_code="0805100000",
            )
        ],
        DeclarationValuationShipmentInput(
            shipment_id="decl-057-adapter",
            invoice_date=date(2026, 5, 20),
        ),
    )

    assert worksheet_input.lines[0].invoice_value == Decimal("1850.00")
    assert worksheet_input.lines[0].taric_code == "0805100000"
    assert worksheet_input.lines[0].origin_country == "MA"


@pytest.mark.asyncio
async def test_batch_valuator_attaches_declaration_valuation_line_worksheet() -> None:
    """Batch valuation preserves a declaration valuation worksheet for real results."""

    val_result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("5"),
        duty_amount=Decimal("50"),
        total_landed_cost=Decimal("1050"),
    )
    orchestrator = MagicMock()
    orchestrator.calculate = AsyncMock(return_value=val_result)
    valuator = BatchValuator(orchestrator)

    result = await valuator.valuate_item(
        ProcessedLineItem(
            line_number=1,
            description="Laptop computer",
            invoice_value=1000.0,
            currency="EUR",
            taric_code="8471300000",
            origin_country="VN",
            quantity=10,
            unit="pcs",
            declaration_evidence_ids=["ev-123"],
        ),
        job=BatchJob(
            job_id="decl-057-batch",
            trade_direction="import",
            invoice_date=date(2026, 5, 20),
        ),
    )

    assert result.declaration_valuation_worksheet is not None
    assert result.declaration_valuation_worksheet.line_id == "batch-line-001"
    assert result.declaration_valuation_worksheet.cascade_review.selected_method_code == "A"
    assert result.declaration_valuation_worksheet.duty.duty_amount == Decimal("50.00")
    assert result.declaration_valuation_worksheet.source_references == ["ev-123"]
