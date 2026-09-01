"""Evidence-based valuation readiness helpers for batch workflows."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentRole,
    DocumentType,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.valuation.declaration_worksheet import DeclarationMethodAEvidenceProfile

if TYPE_CHECKING:
    from customs_assistant.batch.models import BatchJob, ProcessedLineItem, SupportingDocContext


def build_method_a_evidence_profile(
    *,
    item: ProcessedLineItem | None = None,
    items: Sequence[ProcessedLineItem] | None = None,
    job: BatchJob | None,
) -> DeclarationMethodAEvidenceProfile | None:
    """Build Method A evidence from batch document intelligence.

    Args:
        item: Single batch line item (legacy per-line call site).
        items: All declaration line items; presence flags use ``any(...)``.
        job: Batch job carrying document bundle and supporting context.

    Returns:
        Evidence profile when document intelligence is available, otherwise
        ``None`` so legacy worksheet behavior is preserved.
    """

    if job is None or job.document_bundle is None:
        return None
    line_items: list[ProcessedLineItem]
    if items is not None:
        line_items = list(items)
    elif item is not None:
        line_items = [item]
    else:
        line_items = []
    bundle = job.document_bundle
    facts = bundle.declaration_facts
    supporting_context = job.supporting_context
    ignored_refs = _ignored_non_goods_invoice_refs(bundle)
    evidence_refs = _profile_evidence_refs(bundle)
    conflicts = [
        conflict.explanation or conflict.field_key
        for conflict in [*bundle.conflicts, *facts.conflicts]
        if conflict.explanation or conflict.field_key
    ]
    return DeclarationMethodAEvidenceProfile(
        primary_commercial_invoice_present=_has_primary_goods_invoice(bundle),
        seller_or_exporter_present=bool(facts.parties.seller or facts.parties.exporter),
        buyer_or_importer_or_consignee_present=bool(
            facts.parties.buyer or facts.parties.importer or facts.parties.consignee
        ),
        invoice_number_present=facts.invoice.invoice_number is not None,
        invoice_date_present=facts.invoice.invoice_date is not None or job.invoice_date is not None,
        invoice_value_present=(
            facts.invoice.goods_value is not None
            or any(_positive_value(line.invoice_value) for line in line_items)
        ),
        currency_present=(
            facts.currencies.transaction_currency is not None
            or any(bool(line.currency) for line in line_items)
        ),
        goods_line_value_present=(
            any(_positive_value(line.invoice_value) for line in line_items)
            or _bundle_has_goods_value(bundle)
        ),
        incoterm_present=bool(
            facts.incoterms.incoterm
            or any(line.incoterm for line in line_items)
            or (supporting_context and supporting_context.incoterm_mentioned)
        ),
        destination_or_import_market_present=_destination_or_import_market_present(
            bundle,
            supporting_context,
            trade_direction=job.trade_direction,
        ),
        linked_transport_document_present=_linked_transport_document_present(bundle, supporting_context),
        conflicts=conflicts,
        ignored_non_goods_invoice_refs=ignored_refs,
        evidence_refs=evidence_refs,
    )


def _has_primary_goods_invoice(bundle: DocumentBundle) -> bool:
    for document in bundle.documents:
        if document.role == DocumentRole.PRIMARY_GOODS_INVOICE:
            return True
        if (
            bundle.primary_goods_document
            and document.filename == bundle.primary_goods_document
            and document.document_type == DocumentType.COMMERCIAL_INVOICE
        ):
            return True
    return False


def _bundle_has_goods_value(bundle: DocumentBundle) -> bool:
    return any(item.get("value") is not None for item in bundle.extraction_items())


def _destination_or_import_market_present(
    bundle: DocumentBundle,
    supporting_context: SupportingDocContext | None,
    *,
    trade_direction: str | None,
) -> bool:
    facts = bundle.declaration_facts
    if facts.countries.destination_country or facts.transport.route_to:
        return True
    if supporting_context and (
        supporting_context.incoterm_named_place
        or supporting_context.shipping_route
        or supporting_context.direct_transport_evidence
    ):
        return trade_direction == "import"
    return False


def _linked_transport_document_present(
    bundle: DocumentBundle,
    supporting_context: SupportingDocContext | None,
) -> bool:
    linked_documents = {
        *bundle.linked_supporting_documents(DocumentEvidenceUse.TRANSPORT),
        *bundle.linked_supporting_documents(DocumentEvidenceUse.VALUATION),
    }
    if linked_documents:
        return True
    if not bundle.primary_goods_document:
        return any(
            document.document_type in {DocumentType.BILL_OF_LADING, DocumentType.CMR, DocumentType.TRANSPORT_DOCUMENT}
            and document.role == DocumentRole.SUPPORTING_TRANSPORT
            for document in bundle.documents
        )
    return bool(supporting_context and (supporting_context.direct_transport_hint or supporting_context.shipping_route))


def _ignored_non_goods_invoice_refs(bundle: DocumentBundle) -> list[str]:
    refs: list[str] = []
    for document in bundle.documents:
        if (
            document.document_type == DocumentType.SERVICE_INVOICE or document.role == DocumentRole.IGNORE
        ) and document.filename:
            refs.append(document.filename)
    for link in bundle.entity_graph.links:
        if link.decision.value == "approved":
            continue
        filename = bundle._display_name_for_document_id(link.source_entity_id)
        if filename:
            refs.append(filename)
    return list(dict.fromkeys(refs))


def _profile_evidence_refs(bundle: DocumentBundle) -> list[EvidenceProvenance]:
    refs: list[EvidenceProvenance] = []
    for document in bundle.documents:
        if document.role in {
            DocumentRole.PRIMARY_GOODS_INVOICE,
            DocumentRole.SUPPORTING_TRANSPORT,
            DocumentRole.SUPPORTING_VALUATION,
        }:
            refs.extend(document.provenance)
            if not document.provenance and document.filename:
                refs.append(
                    EvidenceProvenance(
                        source_document=document.filename,
                        source_type=document.document_type.value,
                        field_path="document.role",
                        excerpt=document.title or document.role.value,
                        confidence=document.confidence,
                    )
                )
    for fact in bundle.declaration_facts.all_facts():
        refs.extend(_fact_refs(fact))
    for insurance in bundle.valuation_evidence.insurance_documents:
        for insurance_fact in insurance.facts():
            refs.extend(insurance_fact.provenance)
    return _dedupe_provenance(refs)


def _fact_refs(fact: DeclarationFact) -> list[EvidenceProvenance]:
    return [anchor.to_provenance() for anchor in fact.anchors]


def _positive_value(value: float | int | str | None) -> bool:
    if value is None:
        return False
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def _dedupe_provenance(records: list[EvidenceProvenance]) -> list[EvidenceProvenance]:
    seen: set[tuple[str, str, str, str, int | None]] = set()
    deduped: list[EvidenceProvenance] = []
    for record in records:
        key = (
            record.source_document,
            record.source_type,
            record.field_path,
            record.excerpt,
            record.page_number,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(record)
    return deduped
