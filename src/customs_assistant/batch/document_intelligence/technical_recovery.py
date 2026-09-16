"""Conservative technical recovery eligibility and source coverage."""

from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord
from customs_assistant.batch.document_intelligence.legacy_link_migration import approved_item_linked_documents
from customs_assistant.core.classification_evidence import DocumentCoverage, ProductProfile

TECHNICAL_TYPES = {
    "certificate_of_analysis",
    "certificate_of_quality",
    "inspection_certificate",
    "health_certificate",
    "technical_sheet",
    "safety_data_sheet",
}


def _has_primary_item_link(bundle: DocumentBundle, document: DocumentRecord) -> bool:
    document_id = document.document_id or document.segment_id
    return bool(document_id) and any(
        (linked.document_id or linked.segment_id) == document_id
        and "classification" in link.usable_for and "review_only" not in link.usable_for
        and link.shipment_linkage == "primary_current_shipment" and not link.exclusion_reasons
        for linked, link in approved_item_linked_documents(
            bundle, source_document=bundle.primary_goods_document or "",
            source_document_id=bundle.primary_goods_document_id or None,
        )
    )


def recovery_disposition(bundle: DocumentBundle, document: DocumentRecord, text: str) -> str:
    """Explain why cached technical text may or may not be recovered."""
    if document.document_type not in TECHNICAL_TYPES:
        return "not_technical"
    if (
        "classification" not in document.usable_for
        or "review_only" in document.usable_for
        or (
            (document.triage_disagreement_scope or document.triage_needs_human_review)
            and not document.reviewer_confirmed
        )
    ):
        return "unresolved_source_authority"
    if not text.strip() or (document.quality_score is not None and document.quality_score < 0.2):
        return "unreadable"
    if not _has_primary_item_link(bundle, document):
        return "product_lot_linkage_failure"
    technical_keys = {
        "composition",
        "material",
        "material_family",
        "physical_form",
        "product_form",
        "density",
        "intended_use",
        "analyte",
    }
    if any(
        fact.key.split(".")[-1] in technical_keys and fact.value is not None and not fact.requires_confirmation
        for fact in document.facts
    ):
        return "included"
    unique_filename = sum(record.filename == document.filename for record in bundle.documents) == 1
    if any(
        any(
            bundle._record_for_provenance(provenance) is document
            if provenance.source_document_id or provenance.source_segment_id
            else unique_filename and provenance.source_document == document.filename
            for provenance in row.source_provenance
        )
        for row in bundle.declaration_facts.technical_analysis_rows
    ):
        return "included"
    return "extraction_failure"


def add_document_coverage(profile: ProductProfile, bundle: DocumentBundle) -> None:
    """Include relevant sources which contributed no admissible product facts."""
    existing = {c.source_document for c in profile.coverage}
    for doc in bundle.documents:
        if doc.filename in existing or doc.document_type not in TECHNICAL_TYPES:
            continue
        # Readability is based on persisted OCR diagnostics, not an invented text value.
        if (
            "classification" not in doc.usable_for
            or "review_only" in doc.usable_for
            or ((doc.triage_disagreement_scope or doc.triage_needs_human_review) and not doc.reviewer_confirmed)
        ):
            reason, status = "unresolved_source_authority", "awaiting_review"
        elif doc.quality_score is not None and doc.quality_score < 0.2:
            reason, status = "unreadable", "unreadable"
        elif not _has_primary_item_link(bundle, doc):
            reason, status = "product_lot_linkage_failure", "awaiting_review"
        else:
            reason, status = "extraction_failure", "awaiting_review"
        attempts = [a for a in bundle.technical_recovery_attempts if a.source_document == doc.filename]
        if reason == "extraction_failure" and attempts and attempts[-1].status == "no_facts" and attempts[-1].absent_fields:
            reason = "information_absent_after_targeted_extraction"
        profile.coverage.append(
            DocumentCoverage(
                source_document=doc.filename,
                status=status,
                reason=reason,
                review_action="Review this source and confirm the decisive product facts.",
            )
        )
