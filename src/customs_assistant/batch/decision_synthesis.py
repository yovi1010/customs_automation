"""Broker-facing synthesis for batch declaration line decisions."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecisionStatus,
)
from customs_assistant.batch.declaration_lines import classification_eligible_line_hs_code
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFactCategory,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR

if TYPE_CHECKING:
    from collections.abc import Iterable

    from customs_assistant.batch.declaration_classification import (
        DeclarationClassificationCandidate,
        DeclarationClassificationWorkbench,
    )
    from customs_assistant.batch.declaration_completeness import DeclarationCompletenessResolution
    from customs_assistant.batch.declaration_lines import (
        ClassificationEvidenceIndicator,
        ClassificationEvidenceProfile,
        DocumentSuppliedClassificationCode,
        NormalizedDeclarationLine,
    )
    from customs_assistant.batch.declaration_origin import DeclarationOriginPreferenceResult
    from customs_assistant.batch.document_intelligence.models import (
        DeclarationFact,
        DeclarationFactBundle,
        DeclarationSourceAnchor,
    )
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
    from customs_assistant.core.models import EvidenceProvenance
    from customs_assistant.valuation.declaration_worksheet import (
        DeclarationValuationLineWorksheet,
        DeclarationValuationWorksheet,
    )


EvidenceDomain = Literal[
    "classification",
    "origin",
    "valuation",
    "transport",
    "packing",
    "regulatory",
]


class EvidenceTableEntry(BaseModel):
    """One source-backed fact used or retained in the decision synthesis.

    Args:
        domain: Customs decision domain the fact supports.
        fact_key: Stable fact key, such as ``goods.density_value``.
        value: Reviewer-facing fact value.
        source_document: Source document file name or logical identifier.
        document_type: Source document family, when known.
        page_number: One-based source page number, when available.
        line_number: One-based text line number, when available.
        row_number: One-based table row number, when available.
        excerpt: Short source text shown to reviewers.
        confidence: Extraction or reconciliation confidence from 0.0 to 1.0.
        used_for_decision: Whether this fact was decisive for the synthesis.
        note: Reviewer-facing qualification or source role.
        shipment_match_status: Linked/review/unlinked status for this fact.
        shipment_match_score: Document-link confidence for this fact.
        usable_for: Workflows allowed to consume this fact.
        source_reliability_for_field: Field-specific reliability label.
        evidence_strength: Whether the fact decides, corroborates, conflicts,
            or remains audit-only.
        normalization_status: Whether the fact normalized cleanly.
    """

    domain: EvidenceDomain
    fact_key: str
    value: str
    source_document: str = ""
    document_type: str | None = None
    page_number: int | None = None
    line_number: int | None = None
    row_number: int | None = None
    excerpt: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    used_for_decision: bool = False
    note: str = ""
    shipment_match_status: str = "linked"
    shipment_match_score: float = Field(default=1.0, ge=0.0, le=1.0)
    usable_for: list[str] = Field(default_factory=list)
    source_reliability_for_field: str = ""
    evidence_strength: str = ""
    normalization_status: str = ""


class RejectedAlternativeSynthesis(BaseModel):
    """Rejected classification candidate retained for audit.

    Args:
        code: Candidate HS/CN/TARIC code.
        description: Candidate description.
        reason: Reviewer-facing rejection reason.
        source: Source that produced the candidate.
    """

    code: str
    description: str = ""
    reason: str = ""
    source: str = ""


class BatchLineDecisionSynthesis(BaseModel):
    """Broker-style decision synthesis for one normalized declaration line.

    Args:
        line_id: Normalized declaration line identifier.
        product_identity_summary: Concise goods identity and presentation.
        classification_decision: Current classification decision status.
        selected_taric_code: Selected TARIC code, if available.
        selected_taric_description: Selected TARIC description, if available.
        classification_reasoning: Audit-facing classification explanation.
        rejected_alternatives: Non-selected candidates retained with reasons.
        origin_summary: Origin conclusion and proof caveats.
        valuation_summary: Customs value and valuation-method conclusion.
        regulatory_summary: TARIC measure and regulatory readiness summary.
        evidence_table: Source-backed facts for this line.
        readiness_status: Filing or review readiness state.
        blockers: Remaining blocking issues for this line.
        reviewer_actions: Reviewer actions still surfaced by upstream workflow.
    """

    line_id: str
    product_identity_summary: str
    classification_decision: str
    selected_taric_code: str | None = None
    selected_taric_description: str = ""
    classification_reasoning: str = ""
    rejected_alternatives: list[RejectedAlternativeSynthesis] = Field(default_factory=list)
    origin_summary: str = ""
    valuation_summary: str = ""
    regulatory_summary: str = ""
    evidence_table: list[EvidenceTableEntry] = Field(default_factory=list)
    readiness_status: str = "pending_review"
    blockers: list[str] = Field(default_factory=list)
    reviewer_actions: list[str] = Field(default_factory=list)


class BatchDecisionSynthesis(BaseModel):
    """Shipment-level broker-style synthesis for batch decisions.

    Args:
        shipment_id: Shipment, batch, or declaration identifier.
        created_at: Synthesis creation timestamp.
        line_summaries: Per-line decision syntheses.
        classification_total_line_count: Normalized lines represented in classification coverage.
        classification_classified_line_count: Lines with a non-failed classifier result.
        classification_blocked_line_count: Lines blocked by a group-local classifier failure.
        shipment_summary: Compact shipment-level conclusion.
        remaining_blockers: Blocking issues across all lines.
        warnings: Non-blocking caveats to carry into review/export.
        evidence_table: Shipment-level flattened evidence table.
    """

    shipment_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    line_summaries: list[BatchLineDecisionSynthesis] = Field(default_factory=list)
    classification_total_line_count: int = Field(default=0, ge=0)
    classification_classified_line_count: int = Field(default=0, ge=0)
    classification_blocked_line_count: int = Field(default=0, ge=0)
    shipment_summary: str = ""
    remaining_blockers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    evidence_table: list[EvidenceTableEntry] = Field(default_factory=list)


def build_batch_decision_synthesis(
    *,
    shipment_id: str,
    normalized_lines: list[NormalizedDeclarationLine],
    document_facts: DeclarationFactBundle | None = None,
    processed_items: list[ProcessedLineItem] | None = None,
    classification_workbenches: list[DeclarationClassificationWorkbench] | None = None,
    origin_preferences: list[DeclarationOriginPreferenceResult] | None = None,
    valuation_worksheet: DeclarationValuationWorksheet | None = None,
    taric_enrichments: list[DeclarationTaricEnrichment] | None = None,
    completeness_resolution: DeclarationCompletenessResolution | None = None,
    created_at: datetime | None = None,
) -> BatchDecisionSynthesis:
    """Build a deterministic broker-style synthesis from existing workflow outputs.

    Args:
        shipment_id: Shipment, batch, or declaration identifier.
        normalized_lines: Normalized declaration lines to summarize.
        document_facts: Optional reconciled declaration fact bundle.
        processed_items: Optional batch line items carrying origin/valuation state.
        classification_workbenches: Optional classification workbench states.
        origin_preferences: Optional deterministic origin preference results.
        valuation_worksheet: Optional declaration valuation worksheet.
        taric_enrichments: Optional TARIC measure enrichment results.
        completeness_resolution: Optional declaration completeness/readiness result.
        created_at: Optional synthesis timestamp for deterministic tests.

    Returns:
        Shipment-level decision synthesis with evidence provenance.
    """

    fact_entries = _entries_from_fact_bundle(document_facts)
    workbench_by_line = {workbench.line_id: workbench for workbench in classification_workbenches or []}
    origin_by_line = {origin.line_id: origin for origin in origin_preferences or []}
    taric_by_line = {taric.line_id: taric for taric in taric_enrichments or []}
    valuation_by_line = _valuation_line_map(valuation_worksheet)
    completeness_by_line = {
        line.line_id: line for line in (completeness_resolution.lines if completeness_resolution else [])
    }
    processed_by_line = _processed_item_map(normalized_lines, processed_items or [])

    line_summaries: list[BatchLineDecisionSynthesis] = []
    for line in normalized_lines:
        item = processed_by_line.get(line.line_id)
        workbench = workbench_by_line.get(line.line_id)
        origin = origin_by_line.get(line.line_id)
        taric = taric_by_line.get(line.line_id)
        valuation_line = valuation_by_line.get(line.line_id)
        completeness = completeness_by_line.get(line.line_id)
        evidence_table = _dedupe_entries(
            [
                *fact_entries,
                *_entries_from_classification_evidence(line.classification_evidence),
                *_entries_from_processed_item(item),
            ]
        )
        line_summaries.append(
            _build_line_synthesis(
                line=line,
                item=item,
                workbench=workbench,
                origin=origin,
                valuation_line=valuation_line,
                taric=taric,
                completeness_line=completeness,
                evidence_table=evidence_table,
            )
        )

    remaining_blockers = _dedupe_text(
        blocker
        for line in line_summaries
        for blocker in line.blockers
    )
    if completeness_resolution is not None:
        remaining_blockers = _dedupe_text(
            [
                *remaining_blockers,
                *(blocker.reason for blocker in completeness_resolution.blockers),
            ]
        )
    warnings = _dedupe_text(
        warning
        for line in line_summaries
        for warning in _line_warnings(line)
    )
    shipment_evidence = _dedupe_entries(
        entry for line in line_summaries for entry in line.evidence_table
    )
    classification_total_line_count = len(normalized_lines)
    classification_blocked_line_count = sum(
        bool(workbench and workbench.classification_failure_code)
        for line in normalized_lines
        if (workbench := workbench_by_line.get(line.line_id)) is not None
    )
    classification_classified_line_count = sum(
        bool(workbench and workbench.candidates and not workbench.classification_failure_code)
        for line in normalized_lines
        if (workbench := workbench_by_line.get(line.line_id)) is not None
    )
    return BatchDecisionSynthesis(
        shipment_id=shipment_id,
        created_at=created_at or datetime.now(UTC),
        line_summaries=line_summaries,
        classification_total_line_count=classification_total_line_count,
        classification_classified_line_count=classification_classified_line_count,
        classification_blocked_line_count=classification_blocked_line_count,
        shipment_summary=_shipment_summary(line_summaries, remaining_blockers),
        remaining_blockers=remaining_blockers,
        warnings=warnings,
        evidence_table=shipment_evidence,
    )


def _build_line_synthesis(
    *,
    line: NormalizedDeclarationLine,
    item: ProcessedLineItem | None,
    workbench: DeclarationClassificationWorkbench | None,
    origin: DeclarationOriginPreferenceResult | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
    taric: DeclarationTaricEnrichment | None,
    completeness_line: object | None,
    evidence_table: list[EvidenceTableEntry],
) -> BatchLineDecisionSynthesis:
    selected_candidate = _selected_candidate(workbench)
    selected_code = _selected_code(line, item, workbench, selected_candidate)
    rejected_alternatives = _rejected_alternatives(workbench, selected_code, line.classification_evidence)
    blockers = _line_blockers(
        item=item,
        workbench=workbench,
        origin=origin,
        valuation_line=valuation_line,
        taric=taric,
        completeness_line=completeness_line,
    )
    reviewer_actions = _reviewer_actions(
        workbench=workbench,
        origin=origin,
        valuation_line=valuation_line,
        taric=taric,
    )
    return BatchLineDecisionSynthesis(
        line_id=line.line_id,
        product_identity_summary=_product_identity_summary(line),
        classification_decision=_classification_decision_text(workbench, selected_code),
        selected_taric_code=selected_code,
        selected_taric_description=_selected_description(item, selected_candidate),
        classification_reasoning=_classification_reasoning(
            selected_code=selected_code,
            workbench=workbench,
            profile=line.classification_evidence,
            rejected_alternatives=rejected_alternatives,
        ),
        rejected_alternatives=rejected_alternatives,
        origin_summary=_origin_summary(line=line, item=item, origin=origin, evidence_table=evidence_table),
        valuation_summary=_valuation_summary(line=line, item=item, valuation_line=valuation_line),
        regulatory_summary=_regulatory_summary(item=item, taric=taric),
        evidence_table=evidence_table,
        readiness_status=_readiness_status(item=item, completeness_line=completeness_line, blockers=blockers),
        blockers=blockers,
        reviewer_actions=reviewer_actions,
    )


def _valuation_line_map(
    valuation_worksheet: DeclarationValuationWorksheet | None,
) -> dict[str, DeclarationValuationLineWorksheet]:
    if valuation_worksheet is None:
        return {}
    return {line.line_id: line for line in valuation_worksheet.lines}


def _processed_item_map(
    lines: list[NormalizedDeclarationLine],
    processed_items: list[ProcessedLineItem],
) -> dict[str, ProcessedLineItem]:
    item_by_line: dict[str, ProcessedLineItem] = {}
    for item in processed_items:
        explicit_line_id = getattr(item, "line_id", None)
        if isinstance(explicit_line_id, str) and explicit_line_id:
            item_by_line[explicit_line_id] = item
    if not item_by_line and len(lines) == len(processed_items):
        item_by_line.update({line.line_id: item for line, item in zip(lines, processed_items, strict=True)})
    return item_by_line


def _entries_from_fact_bundle(bundle: DeclarationFactBundle | None) -> list[EvidenceTableEntry]:
    if bundle is None:
        return []
    entries: list[EvidenceTableEntry] = []
    for fact in [*bundle.all_facts(), *bundle.alternatives]:
        entries.extend(_entries_from_fact(fact))
    return entries


def _entries_from_fact(fact: DeclarationFact) -> list[EvidenceTableEntry]:
    domain = _domain_for_fact_category(fact.category)
    if not fact.anchors:
        return [
            EvidenceTableEntry(
                domain=domain,
                fact_key=fact.key,
                value=_stringify_value(fact.value),
                confidence=fact.confidence,
                used_for_decision=fact.material,
                note=fact.notes,
            )
        ]
    return [
        _entry_from_anchor(
            anchor,
            domain=domain,
            fact_key=fact.key,
            value=_stringify_value(fact.value),
            confidence=min(fact.confidence, anchor.confidence),
            used_for_decision=fact.material,
            note=fact.notes,
        )
        for anchor in fact.anchors
    ]


def _entry_from_anchor(
    anchor: DeclarationSourceAnchor,
    *,
    domain: EvidenceDomain,
    fact_key: str,
    value: str,
    confidence: float,
    used_for_decision: bool,
    note: str,
) -> EvidenceTableEntry:
    return EvidenceTableEntry(
        domain=domain,
        fact_key=fact_key,
        value=value,
        source_document=anchor.source_document,
        document_type=anchor.source_type,
        page_number=anchor.page_number,
        line_number=anchor.line_number,
        row_number=anchor.row_number,
        excerpt=anchor.excerpt,
        confidence=confidence,
        used_for_decision=used_for_decision,
        note=note,
    )


def _entries_from_classification_evidence(
    profile: ClassificationEvidenceProfile | None,
) -> list[EvidenceTableEntry]:
    if profile is None:
        return []
    entries: list[EvidenceTableEntry] = []
    entries.extend(_entries_from_document_codes(profile.document_hs_codes))
    entries.extend(_entries_from_profile_fields(profile))
    entries.extend(_entries_from_indicators(profile.primary_form_indicators, used_for_decision=True))
    entries.extend(_entries_from_indicators(profile.finished_article_indicators, used_for_decision=True))
    entries.extend(_entries_from_indicators(profile.intended_use_indicators, used_for_decision=False))
    return entries


def _entries_from_document_codes(
    codes: list[DocumentSuppliedClassificationCode],
) -> list[EvidenceTableEntry]:
    return [
        EvidenceTableEntry(
            domain="classification",
            fact_key="goods.document_hs_code",
            value=code.normalized_code or code.code,
            source_document=code.source_document,
            document_type=code.document_type.value,
            page_number=code.page_number,
            excerpt=code.excerpt,
            confidence=code.confidence,
            used_for_decision=_evidence_item_used_for_decision(code),
            note=f"Document-supplied classification code ({code.role}).",
            shipment_match_status=code.shipment_match_status,
            shipment_match_score=code.shipment_match_score,
            usable_for=list(code.usable_for),
            source_reliability_for_field=code.source_reliability_for_field,
            evidence_strength=code.evidence_strength,
            normalization_status=code.normalization_status,
        )
        for code in codes
    ]


def _entries_from_profile_fields(profile: ClassificationEvidenceProfile) -> list[EvidenceTableEntry]:
    provenance = _first_provenance(profile.evidence_refs)
    entries: list[EvidenceTableEntry] = []
    for fact_key, value, domain in (
        ("goods.trade_name", profile.trade_name, "classification"),
        ("goods.material_family", profile.material_family, "classification"),
        ("goods.polymer_type", profile.polymer_type, "classification"),
        ("goods.grade_or_application", profile.grade_or_application, "classification"),
        ("goods.physical_form", profile.physical_form, "classification"),
        ("package.physical_presentation", profile.packaging_summary, "packing"),
        ("package.package_count", profile.package_count, "packing"),
        ("package.package_type", profile.package_type, "packing"),
        ("package.net_weight", profile.net_weight, "packing"),
        ("package.gross_weight", profile.gross_weight, "packing"),
    ):
        if value:
            entries.append(
                _entry_from_optional_provenance(
                    provenance,
                    domain=domain,
                    fact_key=fact_key,
                    value=value,
                    used_for_decision=domain in {"classification", "packing"},
                )
            )
    if profile.density_value is not None:
        density_value = _join_non_empty(
            str(profile.density_value),
            profile.density_unit,
            separator=" ",
        )
        entries.append(
            _entry_from_optional_provenance(
                provenance,
                domain="classification",
                fact_key="goods.density_value",
                value=density_value,
                used_for_decision=True,
            )
        )
    if profile.specific_gravity is not None:
        entries.append(
            _entry_from_optional_provenance(
                provenance,
                domain="classification",
                fact_key="goods.specific_gravity",
                value=str(profile.specific_gravity),
                used_for_decision=True,
            )
        )
    return entries


def _entries_from_indicators(
    indicators: list[ClassificationEvidenceIndicator],
    *,
    used_for_decision: bool,
) -> list[EvidenceTableEntry]:
    entries: list[EvidenceTableEntry] = []
    for indicator in indicators:
        provenance = _first_provenance(indicator.provenance)
        entries.append(
            EvidenceTableEntry(
                domain="classification",
                fact_key=f"goods.{indicator.indicator_type}_indicator",
                value=indicator.value,
                source_document=provenance.source_document if provenance else indicator.source_document,
                document_type=provenance.source_type if provenance else None,
                page_number=provenance.page_number if provenance else indicator.page_number,
                line_number=provenance.line_number if provenance else None,
                excerpt=provenance.excerpt if provenance else indicator.excerpt,
                confidence=min(indicator.confidence, provenance.confidence) if provenance else indicator.confidence,
                used_for_decision=used_for_decision and _evidence_item_used_for_decision(indicator),
                note=indicator.field_path,
                shipment_match_status=indicator.shipment_match_status,
                shipment_match_score=indicator.shipment_match_score,
                usable_for=list(indicator.usable_for),
                source_reliability_for_field=indicator.source_reliability_for_field,
                evidence_strength=indicator.evidence_strength,
                normalization_status=indicator.normalization_status,
            )
        )
    return entries


def _evidence_item_used_for_decision(item: object) -> bool:
    status = getattr(item, "shipment_match_status", "linked")
    usable_for = set(getattr(item, "usable_for", []))
    evidence_strength = getattr(item, "evidence_strength", "")
    normalization_status = getattr(item, "normalization_status", "normalized")
    return (
        status == "linked"
        and normalization_status in {"", "normalized"}
        and evidence_strength != "audit_only"
        and (not usable_for or "classification" in usable_for or "packing" in usable_for)
    )


def _entries_from_processed_item(item: ProcessedLineItem | None) -> list[EvidenceTableEntry]:
    if item is None:
        return []
    entries: list[EvidenceTableEntry] = []
    for provenance in item.source_provenance:
        entries.append(
            EvidenceTableEntry(
                domain="valuation",
                fact_key=provenance.field_path or "valuation.source",
                value=provenance.excerpt,
                source_document=provenance.source_document,
                document_type=provenance.source_type,
                page_number=provenance.page_number,
                line_number=provenance.line_number,
                excerpt=provenance.excerpt,
                confidence=provenance.confidence,
                used_for_decision=True,
            )
        )
    if item.customs_value is not None:
        entries.append(
            EvidenceTableEntry(
                domain="valuation",
                fact_key="valuation.customs_value",
                value=_format_money(_decimal_or_none(item.customs_value), item.currency),
                used_for_decision=True,
                note="Customs value used by batch line.",
            )
        )
    if item.origin_country:
        entries.append(
            EvidenceTableEntry(
                domain="origin",
                fact_key="country.origin_country",
                value=item.origin_country,
                used_for_decision=True,
                note=item.origin_reasoning or "",
            )
        )
    duty_treatment = _duty_treatment_display(item)
    if duty_treatment:
        entries.append(
            EvidenceTableEntry(
                domain="valuation",
                fact_key="duty_treatment",
                value=duty_treatment,
                used_for_decision=item.duty_rate is not None,
                note=_duty_treatment_note(item),
            )
        )
    return entries


def _entry_from_optional_provenance(
    provenance: EvidenceProvenance | None,
    *,
    domain: EvidenceDomain,
    fact_key: str,
    value: str,
    used_for_decision: bool,
) -> EvidenceTableEntry:
    return EvidenceTableEntry(
        domain=domain,
        fact_key=fact_key,
        value=value,
        source_document=provenance.source_document if provenance else "",
        document_type=provenance.source_type if provenance else None,
        page_number=provenance.page_number if provenance else None,
        line_number=provenance.line_number if provenance else None,
        excerpt=provenance.excerpt if provenance else "",
        confidence=provenance.confidence if provenance else 0.75,
        used_for_decision=used_for_decision,
    )


def _domain_for_fact_category(category: DeclarationFactCategory) -> EvidenceDomain:
    return {
        DeclarationFactCategory.GOODS: "classification",
        DeclarationFactCategory.COUNTRY: "origin",
        DeclarationFactCategory.INVOICE: "valuation",
        DeclarationFactCategory.CURRENCY: "valuation",
        DeclarationFactCategory.INCOTERM: "valuation",
        DeclarationFactCategory.PACKAGE: "packing",
        DeclarationFactCategory.TRANSPORT: "transport",
        DeclarationFactCategory.REFERENCE_NUMBER: "transport",
        DeclarationFactCategory.PARTY: "transport",
        DeclarationFactCategory.SHIPMENT: "transport",
    }[category]


def _selected_candidate(
    workbench: DeclarationClassificationWorkbench | None,
) -> DeclarationClassificationCandidate | None:
    if workbench is None:
        return None
    decision_code = workbench.decision.selected_taric_code
    if decision_code:
        for candidate in workbench.candidates:
            if candidate.taric_code == decision_code:
                return candidate
    for candidate in workbench.candidates:
        if candidate.selected:
            return candidate
    return workbench.candidates[0] if workbench.candidates else None


def _selected_code(
    line: NormalizedDeclarationLine,
    item: ProcessedLineItem | None,
    workbench: DeclarationClassificationWorkbench | None,
    selected_candidate: DeclarationClassificationCandidate | None,
) -> str | None:
    if workbench and _is_declarable_taric(workbench.decision.selected_taric_code):
        return workbench.decision.selected_taric_code
    if selected_candidate and _is_declarable_taric(selected_candidate.taric_code):
        return selected_candidate.taric_code
    if item and item.taric_code:
        return item.taric_code
    return classification_eligible_line_hs_code(line)


def _is_declarable_taric(code: str | None) -> bool:
    digits = "".join(char for char in str(code or "") if char.isdigit())
    return len(digits) == 10 and digits != "0000000000"


def _selected_description(
    item: ProcessedLineItem | None,
    candidate: DeclarationClassificationCandidate | None,
) -> str:
    if candidate and candidate.description:
        return candidate.description
    if item and item.taric_description:
        return item.taric_description
    return ""


def _rejected_alternatives(
    workbench: DeclarationClassificationWorkbench | None,
    selected_code: str | None,
    profile: ClassificationEvidenceProfile | None,
) -> list[RejectedAlternativeSynthesis]:
    if workbench is None:
        return []
    rejected: list[RejectedAlternativeSynthesis] = []
    for candidate in workbench.candidates:
        if selected_code and candidate.taric_code == selected_code:
            continue
        rejected.append(
            RejectedAlternativeSynthesis(
                code=candidate.taric_code,
                description=candidate.description,
                reason=_candidate_rejection_reason(candidate, profile),
                source=candidate.source.value,
            )
        )
    return rejected


def _candidate_rejection_reason(
    candidate: DeclarationClassificationCandidate,
    profile: ClassificationEvidenceProfile | None,
) -> str:
    if candidate.reasoning:
        return candidate.reasoning
    if candidate.taric_code.startswith("3917") and _has_primary_form_evidence(profile):
        return (
            "Heading 3917 covers finished tubes, pipes, and hoses. The evidence "
            "shows material in primary-form packaging and does not show finished "
            "pipe dimensions, pieces, coils, bundles, or fittings."
        )
    return "Not selected by the current classification decision."


def _product_identity_summary(line: NormalizedDeclarationLine) -> str:
    profile = line.classification_evidence
    if profile is None:
        return line.description
    identity = profile.trade_name or line.description
    material = _join_non_empty(profile.polymer_type, profile.material_family, separator="/")
    if material:
        identity = f"{identity} {material} material"
    elif profile.material_family:
        identity = f"{identity} {profile.material_family} material"
    presentation = profile.packaging_summary or profile.physical_form
    if presentation:
        identity = f"{identity}, shipped in {presentation}"
    return _sentence(identity)


def _classification_decision_text(
    workbench: DeclarationClassificationWorkbench | None,
    selected_code: str | None,
) -> str:
    if selected_code is None:
        return "No classification selected."
    if workbench and workbench.decision.status is DeclarationClassificationDecisionStatus.APPROVED:
        return f"Approved selected TARIC {selected_code}."
    if workbench:
        return f"Selected TARIC {selected_code}; reviewer decision is {workbench.decision.status.value}."
    return f"Selected TARIC {selected_code}."


def _classification_reasoning(
    *,
    selected_code: str | None,
    workbench: DeclarationClassificationWorkbench | None,
    profile: ClassificationEvidenceProfile | None,
    rejected_alternatives: list[RejectedAlternativeSynthesis],
) -> str:
    parts: list[str] = []
    if selected_code:
        parts.append(f"Selected {selected_code}.")
    if workbench and workbench.gir_reasoning:
        parts.append(_sentence(workbench.gir_reasoning))
    if profile:
        facts = _classification_fact_sentences(profile)
        parts.extend(facts)
    rejected_3917 = next((alternative for alternative in rejected_alternatives if alternative.code.startswith("3917")), None)
    if rejected_3917:
        parts.append(_sentence(f"{rejected_3917.code} rejected because {rejected_3917.reason}"))
    return " ".join(_dedupe_text(parts))


def _classification_fact_sentences(profile: ClassificationEvidenceProfile) -> list[str]:
    sentences: list[str] = []
    material = _join_non_empty(profile.polymer_type, profile.material_family, separator="/")
    if material:
        sentences.append(f"Goods evidence identifies {material}.")
    if profile.density_value is not None:
        density = _join_non_empty(str(profile.density_value), profile.density_unit, separator=" ")
        sentences.append(f"Density about {density} supports the polyethylene primary-form analysis.")
    if profile.packaging_summary:
        sentences.append(f"Physical presentation shows {profile.packaging_summary}.")
    document_codes = _dedupe_text(code.normalized_code or code.code for code in profile.document_hs_codes)
    if document_codes:
        sentences.append(f"Document-supplied HS/CN evidence includes {', '.join(document_codes)}.")
    if profile.finished_article_indicators:
        indicators = ", ".join(indicator.value for indicator in profile.finished_article_indicators)
        sentences.append(f"Finished-article indicators are present: {indicators}.")
    elif _has_primary_form_evidence(profile):
        sentences.append("No finished-article dimensions, pieces, coils, bundles, or fittings are evidenced.")
    return sentences


def _origin_summary(
    *,
    line: NormalizedDeclarationLine,
    item: ProcessedLineItem | None,
    origin: DeclarationOriginPreferenceResult | None,
    evidence_table: list[EvidenceTableEntry],
) -> str:
    origin_country = _origin_country(line=line, item=item, origin=origin)
    parts: list[str] = []
    if origin_country:
        parts.append(_sentence(origin_country))
    if origin and (origin.summary or origin.explanation):
        parts.append(_sentence(origin.summary or origin.explanation))
    elif item and item.origin_reasoning:
        parts.append(_sentence(item.origin_reasoning))
    atr_note = _atr_note(item=item, evidence_table=evidence_table)
    if atr_note:
        parts.append(atr_note)
    if not parts:
        return "Origin conclusion is not available."
    return " ".join(_dedupe_text(parts))


def _origin_country(
    *,
    line: NormalizedDeclarationLine,
    item: ProcessedLineItem | None,
    origin: DeclarationOriginPreferenceResult | None,
) -> str:
    value = (
        (item.origin_country if item else None)
        or line.origin_country
        or (origin.source_country if origin else None)
        or ""
    ).strip()
    if not value:
        return ""
    if value.casefold() in {"de", "germany"}:
        return "Germany / DE"
    return value


def _atr_note(
    *,
    item: ProcessedLineItem | None,
    evidence_table: list[EvidenceTableEntry],
) -> str:
    searchable = " ".join(
        [
            *(item.origin_evidence if item else []),
            *(entry.excerpt for entry in evidence_table),
            *(entry.note for entry in evidence_table),
            *(entry.document_type or "" for entry in evidence_table),
            *(entry.source_document for entry in evidence_table),
        ]
    ).casefold()
    if ("a.tr" in searchable or "atr" in searchable or "atr_movement_certificate" in searchable) and (
        "movement" in searchable
        or "free circulation" in searchable
        or "not origin" in searchable
        or "not proof" in searchable
    ):
        return "A.TR evidence is movement/free-circulation evidence, not product-origin proof."
    return ""


def _valuation_summary(
    *,
    line: NormalizedDeclarationLine,
    item: ProcessedLineItem | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
) -> str:
    value = _valuation_value(item=item, valuation_line=valuation_line)
    currency = _valuation_currency(line=line, item=item, valuation_line=valuation_line)
    method = _valuation_method(item=item, valuation_line=valuation_line)
    incoterm = _valuation_incoterm(item=item, valuation_line=valuation_line)
    parts: list[str] = []
    if value is not None:
        parts.append(f"Customs value {_format_money(value, currency)} from commercial invoice evidence.")
    if method:
        parts.append(f"Valuation method: {method}.")
    if incoterm:
        parts.append(_sentence(incoterm))
    if item:
        duty_treatment = _duty_treatment_display(item)
        if duty_treatment:
            parts.append(f"Duty treatment: {duty_treatment}.")
    if item:
        parts.extend(_sentence(assumption) for assumption in item.valuation_review_required_assumptions)
    if not parts:
        return "Valuation conclusion is not available."
    return " ".join(_dedupe_text(parts))


def _duty_treatment_display(item: ProcessedLineItem) -> str:
    """Return a concise duty-treatment label for synthesis surfaces."""

    treatment = item.duty_treatment_result
    basis = item.duty_treatment_basis or (treatment.treatment_basis if treatment else "")
    route = treatment.route if treatment else ""
    if basis == EU_TR_CUSTOMS_UNION_ATR or route == "customs_union":
        return f"EU-Turkiye customs union (A.TR movement evidence): {_duty_rate_text(item)} duty"
    if treatment and treatment.treatment_name:
        rate = _duty_rate_text(item)
        suffix = f": {rate} duty" if rate != "pending" else ""
        return f"{treatment.treatment_name}{suffix}"
    if item.duty_rate is not None:
        return f"Default duty: {_duty_rate_text(item)}"
    return ""


def _duty_treatment_note(item: ProcessedLineItem) -> str:
    """Return the qualification note for duty-treatment evidence."""

    treatment = item.duty_treatment_result
    basis = item.duty_treatment_basis or (treatment.treatment_basis if treatment else "")
    route = treatment.route if treatment else ""
    if basis == EU_TR_CUSTOMS_UNION_ATR or route == "customs_union":
        return "A.TR is movement/free-circulation evidence, not proof of product origin."
    if item.why_not_preferential:
        return item.why_not_preferential
    if treatment and treatment.notes:
        return " ".join(_dedupe_text(treatment.notes))
    return ""


def _duty_rate_text(item: ProcessedLineItem) -> str:
    """Return a display duty-rate percentage."""

    value = item.duty_rate
    if value is None and item.duty_treatment_result is not None:
        value = item.duty_treatment_result.duty_rate
    decimal = _decimal_or_none(value)
    if decimal is None:
        return "pending"
    if decimal == decimal.to_integral_value():
        return f"{decimal.quantize(Decimal('1'))}%"
    return f"{decimal.normalize()}%"


def _valuation_value(
    *,
    item: ProcessedLineItem | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
) -> Decimal | None:
    if item and item.customs_value is not None:
        return _decimal_or_none(item.customs_value)
    if valuation_line is not None:
        return _decimal_or_none(getattr(valuation_line.valuation_result, "customs_value", None))
    if item and item.invoice_value is not None:
        return _decimal_or_none(item.invoice_value)
    return None


def _valuation_currency(
    *,
    line: NormalizedDeclarationLine,
    item: ProcessedLineItem | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
) -> str:
    if item and item.currency:
        return item.currency
    if valuation_line is not None and valuation_line.valuation_input.currency:
        return valuation_line.valuation_input.currency
    return line.currency


def _valuation_method(
    *,
    item: ProcessedLineItem | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
) -> str:
    if item and item.valuation_method_used:
        return item.valuation_method_used
    if valuation_line is not None:
        method = getattr(valuation_line.cascade_review, "selected_method_code", None)
        if method:
            return f"Method {method}"
    return ""


def _valuation_incoterm(
    *,
    item: ProcessedLineItem | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
) -> str:
    if item and item.incoterm:
        return item.incoterm
    if valuation_line is not None:
        values = [
            valuation_line.valuation_input.incoterm,
            valuation_line.valuation_input.incoterm_named_place,
        ]
        return _join_non_empty(*values, separator=" ")
    return ""


def _regulatory_summary(
    *,
    item: ProcessedLineItem | None,
    taric: DeclarationTaricEnrichment | None,
) -> str:
    if taric is None:
        return "TARIC/NTM checks not run."
    if taric.regulatory_summary:
        return taric.regulatory_summary
    not_checked = (
        taric.discovery_status == "not_checked"
        or taric.applicability_status == "not_checked"
    )
    if not_checked and not taric.review_actions:
        return "TARIC/NTM checks not run."
    if item and item.regulatory_warnings:
        return " ".join(item.regulatory_warnings)
    if taric.review_actions:
        return "TARIC regulatory review actions are open."
    return "No regulatory blockers identified."


def _line_blockers(
    *,
    item: ProcessedLineItem | None,
    workbench: DeclarationClassificationWorkbench | None,
    origin: DeclarationOriginPreferenceResult | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
    taric: DeclarationTaricEnrichment | None,
    completeness_line: object | None,
) -> list[str]:
    blockers: list[str] = []
    if item and item.filing_readiness:
        blockers.extend(item.filing_readiness.blocking_reasons)
    if workbench:
        blockers.extend(action.reason for action in workbench.review_actions if action.blocking)
    if origin:
        blockers.extend(origin.blocking_reasons)
        blockers.extend(action.reason for action in origin.review_actions if action.blocking)
    if valuation_line:
        blockers.extend(action.reason for action in valuation_line.review_actions if action.blocking)
    if taric:
        blockers.extend(action.reason for action in taric.review_actions if action.blocking)
    if completeness_line is not None:
        fields = getattr(completeness_line, "fields", [])
        blockers.extend(
            str(getattr(field, "reason", ""))
            for field in fields
            if bool(getattr(field, "blocking", False))
        )
    return _dedupe_text(blockers)


def _reviewer_actions(
    *,
    workbench: DeclarationClassificationWorkbench | None,
    origin: DeclarationOriginPreferenceResult | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
    taric: DeclarationTaricEnrichment | None,
) -> list[str]:
    actions: list[str] = []
    if workbench:
        actions.extend(_review_action_text(action) for action in workbench.review_actions)
    if origin:
        actions.extend(_review_action_text(action) for action in origin.review_actions)
    if valuation_line:
        actions.extend(_review_action_text(action) for action in valuation_line.review_actions)
    if taric:
        actions.extend(_review_action_text(action) for action in taric.review_actions)
    return _dedupe_text(actions)


def _review_action_text(action: object) -> str:
    label = str(getattr(action, "label", "") or "").strip()
    reason = str(getattr(action, "reason", "") or "").strip()
    if label and reason:
        return f"{label}: {reason}"
    return label or reason


def _readiness_status(
    *,
    item: ProcessedLineItem | None,
    completeness_line: object | None,
    blockers: list[str],
) -> str:
    if item and item.filing_readiness:
        return item.filing_readiness.status.value
    if completeness_line is not None:
        return "ready" if bool(getattr(completeness_line, "can_approve", False)) else "pending_review"
    return "ready" if not blockers else "pending_review"


def _line_warnings(line: BatchLineDecisionSynthesis) -> list[str]:
    warnings: list[str] = []
    if "no separable post-border deduction" in line.valuation_summary.casefold():
        warnings.append("DAP/DDP valuation caveat: no separable post-border deduction evidenced.")
    return warnings


def _shipment_summary(
    line_summaries: list[BatchLineDecisionSynthesis],
    blockers: list[str],
) -> str:
    line_count = len(line_summaries)
    if blockers:
        return f"{line_count} line(s) synthesized with {len(blockers)} remaining blocker(s)."
    return f"{line_count} line(s) synthesized with no remaining blockers."


def _has_primary_form_evidence(profile: ClassificationEvidenceProfile | None) -> bool:
    if profile is None:
        return False
    text = " ".join(
        value
        for value in (
            profile.physical_form,
            profile.packaging_summary,
            profile.package_type,
            profile.summary,
            *(indicator.value for indicator in profile.primary_form_indicators),
        )
        if value
    ).casefold()
    return any(token in text for token in ("bag", "pallet", "granule", "resin", "compound", "pellet", "powder"))


def _first_provenance(records: list[EvidenceProvenance]) -> EvidenceProvenance | None:
    return records[0] if records else None


def _stringify_value(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    if value is None:
        return ""
    return str(value)


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _format_money(value: Decimal | None, currency: str) -> str:
    if value is None:
        return _join_non_empty("", currency, separator=" ")
    amount = f"{value.quantize(Decimal('0.01')):,.2f}"
    return _join_non_empty(amount, currency, separator=" ")


def _join_non_empty(*values: str | None, separator: str) -> str:
    return separator.join(value.strip() for value in values if value and value.strip())


def _sentence(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        return ""
    return stripped if stripped.endswith((".", "!", "?")) else f"{stripped}."


def _dedupe_text(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        stripped = value.strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        deduped.append(stripped)
    return deduped


def _dedupe_entries(entries: Iterable[EvidenceTableEntry]) -> list[EvidenceTableEntry]:
    seen: set[tuple[str, str, str, str, str]] = set()
    deduped: list[EvidenceTableEntry] = []
    for entry in entries:
        key = (
            entry.domain,
            entry.fact_key,
            entry.value,
            entry.source_document,
            entry.excerpt,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
    return deduped
