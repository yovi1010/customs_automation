"""Regressions for the transaction-scoped valuation evidence ledger."""

from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_input_from_bundle,
    declaration_valuation_shipment_input_from_bundle,
    value_declaration_lines_from_bundle,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    PacketEntityGraph,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentEvidenceUse,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ValuationEvidence,
)
from customs_assistant.core.models import (
    ConfidenceLevel,
    EvidenceFact,
    EvidenceProvenance,
    ValuationResult,
)
from tests.test_ca07_declaration_valuation_adapter import _bundle, _evidence_fact


class _FreightOmittingProvider:
    """Provider that reproduces the live SET_9 EUR 315 failure."""

    async def calculate(self, input_data, item_info) -> ValuationResult:
        """Return the invoice value while incorrectly ignoring linked freight."""

        _ = item_info
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=input_data.base_price,
            exchange_rate_used=Decimal("1"),
        )


class _MissingFxProvider:
    """Provider that returns a number without a source exchange rate."""

    async def calculate(self, input_data, item_info) -> ValuationResult:
        """Return an intentionally unconvertible result for blocking checks."""

        _ = item_info
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=input_data.base_price,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.LOW,
            finality="blocked",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=input_data.base_price,
            exchange_rate_used=None,
        )


@pytest.mark.asyncio
async def test_set9_ledger_reconciles_omitted_freight_to_exact_bgn_benchmark() -> None:
    """Linked EUR 280 freight must deterministically correct a EUR 315 result."""

    bundle = _bundle(
        currency="EUR",
        incoterm="EXW",
        named_place="Istanbul",
        valuation_evidence=ValuationEvidence(
            freight_amounts=[_evidence_fact("valuation.freight_amount", "280.00 EUR")]
        ),
    )
    bundle.declaration_facts.invoice.goods_value.value = "315.00 EUR"

    worksheet = await value_declaration_lines_from_bundle(
        [
            NormalizedDeclarationLine(
                line_id="set9-line-001",
                source_line_id="set9-source-001",
                description="Expanded perlite",
                value="315.00 EUR",
                currency="EUR",
            )
        ],
        bundle,
        fallback_shipment_id="SET-9-ledger",
        declaration_currency="BGN",
        orchestrator=_FreightOmittingProvider(),
    )

    line = worksheet.lines[0]
    freight_review = next(
        adjustment
        for adjustment in line.cascade_review.additions
        if adjustment.key == "transport_to_border"
    )
    assert line.valuation_input.freight_to_eu_border == Decimal("280.00")
    assert freight_review.amount == Decimal("280.00")
    assert freight_review.status == "present"
    assert line.valuation_result.customs_value == Decimal("595.00")
    assert worksheet.total_customs_value_eur == Decimal("595.00")
    assert worksheet.total_customs_value_declaration_currency == Decimal("1163.72")
    assert any(
        note == "customs_value_reconciled_to_valuation_ledger=595.00 EUR"
        for note in line.valuation_result.notes
    )


def test_only_freight_linked_to_selected_transaction_is_consumed() -> None:
    """An unrelated shipment charge stays visible but cannot affect valuation."""

    linked = _freight_fact("280.00 EUR", "freight-linked.pdf")
    unrelated = _freight_fact("999.00 EUR", "freight-other-shipment.pdf")
    bundle = _bundle(
        currency="EUR",
        incoterm="EXW",
        named_place="Istanbul",
        valuation_evidence=ValuationEvidence(freight_amounts=[unrelated, linked]),
    )
    bundle.primary_goods_document_id = "document:primary"
    bundle.documents = [
        _document("document:primary", "COMMERCIAL INVOICE.pdf#pages=1", DocumentRole.PRIMARY_GOODS_INVOICE),
        _document("document:freight-linked", "freight-linked.pdf", DocumentRole.SUPPORTING_VALUATION),
        _document(
            "document:freight-other",
            "freight-other-shipment.pdf",
            DocumentRole.SUPPORTING_VALUATION,
        ),
    ]
    bundle.entity_graph = PacketEntityGraph(
        packet_id=bundle.bundle_id,
        entities=[
            GraphEntity(entity_id=record.document_id, entity_type=GraphEntityType.DOCUMENT)
            for record in bundle.documents
        ],
        links=[
            _link(
                "link:freight-linked",
                "document:freight-linked",
                "document:primary",
                LinkDecision.APPROVED,
            ),
            _link(
                "link:freight-other",
                "document:freight-other",
                "document:primary",
                LinkDecision.REJECTED,
            ),
        ],
    )

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="transaction-scoped-freight",
    )

    freight = [charge for charge in shipment.charge_decisions if charge.service_type == "freight"]
    linked_charge = next(charge for charge in freight if charge.source_document == "freight-linked.pdf")
    unrelated_charge = next(
        charge for charge in freight if charge.source_document == "freight-other-shipment.pdf"
    )
    assert shipment.freight_to_eu_border == Decimal("280.00")
    assert linked_charge.transaction_id == "document:primary"
    assert linked_charge.association_status == "linked"
    assert linked_charge.customs_value_decision == "include"
    assert unrelated_charge.transaction_id == "document:primary"
    assert unrelated_charge.association_status == "excluded"
    assert unrelated_charge.customs_value_decision == "exclude"
    assert "selected transaction" in unrelated_charge.association_reason


def test_set5_separate_fca_freight_remains_visible_for_allocation_review() -> None:
    """SET_5-style freight is retained even when route allocation is unresolved."""

    bundle = _bundle(
        currency="EUR",
        incoterm="FCA",
        named_place="Istanbul",
        valuation_evidence=ValuationEvidence(
            freight_amounts=[_freight_fact("1250.00 EUR", "SET_5_freight.pdf")]
        ),
    )

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="SET-5-freight-ledger",
    )
    freight = next(
        charge
        for charge in shipment.charge_decisions
        if charge.service_type == "freight"
    )

    assert freight.amount == Decimal("1250.00")
    assert freight.currency == "EUR"
    assert freight.source_document == "SET_5_freight.pdf"
    assert freight.association_status == "linked"
    assert freight.route_segment == "unallocated_pre_post_entry"
    assert freight.customs_value_decision == "review_required"


def test_set6_credit_note_keeps_page_provenance_and_net_starting_value() -> None:
    """Gross invoice, sourced credit and net transaction value remain reconcilable."""

    bundle = _bundle(
        currency="USD",
        incoterm="CIP",
        named_place="Varna",
        credit_note_amount="118.80 USD",
    )
    credit_line = bundle.declaration_facts.goods.lines[0]
    for fact in credit_line.facts():
        for anchor in fact.anchors:
            anchor.page_number = 2

    worksheet_input = declaration_valuation_input_from_bundle(
        [
            NormalizedDeclarationLine(
                line_id="set6-line-001",
                source_line_id="set6-source-001",
                description="Soap noodles 80/20",
                value="18700.00 USD",
                currency="USD",
            )
        ],
        bundle,
        fallback_shipment_id="SET-6-credit-ledger",
    )

    adjustment = worksheet_input.shipment.valuation_adjustments[0]
    credit_charge = next(
        charge
        for charge in worksheet_input.shipment.charge_decisions
        if charge.service_type == "price_adjustment"
    )
    assert adjustment.amount == Decimal("118.80")
    assert adjustment.evidence_refs[0].page_number == 2
    assert credit_charge.amount == Decimal("118.80")
    assert credit_charge.evidence_refs[0].page_number == 2
    assert worksheet_input.lines[0].invoice_value == Decimal("18581.20")


@pytest.mark.asyncio
async def test_missing_fx_blocks_without_zeroing_source_ledger_amount() -> None:
    """A missing non-EUR conversion keeps the source amount visible and blocks."""

    bundle = _bundle(currency="USD", incoterm="CIP", named_place="Varna")
    bundle.declaration_facts.invoice.goods_value.value = "5566.00 USD"
    worksheet = await value_declaration_lines_from_bundle(
        [
            NormalizedDeclarationLine(
                line_id="missing-fx-line-001",
                source_line_id="missing-fx-source-001",
                description="Soap noodles",
                value="5566.00 USD",
                currency="USD",
            )
        ],
        bundle,
        fallback_shipment_id="missing-fx-ledger",
        declaration_currency="EUR",
        orchestrator=_MissingFxProvider(),
    )

    invoice = next(
        charge
        for charge in worksheet.shipment.charge_decisions
        if charge.service_type == "goods_value"
    )
    assert invoice.amount == Decimal("5566.00")
    assert invoice.currency == "USD"
    assert invoice.amount != Decimal("0")
    assert worksheet.lines[0].currency_conversion.review_required is True
    assert worksheet.can_approve is False


def _freight_fact(value: str, source_document: str) -> EvidenceFact:
    return EvidenceFact(
        key="valuation.freight_amount",
        value=value,
        label="Freight amount",
        confidence=0.95,
        provenance=[
            EvidenceProvenance(
                source_document=source_document,
                source_type=DocumentType.FREIGHT_INVOICE.value,
                field_path="valuation.freight_amount",
                excerpt=f"Freight amount {value}",
                page_number=1,
                confidence=0.95,
            )
        ],
        material=True,
    )


def _document(document_id: str, filename: str, role: DocumentRole) -> DocumentRecord:
    return DocumentRecord(
        document_id=document_id,
        filename=filename,
        document_type=(
            DocumentType.COMMERCIAL_INVOICE
            if role == DocumentRole.PRIMARY_GOODS_INVOICE
            else DocumentType.FREIGHT_INVOICE
        ),
        role=role,
        confidence=0.95,
        usable_for=[DocumentEvidenceUse.VALUATION],
    )


def _link(
    link_id: str,
    source: str,
    target: str,
    decision: LinkDecision,
) -> EntityGraphLink:
    return EntityGraphLink(
        link_id=link_id,
        source_entity_id=source,
        target_entity_id=target,
        link_type="supports_primary_goods_document",
        confidence=Decimal("0.95"),
        decision=decision,
        reviewer_command_id=("reviewer-approved-link" if decision is LinkDecision.APPROVED else None),
        usable_for=(DocumentEvidenceUse.VALUATION.value,),
        exclusion_reasons=(
            ("Document belongs to a different shipment.",)
            if decision is LinkDecision.REJECTED
            else ()
        ),
    )
