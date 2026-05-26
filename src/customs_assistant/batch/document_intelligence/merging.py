"""Source-prioritized declaration fact merge helpers."""

from __future__ import annotations

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationSourceAnchor,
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
) -> FactMergeResult:
    """Select one fact deterministically using field-specific source priority.

    Args:
        field_key: Stable declaration field key.
        candidates: Candidate facts extracted from all documents.
        source_types_by_document: Document type lookup keyed by source filename.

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
) -> tuple[int, float, str, str]:
    """Return deterministic sort key for selecting a fact."""

    document_type = _fact_document_type(fact, source_types_by_document)
    document_name = _fact_document_name(fact)
    return (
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

    if isinstance(fact.value, dict) and fact.value.get("parsed_date"):
        return str(fact.value["parsed_date"]).strip().casefold()
    return str(fact.value).strip().casefold()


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
) -> EvidenceConflict | None:
    """Return a conflict when candidate values disagree."""

    values_by_normalized: dict[str, DeclarationFact] = {}
    for fact in candidates:
        normalized = _normalized_value(fact)
        if normalized and normalized not in values_by_normalized:
            values_by_normalized[normalized] = fact
    if len(values_by_normalized) <= 1:
        return None

    selected_value = _display_value(selected)
    values = [selected_value]
    for fact in values_by_normalized.values():
        value = _display_value(fact)
        if value not in values:
            values.append(value)
    return EvidenceConflict(
        field_key=field_key,
        values=values,
        explanation=(
            f"Conflicting declaration values were extracted for {field_key}. "
            f"{explanation} Review rejected alternatives before filing."
        ),
        provenance=[
            anchor.to_provenance()
            for fact in candidates
            for anchor in fact.anchors
        ],
        severity="review_required",
    )


def _append_note(existing: str, note: str) -> str:
    """Append a note unless it is already present."""

    if not existing:
        return note
    if note in existing:
        return existing
    return f"{existing} {note}"


def _display_value(fact: DeclarationFact) -> str:
    """Return a human-readable fact value."""

    if isinstance(fact.value, dict):
        parsed_date = fact.value.get("parsed_date")
        raw_date = fact.value.get("raw_date")
        if parsed_date and raw_date:
            return f"{parsed_date} (raw: {raw_date})"
        if parsed_date:
            return str(parsed_date)
    return str(fact.value)
