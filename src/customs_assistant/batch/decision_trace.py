"""Packet decision trace artifact builders for batch document runs."""

from __future__ import annotations

import json
from collections.abc import Sequence  # noqa: TC003
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from customs_assistant.batch.decision_synthesis import BatchDecisionSynthesis  # noqa: TC001
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    classification_eligible_line_hs_code,
)
from customs_assistant.batch.declaration_origin import (  # noqa: TC001
    DeclarationOriginPreferenceResult,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    SupportingDocumentEvidenceItem,
    SupportingFactReliability,
    TriageDecisionAudit,
)
from customs_assistant.batch.document_intelligence.validation import (  # noqa: TC001
    DocumentValidationIssue,
    DocumentValidationReport,
)
from customs_assistant.batch.domain_failures import DomainFailureOutcome  # noqa: TC001
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment  # noqa: TC001
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.valuation.declaration_worksheet import (  # noqa: TC001
    DeclarationValuationWorksheet,
)

PacketDecisionTraceOutcome = Literal["complete", "partial", "blocked", "error", "processing"]
_TRACE_VERSION = "packet_decision_trace.v2"
_NOT_CHECKED = "not_checked"


class PacketTraceSourceReference(BaseModel):
    """Bounded source reference retained in packet decision traces."""

    source_document: str = ""
    source_type: str = ""
    field_path: str = ""
    excerpt: str = ""
    page_number: int | None = None
    row_number: int | None = None
    line_number: int | None = None
    table_id: str | None = None
    confidence: float | None = None


class PacketTraceFact(BaseModel):
    """Structured declaration fact considered during a packet run."""

    key: str
    category: str = ""
    value_text: str = ""
    confidence: float | None = None
    material: bool = False
    requires_confirmation: bool = False
    source_refs: list[PacketTraceSourceReference] = Field(default_factory=list)
    notes: str = ""


class PacketTraceRejectedFact(PacketTraceFact):
    """Structured declaration fact retained as rejected or not applied."""

    rejection_reason: str = ""


class PacketTraceOcrSource(BaseModel):
    """OCR source and quality summary for one document or segment."""

    filename: str
    parent_filename: str = ""
    segment_id: str = ""
    page_range: list[int] = Field(default_factory=list)
    ocr_provider_version: str = _NOT_CHECKED
    quality_score: float | None = None
    quality_warnings: list[str] = Field(default_factory=list)


class PacketTracePageSegmentationDecision(BaseModel):
    """Page segmentation decision retained without raw OCR text."""

    filename: str
    parent_filename: str = ""
    segment_id: str = ""
    page_range: list[int] = Field(default_factory=list)
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    is_primary: bool = False
    confidence: float | None = None
    decision_reason: str = ""


class PacketTraceDocumentRoleDecision(BaseModel):
    """Document role decision carried into packet processing."""

    filename: str
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    confidence: float | None = None
    page_range: list[int] = Field(default_factory=list)
    is_primary: bool = False
    reviewer_confirmed: bool = False
    evidence_snippets: list[str] = Field(default_factory=list)
    triage_disagreement_scope: list[str] = Field(default_factory=list)
    triage_audits: list[TriageDecisionAudit] = Field(default_factory=list)


class PacketTracePrimaryInvoiceCandidate(BaseModel):
    """Primary invoice candidate and score available to reviewers."""

    filename: str
    selected: bool = False
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    page_range: list[int] = Field(default_factory=list)
    selection_score: float | None = None
    ocr_quality_score: float | None = None
    warnings: list[str] = Field(default_factory=list)
    decision_reason: str = ""


class PacketTraceSupportingFactDecision(BaseModel):
    """Supporting fact reliability and allowed-use decision retained for audit."""

    field_key: str
    source_document: str = ""
    document_type: DocumentType = DocumentType.UNKNOWN
    value_text: str = ""
    reliability: SupportingFactReliability
    allowed_uses: list[DocumentEvidenceUse] = Field(default_factory=list)
    disposition: Literal[
        "allowed_support",
        "reviewer_rescue",
        "audit_only",
        "ignored",
    ]
    can_create_goods_line: bool = False
    source_refs: list[PacketTraceSourceReference] = Field(default_factory=list)
    use_explanation: str = ""


class PacketTraceTaricEnrichmentInput(BaseModel):
    """TARIC enrichment input reconstructed from the approved line context."""

    line_id: str
    taric_code: str = ""
    origin_country: str | None = None
    reference_date: str | None = None
    classification_approved: bool = False
    alternative_candidate_codes: list[str] = Field(default_factory=list)


class PacketTraceTaricEnrichmentTrace(BaseModel):
    """TARIC enrichment input/output trace for one declaration line."""

    input: PacketTraceTaricEnrichmentInput
    output: DeclarationTaricEnrichment | None = None
    status: Literal[
        "checked",
        "provisional_not_approved",
        "lookup_failed",
        "not_checked",
    ] = "not_checked"


class PacketDecisionTrace(BaseModel):
    """Single audit artifact for a document-bundle packet run."""

    trace_id: str
    artifact_version: str = _TRACE_VERSION
    job_id: str
    status: str
    outcome: PacketDecisionTraceOutcome
    language: str = "en"
    created_at: datetime = Field(default_factory=datetime.now)
    blocker_reason: str | None = None
    domain_failures: list[DomainFailureOutcome] = Field(default_factory=list)
    document_bundle_id: str = ""
    primary_goods_document: str | None = None
    ocr_sources: list[PacketTraceOcrSource] = Field(default_factory=list)
    page_segmentation_decisions: list[PacketTracePageSegmentationDecision] = Field(
        default_factory=list
    )
    document_role_decisions: list[PacketTraceDocumentRoleDecision] = Field(
        default_factory=list
    )
    primary_invoice_candidates: list[PacketTracePrimaryInvoiceCandidate] = Field(
        default_factory=list
    )
    validation_issues: list[DocumentValidationIssue] = Field(default_factory=list)
    regulatory_context: TaricRegulatoryContext = Field(
        default_factory=TaricRegulatoryContext
    )
    extracted_facts: list[PacketTraceFact] = Field(default_factory=list)
    candidate_facts_considered: list[PacketTraceFact] = Field(default_factory=list)
    rejected_facts: list[PacketTraceRejectedFact] = Field(default_factory=list)
    supporting_fact_decisions: list[PacketTraceSupportingFactDecision] = Field(
        default_factory=list
    )
    normalized_lines: list[NormalizedDeclarationLine] = Field(default_factory=list)
    classification_dossiers: list[DeclarationClassificationWorkbench] = Field(
        default_factory=list
    )
    taric_enrichment_traces: list[PacketTraceTaricEnrichmentTrace] = Field(
        default_factory=list
    )
    valuation_worksheet: DeclarationValuationWorksheet | None = None
    origin_workbench: list[DeclarationOriginPreferenceResult] = Field(default_factory=list)
    decision_synthesis: BatchDecisionSynthesis | None = None


def build_packet_decision_trace(
    *,
    job_id: str,
    status: str,
    language: str,
    document_bundle: DocumentBundle,
    validation_report: DocumentValidationReport | None,
    outcome: PacketDecisionTraceOutcome,
    blocker_reason: str | None = None,
    domain_failures: Sequence[DomainFailureOutcome] | None = None,
    normalized_lines: Sequence[NormalizedDeclarationLine] | None = None,
    classification_dossiers: Sequence[DeclarationClassificationWorkbench] | None = None,
    taric_enrichments: Sequence[DeclarationTaricEnrichment] | None = None,
    valuation_worksheet: DeclarationValuationWorksheet | None = None,
    origin_workbench: Sequence[DeclarationOriginPreferenceResult] | None = None,
    decision_synthesis: BatchDecisionSynthesis | None = None,
    regulatory_context: TaricRegulatoryContext | None = None,
) -> PacketDecisionTrace:
    """Build the persisted packet decision trace from existing run state.

    Args:
        job_id: Batch job identifier.
        status: Serialized job status at the time the artifact is persisted.
        language: Processing language for the run.
        document_bundle: Reconciled document packet used by the run.
        validation_report: Packet validation report, if one ran.
        outcome: Run outcome represented by this trace.
        blocker_reason: Reviewer-facing blocked/error reason, when applicable.
        domain_failures: Safe per-domain outcomes from a partial decision run.
        normalized_lines: Normalized declaration lines produced by the run.
        classification_dossiers: Classification workbenches and evidence dossiers.
        taric_enrichments: TARIC enrichment outputs.
        valuation_worksheet: Valuation worksheet output.
        origin_workbench: Origin preference outputs.
        decision_synthesis: Broker-facing decision synthesis output.
        regulatory_context: Typed legal context used for dated TARIC decisions.

    Returns:
        A single Pydantic artifact suitable for job snapshots and audit export.
    """

    extracted_facts = _fact_snapshots(document_bundle.declaration_facts.all_facts())
    rejected_facts = _rejected_fact_snapshots(document_bundle)
    candidate_facts = [
        *extracted_facts,
        *[
            _fact_snapshot(fact)
            for fact in document_bundle.declaration_facts.alternatives
        ],
    ]
    normalized_line_copies = [
        line.model_copy(deep=True) for line in normalized_lines or []
    ]
    classification_copies = [
        workbench.model_copy(deep=True) for workbench in classification_dossiers or []
    ]
    taric_copies = [
        enrichment.model_copy(deep=True) for enrichment in taric_enrichments or []
    ]
    origin_copies = [
        origin.model_copy(deep=True) for origin in origin_workbench or []
    ]
    failure_copies = [
        failure.model_copy(deep=True) for failure in domain_failures or []
    ]

    return PacketDecisionTrace(
        trace_id=f"{job_id}:{_TRACE_VERSION}",
        job_id=job_id,
        status=status,
        outcome=outcome,
        language=language,
        blocker_reason=blocker_reason,
        domain_failures=failure_copies,
        document_bundle_id=document_bundle.bundle_id,
        primary_goods_document=document_bundle.primary_goods_document,
        ocr_sources=_ocr_sources(document_bundle.documents),
        page_segmentation_decisions=_page_segmentation_decisions(document_bundle),
        document_role_decisions=_document_role_decisions(document_bundle),
        primary_invoice_candidates=_primary_invoice_candidates(document_bundle),
        validation_issues=[
            issue.model_copy(deep=True)
            for issue in (
                validation_report.issues if validation_report is not None else []
            )
        ],
        regulatory_context=(regulatory_context or TaricRegulatoryContext()).model_copy(
            deep=True
        ),
        extracted_facts=extracted_facts,
        candidate_facts_considered=candidate_facts,
        rejected_facts=rejected_facts,
        supporting_fact_decisions=_supporting_fact_decisions(document_bundle),
        normalized_lines=normalized_line_copies,
        classification_dossiers=classification_copies,
        taric_enrichment_traces=_taric_enrichment_traces(
            normalized_line_copies,
            classification_copies,
            taric_copies,
            reference_date=_worksheet_invoice_date_text(valuation_worksheet),
        ),
        valuation_worksheet=(
            valuation_worksheet.model_copy(deep=True)
            if valuation_worksheet is not None
            else None
        ),
        origin_workbench=origin_copies,
        decision_synthesis=(
            decision_synthesis.model_copy(deep=True)
            if decision_synthesis is not None
            else None
        ),
    )


def _ocr_sources(documents: Sequence[DocumentRecord]) -> list[PacketTraceOcrSource]:
    return [
        PacketTraceOcrSource(
            filename=document.filename,
            parent_filename=document.parent_filename,
            segment_id=document.segment_id,
            page_range=list(document.page_range),
            ocr_provider_version=_non_empty(document.page_source_summary),
            quality_score=document.quality_score,
            quality_warnings=list(document.quality_warnings),
        )
        for document in documents
    ]


def _page_segmentation_decisions(
    document_bundle: DocumentBundle,
) -> list[PacketTracePageSegmentationDecision]:
    return [
        PacketTracePageSegmentationDecision(
            filename=document.filename,
            parent_filename=document.parent_filename,
            segment_id=document.segment_id,
            page_range=list(document.page_range),
            document_type=document.document_type,
            role=document.role,
            is_primary=document.filename == document_bundle.primary_goods_document,
            confidence=document.confidence,
            decision_reason=_segmentation_reason(document),
        )
        for document in document_bundle.documents
    ]


def _document_role_decisions(
    document_bundle: DocumentBundle,
) -> list[PacketTraceDocumentRoleDecision]:
    return [
        PacketTraceDocumentRoleDecision(
            filename=document.filename,
            document_type=document.document_type,
            role=document.role,
            confidence=document.confidence,
            page_range=list(document.page_range),
            is_primary=document.filename == document_bundle.primary_goods_document,
            reviewer_confirmed=document.reviewer_confirmed,
            evidence_snippets=_document_evidence_snippets(document),
            triage_disagreement_scope=list(document.triage_disagreement_scope),
            triage_audits=[
                audit.model_copy(deep=True) for audit in document.triage_audits
            ],
        )
        for document in document_bundle.documents
    ]


def _primary_invoice_candidates(
    document_bundle: DocumentBundle,
) -> list[PacketTracePrimaryInvoiceCandidate]:
    return [
        PacketTracePrimaryInvoiceCandidate(
            filename=document.filename,
            selected=document.filename == document_bundle.primary_goods_document,
            document_type=document.document_type,
            role=document.role,
            page_range=list(document.page_range),
            selection_score=(
                document.primary_invoice_selection_score
                if document.primary_invoice_selection_score is not None
                else document.confidence
            ),
            ocr_quality_score=document.quality_score,
            warnings=list(document.warnings),
            decision_reason=_primary_invoice_reason(document, document_bundle),
        )
        for document in document_bundle.documents
        if _is_invoice_candidate(document)
    ]


def _is_invoice_candidate(document: DocumentRecord) -> bool:
    if document.primary_invoice_selection_decision.startswith("not_candidate_"):
        return False
    return (
        "invoice" in document.document_type.value
        or document.role == DocumentRole.PRIMARY_GOODS_INVOICE
    )


def _primary_invoice_reason(
    document: DocumentRecord,
    document_bundle: DocumentBundle,
) -> str:
    if document.primary_invoice_selection_decision:
        if document.primary_invoice_selection_reasons:
            return (
                f"{document.primary_invoice_selection_decision}; reasons="
                f"{','.join(document.primary_invoice_selection_reasons)}"
            )
        return document.primary_invoice_selection_decision
    if document.filename == document_bundle.primary_goods_document:
        return "selected_primary_goods_document"
    if document.role == DocumentRole.PRIMARY_GOODS_INVOICE:
        return "primary_role_candidate_not_selected"
    return "invoice_like_supporting_document"


def _segmentation_reason(document: DocumentRecord) -> str:
    reasons: list[str] = []
    if document.segment_id:
        reasons.append(f"segment_id={document.segment_id}")
    if document.parent_filename:
        reasons.append(f"parent={document.parent_filename}")
    if document.page_range:
        reasons.append(f"pages={','.join(str(page) for page in document.page_range)}")
    return "; ".join(reasons)


def _document_evidence_snippets(document: DocumentRecord) -> list[str]:
    snippets = [
        _bounded_text(provenance.excerpt)
        for provenance in document.provenance
        if provenance.excerpt
    ]
    if not snippets and document.title:
        snippets.append(_bounded_text(document.title))
    for warning in document.warnings:
        bounded = _bounded_text(warning)
        if bounded and bounded not in snippets:
            snippets.append(bounded)
    return snippets[:5]


def _fact_snapshots(facts: Sequence[DeclarationFact]) -> list[PacketTraceFact]:
    return [_fact_snapshot(fact) for fact in facts]


def _fact_snapshot(fact: DeclarationFact) -> PacketTraceFact:
    return PacketTraceFact(
        key=fact.key,
        category=fact.category.value,
        value_text=_value_text(fact.value),
        confidence=fact.confidence,
        material=fact.material,
        requires_confirmation=fact.requires_confirmation,
        source_refs=_source_refs(fact.anchors),
        notes=_bounded_text(fact.notes),
    )


def _rejected_fact_snapshots(
    document_bundle: DocumentBundle,
) -> list[PacketTraceRejectedFact]:
    rejected = [
        _rejected_fact_snapshot(fact, reason="retained_alternative_not_applied")
        for fact in document_bundle.declaration_facts.alternatives
    ]
    for conflict in [
        *document_bundle.declaration_facts.conflicts,
        *document_bundle.conflicts,
    ]:
        rejected.append(
            PacketTraceRejectedFact(
                key=conflict.field_key,
                category="conflict",
                value_text=_value_text(getattr(conflict, "values", [])),
                source_refs=[
                    PacketTraceSourceReference(
                        source_document=provenance.source_document,
                        source_type=provenance.source_type,
                        field_path=provenance.field_path,
                        excerpt=_bounded_text(provenance.excerpt),
                        page_number=provenance.page_number,
                        line_number=provenance.line_number,
                        table_id=provenance.table_id,
                        confidence=provenance.confidence,
                    )
                    for provenance in conflict.provenance
                ],
                rejection_reason=_bounded_text(conflict.explanation),
            )
        )
    for warning in document_bundle.declaration_facts.missing_source_warnings:
        rejected.append(
            PacketTraceRejectedFact(
                key=warning.field_key,
                category="missing_source_warning",
                value_text=", ".join(source.value for source in warning.expected_sources),
                rejection_reason=_bounded_text(warning.message),
            )
        )
    return rejected


def _rejected_fact_snapshot(
    fact: DeclarationFact,
    *,
    reason: str,
) -> PacketTraceRejectedFact:
    snapshot = _fact_snapshot(fact)
    return PacketTraceRejectedFact(
        **snapshot.model_dump(mode="python"),
        rejection_reason=reason,
    )


def _supporting_fact_decisions(
    document_bundle: DocumentBundle,
) -> list[PacketTraceSupportingFactDecision]:
    """Return supporting fact policy decisions in deterministic store order."""

    return [
        PacketTraceSupportingFactDecision(
            field_key=item.field_key,
            source_document=item.source_document,
            document_type=item.source_document_type,
            value_text=_value_text(item.value),
            reliability=item.reliability,
            allowed_uses=list(item.usable_for),
            disposition=_supporting_fact_disposition(item),
            can_create_goods_line=item.can_create_goods_line,
            source_refs=[
                PacketTraceSourceReference(
                    source_document=reference.source_document,
                    source_type=reference.source_type,
                    field_path=reference.field_path,
                    excerpt=_bounded_text(reference.excerpt),
                    page_number=reference.page_number,
                    row_number=reference.row_number,
                    line_number=reference.line_number,
                    table_id=reference.table_id,
                    confidence=reference.confidence,
                )
                for reference in item.provenance
            ],
            use_explanation=_bounded_text(item.use_explanation),
        )
        for item in document_bundle.supporting_evidence_store.all_items()
    ]


def _supporting_fact_disposition(
    item: SupportingDocumentEvidenceItem,
) -> Literal["allowed_support", "reviewer_rescue", "audit_only", "ignored"]:
    """Return the audit disposition for one supporting fact."""

    if item.reliability is SupportingFactReliability.IGNORE:
        return "ignored"
    if item.reliability is SupportingFactReliability.AUDIT_ONLY:
        return "audit_only"
    if item.reliability is SupportingFactReliability.REVIEW_ONLY:
        return "reviewer_rescue"
    return "allowed_support"


def _source_refs(
    anchors: Sequence[DeclarationSourceAnchor],
) -> list[PacketTraceSourceReference]:
    return [
        PacketTraceSourceReference(
            source_document=anchor.source_document,
            source_type=anchor.source_type,
            field_path=anchor.field_path,
            excerpt=_bounded_text(anchor.excerpt),
            page_number=anchor.page_number,
            row_number=anchor.row_number,
            line_number=anchor.line_number,
            table_id=anchor.table_id,
            confidence=anchor.confidence,
        )
        for anchor in anchors
    ]


def _taric_enrichment_traces(
    lines: Sequence[NormalizedDeclarationLine],
    workbenches: Sequence[DeclarationClassificationWorkbench],
    enrichments: Sequence[DeclarationTaricEnrichment],
    *,
    reference_date: str | None,
) -> list[PacketTraceTaricEnrichmentTrace]:
    workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
    enrichment_by_line = {enrichment.line_id: enrichment for enrichment in enrichments}
    traces: list[PacketTraceTaricEnrichmentTrace] = []
    for line in lines:
        workbench = workbench_by_line.get(line.line_id)
        output = enrichment_by_line.get(line.line_id)
        traces.append(
            PacketTraceTaricEnrichmentTrace(
                input=PacketTraceTaricEnrichmentInput(
                    line_id=line.line_id,
                    taric_code=_selected_taric_code(line, workbench),
                    origin_country=line.origin_country,
                    reference_date=reference_date,
                    classification_approved=_classification_approved(workbench),
                    alternative_candidate_codes=_alternative_candidate_codes(workbench),
                ),
                output=output,
                status=output.status if output is not None else "not_checked",
            )
        )
    return traces


def _worksheet_invoice_date_text(
    valuation_worksheet: DeclarationValuationWorksheet | None,
) -> str | None:
    if valuation_worksheet is None or valuation_worksheet.shipment.invoice_date is None:
        return None
    return str(valuation_worksheet.shipment.invoice_date)


def _selected_taric_code(
    line: NormalizedDeclarationLine,
    workbench: DeclarationClassificationWorkbench | None,
) -> str:
    if workbench is not None and workbench.decision.selected_taric_code:
        return workbench.decision.selected_taric_code
    if workbench is not None:
        for candidate in workbench.candidates:
            if candidate.selected and candidate.taric_code:
                return candidate.taric_code
    source_code = classification_eligible_line_hs_code(line)
    if source_code:
        return source_code
    return ""


def _classification_approved(
    workbench: DeclarationClassificationWorkbench | None,
) -> bool:
    if workbench is None:
        return False
    return (
        workbench.can_advance_to_taric_enrichment
        or workbench.decision.status == DeclarationClassificationDecisionStatus.APPROVED
    )


def _alternative_candidate_codes(
    workbench: DeclarationClassificationWorkbench | None,
) -> list[str]:
    if workbench is None:
        return []
    return [
        candidate.taric_code
        for candidate in workbench.candidates
        if not candidate.selected
    ]


def _non_empty(value: str) -> str:
    cleaned = value.strip()
    return cleaned if cleaned else _NOT_CHECKED


def _value_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, str):
        return _bounded_text(value)
    if isinstance(value, (bool, int, float)):
        return str(value)
    try:
        return _bounded_text(
            json.dumps(value, default=str, ensure_ascii=False, sort_keys=True)
        )
    except TypeError:
        return _bounded_text(str(value))


def _bounded_text(value: str) -> str:
    text = " ".join(str(value).split())
    if len(text) <= 500:
        return text
    return f"{text[:497]}..."
