"""CA-07 regression tests for declaration valuation evidence wiring."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_input_from_bundle,
    declaration_valuation_shipment_input_from_bundle,
    value_declaration_lines_from_bundle,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentType,
    PrimaryInvoiceScope,
    PrimaryInvoiceScopeSegment,
    ValuationEvidence,
)
from customs_assistant.core.models import ConfidenceLevel, EvidenceFact, EvidenceProvenance, ValuationResult
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineInput,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)
from customs_assistant.valuation.freight_policy import UNSPLIT_FREIGHT_ASSUMPTION_CODE


class _FixedValuationProvider:
    """Valuation provider returning the prepared input as a final result."""

    async def calculate(self, input_data, item_info) -> ValuationResult:
        """Return a deterministic Method A result from the prepared input."""

        _ = item_info
        customs_value = input_data.base_price
        if input_data.freight_to_eu_border is not None:
            customs_value += input_data.freight_to_eu_border
        if input_data.insurance_cost is not None:
            customs_value += input_data.insurance_cost
        customs_value += input_data.additions.transport_to_border
        customs_value += input_data.additions.insurance
        customs_value -= input_data.deductions.transport_internal_eu
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
            exchange_rate_used=Decimal("1"),
        )


def test_exw_unsplit_freight_maps_to_shipment_with_review_note() -> None:
    """EXW/FCA-style unsplit freight is consumed as freight to EU border."""

    shipment = declaration_valuation_shipment_input_from_bundle(
        _bundle(
            currency="EUR",
            incoterm="EXW",
            named_place="Istanbul",
            valuation_evidence=ValuationEvidence(
                freight_amounts=[_evidence_fact("valuation.freight_amount", "280.00 EUR")]
            ),
        ),
        fallback_shipment_id="ca07-exw",
    )

    assert shipment.freight_to_eu_border == Decimal("280.00")
    assert shipment.freight_split_detected is False
    assert any("freight_mapped=280.00 EUR" in note for note in shipment.notes)
    assert any("full freight total applied" in note for note in shipment.notes)


@pytest.mark.asyncio
async def test_unsplit_freight_assumption_reaches_line_valuation_input() -> None:
    """Unsplit freight assumptions must remain visible in valuation review."""

    worksheet = await value_declaration_lines_from_bundle(
        [
            NormalizedDeclarationLine(
                line_id="decl-line-001",
                source_line_id="invoice-line-001",
                description="PVC resin",
                value="315.00 EUR",
                currency="EUR",
            )
        ],
        _bundle(
            currency="EUR",
            incoterm="EXW",
            named_place="Istanbul",
            valuation_evidence=ValuationEvidence(
                freight_amounts=[_evidence_fact("valuation.freight_amount", "280.00 EUR")]
            ),
        ),
        fallback_shipment_id="ca07-unsplit-review",
        orchestrator=_FixedValuationProvider(),
    )

    valuation_input = worksheet.lines[0].valuation_input
    assert valuation_input.freight_to_eu_border == Decimal("280.00")
    assert UNSPLIT_FREIGHT_ASSUMPTION_CODE in valuation_input.review_required_assumptions
    assert valuation_input.requires_human_review is True


def test_cif_eu_port_does_not_add_freight_or_insured_amount() -> None:
    """CIF EU-port price should not double-add freight or insured value."""

    shipment = declaration_valuation_shipment_input_from_bundle(
        _bundle(
            currency="USD",
            incoterm="CIF",
            named_place="Varna",
            valuation_evidence=ValuationEvidence(
                freight_amounts=[_evidence_fact("valuation.freight_amount", "1250.00 USD")],
                insurance_amounts=[
                    _evidence_fact(
                        "valuation.insurance_amount",
                        "21000000.00 USD",
                        excerpt="Insured amount 21000000.00 USD",
                        source_type=DocumentType.INSURANCE_CERTIFICATE,
                    )
                ],
            ),
        ),
        fallback_shipment_id="ca07-cif",
    )

    assert shipment.freight_to_eu_border is None
    assert shipment.insurance_cost is None
    assert any("freight_not_added_incoterm=CIF" in note for note in shipment.notes)
    assert any("insurance_amount_treated_as_insured_value" in note for note in shipment.notes)


def test_credit_note_tied_to_primary_invoice_subtracts_invoice_value() -> None:
    """Primary-scope credit notes reduce invoice value but do not create goods."""

    bundle = _bundle(
        currency="USD",
        incoterm="CIF",
        named_place="Varna",
        credit_note_amount="118.80 USD",
    )
    worksheet_input = declaration_valuation_input_from_bundle(
        [
            NormalizedDeclarationLine(
                line_id="decl-line-001",
                source_line_id="invoice-line-001",
                description="Soap Noodles 80/20",
                value="18700.00 USD",
                currency="USD",
            )
        ],
        bundle,
        fallback_shipment_id="ca07-credit-note",
    )

    assert worksheet_input.lines[0].invoice_value == Decimal("18581.20")
    assert len(worksheet_input.shipment.valuation_adjustments) == 1
    adjustment = worksheet_input.shipment.valuation_adjustments[0]
    assert adjustment.adjustment_type == "credit_note"
    assert adjustment.amount == Decimal("118.80")
    assert adjustment.currency == "USD"
    assert adjustment.sign == "subtract"
    assert adjustment.reviewer_status == "applied"


@pytest.mark.asyncio
async def test_bgn_declaration_currency_output_uses_fixed_eur_bgn_basis() -> None:
    """BG declaration output exposes converted customs value and exchange basis."""

    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=DeclarationValuationShipmentInput(
                shipment_id="ca07-bgn",
                invoice_date=date(2024, 4, 15),
                currency="EUR",
                declaration_currency="BGN",
            ),
            lines=[
                DeclarationValuationLineInput(
                    line_id="decl-line-001",
                    description="Expanded Perlite",
                    invoice_value=Decimal("595.00"),
                    currency="EUR",
                )
            ],
        ),
        orchestrator=_FixedValuationProvider(),
    )

    assert worksheet.declaration_currency == "BGN"
    assert worksheet.total_customs_value_declaration_currency == Decimal("1163.72")
    assert worksheet.declaration_exchange_rate == Decimal("1.95583")
    line_output = worksheet.lines[0].declaration_currency_output
    assert line_output is not None
    assert line_output.customs_value == Decimal("1163.72")
    assert line_output.exchange_rate_source == "Bulgarian National Bank fixed EUR/BGN rate"
    assert any(
        "exchange_basis=EUR_to_BGN_1.95583" in note
        for note in worksheet.lines[0].valuation_result.notes
    )


def _bundle(
    *,
    currency: str,
    incoterm: str,
    named_place: str,
    valuation_evidence: ValuationEvidence | None = None,
    credit_note_amount: str | None = None,
) -> DocumentBundle:
    facts = DeclarationFactBundle(
        invoice=type(DeclarationFactBundle().invoice)(
            invoice_date=_fact("invoice.invoice_date", "2024-04-15"),
            goods_value=_fact("invoice.goods_value", f"18700.00 {currency}"),
        ),
        currencies=type(DeclarationFactBundle().currencies)(
            transaction_currency=_fact("currency.transaction_currency", currency),
            freight_currency=_fact("currency.freight_currency", currency),
        ),
        incoterms=type(DeclarationFactBundle().incoterms)(
            incoterm=_fact("incoterm.code", incoterm),
            named_place=_fact("incoterm.named_place", named_place),
        ),
    )
    if credit_note_amount is not None:
        facts.goods.lines.append(
            DeclarationGoodsLine(
                line_id="credit-line-001",
                description=_fact("goods.description", "Damage"),
                value=_fact(
                    "goods.value",
                    credit_note_amount,
                    source_document="COMMERCIAL INVOICE.pdf#pages=2",
                    source_type=DocumentType.CREDIT_NOTE,
                ),
                currency=_fact(
                    "goods.currency",
                    currency,
                    source_document="COMMERCIAL INVOICE.pdf#pages=2",
                    source_type=DocumentType.CREDIT_NOTE,
                ),
                source_document_type=DocumentType.CREDIT_NOTE,
            )
        )
    return DocumentBundle(
        bundle_id="ca07-bundle",
        primary_goods_document="COMMERCIAL INVOICE.pdf#pages=1",
        primary_invoice_scope=PrimaryInvoiceScope(
            parent_filename="COMMERCIAL INVOICE.pdf",
            selected_primary_document="COMMERCIAL INVOICE.pdf#pages=1",
            included_segments=[
                PrimaryInvoiceScopeSegment(
                    filename="COMMERCIAL INVOICE.pdf#pages=1",
                    parent_filename="COMMERCIAL INVOICE.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    included_for="primary_invoice",
                ),
                PrimaryInvoiceScopeSegment(
                    filename="COMMERCIAL INVOICE.pdf#pages=2",
                    parent_filename="COMMERCIAL INVOICE.pdf",
                    document_type=DocumentType.CREDIT_NOTE,
                    included_for="valuation_adjustment",
                ),
            ],
        ),
        valuation_evidence=valuation_evidence or ValuationEvidence(),
        declaration_facts=facts,
    )


def _fact(
    key: str,
    value: str,
    *,
    source_document: str = "COMMERCIAL INVOICE.pdf#pages=1",
    source_type: DocumentType = DocumentType.COMMERCIAL_INVOICE,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=_fact_category(key),
        value=value,
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type=source_type.value,
                field_path=key,
                excerpt=f"{key}: {value}",
                confidence=0.9,
            )
        ],
    )


def _fact_category(key: str) -> DeclarationFactCategory:
    if key.startswith("invoice."):
        return DeclarationFactCategory.INVOICE
    if key.startswith("currency."):
        return DeclarationFactCategory.CURRENCY
    if key.startswith("incoterm."):
        return DeclarationFactCategory.INCOTERM
    return DeclarationFactCategory.GOODS


def _evidence_fact(
    key: str,
    value: str,
    *,
    excerpt: str | None = None,
    source_type: DocumentType = DocumentType.FREIGHT_INVOICE,
) -> EvidenceFact:
    return EvidenceFact(
        key=key,
        value=value,
        label=key,
        confidence=0.9,
        provenance=[
            EvidenceProvenance(
                source_document=f"{source_type.value}.pdf",
                source_type=source_type.value,
                field_path=key,
                excerpt=excerpt or f"{key}: {value}",
                confidence=0.9,
            )
        ],
        material=True,
        requires_confirmation=True,
    )
