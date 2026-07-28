"""AUDIT-BATCH-010 regressions for the customs-value and import-VAT ledger."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_shipment_input_from_bundle,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLinkApplicability,
    DocumentRole,
    DocumentType,
    SupportingDocumentEvidenceItem,
    SupportingDocumentEvidenceStore,
    SupportingEvidenceBucket,
    SupportingFactReliability,
    ValuationEvidence,
)
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance


def test_fca_unsplit_freight_requires_pre_entry_post_entry_allocation() -> None:
    """FCA freight is provisionally included while its route split stays reviewable."""

    bundle = _bundle(incoterm="FCA", named_place="Istanbul")
    bundle.valuation_evidence.freight_amounts = [
        _evidence_fact(
            "valuation.freight_amount",
            "1250.00 EUR",
            source_document="freight_invoice.pdf",
            page_number=2,
        )
    ]

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="audit-batch-010-fca",
    )
    freight = next(charge for charge in shipment.charge_decisions if charge.service_type == "freight")

    assert shipment.freight_to_eu_border == Decimal("1250.00")
    assert any(
        note == "valuation.freight.unsplit_total_applied_to_border"
        for note in shipment.notes
    )
    assert freight.route_segment == "unallocated_pre_post_entry"
    assert freight.included_in_invoice == "not_included"
    assert freight.customs_value_decision == "review_required"
    assert freight.import_vat_decision == "review_required"
    assert freight.customs_value_review_required is True
    assert freight.import_vat_review_required is True
    assert freight.evidence_refs[0].source_document == "freight_invoice.pdf"
    assert freight.evidence_refs[0].page_number == 2
    assert "pre-entry" in freight.customs_value_reason
    assert "post-entry" in freight.customs_value_reason


def test_cif_freight_and_insurance_are_visible_but_not_double_added() -> None:
    """CIF evidence remains audited while both bases record prior inclusion."""

    bundle = _bundle(incoterm="CIF", named_place="Varna")
    bundle.valuation_evidence = ValuationEvidence(
        freight_amounts=[
            _evidence_fact(
                "valuation.freight_amount",
                "500.00 USD",
                source_document="freight.pdf",
                page_number=1,
            )
        ],
        insurance_amounts=[
            _evidence_fact(
                "valuation.insurance_amount",
                "50.00 USD",
                source_document="insurance.pdf",
                page_number=3,
                excerpt="Insurance premium 50.00 USD",
            )
        ],
    )
    bundle.declaration_facts.currencies.transaction_currency.value = "USD"
    bundle.declaration_facts.currencies.freight_currency.value = "USD"

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="audit-batch-010-cif",
    )
    charges = {
        charge.service_type: charge
        for charge in shipment.charge_decisions
        if charge.service_type in {"freight", "insurance"}
    }

    assert shipment.freight_to_eu_border is None
    assert shipment.insurance_cost is None
    assert set(charges) == {"freight", "insurance"}
    assert all(charge.included_in_invoice == "included" for charge in charges.values())
    assert all(charge.customs_value_decision == "already_included" for charge in charges.values())
    assert all(charge.import_vat_decision == "already_included" for charge in charges.values())
    assert charges["insurance"].evidence_refs[0].page_number == 3


def test_terminal_invoices_remain_separate_with_tax_and_dual_base_decisions() -> None:
    """Every terminal invoice stays visible with explicit CV and VAT treatment."""

    bundle = _bundle(incoterm="CIF", named_place="Varna")
    store = SupportingDocumentEvidenceStore()
    for index, amount in enumerate(("250.00", "175.00"), start=1):
        source_document = f"terminal_invoice_{index}.pdf"
        store.add_item(
            SupportingDocumentEvidenceItem(
                bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
                kind="declaration_fact",
                field_key="valuation.terminal_charge",
                source_document=source_document,
                source_document_type=DocumentType.SERVICE_INVOICE,
                source_role=DocumentRole.IGNORE,
                legal_function="service_charge",
                value=f"Terminal handling charge {amount} EUR; VAT amount: 50.00 EUR",
                excerpt=f"Terminal handling charge {amount} EUR; VAT amount: 50.00 EUR",
                provenance=[
                    EvidenceProvenance(
                        source_document=source_document,
                        source_type="table",
                        field_path="valuation.terminal_charge",
                        excerpt=f"Terminal handling charge {amount} EUR; VAT amount: 50.00 EUR",
                        page_number=index,
                        table_id="charges",
                        row_number=1,
                    )
                ],
                usable_for=[DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY],
                reliability=SupportingFactReliability.REVIEW_ONLY,
            )
        )
    bundle.supporting_evidence_store = store

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="audit-batch-010-terminal",
    )
    terminal = [charge for charge in shipment.charge_decisions if charge.service_type == "terminal_handling"]

    assert len(terminal) == 2
    assert {charge.source_document for charge in terminal} == {
        "terminal_invoice_1.pdf",
        "terminal_invoice_2.pdf",
    }
    assert {charge.amount for charge in terminal} == {Decimal("250.00"), Decimal("175.00")}
    assert all(charge.tax_amount == Decimal("50.00") for charge in terminal)
    assert all(charge.tax_currency == "EUR" for charge in terminal)
    assert all(charge.route_segment == "unknown" for charge in terminal)
    assert all(charge.customs_value_decision == "exclude" for charge in terminal)
    assert all(charge.import_vat_decision == "review_required" for charge in terminal)
    assert {charge.evidence_refs[0].page_number for charge in terminal} == {1, 2}
    assert all(charge.customs_value_reason and charge.import_vat_reason for charge in terminal)


def test_set8_destination_services_are_ledgered_once_and_payment_is_not_a_charge() -> None:
    """Service invoice fields form one charge; payment evidence cannot create one."""

    bundle = _bundle(incoterm="CIF", named_place="Varna")
    store = SupportingDocumentEvidenceStore()
    _add_service_invoice_facts(
        store,
        source_document="first_destination_service.pdf",
        amount="803.06 BGN",
        scope="Service up to first destination Varna",
        page_number=1,
    )
    _add_service_invoice_facts(
        store,
        source_document="unconfirmed_service.pdf",
        amount="664.98 BGN",
        scope="Shipment and destination scope not stated",
        page_number=2,
    )
    store.add_item(
        SupportingDocumentEvidenceItem(
            bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
            kind="declaration_fact",
            field_key="valuation.payment_amount",
            source_document="payment_order.pdf",
            source_document_type=DocumentType.PAYMENT_ORDER,
            source_role=DocumentRole.IGNORE,
            legal_function="payment_audit",
            value="803.06 BGN",
            excerpt="Payment order 803.06 BGN",
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            reliability=SupportingFactReliability.REVIEW_ONLY,
            link_applicability=DocumentLinkApplicability.UNLINKED,
        )
    )
    bundle.supporting_evidence_store = store

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="set8-destination-ledger",
    )
    services = [
        charge
        for charge in shipment.charge_decisions
        if charge.source_document.endswith("service.pdf")
    ]

    assert len(services) == 2
    assert not any(charge.source_document == "payment_order.pdf" for charge in shipment.charge_decisions)
    first_destination = next(
        charge for charge in services if charge.source_document == "first_destination_service.pdf"
    )
    unconfirmed = next(
        charge for charge in services if charge.source_document == "unconfirmed_service.pdf"
    )
    assert first_destination.amount == Decimal("803.06")
    assert first_destination.net_amount == Decimal("803.06")
    assert first_destination.gross_amount == Decimal("803.06")
    assert first_destination.currency == "BGN"
    assert first_destination.first_destination_scope == "to_first_destination"
    assert first_destination.customs_value_decision == "exclude"
    assert first_destination.import_vat_decision == "review_required"
    assert first_destination.review_required is True
    assert unconfirmed.amount == Decimal("664.98")
    assert unconfirmed.first_destination_scope == "unknown"
    assert unconfirmed.customs_value_decision == "exclude"
    assert unconfirmed.import_vat_decision == "review_required"
    assert unconfirmed.review_required is True


def _add_service_invoice_facts(
    store: SupportingDocumentEvidenceStore,
    *,
    source_document: str,
    amount: str,
    scope: str,
    page_number: int,
) -> None:
    for field_key, value in (
        ("valuation.service_net_amount", amount),
        ("valuation.service_tax_amount", "0.00 BGN"),
        ("valuation.service_gross_amount", amount),
        ("currency.service_currency", "BGN"),
        ("valuation.service_scope", scope),
    ):
        store.add_item(
            SupportingDocumentEvidenceItem(
                bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
                kind="declaration_fact",
                field_key=field_key,
                source_document=source_document,
                source_document_type=DocumentType.SERVICE_INVOICE,
                source_role=DocumentRole.SUPPORTING_VALUATION,
                legal_function="service_charge",
                value=value,
                excerpt=f"{field_key}: {value}",
                provenance=[
                    EvidenceProvenance(
                        source_document=source_document,
                        source_type="table",
                        field_path=field_key,
                        excerpt=f"{field_key}: {value}",
                        page_number=page_number,
                        row_number=1,
                    )
                ],
                usable_for=[DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY],
                reliability=SupportingFactReliability.REVIEW_ONLY,
                requires_review=True,
                link_applicability=DocumentLinkApplicability.LINKED,
            )
        )


def _bundle(*, incoterm: str, named_place: str) -> DocumentBundle:
    facts = DeclarationFactBundle(
        invoice=type(DeclarationFactBundle().invoice)(
            invoice_date=_fact("invoice.invoice_date", "2026-07-02"),
            goods_value=_fact("invoice.goods_value", "1500.00 EUR"),
        ),
        currencies=type(DeclarationFactBundle().currencies)(
            transaction_currency=_fact("currency.transaction_currency", "EUR"),
            freight_currency=_fact("currency.freight_currency", "EUR"),
        ),
        incoterms=type(DeclarationFactBundle().incoterms)(
            incoterm=_fact("incoterm.code", incoterm),
            named_place=_fact("incoterm.named_place", named_place),
        ),
    )
    return DocumentBundle(bundle_id="audit-batch-010", declaration_facts=facts)


def _fact(key: str, value: str) -> DeclarationFact:
    category = (
        DeclarationFactCategory.INVOICE
        if key.startswith("invoice.")
        else DeclarationFactCategory.CURRENCY
        if key.startswith("currency.")
        else DeclarationFactCategory.INCOTERM
    )
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="commercial_invoice.pdf",
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path=key,
                excerpt=f"{key}: {value}",
                page_number=1,
                confidence=0.95,
            )
        ],
    )


def _evidence_fact(
    key: str,
    value: str,
    *,
    source_document: str,
    page_number: int,
    excerpt: str | None = None,
) -> EvidenceFact:
    return EvidenceFact(
        key=key,
        value=value,
        label=key,
        confidence=0.9,
        provenance=[
            EvidenceProvenance(
                source_document=source_document,
                source_type="ocr",
                field_path=key,
                excerpt=excerpt or f"{key}: {value}",
                page_number=page_number,
                confidence=0.9,
            )
        ],
        material=True,
        requires_confirmation=False,
    )
