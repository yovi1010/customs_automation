"""Conservative technical recovery eligibility and source coverage."""

from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord
from customs_assistant.core.classification_evidence import DocumentCoverage, ProductProfile

TECHNICAL_TYPES = {
    "certificate_of_analysis",
    "certificate_of_quality",
    "inspection_certificate",
    "health_certificate",
    "technical_sheet",
    "safety_data_sheet",
}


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
    links = [
        link for link in bundle.document_links if document.filename in {link.source_filename, link.target_filename}
    ]
    if not any(
        link.applicability == "linked" and link.scope == "item" and "classification" in link.usable_for
        for link in links
    ):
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
    if any(
        any(p.source_document == document.filename for p in row.source_provenance)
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
        elif not any(
            link.applicability == "linked"
            and link.scope == "item"
            and doc.filename in {link.source_filename, link.target_filename}
            for link in bundle.document_links
        ):
            reason, status = "product_lot_linkage_failure", "awaiting_review"
        else:
            reason, status = "extraction_failure", "awaiting_review"
        attempts = [a for a in bundle.technical_recovery_attempts if a.source_document == doc.filename]
        if attempts and attempts[-1].status == "no_facts" and attempts[-1].absent_fields:
            reason = "information_absent_after_targeted_extraction"
        profile.coverage.append(
            DocumentCoverage(
                source_document=doc.filename,
                status=status,
                reason=reason,
                review_action="Review this source and confirm the decisive product facts.",
            )
        )
