"""Source-prioritized declaration fact merge helpers."""

from __future__ import annotations

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.conflicts import (
    is_missing_value,
    normalize_conflict_value,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationSourceAnchor,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.source_priority import (
    policy_explanation,
    source_rank,
)
from customs_assistant.core.models import EvidenceConflict


class FactMergeResult(BaseModel):
    """Result of merging candidate facts for one declaration field.

    Args:
        selected_fact: Candidate selected by source priority.
        rejected_alternatives: Non-selected candidate facts retained for review.
        conflict: Conflict metadata when candidate values disagree.
        source_priority_explanation: Explanation of the selected source policy.
    """

    selected_fact: DeclarationFact | None = None
    rejected_alternatives: list[DeclarationFact] = Field(default_factory=list)
    conflict: EvidenceConflict | None = None
    source_priority_explanation: str = ""


def merge_declaration_fact_candidates(
    field_key: str,
    candidates: list[DeclarationFact],
    source_types_by_document: dict[str, DocumentType],
    source_roles_by_document: dict[str, DocumentRole] | None = None,
) -> FactMergeResult:
    """Select one fact deterministically using field-specific source priority.

    Args:
        field_key: Stable declaration field key.
        candidates: Candidate facts extracted from all documents.
        source_types_by_document: Document type lookup keyed by source filename.
        source_roles_by_document: Optional document role lookup keyed by
            source filename, used to avoid false conflicts between a primary
            goods invoice and legitimate supporting-document identifiers.

    Returns:
        Merge result containing selected fact, alternatives, and conflict state.
    """

    if not candidates:
        return FactMergeResult()

    ranked = sorted(
        (candidate.model_copy(deep=True) for candidate in candidates),
        key=lambda fact: _fact_sort_key(field_key, fact, source_types_by_document),
    )
    selected = ranked[0]
    alternatives = ranked[1:]
    _merge_same_value_anchors(selected, alternatives)

    selected_type = _fact_document_type(selected, source_types_by_document)
    explanation = policy_explanation(field_key, selected_type)
    selected.notes = _append_note(selected.notes, explanation)

    conflict = _build_conflict(
        field_key=field_key,
        selected=selected,
        candidates=ranked,
        explanation=explanation,
        source_types_by_document=source_types_by_document,
        source_roles_by_document=source_roles_by_document or {},
    )
    if conflict is not None:
        selected.requires_confirmation = True
        if conflict.explanation not in selected.contradictions:
            selected.contradictions.append(conflict.explanation)

    return FactMergeResult(
        selected_fact=selected,
        rejected_alternatives=alternatives,
        conflict=conflict,
        source_priority_explanation=explanation,
    )


def _fact_sort_key(
    field_key: str,
    fact: DeclarationFact,
    source_types_by_document: dict[str, DocumentType],
) -> tuple[int, int, float, str, str]:
    """Return deterministic sort key for selecting a fact."""

    document_type = _fact_document_type(fact, source_types_by_document)
    document_name = _fact_document_name(fact)
    return (
        1 if is_missing_value(fact.value) else 0,
        source_rank(field_key, document_type),
        -fact.confidence,
        _normalized_value(fact),
        document_name,
    )


def _fact_document_type(
    fact: DeclarationFact,
    source_types_by_document: dict[str, DocumentType],
) -> DocumentType:
    """Return the document type that supplied a fact."""

    document_name = _fact_document_name(fact)
    return source_types_by_document.get(document_name, DocumentType.UNKNOWN)


def _fact_document_name(fact: DeclarationFact) -> str:
    """Return the first source document name for a fact."""

    if not fact.anchors:
        return ""
    return fact.anchors[0].source_document


def _normalized_value(fact: DeclarationFact) -> str:
    """Return normalized fact value for deterministic comparison."""

    normalized = normalize_conflict_value(fact.key, fact.value)
    return f"{normalized.kind}:{normalized.key}"


def _merge_same_value_anchors(
    selected: DeclarationFact,
    alternatives: list[DeclarationFact],
) -> None:
    """Attach corroborating same-value anchors to the selected fact."""

    selected_value = _normalized_value(selected)
    existing = _anchor_keys(selected.anchors)
    for alternative in alternatives:
        if _normalized_value(alternative) != selected_value:
            continue
        for anchor in alternative.anchors:
            key = _anchor_key(anchor)
            if key in existing:
                continue
            selected.anchors.append(anchor.model_copy(deep=True))
            existing.add(key)


def _anchor_keys(anchors: list[DeclarationSourceAnchor]) -> set[tuple[object, ...]]:
    """Return comparable keys for anchors."""

    return {_anchor_key(anchor) for anchor in anchors}


def _anchor_key(anchor: DeclarationSourceAnchor) -> tuple[object, ...]:
    """Return a comparable key for one anchor."""

    return (
        anchor.source_document,
        anchor.source_type,
        anchor.field_path,
        anchor.line_number,
        anchor.row_number,
        anchor.excerpt,
    )


def _build_conflict(
    *,
    field_key: str,
    selected: DeclarationFact,
    candidates: list[DeclarationFact],
    explanation: str,
    source_types_by_document: dict[str, DocumentType],
    source_roles_by_document: dict[str, DocumentRole],
) -> EvidenceConflict | None:
    """Return a conflict when candidate values disagree."""

    values_by_normalized: dict[str, DeclarationFact] = {}
    missing_fact: DeclarationFact | None = None
    for fact in candidates:
        normalized = normalize_conflict_value(field_key, fact.value)
        normalized_key = f"{normalized.kind}:{normalized.key}"
        if normalized.is_missing:
            if missing_fact is None:
                missing_fact = fact
            continue
        if normalized_key not in values_by_normalized:
            values_by_normalized[normalized_key] = fact

    has_missing_disagreement = (
        missing_fact is not None and bool(values_by_normalized) and any(fact.material for fact in candidates)
    )
    has_value_disagreement = len(values_by_normalized) > 1
    if not has_missing_disagreement and not has_value_disagreement:
        return None
    if _is_legitimate_cross_document_difference(
        field_key,
        selected=selected,
        candidates=candidates,
        source_types_by_document=source_types_by_document,
        source_roles_by_document=source_roles_by_document,
    ):
        return None

    selected_value = _display_value(selected)
    values = [selected_value]
    if has_missing_disagreement and "<missing>" not in values:
        values.append("<missing>")
    seen_values = set(values)
    for fact in values_by_normalized.values():
        value = _display_value(fact)
        if value not in seen_values:
            values.append(value)
            seen_values.add(value)
    value_summary = _source_value_summary(candidates)
    conflict_kind = "missing_data_disagreement" if has_missing_disagreement else "value_disagreement"
    return EvidenceConflict(
        field_key=field_key,
        values=values,
        explanation=(
            f"{conflict_kind}: conflicting declaration values were extracted "
            f"for {field_key}: {value_summary}. "
            f"{explanation} Review rejected alternatives before filing."
        ),
        provenance=[anchor.to_provenance() for fact in candidates for anchor in fact.anchors],
        severity="review_required",
    )


_DOCUMENT_SCOPED_INVOICE_FIELDS = {
    "invoice.invoice_number",
    "invoice.invoice_date",
    "reference.invoice_number",
}
_PRIMARY_COMMERCIAL_PARTY_FIELDS = {
    "party.seller",
    "party.buyer",
}
_PRIMARY_INVOICE_ROLE = DocumentRole.PRIMARY_GOODS_INVOICE
_SUPPORTING_DOCUMENT_ROLES = {
    DocumentRole.SUPPORTING_TRANSPORT,
    DocumentRole.SUPPORTING_VALUATION,
    DocumentRole.SUPPORTING_PACKING,
    DocumentRole.SUPPORTING_ORIGIN,
    DocumentRole.SUPPORTING_GOODS_DETAIL,
    DocumentRole.IGNORE,
}
_DOCUMENT_SCOPED_INVOICE_TYPES = {
    DocumentType.FREIGHT_INVOICE,
    DocumentType.SERVICE_INVOICE,
    DocumentType.CMR,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.BILL_OF_LADING,
    DocumentType.AIR_WAYBILL,
    DocumentType.PACKING_LIST,
    DocumentType.ATR_MOVEMENT_CERTIFICATE,
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.PROOF_OF_ORIGIN,
}


def _is_legitimate_cross_document_difference(
    field_key: str,
    *,
    selected: DeclarationFact,
    candidates: list[DeclarationFact],
    source_types_by_document: dict[str, DocumentType],
    source_roles_by_document: dict[str, DocumentRole],
) -> bool:
    """Return whether different source-document values should not be conflicts."""

    normalized_key = field_key.strip().casefold()
    if (
        normalized_key not in _DOCUMENT_SCOPED_INVOICE_FIELDS
        and normalized_key not in _PRIMARY_COMMERCIAL_PARTY_FIELDS
    ):
        return False
    selected_document = _fact_document_name(selected)
    selected_role = source_roles_by_document.get(selected_document, DocumentRole.UNKNOWN)
    selected_type = _fact_document_type(selected, source_types_by_document)
    if selected_role != _PRIMARY_INVOICE_ROLE and selected_type != DocumentType.COMMERCIAL_INVOICE:
        return False

    selected_value = _normalized_value(selected)
    differing = [
        fact
        for fact in candidates
        if _normalized_value(fact) != selected_value
    ]
    if not differing:
        return False
    for fact in differing:
        source_document = _fact_document_name(fact)
        role = source_roles_by_document.get(source_document, DocumentRole.UNKNOWN)
        document_type = _fact_document_type(fact, source_types_by_document)
        if normalized_key in _PRIMARY_COMMERCIAL_PARTY_FIELDS:
            if role != _PRIMARY_INVOICE_ROLE:
                continue
            if document_type in _DOCUMENT_SCOPED_INVOICE_TYPES:
                continue
            return False
        if role in _SUPPORTING_DOCUMENT_ROLES:
            continue
        if document_type in _DOCUMENT_SCOPED_INVOICE_TYPES:
            continue
        if document_type == DocumentType.COMMERCIAL_INVOICE and role != _PRIMARY_INVOICE_ROLE:
            continue
        return False
    return True


def _append_note(existing: str, note: str) -> str:
    """Append a note unless it is already present."""

    if not existing:
        return note
    if note in existing:
        return existing
    return f"{existing} {note}"


def _display_value(fact: DeclarationFact) -> str:
    """Return a human-readable fact value."""

    if is_missing_value(fact.value):
        return "<missing>"
    if isinstance(fact.value, dict):
        parsed_date = fact.value.get("parsed_date")
        raw_date = fact.value.get("raw_date")
        if parsed_date and raw_date:
            return f"{parsed_date} (raw: {raw_date})"
        if parsed_date:
            return str(parsed_date)
    return str(fact.value)


def _source_value_summary(facts: list[DeclarationFact]) -> str:
    """Return source filenames paired with display values."""

    seen: set[tuple[str, str]] = set()
    parts: list[str] = []
    for fact in facts:
        source = _fact_document_name(fact) or "unknown source"
        value = _display_value(fact)
        key = (source, value)
        if key in seen:
            continue
        seen.add(key)
        parts.append(f"{source}: {value}")
    return "; ".join(parts)
