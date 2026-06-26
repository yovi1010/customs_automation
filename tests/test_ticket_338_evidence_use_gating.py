"""Regression coverage for ticket #338 legal evidence-use gating."""

from __future__ import annotations

import pytest

from customs_assistant.audit_pack.export import build_batch_audit_pack_export
from customs_assistant.batch.document_intelligence import (
    DocumentEvidenceUse,
    DocumentReconciler,
    DocumentRole,
    DocumentTriageClassifier,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.models import (
    document_evidence_strength_for_field,
    document_evidence_uses,
    document_field_evidence_uses,
    document_legal_function,
    document_source_reliability_for_field,
)
from customs_assistant.batch.models import (
    BatchJob,
    JobStatus,
    OriginEvidenceAttachment,
    ProcessedLineItem,
)
from customs_assistant.batch.origin import build_ocr_fields_from_context

CMR_WITH_ATR_REFERENCE = """
CMR INTERNATIONAL CONSIGNMENT NOTE
Sender: Sanitized Exporter Ltd.
Consignee: Sanitized Importer Ltd.
Place of delivery: Sofia, Bulgaria
Sender instructions: WITH ATR
Gross weight: 1,000 KG
"""

PACKING_LIST_WITH_ATR_REFERENCE = """
PACKING LIST
Package count: 4 pallets
Net weight: 960 KG
Gross weight: 1,000 KG
Attached documents: WITH ATR
"""

COMMERCIAL_INVOICE_WITH_ORIGIN_AND_ATTACHED_ATR = """
COMMERCIAL INVOICE
Invoice No: CI-338
Goods: Synthetic customs fixture goods
Country of Origin: Turkey
Attached documents: WITH ATR
Total amount: 1000 EUR
"""

CERTIFICATE_OF_ORIGIN = """
CERTIFICATE OF ORIGIN
Issued by Sanitized Chamber of Commerce
Country of Origin: Turkey
Goods: Synthetic customs fixture goods
"""


@pytest.mark.parametrize(
    ("document_type", "expected_uses", "forbidden_uses"),
    [
        (
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
            {
                DocumentEvidenceUse.MOVEMENT,
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            },
            {DocumentEvidenceUse.ORIGIN},
        ),
        (
            DocumentType.CMR,
            {DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY},
            {DocumentEvidenceUse.ORIGIN, DocumentEvidenceUse.MOVEMENT},
        ),
        (
            DocumentType.PACKING_LIST,
            {DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY},
            {DocumentEvidenceUse.ORIGIN, DocumentEvidenceUse.MOVEMENT},
        ),
        (
            DocumentType.CERTIFICATE_OF_ORIGIN,
            {DocumentEvidenceUse.ORIGIN, DocumentEvidenceUse.REVIEW_ONLY},
            {DocumentEvidenceUse.MOVEMENT},
        ),
        (
            DocumentType.COMMERCIAL_INVOICE,
            {DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.VALUATION},
            {DocumentEvidenceUse.MOVEMENT},
        ),
    ],
)
def test_document_family_policy_allows_only_legal_evidence_uses(
    document_type: DocumentType,
    expected_uses: set[DocumentEvidenceUse],
    forbidden_uses: set[DocumentEvidenceUse],
) -> None:
    """Document families expose only legally valid downstream uses."""

    uses = set(document_evidence_uses(document_type))

    assert expected_uses.issubset(uses)
    assert uses.isdisjoint(forbidden_uses)
    assert document_legal_function(document_type)


def test_field_policy_downgrades_invoice_attached_atr_but_allows_origin_field() -> None:
    """Commercial invoice origin fields are field-specific, not attachment-wide."""

    assert document_field_evidence_uses(
        DocumentType.COMMERCIAL_INVOICE,
        "origin.proof_type",
        value="A.TR",
    ) == [DocumentEvidenceUse.REVIEW_ONLY]
    assert document_source_reliability_for_field(
        DocumentType.COMMERCIAL_INVOICE,
        "origin.proof_type",
        value="A.TR",
    ) == "review_only"
    assert document_evidence_strength_for_field(
        DocumentType.COMMERCIAL_INVOICE,
        "origin.proof_type",
        value="A.TR",
    ) == "audit_only"
    assert DocumentEvidenceUse.ORIGIN in document_field_evidence_uses(
        DocumentType.COMMERCIAL_INVOICE,
        "origin.claimed_origin",
        value="Turkey",
    )


@pytest.mark.asyncio
async def test_triage_uses_central_policy_for_cmr_and_packing() -> None:
    """Triage exposes transport and packing evidence without origin leakage."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    cmr = await classifier.classify_document(CMR_WITH_ATR_REFERENCE, filename="cmr.pdf")
    assert cmr.document_type == DocumentType.CMR
    assert cmr.role == DocumentRole.SUPPORTING_TRANSPORT
    assert cmr.legal_function == "transport_route_evidence"
    assert cmr.usable_for == [
        DocumentEvidenceUse.TRANSPORT,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]

    packing = await classifier.classify_document(
        PACKING_LIST_WITH_ATR_REFERENCE,
        filename="packing_list.pdf",
    )
    assert packing.document_type == DocumentType.PACKING_LIST
    assert packing.usable_for == [
        DocumentEvidenceUse.CLASSIFICATION,
        DocumentEvidenceUse.REVIEW_ONLY,
    ]


def test_cmr_and_packing_atr_references_are_review_only_not_origin_proof() -> None:
    """A.TR references on non-A.TR documents do not become origin certificates."""

    for document_type, filename, text in (
        (DocumentType.CMR, "cmr_with_atr.pdf", CMR_WITH_ATR_REFERENCE),
        (DocumentType.PACKING_LIST, "packing_with_atr.pdf", PACKING_LIST_WITH_ATR_REFERENCE),
    ):
        bundle = DocumentReconciler().reconcile_text(
            text,
            filename=filename,
            source_type="ocr_verified",
            document_type_override=document_type,
        )

        assert bundle.origin_evidence.proof_type is None
        assert bundle.origin_evidence.origin_needs_review
        assert "origin_certificates" not in bundle.origin_supporting_context()


def test_invoice_origin_country_survives_attached_atr_reference() -> None:
    """Invoice country-of-origin fields stay usable while attached A.TR is review-only."""

    bundle = DocumentReconciler().reconcile_text(
        COMMERCIAL_INVOICE_WITH_ORIGIN_AND_ATTACHED_ATR,
        filename="invoice_with_attached_atr.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert bundle.origin_evidence.proof_type is None
    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.claimed_origin.value == "Turkey"
    fields = build_ocr_fields_from_context(
        supporting_context=bundle.origin_supporting_context()
    )
    assert fields.claimed_origin_country == "TR"
    assert fields.proof_subtype is None


def test_certificate_of_origin_still_supplies_product_origin_country() -> None:
    """Certificate of origin can supply origin country without preferential auto-proof."""

    bundle = DocumentReconciler().reconcile_text(
        CERTIFICATE_OF_ORIGIN,
        filename="certificate_of_origin.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.CERTIFICATE_OF_ORIGIN,
    )

    assert bundle.origin_evidence.claimed_origin is not None
    assert bundle.origin_evidence.proof_type is not None
    context = bundle.origin_supporting_context()
    certificate = context["origin_certificates"][0]
    assert certificate["document_type"] == DocumentType.CERTIFICATE_OF_ORIGIN.value

    fields = build_ocr_fields_from_context(supporting_context=context)
    assert fields.claimed_origin_country == "TR"
    assert fields.proof_type_detected is None
    assert fields.proof_subtype == "Certificate of Origin"
    assert any("origin-country evidence" in item for item in fields.origin_country_evidence)


def test_audit_pack_groups_origin_movement_transport_and_packing_evidence() -> None:
    """Audit summaries separate product origin from movement and logistics evidence."""

    item = ProcessedLineItem(
        line_number=1,
        description="Synthetic customs fixture goods",
        origin_country="TR",
        origin_evidence=[
            "Certificate of Origin country TR",
            "A.TR movement/free-circulation evidence; not product-origin proof.",
            "CMR transport route Istanbul to Sofia",
            "Packing list gross weight 1,000 KG",
        ],
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="atr-1",
                filename="A_TR.pdf",
                sha256="0" * 64,
                mime_type="application/pdf",
                size_bytes=0,
                extraction_status="extracted",
                proof_type="A.TR",
                summary_lines=[
                    "A.TR movement/free-circulation evidence; not product-origin proof."
                ],
            )
        ],
    )
    export = build_batch_audit_pack_export(
        batch=BatchJob(
            job_id="ticket-338-audit",
            status=JobStatus.COMPLETE,
            total_items=1,
            processed_items=1,
            items=[item],
        )
    )

    assert "Product origin evidence: Certificate of Origin country TR" in export.markdown
    assert "Movement evidence: A.TR movement/free-circulation evidence" in export.markdown
    assert "Transport evidence: CMR transport route Istanbul to Sofia" in export.markdown
    assert "Packing evidence: Packing list gross weight 1,000 KG" in export.markdown
    assert "Movement evidence: attachment A_TR.pdf" in export.markdown
