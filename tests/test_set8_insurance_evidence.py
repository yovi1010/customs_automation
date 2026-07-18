"""SET8-005 insurance evidence and valuation-boundary regressions."""

from __future__ import annotations

from datetime import date

from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_shipment_input_from_bundle,
)
from customs_assistant.batch.document_intelligence import (
    CurrencyDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    IncotermDeclarationFacts,
    InsuranceAmountSemanticLevel,
    InsuranceInclusionDecision,
    InvoiceDeclarationFacts,
)


def _insurance_packet(text: str) -> DocumentBundle:
    """Return a synthetic reviewer-typed insurance document packet."""

    return DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="insurance-certificate.pdf",
                text=text,
                source_file_id=805,
                segment_id="segment-insurance-page-3",
                page_range=[3],
                confirmed_document_type=DocumentType.INSURANCE_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            )
        ]
    )


def _fact(key: str, value: str) -> DeclarationFact:
    """Return a small source-backed declaration fact."""

    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.INVOICE,
        value=value,
        confidence=0.99,
        anchors=[
            DeclarationSourceAnchor(
                source_document="invoice.pdf",
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path=key,
                excerpt=value,
            )
        ],
    )


def _valuation_ready(bundle: DocumentBundle, *, incoterm: str = "EXW") -> DocumentBundle:
    """Attach the minimum deterministic invoice facts used by the adapter."""

    bundle.bundle_id = "set8-insurance"
    bundle.declaration_facts = DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_date=_fact("invoice.invoice_date", date(2026, 7, 1).isoformat()),
        ),
        currencies=CurrencyDeclarationFacts(
            transaction_currency=_fact("currency.transaction_currency", "USD"),
        ),
        incoterms=IncotermDeclarationFacts(
            incoterm=_fact("incoterm.incoterm", incoterm),
            named_place=_fact("incoterm.named_place", "Burgas, Bulgaria"),
        ),
    )
    # The one-document helper intentionally represents a legacy single-
    # transaction packet, letting this test isolate the inclusion boundary.
    bundle.documents = []
    return bundle


def test_insured_value_is_typed_corroborating_evidence_not_a_premium() -> None:
    """The policy limit remains visible without becoming a valuation charge."""

    bundle = _insurance_packet(
        "\n".join(
            (
                "MARINE INSURANCE CERTIFICATE",
                "Invoice No: INV-SET8-005",
                "Shipment Reference: BL-SET8-005",
                "Insured Party: EXAMPLE IMPORTER LTD",
                "Goods: SYNTHETIC MACHINE PARTS",
                "Route: GEMLIK TO BURGAS",
                "Coverage Start: 2026-07-01",
                "Insured Value: USD 46,044.90",
            )
        )
    )

    assert len(bundle.valuation_evidence.insurance_documents) == 1
    evidence = bundle.valuation_evidence.insurance_documents[0]
    assert evidence.insured_value is not None
    assert evidence.insured_value.amount.value == "46,044.90 USD"
    assert evidence.insured_value.currency == "USD"
    assert evidence.insured_value.semantic_level is InsuranceAmountSemanticLevel.INSURED_VALUE
    assert evidence.premium_or_cost is None
    assert evidence.invoice_reference is not None
    assert evidence.invoice_reference.value == "INV-SET8-005"
    assert evidence.shipment_reference is not None
    assert evidence.shipment_reference.value == "BL-SET8-005"
    assert evidence.coverage_start is not None
    assert evidence.coverage_start.value == "2026-07-01"
    assert evidence.route_from is not None and evidence.route_from.value == "GEMLIK"
    assert evidence.route_to is not None and evidence.route_to.value == "BURGAS"
    assert bundle.valuation_evidence.insurance_amounts == []
    assert any(
        request.field_key == "insurance.premium_or_cost"
        and "premium" in request.question.casefold()
        for request in bundle.confirmation_requests
    )
    assert all(
        provenance.source_segment_id == "segment-insurance-page-3"
        and provenance.page_number == 3
        and provenance.line_number is not None
        for fact in evidence.facts()
        for provenance in fact.provenance
    )


def test_explicit_premium_stays_out_of_arithmetic_until_inclusion_review() -> None:
    """A typed premium is reviewable but fail-closed until a reviewer includes it."""

    bundle = _valuation_ready(
        _insurance_packet(
            "\n".join(
                (
                    "CARGO INSURANCE CERTIFICATE",
                    "Invoice No: INV-SET8-005",
                    "Insurance Premium: USD 125.00",
                )
            )
        )
    )
    evidence = bundle.valuation_evidence.insurance_documents[0]
    assert evidence.premium_or_cost is not None
    assert evidence.premium_or_cost.semantic_level is InsuranceAmountSemanticLevel.PREMIUM_OR_COST

    pending = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="set8-insurance",
    )
    assert pending.insurance_cost is None
    insurance_decision = next(
        decision for decision in pending.charge_decisions if decision.service_type == "insurance"
    )
    assert insurance_decision.decision == "review_required"
    assert insurance_decision.amount_semantic_level == "premium_or_cost"
    assert insurance_decision.inclusion_decision == "pending"

    evidence.premium_or_cost.reviewer_command_id = "review-command-set8-005"
    evidence.premium_or_cost.inclusion_decision = InsuranceInclusionDecision.INCLUDE
    approved = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="set8-insurance",
    )
    assert approved.insurance_cost == 125
    insurance_decision = next(
        decision for decision in approved.charge_decisions if decision.service_type == "insurance"
    )
    assert insurance_decision.decision == "include"
    assert insurance_decision.review_required is False


def test_linked_premium_stays_a_candidate_allocation_until_inclusion_review() -> None:
    """Shipment linkage alone cannot approve a premium ledger allocation."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                text=(
                    "COMMERCIAL INVOICE\nInvoice No: INV-SET8-005\n"
                    "Description Quantity Amount\nSynthetic parts 1 PCS 1000 USD\n"
                    "Invoice Total: 1000 USD"
                ),
                is_primary=True,
                source_file_id=801,
                segment_id="segment-invoice-page-1",
                page_range=[1],
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="insurance-certificate.pdf",
                text=(
                    "CARGO INSURANCE CERTIFICATE\nInvoice No: INV-SET8-005\n"
                    "Insurance Premium: USD 125.00"
                ),
                source_file_id=805,
                segment_id="segment-insurance-page-3",
                page_range=[3],
                confirmed_document_type=DocumentType.INSURANCE_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            ),
        ]
    )

    assert any(
        link.source_entity_id == "segment-insurance-page-3"
        and link.decision.value == "approved"
        and "valuation" in link.usable_for
        for link in bundle.entity_graph.links
    )
    assert len(bundle.entity_graph.charge_allocations) == 1
    allocation = bundle.entity_graph.charge_allocations[0]
    assert allocation.field_key == "valuation.insurance_amount"
    assert allocation.decision.value == "needs_review"
    assert allocation.allocations == ()
    assert any(
        request.field_key == "insurance.inclusion_decision"
        for request in bundle.confirmation_requests
    )


def test_currency_mismatch_and_ambiguous_scope_remain_review_only() -> None:
    """Currency and transaction scope gates both block premium arithmetic."""

    bundle = _valuation_ready(
        _insurance_packet("CARGO INSURANCE CERTIFICATE\nInsurance Premium: EUR 125.00")
    )
    premium = bundle.valuation_evidence.insurance_documents[0].premium_or_cost
    assert premium is not None
    premium.reviewer_command_id = "review-command-set8-005"
    premium.inclusion_decision = InsuranceInclusionDecision.INCLUDE

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="set8-insurance",
    )
    assert shipment.insurance_cost is None
    assert shipment.insurance_status == "needs_review"

    # Restoring packet documents makes transaction association explicit; no
    # approved stable link exists, so scope remains review-required as well.
    scoped = _insurance_packet("CARGO INSURANCE CERTIFICATE\nInsurance Premium: USD 125.00")
    scoped = _valuation_ready(scoped)
    scoped.documents = _insurance_packet(
        "CARGO INSURANCE CERTIFICATE\nInsurance Premium: USD 125.00"
    ).documents
    premium = scoped.valuation_evidence.insurance_documents[0].premium_or_cost
    assert premium is not None
    premium.reviewer_command_id = "review-command-set8-005"
    premium.inclusion_decision = InsuranceInclusionDecision.INCLUDE
    shipment = declaration_valuation_shipment_input_from_bundle(
        scoped,
        fallback_shipment_id="set8-insurance",
    )
    assert shipment.insurance_cost is None
    assert shipment.insurance_status == "needs_review"


def test_cif_evidence_never_double_adds_reviewed_premium() -> None:
    """Even an included, scoped premium remains excluded when CIF already covers it."""

    bundle = _valuation_ready(
        _insurance_packet("CARGO INSURANCE CERTIFICATE\nInsurance Premium: USD 125.00"),
        incoterm="CIF",
    )
    premium = bundle.valuation_evidence.insurance_documents[0].premium_or_cost
    assert premium is not None
    premium.reviewer_command_id = "review-command-set8-005"
    premium.inclusion_decision = InsuranceInclusionDecision.INCLUDE

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="set8-insurance",
    )
    assert shipment.insurance_cost is None
    assert shipment.insurance_status == "included_in_price"
    decision = next(item for item in shipment.charge_decisions if item.service_type == "insurance")
    assert decision.decision == "already_included"
    assert decision.inclusion_decision == "already_included"
