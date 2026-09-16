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
    DocumentEvidenceUse,
    DocumentRole,
    DocumentType,
    PrimaryInvoiceScope,
    PrimaryInvoiceScopeSegment,
    SupportingDocumentEvidenceItem,
    SupportingDocumentEvidenceStore,
    SupportingEvidenceBucket,
    SupportingFactReliability,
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


def test_goods_transaction_currency_prefers_commercial_invoice_over_service_invoice() -> None:
    """Valuation uses the commercial-invoice currency, not a service-invoice BGN amount."""

    bundle = _bundle(currency="EUR", incoterm="DAP", named_place="Sofia")
    bundle.declaration_facts.currencies.transaction_currency = _fact(
        "currency.transaction_currency",
        "BGN",
        source_document="custom_import_inv.pdf",
        source_type=DocumentType.SERVICE_INVOICE,
    )
    bundle.declaration_facts.alternatives.append(
        _fact("currency.transaction_currency", "EUR")
    )

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="ca07-goods-currency",
    )

    assert shipment.currency == "EUR"
    assert shipment.declaration_currency == "EUR"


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
        customs_date=date(2020, 10, 2),
    )

    valuation_input = worksheet.lines[0].valuation_input
    assert valuation_input.freight_to_eu_border == Decimal("280.00")
    assert UNSPLIT_FREIGHT_ASSUMPTION_CODE in valuation_input.review_required_assumptions
    assert valuation_input.requires_human_review is True
    assert worksheet.shipment.invoice_date != date(2020, 10, 2)
    assert worksheet.shipment.customs_date == date(2020, 10, 2)
    assert valuation_input.invoice_date == date(2020, 10, 2)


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
async def test_set6_style_worksheet_explains_every_charge_decision() -> None:
    """VAL-001 keeps the CIF basis while separating non-goods charges."""

    bundle = _bundle(
        currency="USD",
        incoterm="CIF",
        named_place="Varna",
        invoice_requires_confirmation=True,
        credit_note_amount="118.80 USD",
        valuation_evidence=ValuationEvidence(
            freight_amounts=[
                _evidence_fact("valuation.freight_amount", "1250.00 USD"),
                _evidence_fact("valuation.freight_amount", "250.00 USD"),
            ],
            insurance_amounts=[
                _evidence_fact(
                    "valuation.insurance_amount",
                    "60.00 USD",
                    excerpt="Cargo insurance premium 60.00 USD",
                    source_type=DocumentType.INSURANCE_CERTIFICATE,
                )
            ],
        ),
    )
    store = SupportingDocumentEvidenceStore()
    for item in (
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="valuation.port_service_charge",
            source_document="port_service_invoice.pdf",
            source_document_type=DocumentType.SERVICE_INVOICE,
            source_role=DocumentRole.IGNORE,
            legal_function="service_charge",
            value="Port handling charge 250.00 USD",
            excerpt=(
                "Invoice 2026-77 dated 2026-07-01; "
                "port handling charge 999.00 USD"
            ),
            usable_for=[DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY],
            reliability=SupportingFactReliability.REVIEW_ONLY,
        ),
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.TRANSPORT,
            kind="declaration_fact",
            field_key="valuation.post_import_transport",
            source_document="inland_transport_invoice.pdf",
            source_document_type=DocumentType.FREIGHT_INVOICE,
            source_role=DocumentRole.SUPPORTING_TRANSPORT,
            legal_function="transport_charge_evidence",
            value="Post-import inland transport 300.00 USD",
            excerpt="Post-import inland transport 300.00 USD",
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            reliability=SupportingFactReliability.REVIEW_ONLY,
        ),
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="valuation.vat_only_charge",
            source_document="vat_base_support.pdf",
            source_document_type=DocumentType.SERVICE_INVOICE,
            source_role=DocumentRole.IGNORE,
            legal_function="service_charge",
            value="VAT-only charge 75.00 USD",
            excerpt="VAT-only charge 75.00 USD",
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            reliability=SupportingFactReliability.AUDIT_ONLY,
        ),
    ):
        store.add_item(item)
    bundle.supporting_evidence_store = store

    worksheet = await value_declaration_lines_from_bundle(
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
        fallback_shipment_id="val-001-set6-style",
        orchestrator=_FixedValuationProvider(),
    )

    assert worksheet.lines[0].valuation_input.base_price == Decimal("18581.20")
    assert [section.section_key for section in worksheet.charge_sections] == [
        "invoice_value",
        "deductions_credit_notes",
        "cif_included_charges",
        "insurance",
        "freight",
        "port_service_charges",
        "post_import_transport",
        "vat_only_charges",
    ]
    charges = [
        charge
        for section in worksheet.charge_sections
        for charge in section.charges
    ]
    assert all(
        charge.source_document
        and charge.decision
        and charge.reason
        and charge.legal_category
        for charge in charges
    )
    invoice_charge = next(
        charge for charge in charges if charge.section_key == "invoice_value"
    )
    assert invoice_charge.amount == Decimal("18700.00")
    assert invoice_charge.currency == "USD"
    assert invoice_charge.decision == "include"
    assert invoice_charge.review_required is True
    credit_note = next(
        charge
        for charge in charges
        if charge.section_key == "deductions_credit_notes"
    )
    assert credit_note.amount == Decimal("118.80")
    assert credit_note.decision == "exclude"
    assert {
        (charge.amount, charge.decision, charge.review_required)
        for charge in charges
        if charge.section_key == "cif_included_charges"
    } == {
        (Decimal("1250.00"), "already_included", True),
        (Decimal("250.00"), "already_included", True),
        (Decimal("60.00"), "already_included", True),
    }
    required_charge_ids = {
        charge.charge_id
        for charge in charges
        if charge.review_required
        and charge.section_key in {"invoice_value", "cif_included_charges"}
    }
    assert {
        action.action_id.split(":charge:", 1)[1]
        for action in worksheet.review_actions
        if ":charge:" in action.action_id
    } >= required_charge_ids
    port_charge = next(
        charge
        for charge in charges
        if charge.section_key == "port_service_charges"
    )
    assert port_charge.decision == "exclude"
    assert port_charge.amount == Decimal("250.00")
    assert port_charge.review_required is True
    assert any(
        action.action_id.endswith(f"charge:{port_charge.charge_id}")
        and action.severity == "blocking"
        and action.blocking
        for action in worksheet.review_actions
    )
    assert worksheet.can_approve is False
    inland_transport = next(
        charge
        for charge in charges
        if charge.section_key == "post_import_transport"
    )
    assert inland_transport.amount == Decimal("300.00")
    assert inland_transport.decision == "exclude"
    assert inland_transport.legal_category == "UCC Article 72(a)"
    vat_charge = next(
        charge
        for charge in charges
        if charge.section_key == "vat_only_charges"
    )
    assert vat_charge.amount == Decimal("75.00")
    assert vat_charge.decision == "exclude"
    assert "not Article 70" in vat_charge.legal_category


def test_supporting_charge_ids_are_stable_and_ignore_non_charge_facts() -> None:
    """Charge IDs do not depend on unrelated supporting-store positions."""

    charge = SupportingDocumentEvidenceItem(
        bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
        kind="declaration_fact",
        field_key="valuation.port_service_charge",
        source_document="port_service_invoice.pdf",
        source_document_type=DocumentType.SERVICE_INVOICE,
        source_role=DocumentRole.IGNORE,
        legal_function="service_charge",
        value=(
            "Invoice 2026-77 dated 2026-07-01; "
            "port handling charge 250.00 USD"
        ),
        excerpt="Invoice 2026-77; port handling charge 999.00 USD",
        usable_for=[DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY],
        reliability=SupportingFactReliability.REVIEW_ONLY,
    )
    unrelated = SupportingDocumentEvidenceItem(
        bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
        kind="declaration_fact",
        field_key="party.buyer",
        source_document="port_service_invoice.pdf",
        source_document_type=DocumentType.SERVICE_INVOICE,
        source_role=DocumentRole.IGNORE,
        legal_function="service_charge",
        value="Buyer reference 12345",
        excerpt="Buyer reference 12345",
        usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
        reliability=SupportingFactReliability.REVIEW_ONLY,
    )
    route_reference = SupportingDocumentEvidenceItem(
        bucket=SupportingEvidenceBucket.TRANSPORT,
        kind="declaration_fact",
        field_key="transport.route_to",
        source_document="transport_document.pdf",
        source_document_type=DocumentType.TRANSPORT_DOCUMENT,
        source_role=DocumentRole.SUPPORTING_TRANSPORT,
        legal_function="transport_charge_evidence",
        value="Port 3, Varna",
        excerpt="Route destination: Port 3, Varna",
        usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
        reliability=SupportingFactReliability.REVIEW_ONLY,
    )
    baseline_store = SupportingDocumentEvidenceStore()
    baseline_store.add_item(charge)
    shifted_store = SupportingDocumentEvidenceStore()
    shifted_store.add_item(unrelated)
    shifted_store.add_item(route_reference)
    shifted_store.add_item(charge)

    charge_ids: list[str] = []
    for store in (baseline_store, shifted_store):
        bundle = _bundle(currency="USD", incoterm="CIF", named_place="Varna")
        bundle.supporting_evidence_store = store
        shipment = declaration_valuation_shipment_input_from_bundle(
            bundle,
            fallback_shipment_id="val-001-stable-charge-id",
        )
        port_charges = [
            decision
            for decision in shipment.charge_decisions
            if decision.section_key == "port_service_charges"
        ]
        assert len(port_charges) == 1
        assert port_charges[0].amount == Decimal("250.00")
        charge_ids.append(port_charges[0].charge_id)

    assert charge_ids[0] == charge_ids[1]

    repeated_store = SupportingDocumentEvidenceStore()
    for row_number in (1, 2):
        repeated_store.add_item(
            charge.model_copy(
                update={
                    "excerpt": "Port handling charge 250.00 USD",
                    "provenance": [
                        EvidenceProvenance(
                            source_document="port_service_invoice.pdf",
                            source_type="table",
                            field_path="valuation.port_service_charge",
                            excerpt="Port handling charge 250.00 USD",
                            page_number=1,
                            table_id="charges-table",
                            row_number=row_number,
                        )
                    ],
                }
            )
        )
    repeated_bundle = _bundle(currency="USD", incoterm="CIF", named_place="Varna")
    repeated_bundle.supporting_evidence_store = repeated_store
    repeated_shipment = declaration_valuation_shipment_input_from_bundle(
        repeated_bundle,
        fallback_shipment_id="val-001-repeated-charge-id",
    )
    repeated_ids = [
        decision.charge_id
        for decision in repeated_shipment.charge_decisions
        if decision.section_key == "port_service_charges"
    ]
    assert len(repeated_ids) == 2
    assert len(set(repeated_ids)) == 2


@pytest.mark.parametrize(
    ("value", "excerpt", "expected_currency", "expects_currency_conflict"),
    [
        (
            "Port handling charge USD 250 invoice 2026-77",
            "Port handling charge USD 250 invoice 2026-77",
            "USD",
            False,
        ),
        (
            "250.00",
            "Port handling charge 250.00 EUR",
            "EUR",
            True,
        ),
        (
            "Port handling charge 250 Euro",
            "Port handling charge 250 Euro",
            "EUR",
            True,
        ),
    ],
)
def test_supporting_charge_parser_uses_nearest_amount_and_explicit_currency(
    value: str,
    excerpt: str,
    expected_currency: str,
    expects_currency_conflict: bool,
) -> None:
    """Supporting charges retain the labelled amount and source currency."""

    store = SupportingDocumentEvidenceStore()
    store.add_item(
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="valuation.port_service_charge",
            source_document="port_service_invoice.pdf",
            source_document_type=DocumentType.SERVICE_INVOICE,
            source_role=DocumentRole.IGNORE,
            legal_function="service_charge",
            value=value,
            excerpt=excerpt,
            usable_for=[
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ],
            reliability=SupportingFactReliability.REVIEW_ONLY,
        )
    )
    bundle = _bundle(currency="USD", incoterm="CIF", named_place="Varna")
    bundle.supporting_evidence_store = store

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="val-001-labelled-supporting-charge",
    )

    charge = next(
        decision
        for decision in shipment.charge_decisions
        if decision.section_key == "port_service_charges"
    )
    assert charge.amount == Decimal("250.00")
    assert charge.currency == expected_currency
    assert ("differs from transaction currency" in charge.reason) is (
        expects_currency_conflict
    )


def test_supporting_charges_use_source_currency_and_review_inland_route() -> None:
    """Sibling currency facts and ambiguous inland routes remain reviewable."""

    store = SupportingDocumentEvidenceStore()
    for item in (
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="currency.service_currency",
            source_document="port_service_invoice.pdf",
            source_document_type=DocumentType.SERVICE_INVOICE,
            source_role=DocumentRole.IGNORE,
            legal_function="service_charge",
            value="USD",
            excerpt="Invoice currency: USD",
            usable_for=[DocumentEvidenceUse.VALUATION],
            reliability=SupportingFactReliability.CORROBORATING,
        ),
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="valuation.port_service_charge",
            source_document="port_service_invoice.pdf",
            source_document_type=DocumentType.SERVICE_INVOICE,
            source_role=DocumentRole.IGNORE,
            legal_function="service_charge",
            value="1,250",
            excerpt="Port handling charge 1,250",
            usable_for=[DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY],
            reliability=SupportingFactReliability.REVIEW_ONLY,
        ),
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.TRANSPORT,
            kind="declaration_fact",
            field_key="valuation.inland_transport",
            source_document="origin_inland_transport.pdf",
            source_document_type=DocumentType.FREIGHT_INVOICE,
            source_role=DocumentRole.SUPPORTING_TRANSPORT,
            legal_function="transport_charge_evidence",
            value="100.00 USD",
            excerpt="Factory to export port inland transport 100.00 USD",
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            reliability=SupportingFactReliability.REVIEW_ONLY,
        ),
    ):
        store.add_item(item)
    bundle = _bundle(currency="EUR", incoterm="CIF", named_place="Varna")
    bundle.supporting_evidence_store = store

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="val-001-source-currency",
    )

    port_charge = next(
        decision
        for decision in shipment.charge_decisions
        if decision.section_key == "port_service_charges"
    )
    assert port_charge.amount == Decimal("1250.00")
    assert port_charge.currency == "USD"
    assert port_charge.review_required is True
    inland_charge = next(
        decision
        for decision in shipment.charge_decisions
        if decision.source_field == "valuation.inland_transport"
    )
    assert inland_charge.section_key == "freight"
    assert inland_charge.decision == "review_required"
    assert "71" in inland_charge.legal_category
    assert "72" in inland_charge.legal_category
    assert inland_charge.review_required is True


def test_addable_freight_ledger_marks_unconsumed_candidates_for_review() -> None:
    """Only freight consumed by deterministic mapping is labeled included."""

    shipment = declaration_valuation_shipment_input_from_bundle(
        _bundle(
            currency="EUR",
            incoterm="EXW",
            named_place="Istanbul",
            valuation_evidence=ValuationEvidence(
                freight_amounts=[
                    _evidence_fact("valuation.freight_amount", "100.00 EUR"),
                    _evidence_fact("valuation.freight_amount", "40.00 EUR"),
                ]
            ),
        ),
        fallback_shipment_id="val-001-multiple-addable-freight",
    )

    freight = [
        decision
        for decision in shipment.charge_decisions
        if decision.section_key == "freight"
        and decision.source_field == "valuation.freight_amount"
    ]
    assert shipment.freight_to_eu_border == Decimal("100.00")
    assert len(freight) == 2
    assert freight[0].decision == "include"
    assert freight[1].decision == "review_required"
    assert freight[1].review_required is True
    assert "not consumed" in freight[1].reason.casefold()


def test_untyped_insurance_ledger_keeps_all_candidates_out_of_arithmetic() -> None:
    """Legacy amounts need semantic and inclusion review before consumption."""

    shipment = declaration_valuation_shipment_input_from_bundle(
        _bundle(
            currency="EUR",
            incoterm="EXW",
            named_place="Istanbul",
            valuation_evidence=ValuationEvidence(
                insurance_amounts=[
                    _evidence_fact("valuation.insurance_amount", "25.00 EUR"),
                    _evidence_fact("valuation.insurance_amount", "10.00 EUR"),
                ]
            ),
        ),
        fallback_shipment_id="val-001-multiple-addable-insurance",
    )

    insurance = [
        decision
        for decision in shipment.charge_decisions
        if decision.section_key == "insurance"
        and decision.source_field == "valuation.insurance_amount"
    ]
    assert shipment.insurance_cost is None
    assert len(insurance) == 2
    assert insurance[0].decision == "review_required"
    assert insurance[0].amount_semantic_level == "premium_or_cost"
    assert insurance[0].inclusion_decision == "pending"
    assert insurance[1].decision == "review_required"
    assert insurance[1].review_required is True
    assert "not consumed" in insurance[1].reason.casefold()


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
    invoice_requires_confirmation: bool = False,
) -> DocumentBundle:
    facts = DeclarationFactBundle(
        invoice=type(DeclarationFactBundle().invoice)(
            invoice_date=_fact("invoice.invoice_date", "2024-04-15"),
            goods_value=_fact(
                "invoice.goods_value",
                f"18700.00 {currency}",
                requires_confirmation=invoice_requires_confirmation,
            ),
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
    requires_confirmation: bool = False,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=_fact_category(key),
        value=value,
        confidence=0.9,
        requires_confirmation=requires_confirmation,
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
