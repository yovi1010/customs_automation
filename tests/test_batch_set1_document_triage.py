"""SET_1 document-triage regression tests."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentRole,
    DocumentType,
)

from .batch_set1_helpers import load_documents, segment_for


def test_set1_triage_preserves_broker_document_roles() -> None:
    """SET_1 documents keep the roles needed for downstream BATCH decisions."""

    documents = {document.filename: document for document in load_documents().documents}

    assert documents["inspection_certificate.pdf"].expected_primary_type == DocumentType.INSPECTION_CERTIFICATE
    assert documents["inspection_certificate.pdf"].expected_primary_role == DocumentRole.SUPPORTING_GOODS_DETAIL
    assert documents["packing_list.pdf"].expected_primary_type == DocumentType.PACKING_LIST
    assert documents["packing_list.pdf"].expected_primary_role == DocumentRole.SUPPORTING_PACKING
    assert documents["Bill_of_Landing.pdf"].expected_primary_role == DocumentRole.SUPPORTING_TRANSPORT
    assert documents["CMR.pdf"].expected_primary_role == DocumentRole.SUPPORTING_TRANSPORT

    inspection = segment_for("inspection_certificate.pdf")
    packing = segment_for("packing_list.pdf")
    bill_of_lading = segment_for("Bill_of_Landing.pdf")
    assert DocumentEvidenceUse.CLASSIFICATION in inspection.evidence_uses
    assert DocumentEvidenceUse.CLASSIFICATION in packing.evidence_uses
    assert DocumentEvidenceUse.CLASSIFICATION in bill_of_lading.evidence_uses
    assert DocumentEvidenceUse.TRANSPORT in bill_of_lading.evidence_uses


def test_set1_atr_is_movement_evidence_not_product_origin_proof() -> None:
    """A.TR certificates remain origin-context evidence, not product-origin proof."""

    for filename in ("A_TR.pdf", "A_TR_DE.pdf"):
        atr = segment_for(filename)

        assert atr.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
        assert atr.role == DocumentRole.SUPPORTING_ORIGIN
        assert atr.evidence_uses == [
            DocumentEvidenceUse.MOVEMENT,
            DocumentEvidenceUse.TRANSPORT,
            DocumentEvidenceUse.REVIEW_ONLY,
        ]
        assert atr.legal_function is not None
        assert "movement" in atr.legal_function.lower()
        assert "not product-origin proof" in atr.legal_function.lower()


def test_set1_review_only_documents_do_not_contaminate_goods_value_or_classification() -> None:
    """Service and customs helper documents are retained for review only."""

    service = segment_for("custom_import_inv.pdf")
    assert service.role == DocumentRole.SUPPORTING_VALUATION
    assert service.evidence_uses == [DocumentEvidenceUse.REVIEW_ONLY]
    assert {fact.field for fact in service.extracted_facts} == {
        "valuation.service_net_amount",
        "currency.service_currency",
        "valuation.service_scope",
    }

    temporary_storage = segment_for("declaration_temp_storage.pdf")
    assert temporary_storage.role == DocumentRole.IGNORE
    assert temporary_storage.evidence_uses == [DocumentEvidenceUse.REVIEW_ONLY]
    assert temporary_storage.extracted_facts == []

    helper_segments = load_documents().documents[-1].expected_segments
    assert helper_segments[0].document_type == DocumentType.TRANSIT_DECLARATION
    assert helper_segments[0].evidence_uses == [DocumentEvidenceUse.TRANSPORT]
    assert helper_segments[1].document_type == DocumentType.TRANSIT_ITEM_LIST
    assert DocumentEvidenceUse.CLASSIFICATION in helper_segments[1].evidence_uses
    assert helper_segments[-1].document_type == DocumentType.CUSTOMS_DECLARATION
    assert helper_segments[-1].evidence_uses == [DocumentEvidenceUse.REVIEW_ONLY]
