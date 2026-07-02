"""Deterministic expected-document profiles for customs document packets."""

from __future__ import annotations

from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from customs_assistant.core.models import EvidenceFact


IMPORT_BASELINE_DOCUMENT_KEYS: tuple[str, ...] = (
    "commercial_invoice",
    "packing_list",
    "transport_document",
)

_ORIGIN_SIGNAL_DOCUMENT_TYPES: frozenset[DocumentType] = frozenset(
    {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.NON_MANIPULATION_STATEMENT,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.SUPPLIER_DECLARATION,
    }
)
_FREIGHT_SIGNAL_DOCUMENT_TYPES: frozenset[DocumentType] = frozenset(
    {DocumentType.FREIGHT_INVOICE}
)
_FREIGHT_FIELD_MARKERS = (
    "freight",
    "transport_cost",
    "transport_charge",
    "border_freight",
    "shipping_cost",
)


def infer_expected_document_keys(
    bundle: DocumentBundle,
    *,
    workflow: str = "import",
) -> list[str]:
    """Infer expected packet document families for deterministic validation.

    Args:
        bundle: Reconciled shipment document bundle.
        workflow: Current packet workflow. The import workflow expects the
            MVP baseline commercial invoice, packing list, and transport
            document. Other workflows stay conservative.

    Returns:
        Ordered document-family keys accepted by
        ``DocumentValidationEngine.validate(..., expected_document_keys=...)``.
    """

    normalized_workflow = (workflow or "import").strip().casefold()
    keys = (
        list(IMPORT_BASELINE_DOCUMENT_KEYS)
        if normalized_workflow == "import"
        else ["commercial_invoice"]
    )

    if _origin_proof_is_expected(bundle):
        keys.append("origin_proof")
    if _freight_invoice_is_expected(bundle):
        keys.append("freight_invoice")

    return _dedupe(keys)


def _origin_proof_is_expected(bundle: DocumentBundle) -> bool:
    """Return whether origin context warrants an origin-proof checklist item."""

    if any(
        record.document_type in _ORIGIN_SIGNAL_DOCUMENT_TYPES
        or record.role == DocumentRole.SUPPORTING_ORIGIN
        or DocumentEvidenceUse.ORIGIN in record.usable_for
        for record in _active_documents(bundle.documents)
    ):
        return True

    if any(
        DocumentEvidenceUse.ORIGIN in link.usable_for for link in bundle.document_links
    ):
        return True

    origin = bundle.origin_evidence
    if any(
        _has_evidence_fact(fact)
        for fact in (
            origin.claimed_origin,
            origin.dispatch_country,
            origin.proof_type,
            origin.supplier_declaration,
        )
    ):
        return True
    if origin.origin_needs_review or origin.invalid_country_codes or origin.bom_facts:
        return True
    if any(_mentions_origin(value) for value in origin.missing_fields):
        return True

    countries = bundle.declaration_facts.countries
    if _has_declaration_fact(countries.origin_country):
        return True
    return any(
        _has_declaration_fact(line.origin_country)
        for line in bundle.declaration_facts.goods.lines
    )


def _freight_invoice_is_expected(bundle: DocumentBundle) -> bool:
    """Return whether freight context warrants a freight-invoice checklist item."""

    if any(
        record.document_type in _FREIGHT_SIGNAL_DOCUMENT_TYPES
        for record in _active_documents(bundle.documents)
    ):
        return True

    if bundle.valuation_evidence.freight_amounts:
        return True
    if bundle.transport_evidence.freight_amounts:
        return True

    freight_fields = [
        *bundle.valuation_evidence.missing_fields,
        *bundle.missing_information,
    ]
    return any(_mentions_freight(value) for value in freight_fields)


def _active_documents(records: Iterable[DocumentRecord]) -> list[DocumentRecord]:
    """Return non-ignored document records."""

    return [record for record in records if record.role != DocumentRole.IGNORE]


def _has_evidence_fact(fact: EvidenceFact | None) -> bool:
    """Return whether an evidence fact carries a value or source context."""

    if fact is None:
        return False
    if fact.value not in (None, "", [], {}):
        return True
    return bool(fact.provenance)


def _has_declaration_fact(fact: DeclarationFact | None) -> bool:
    """Return whether a declaration fact carries a value."""

    if fact is None:
        return False
    return fact.value not in (None, "", [], {})


def _mentions_origin(value: object) -> bool:
    """Return whether a text value references origin context."""

    return "origin" in str(value or "").casefold()


def _mentions_freight(value: object) -> bool:
    """Return whether a text value references freight valuation context."""

    text = str(value or "").casefold()
    return any(marker in text for marker in _FREIGHT_FIELD_MARKERS)


def _dedupe(values: Iterable[str]) -> list[str]:
    """Return values in first-seen order without duplicates."""

    deduped: list[str] = []
    for value in values:
        if value not in deduped:
            deduped.append(value)
    return deduped
