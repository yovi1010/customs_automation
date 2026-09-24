"""Authoritative batch decision pipeline for validated document bundles."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Protocol

from httpx import NetworkError, TimeoutException
from pydantic import BaseModel, Field, ValidationError

from customs_assistant.batch.approved_snapshot_handoff import (
    ApprovedExtractionSnapshotHandoff,
    ApprovedSnapshotHandoffBlockedError,
    HandoffDomainStates,
    build_approved_extraction_snapshot_handoff,
    requires_approved_extraction_handoff,
)
from customs_assistant.batch.decision_synthesis import (
    BatchDecisionSynthesis,
    build_batch_decision_synthesis,
)
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationProvider,
    DeclarationClassificationReviewAction,
    DeclarationClassificationWorkbench,
    DeclarationDocumentCodeExpansionProvider,
    classify_declaration_line_groups,
)
from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessResolution,
    build_declaration_completeness_resolution,
)
from customs_assistant.batch.declaration_group_classification import (
    DeclarationGroupTaricEnrichmentStatus,
    build_group_taric_enrichment_statuses,
)
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineReviewGroup,
    group_declaration_lines_for_classification,
    group_declaration_lines_for_review,
    validate_classification_line_propagation,
)
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    attach_prior_customs_classification_evidence,
    classification_eligible_line_hs_code,
    normalize_declaration_lines,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginLineContext,
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
    DeclarationOriginRuleProvider,
    attach_batch_origin_recommendation,
    determine_declaration_origin_preference,
)
from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_shipment_input_from_bundle,
    value_declaration_lines_from_bundle,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    AllocationDecision,
    LinkDecision,
    PacketEntityGraph,
)
from customs_assistant.batch.document_intelligence.legacy_link_migration import resolve_authoritative_entity_graph
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DocumentBundle,
    DocumentRecord,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    ReviewedPacketProjectionRejectedError,
    effective_reviewed_rows,
    excluded_document_ids_for_snapshot,
    project_reviewed_packet_with_outcomes,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_dossiers import (
    OriginDossier,
    SnapshotBoundDomainDossiers,
    build_snapshot_bound_domain_dossiers,
)
from customs_assistant.origin.batch_recommendation import (
    BatchOriginRecommendation,
    BatchOriginRecommendationRequest,
    OriginRecommendationEvidence,
    recommend_batch_origin,
)
from customs_assistant.batch.domain_failures import (
    DecisionDomain,
    DomainFailureOutcome,
    DomainInputUnavailableError,
)
from customs_assistant.batch.duty_treatment import (
    UNRESOLVED_DUTY_RATE,
    DutyTreatmentResolverInput,
    customs_union_duty_lookup_country,
    resolve_duty_treatment,
)
from customs_assistant.batch.filing_readiness import update_filing_readiness
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityBlockedError,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
    apply_reviewed_rows_to_normalized_lines,
    pipeline_line_set_integrity_report,
    reviewed_rows_for_normalization,
)
from customs_assistant.batch.models import (
    BatchDecisionPipelineResult,
    BatchJob,
    ItemStatus,
    OriginEvidenceAttachment,
    ProcessedLineItem,
    ProviderStageIdentity,
)
from customs_assistant.batch.origin_precedence import (
    OriginCountrySource,
    effective_origin,
    latest_explicit_origin_override,
)
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    DeclarationTaricRiskProvider,
    TaricReviewComponentState,
    TaricReviewComponentStatus,
    enrich_approved_declaration_taric_lines,
)
from customs_assistant.batch.trade_dates import parse_trade_document_date
from customs_assistant.batch.valuation import apply_pending_freight_review_to_item
from customs_assistant.batch.valuation_readiness import build_method_a_evidence_profile
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_config
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.log_safety import safe_content_metadata
from customs_assistant.core.models import (
    Alternative,
    Citation,
    ConfidenceLevel,
    EvidenceFact,
    OriginEvidence,
    ValuationResult,
)
from customs_assistant.valuation.declaration_worksheet import DeclarationValuationWorksheet  # noqa: TC001

if TYPE_CHECKING:
    from customs_assistant.batch.origin_results import DutyTreatmentResult
    from customs_assistant.core.declaration_intake import DeclarationEvidenceLineage
    from customs_assistant.core.regulatory_context import TaricRegulatoryContext
    from customs_assistant.valuation.declaration_worksheet import (
        DeclarationValuationLineWorksheet,
        DeclarationValuationProvider,
    )

logger = logging.getLogger(__name__)

_ATR_EVIDENCE_RE = re.compile(r"\bA\s*\.?\s*T\s*\.?\s*R\s*\.?\b", re.IGNORECASE)
_RESOLVED_DUTY_REVIEW_FIELDS = {"duty_rate_override", "duty_amount_override"}
_APPROVED_HANDOFF_LINK_USES = frozenset(
    {"classification", "origin", "valuation", "transport", "movement", "taric_ntm", "duty"}
)
_EXPECTED_DOMAIN_FAILURE_TYPES = (
    ConnectionError,
    TimeoutError,
    TimeoutException,
    NetworkError,
    json.JSONDecodeError,
    ValidationError,
    DomainInputUnavailableError,
)
_DOMAIN_FAILURE_MESSAGES = {
    DecisionDomain.CLASSIFICATION: "Classification could not complete. Review the goods evidence and retry.",
    DecisionDomain.ORIGIN: "Origin determination could not complete. Review origin evidence and retry.",
    DecisionDomain.VALUATION: "Valuation could not complete. Review the value evidence and retry.",
    DecisionDomain.TARIC_ENRICHMENT: "TARIC enrichment could not complete. Review the regulatory evidence and retry.",
    DecisionDomain.REGULATORY: "Regulatory review could not complete. Review the regulatory evidence and retry.",
}


class AsyncRateLimiter(Protocol):
    """Minimal async rate limiter contract used by the decision pipeline."""

    async def acquire(self) -> None:
        """Wait until one unit of work can proceed.

        Returns:
            None.
        """


class RegulatoryContextExtractor(Protocol):
    """Callable contract for mapping valuation output to regulatory context."""

    def __call__(
        self,
        result: ValuationResult,
        item: ProcessedLineItem,
        *,
        language: str,
    ) -> tuple[list[str], list[str]]:
        """Extract regulatory warnings and citations.

        Args:
            result: Valuation result containing duty and measure context.
            item: Batch UI adapter item being populated.
            language: UI language code.

        Returns:
            Tuple of warning strings and citation strings.
        """


def bind_reviewed_preview(job: BatchJob, result: BatchDecisionPipelineResult) -> BatchDecisionPipelineResult:
    """Bind unchanged reviewed calculations to an explicit approval, without APIs.

    The caller must verify the preview's input hash before appending approval.
    Rebuild the approved extraction handoff and integrity checks; approving inputs
    never upgrades the confidence or legal applicability of domain suggestions.
    """
    ledger = job.packet_snapshot_ledger
    if ledger is None or ledger.active_approval is None or job.document_bundle is None:
        raise ValueError("review_pending")
    projection = project_reviewed_packet_with_outcomes(job.document_bundle, ledger.current_snapshot)
    if projection.rejected_corrections:
        raise ReviewedPacketProjectionRejectedError(projection.rejected_corrections)
    bundle = projection.effective_bundle
    resolve_authoritative_entity_graph(bundle, packet_id=bundle.bundle_id or job.job_id, tenant_id=job.tenant_id or job.owner_id)
    _validate_entity_graph_scope(job, bundle)
    bundle = bundle.model_copy(update={"entity_graph": _approved_entity_graph_for_snapshot(bundle.entity_graph, ledger.current_snapshot)}, deep=True)
    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        primary_invoice_scope_documents=bundle.primary_invoice_scope_documents(include_adjustments=False),
        primary_goods_document_id=bundle.primary_goods_document_id,
        primary_invoice_scope_document_ids=_primary_invoice_scope_document_ids(bundle),
        entity_graph=bundle.entity_graph, document_records=bundle.documents,
    )
    config = get_config()
    handoff = build_approved_extraction_snapshot_handoff(
        ledger=ledger, normalization=normalization, bundle=bundle,
        command_log=job.packet_review_command_log, change_events=job.line_set_change_events,
        enabled=config.approved_extraction_handoff_enabled, algorithm_version=config.approved_extraction_handoff_version,
    )
    if handoff.status != "ready":
        raise ApprovedSnapshotHandoffBlockedError(handoff)
    result = result.model_copy(deep=True)
    if [line.line_id for line in handoff.normalized_lines] != [line.line_id for line in result.normalized_lines]:
        raise ValueError("preview_line_set_changed")
    normalization = normalization.model_copy(update={"lines": handoff.normalized_lines}, deep=True)
    result.line_set_integrity = pipeline_line_set_integrity_report(
        bundle=bundle, normalization=normalization,
        reviewed_rows=effective_reviewed_rows(ledger.current_snapshot, bundle),
        change_events=job.line_set_change_events, processed_items=result.processed_items,
    )
    if result.line_set_integrity.status is LineSetIntegrityStatus.BLOCKED:
        raise LineSetIntegrityBlockedError(result.line_set_integrity)
    result.classification_workbenches = _snapshot_bound_classification_workbenches(
        result.classification_workbenches, source_snapshot=ledger.current_snapshot)
    # Manual decisions may have changed after the initial preview. Never bind
    # a previous code's regulatory measures to a different displayed code.
    items_by_line = {item.line_id: item for item in result.processed_items}
    result.normalized_lines = [line.model_copy(update={"hs_code": items_by_line[line.line_id].taric_code}, deep=True)
        if line.line_id in items_by_line else line for line in result.normalized_lines]
    result.taric_enrichments = [enrichment for enrichment in result.taric_enrichments
        if enrichment.line_id in items_by_line
        and enrichment.taric_code == items_by_line[enrichment.line_id].taric_code
        and enrichment.origin_country == items_by_line[enrichment.line_id].origin_country]
    result.line_groups = group_declaration_lines_for_review(result.normalized_lines, result.classification_workbenches)
    result.group_taric_statuses = build_group_taric_enrichment_statuses(result.line_groups, result.taric_enrichments)
    result.completeness_resolution = build_declaration_completeness_resolution(
        shipment_id=bundle.bundle_id or job.job_id, lines=result.normalized_lines,
        classifications=result.classification_workbenches, taric_enrichments=result.taric_enrichments,
        origin_preferences=result.origin_preferences, valuation_worksheet=result.valuation_worksheet)
    result.synthesis = build_batch_decision_synthesis(
        shipment_id=bundle.bundle_id or job.job_id, normalized_lines=result.normalized_lines,
        document_facts=bundle.declaration_facts, processed_items=result.processed_items,
        classification_workbenches=result.classification_workbenches, origin_preferences=result.origin_preferences,
        valuation_worksheet=result.valuation_worksheet, taric_enrichments=result.taric_enrichments,
        completeness_resolution=result.completeness_resolution,
    )
    domain_outputs = dict(workbenches=result.classification_workbenches, origin_preferences=result.origin_preferences,
        valuation_worksheet=result.valuation_worksheet, taric_enrichments=result.taric_enrichments, processed_items=result.processed_items)
    handoff = handoff.model_copy(update={"domain_states": _completed_handoff_domain_states(**domain_outputs)}, deep=True)
    _upsert_snapshot_artifacts(job, handoff=handoff, **domain_outputs)
    result.approved_snapshot_handoff = handoff
    result.derived_snapshot_artifacts = list(job.derived_snapshot_artifacts)
    return result


def _is_expected_domain_failure(error: Exception) -> bool:
    """Return whether a domain exception is safe to convert into review work."""

    from customs_assistant.core.provider_failures import provider_failure_metadata

    return isinstance(error, _EXPECTED_DOMAIN_FAILURE_TYPES) or provider_failure_metadata(error) is not None


def _domain_failure_from_exception(
    job: BatchJob,
    *,
    domain: DecisionDomain,
    error: Exception,
    affected_line_ids: list[str],
    group_id: str | None = None,
) -> DomainFailureOutcome:
    """Build a safe failure record without retaining provider text or payloads."""

    from customs_assistant.core.provider_failures import provider_failure_metadata

    provider_failure = provider_failure_metadata(error)
    if provider_failure is not None:
        suffix, retryable = provider_failure.category, provider_failure.retryable
    elif isinstance(error, (TimeoutError, TimeoutException)):
        suffix, retryable = "timeout", True
    elif isinstance(error, (ConnectionError, NetworkError)):
        suffix, retryable = "provider_unavailable", True
    elif isinstance(error, DomainInputUnavailableError):
        suffix, retryable = "missing_input", False
    else:
        suffix, retryable = "parse_failed", False
    ledger = job.packet_snapshot_ledger
    snapshot = ledger.current_snapshot if ledger is not None and ledger.snapshots else None
    return DomainFailureOutcome(
        domain=domain,
        code=f"{domain.value}.{suffix}",
        retryable=retryable,
        safe_message=(
            f"{domain.value.title()} could not complete because the provider reports a monthly spending cap exceeded "
            f"({provider_failure.provider}, HTTP {provider_failure.http_status}). "
            "Review the provider project's spending cap and billing before retrying."
            if provider_failure and provider_failure.category == "spending_cap_exceeded" else
            f"{domain.value.title()} could not complete because of provider availability "
            f"({provider_failure.provider}, HTTP {provider_failure.http_status}). "
            "Resolve provider access or capacity before retrying."
            if provider_failure else _DOMAIN_FAILURE_MESSAGES[domain]
        ),
        provider=provider_failure.provider if provider_failure else None,
        http_status=provider_failure.http_status if provider_failure else None,
        stage=f"decision_pipeline.{domain.value}",
        source_snapshot_id=getattr(snapshot, "snapshot_id", None),
        source_snapshot_sha256=getattr(snapshot, "content_sha256", None),
        group_id=group_id,
        affected_line_ids=sorted(set(affected_line_ids)),
    )


def _record_domain_failure(
    job: BatchJob,
    failures: list[DomainFailureOutcome],
    failure: DomainFailureOutcome,
) -> None:
    """Persist one deterministic partial-domain outcome without clearing peers."""

    failures.append(failure)
    job.domain_failures = sorted(
        failures,
        key=lambda item: (
            item.domain.value,
            item.code,
            item.group_id or "",
            tuple(item.affected_line_ids),
        ),
    )
    history = {
        _domain_failure_identity(item): item
        for item in job.domain_failure_history
    }
    history[_domain_failure_identity(failure)] = failure
    job.domain_failure_history = sorted(
        history.values(),
        key=lambda item: (
            item.source_snapshot_id or "",
            item.domain.value,
            item.code,
            item.group_id or "",
            tuple(item.affected_line_ids),
        ),
    )


def _domain_failure_identity(failure: DomainFailureOutcome) -> tuple[object, ...]:
    """Return the logical retry id for one snapshot-bound failure outcome."""

    return (
        failure.source_snapshot_id,
        failure.source_snapshot_sha256,
        failure.domain.value,
        failure.code,
        failure.group_id,
        tuple(failure.affected_line_ids),
    )


def _classification_failure_workbenches(
    lines: list[NormalizedDeclarationLine],
    *,
    classification_groups: list[object],
    regulatory_context: TaricRegulatoryContext,
    failure: DomainFailureOutcome,
) -> list[DeclarationClassificationWorkbench]:
    """Create review-only workbenches when a recoverable classifier call fails."""

    group_by_line = {
        line_id: group
        for group in classification_groups
        for line_id in getattr(group, "line_ids", ())
    }
    return [
        DeclarationClassificationWorkbench(
            line_id=line.line_id,
            source_line_id=line.source_line_id,
            description=line.description,
            origin_country=line.origin_country,
            source_hs_code=classification_eligible_line_hs_code(line),
            classification_group_id=getattr(group_by_line.get(line.line_id), "group_id", None),
            classification_group_member_line_ids=list(
                getattr(group_by_line.get(line.line_id), "line_ids", ())
            ),
            classification_representative_line_id=getattr(
                group_by_line.get(line.line_id), "representative_line_id", None
            ),
            classification_group_review_reasons=list(
                getattr(group_by_line.get(line.line_id), "review_reasons", ())
            ),
            classification_failure_code=failure.code,
            confidence=ConfidenceLevel.LOW,
            confidence_reasoning=failure.safe_message,
            missing_classification_attributes=[failure.code],
            regulatory_context=regulatory_context,
            review_actions=[
                DeclarationClassificationReviewAction(
                    action_id=f"classification:retry:{line.line_id}",
                    label="Retry classification",
                    reason=failure.safe_message,
                    blocking=True,
                )
            ],
            can_advance_to_taric_enrichment=False,
        )
        for line in lines
    ]


def _snapshot_bound_classification_workbenches(
    workbenches: list[DeclarationClassificationWorkbench],
    *,
    source_snapshot: ReviewedPacketSnapshot | None,
) -> list[DeclarationClassificationWorkbench]:
    """Bind group results to the exact reviewed snapshot used in their prompt."""

    return [
        workbench.model_copy(
            update={
                "source_snapshot_id": getattr(source_snapshot, "snapshot_id", None),
                "source_snapshot_sha256": getattr(source_snapshot, "content_sha256", None),
            },
            deep=True,
        )
        for workbench in workbenches
    ]


def _clear_current_classification_results(job: BatchJob) -> None:
    """Remove prior-snapshot classification projections before a new run gates work."""

    job.classification_workbenches = []
    job.declaration_classification_workbenches = []
    job.declaration_line_groups = []


def _origin_failure_preferences(
    lines: list[NormalizedDeclarationLine],
    *,
    job: BatchJob,
    bundle: DocumentBundle,
    failure: DomainFailureOutcome,
) -> list[DeclarationOriginPreferenceResult]:
    """Create explicit origin-review results after an expected provider failure."""

    results: list[DeclarationOriginPreferenceResult] = []
    for line in lines:
        if not _digits(line.hs_code or ""):
            continue
        context = _origin_context_from_line(line, job=job, bundle=bundle)
        results.append(
            DeclarationOriginPreferenceResult(
                line_id=context.line_id,
                taric_code=context.taric_code,
                source_country=context.source_country,
                destination_market=context.destination_market,
                agreement_slug=context.agreement_slug,
                agreement_name=context.agreement_name,
                status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
                missing_evidence=[failure.code],
                required_evidence=[failure.code],
                blocking_reasons=[failure.safe_message],
                warnings=[failure.safe_message],
                finality="requires_input",
                explanation=failure.safe_message,
                summary=failure.safe_message,
            )
        )
    return results


def _mark_items_valuation_not_checked(
    items: list[ProcessedLineItem],
    *,
    failure: DomainFailureOutcome,
) -> None:
    """Keep unknown valuation and duty amounts null after a recoverable failure."""

    for item in items:
        item.customs_value = None
        item.duty_amount = None
        item.valuation_confidence = ConfidenceLevel.LOW
        item.error_message = failure.safe_message
        _append_missing(item, failure.code)


def _mark_items_taric_not_checked(
    items: list[ProcessedLineItem],
    *,
    failure: DomainFailureOutcome,
) -> None:
    """Preserve earlier values while marking TARIC-derived duty state unresolved."""

    for item in items:
        _mark_item_duty_not_checked(item, reason=failure.safe_message)
        _append_missing(item, failure.code)


def _provider_report(
    bundle: DocumentBundle,
    *,
    classifier: object | None,
    valuation_provider: object | None,
    origin_provider: object | None,
    taric_provider: object | None,
    classification_checked: bool,
    valuation_checked: bool,
    origin_checked: bool,
    taric_checked: bool,
) -> list[ProviderStageIdentity]:
    """Return reproducible, PII-safe stage provider identities for a packet run."""

    ocr_sources = sorted(
        {document.page_source_summary.strip() for document in bundle.documents if document.page_source_summary.strip()}
    )
    return [
        ProviderStageIdentity(
            stage="ocr",
            provider="document_bundle",
            model=" | ".join(ocr_sources) or "not_recorded",
        ),
        _extraction_stage_identity(bundle),
        _stage_identity("classification", classifier, "TARICClassifier", checked=classification_checked),
        _stage_identity("valuation", valuation_provider, "DeclarationValuationService", checked=valuation_checked),
        _stage_identity("origin", origin_provider, "DeterministicOriginRuleProvider", checked=origin_checked),
        _stage_identity("taric", taric_provider, "TaricDutyService", checked=taric_checked),
    ]


def _extraction_stage_identity(bundle: DocumentBundle) -> ProviderStageIdentity:
    """Return extraction identity linked to the persisted safe run traces."""

    traces = bundle.extraction_run_traces
    if not traces:
        return ProviderStageIdentity(
            stage="extraction",
            provider="deterministic_document_intelligence",
            model="declaration_fact_bundle",
        )
    latest_by_input: dict[tuple[str, str | None, str, str], ExtractionRunTrace] = {}
    for trace in traces:
        key = (
            trace.document_id,
            trace.segment_id,
            trace.schema_document_type.value,
            trace.extractor_version,
        )
        latest_by_input[key] = trace
    current_traces = list(latest_by_input.values())
    providers = sorted({trace.provider for trace in current_traces if trace.provider})
    models = sorted({trace.model_id for trace in current_traces if trace.model_id})
    prompt_versions = sorted({trace.prompt_version for trace in traces})
    extractor_versions = sorted({trace.extractor_version for trace in traces})
    status_precedence = {
        ExtractionRunStatus.COMPLETE: 0,
        ExtractionRunStatus.NOT_CHECKED: 1,
        ExtractionRunStatus.NEEDS_REVIEW: 2,
        ExtractionRunStatus.BLOCKED: 3,
        ExtractionRunStatus.FAILED: 4,
    }
    terminal_status = max(
        (trace.terminal_status for trace in current_traces),
        key=status_precedence.__getitem__,
    )
    return ProviderStageIdentity(
        stage="extraction",
        provider=" | ".join(providers) or "deterministic_document_intelligence",
        model=" | ".join(models) or "declaration_fact_bundle",
        extraction_run_ids=[trace.run_id for trace in traces],
        prompt_versions=prompt_versions,
        extractor_versions=extractor_versions,
        terminal_status=terminal_status,
    )


def _stage_identity(
    stage: str,
    provider: object | None,
    default_provider: str,
    *,
    checked: bool = True,
) -> ProviderStageIdentity:
    """Return class and configured model identity without logging credentials or payloads."""

    if not checked:
        return ProviderStageIdentity(stage=stage, provider="not_checked", model="not_checked")
    provider_name = str(
        getattr(provider, "_model_provider", "")
        or (provider.__class__.__name__ if provider is not None else default_provider)
    )
    model = str(
        getattr(provider, "_model_id", "")
        or getattr(provider, "model", "")
        or getattr(provider, "model_name", "")
        or "default"
    )
    return ProviderStageIdentity(stage=stage, provider=provider_name, model=model)


def _validate_entity_graph_scope(job: BatchJob, document_bundle: DocumentBundle) -> None:
    """Reject a graph that is not bound to the current packet and tenant."""

    graph = document_bundle.entity_graph
    if graph.tenant_id not in {"", "unscoped"} and graph.tenant_id not in {
        job.owner_id,
        job.tenant_id,
    }:
        raise PermissionError("packet entity graph is outside the batch job tenant scope")
    if graph.packet_id and graph.packet_id != document_bundle.bundle_id:
        raise ValueError("packet entity graph does not match the document bundle")


def _approved_entity_graph_for_snapshot(
    source_graph: PacketEntityGraph,
    snapshot: ReviewedPacketSnapshot,
) -> PacketEntityGraph:
    """Project only approved, applicable snapshot relationships for domain use."""

    excluded_document_ids = excluded_document_ids_for_snapshot(snapshot)
    entities = tuple(
        entity
        for entity in (snapshot.reviewed_entities or source_graph.entities)
        if entity.source_document_id not in excluded_document_ids
    )
    known_entity_ids = {entity.entity_id for entity in entities}
    return PacketEntityGraph(
        packet_id=source_graph.packet_id,
        tenant_id=source_graph.tenant_id,
        revision=source_graph.revision,
        entities=entities,
        links=tuple(
            link
            for link in snapshot.reviewed_links
            if link.decision is LinkDecision.APPROVED
            and _APPROVED_HANDOFF_LINK_USES.intersection(link.usable_for)
            and {
                link.source_entity_id,
                link.target_entity_id,
                *link.covered_entity_ids,
            }
            <= known_entity_ids
        ),
        conflicts=tuple(
            conflict
            for conflict in snapshot.reviewed_conflicts
            if set(conflict.entity_ids) <= known_entity_ids
            and set(conflict.affected_entity_ids) <= known_entity_ids
        ),
        charge_allocations=tuple(
            item
            for item in snapshot.reviewed_charge_allocations
            if item.decision is AllocationDecision.APPROVED
            and item.charge_entity_id in known_entity_ids
            and all(allocation.target_entity_id in known_entity_ids for allocation in item.allocations)
        ),
        migration_issues=source_graph.migration_issues,
        migration_audit=source_graph.migration_audit,
    )


def _primary_invoice_scope_document_ids(
    document_bundle: DocumentBundle,
) -> list[str]:
    """Return immutable invoice-scope IDs with unique legacy migration only."""

    scope = document_bundle.primary_invoice_scope
    selected = [document_bundle.primary_goods_document_id] if document_bundle.primary_goods_document_id else []
    legacy_names: list[str] = []
    if scope is not None:
        for segment in scope.included_segments:
            if segment.included_for == "valuation_adjustment":
                continue
            if segment.document_id:
                if segment.document_id not in selected:
                    selected.append(segment.document_id)
                continue
            if segment.filename and segment.filename not in legacy_names:
                legacy_names.append(segment.filename)
    elif not document_bundle.primary_goods_document_id and document_bundle.primary_goods_document:
        legacy_names.append(document_bundle.primary_goods_document)

    records_by_filename: dict[str, list[DocumentRecord]] = {}
    for record in document_bundle.documents:
        records_by_filename.setdefault(record.filename, []).append(record)
    for filename in legacy_names:
        matches = records_by_filename.get(filename, [])
        if len(matches) != 1:
            continue
        record = matches[0]
        source_key = record.document_id or record.segment_id or record.filename
        if source_key and source_key not in selected:
            selected.append(source_key)
    return selected


class BatchDecisionPipeline:
    """Run the authoritative document-bundle batch decision workflow."""

    def __init__(
        self,
        *,
        origin_rule_provider: DeclarationOriginRuleProvider | None = None,
        default_valuation_provider: DeclarationValuationProvider | None = None,
        default_taric_risk_provider: DeclarationTaricRiskProvider | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
        regulatory_context_extractor: RegulatoryContextExtractor | None = None,
    ) -> None:
        """Initialize the decision pipeline.

        Args:
            origin_rule_provider: Optional provider for deterministic origin PSR lookup.
            default_valuation_provider: Optional fallback valuation provider.
            default_taric_risk_provider: Optional TARIC duty/risk provider.
            rate_limiter: Optional async limiter used before classifier calls.
            regulatory_context_extractor: Optional callable that maps valuation
                results to regulatory warnings/citations for the batch grid.

        Returns:
            None.
        """

        self.origin_rule_provider = origin_rule_provider
        self.default_valuation_provider = default_valuation_provider
        self.default_taric_risk_provider = default_taric_risk_provider
        self.rate_limiter = rate_limiter
        self.regulatory_context_extractor = regulatory_context_extractor

    async def run(
        self,
        *,
        job: BatchJob,
        document_bundle: DocumentBundle,
        language: str = "en",
        classifier: DeclarationClassificationProvider | None = None,
        document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None = None,
        valuation_provider: DeclarationValuationProvider | None = None,
        origin_rule_provider: DeclarationOriginRuleProvider | None = None,
        taric_risk_provider: DeclarationTaricRiskProvider | None = None,
        provisional: bool = False,
    ) -> BatchDecisionPipelineResult:
        """Run the hardened document-bundle decision path.

        Args:
            job: Batch job carrying workflow configuration and lineage.
            document_bundle: Validated document bundle with declaration facts.
            language: UI/classification language code.
            classifier: Optional declaration classifier provider.
            document_code_expansion_provider: Optional provider for expanding
                document-supplied CN codes to TARIC candidates.
            valuation_provider: Optional declaration valuation provider.
            origin_rule_provider: Optional origin PSR provider for this run.
            taric_risk_provider: Optional TARIC duty/risk provider for this run.

        Returns:
            Hardened outputs and UI-compatible processed line items.

        Raises:
            pydantic.ValidationError: If downstream typed contracts reject data.
            ValueError: If valuation inputs contain invalid declaration values.
        """

        review_document_bundle = document_bundle
        from customs_assistant.batch.provisional_decision import preview_view, set_preview_stage
        set_preview_stage("preflight")
        prior_origin_items = list(preview_view(job).items)
        ledger = job.packet_snapshot_ledger
        if ledger is not None and ledger.snapshots:
            projection = project_reviewed_packet_with_outcomes(
                document_bundle,
                ledger.current_snapshot,
            )
            if projection.rejected_corrections:
                raise ReviewedPacketProjectionRejectedError(projection.rejected_corrections)
            document_bundle = projection.effective_bundle
        resolve_authoritative_entity_graph(
            document_bundle,
            packet_id=document_bundle.bundle_id or job.job_id,
            tenant_id=job.tenant_id or job.owner_id,
        )
        _validate_entity_graph_scope(job, document_bundle)
        handoff_required = not provisional and requires_approved_extraction_handoff(ledger)
        if handoff_required and ledger is not None:
            snapshot = ledger.current_snapshot
            source_graph = document_bundle.entity_graph
            document_bundle = document_bundle.model_copy(
                update={
                    "entity_graph": _approved_entity_graph_for_snapshot(source_graph, snapshot)
                },
                deep=True,
            )
        shipment_id = document_bundle.bundle_id or job.job_id
        source_document_types = {document.filename: document.document_type for document in document_bundle.documents}
        primary_scope_ids = _primary_invoice_scope_document_ids(document_bundle)
        normalization = normalize_declaration_lines(
            document_bundle.declaration_facts,
            source_document_types=source_document_types,
            primary_goods_document=document_bundle.primary_goods_document,
            primary_invoice_scope_documents=document_bundle.primary_invoice_scope_documents(include_adjustments=False),
            primary_goods_document_id=document_bundle.primary_goods_document_id,
            primary_invoice_scope_document_ids=primary_scope_ids,
            entity_graph=document_bundle.entity_graph,
            document_records=document_bundle.documents,
        )
        reviewed_rows = ()
        approved_handoff: ApprovedExtractionSnapshotHandoff | None = None
        if handoff_required and ledger is not None:
            config = get_config()
            approved_handoff = build_approved_extraction_snapshot_handoff(
                ledger=ledger,
                normalization=normalization,
                bundle=document_bundle,
                command_log=job.packet_review_command_log,
                change_events=job.line_set_change_events,
                enabled=config.approved_extraction_handoff_enabled,
                algorithm_version=config.approved_extraction_handoff_version,
            )
            job.approved_extraction_handoff = approved_handoff
            if approved_handoff.status != "ready":
                _mark_snapshot_artifacts_not_checked(job, approved_handoff)
                raise ApprovedSnapshotHandoffBlockedError(approved_handoff)
            reviewed_rows = effective_reviewed_rows(ledger.current_snapshot, document_bundle)
            lines = list(approved_handoff.normalized_lines)
        else:
            if ledger is not None and ledger.snapshots:
                reviewed_rows = reviewed_rows_for_normalization(
                    normalization,
                    document_bundle,
                    effective_reviewed_rows(ledger.current_snapshot, document_bundle),
                )
            lines = apply_reviewed_rows_to_normalized_lines(
                normalization.lines,
                reviewed_rows,
                change_events=job.line_set_change_events,
            )
        lines = attach_prior_customs_classification_evidence(
            lines,
            document_bundle.prior_customs_outputs,
        )
        packet_origin_default = _packet_origin_default(document_bundle)
        lines = _apply_prior_line_origin_precedence(
            lines,
            prior_items=prior_origin_items,
            packet_default=packet_origin_default,
        )
        normalization = normalization.model_copy(update={"lines": lines}, deep=True)
        job.document_bundle = review_document_bundle
        job.invoice_date = job.invoice_date or _invoice_date_from_bundle(document_bundle)
        regulatory_context = _resolve_job_regulatory_context(
            job,
            document_bundle,
            lines=lines,
        )
        job.regulatory_context = regulatory_context
        _clear_current_classification_results(job)
        line_set_integrity = pipeline_line_set_integrity_report(
            bundle=document_bundle,
            normalization=normalization,
            reviewed_rows=reviewed_rows,
            change_events=job.line_set_change_events,
        )
        job.line_set_integrity = line_set_integrity
        _publish_normalized_line_progress(job, lines)
        if line_set_integrity.status is LineSetIntegrityStatus.BLOCKED:
            raise LineSetIntegrityBlockedError(line_set_integrity)

        set_preview_stage("classification")
        classification_groups = group_declaration_lines_for_classification(lines)
        domain_failures: list[DomainFailureOutcome] = []
        job.domain_failures = []

        effective_classifier = classifier or (TARICClassifier(llm_provider=get_llm_provider(config=get_config().batch_classification)) if lines else None)
        workbenches: list[DeclarationClassificationWorkbench] = []
        for classification_group in classification_groups:
            if self.rate_limiter is not None:
                await self.rate_limiter.acquire()
            try:
                classification_snapshot = (
                    job.packet_snapshot_ledger.current_snapshot
                    if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots
                    else None
                )
                group_workbenches = await classify_declaration_line_groups(
                    [classification_group],
                    classifier=effective_classifier,
                    document_code_expansion_provider=document_code_expansion_provider,
                    regulatory_context=regulatory_context,
                    language=language,
                    packet_lines=lines,
                    document_bundle=document_bundle,
                    snapshot_id=classification_snapshot.snapshot_id if classification_snapshot else None,
                    snapshot_sha256=classification_snapshot.content_sha256 if classification_snapshot else None,
                )
            except Exception as exc:
                if not _is_expected_domain_failure(exc):
                    raise
                failure = _domain_failure_from_exception(
                    job,
                    domain=DecisionDomain.CLASSIFICATION,
                    error=exc,
                    group_id=classification_group.group_id,
                    affected_line_ids=list(classification_group.line_ids),
                )
                _record_domain_failure(job, domain_failures, failure)
                group_workbenches = _classification_failure_workbenches(
                    list(classification_group.lines),
                    classification_groups=[classification_group],
                    regulatory_context=regulatory_context,
                    failure=failure,
                )
            group_workbenches = _snapshot_bound_classification_workbenches(
                group_workbenches,
                source_snapshot=classification_snapshot,
            )
            workbenches.extend(group_workbenches)
            # Retain completed groups if a later provider call fails unexpectedly.
            job.classification_workbenches = list(workbenches)
            job.declaration_classification_workbenches = list(workbenches)
        job.classification_workbenches = workbenches
        job.declaration_classification_workbenches = workbenches
        classified_lines = _lines_with_selected_classification(lines, workbenches)
        line_groups = group_declaration_lines_for_review(classified_lines, workbenches)
        job.declaration_line_groups = line_groups
        set_preview_stage("origin")
        domain_dossiers = _approved_domain_dossiers(
            job=job,
            bundle=document_bundle,
            lines=classified_lines,
            groups=line_groups,
            source_line_ids_in_scope=normalization.source_line_ids_in_scope,
        )
        try:
            origin_preferences = await self._determine_origin_preferences(
                classified_lines,
                job=job,
                bundle=document_bundle,
                rule_provider=origin_rule_provider,
                origin_dossier=domain_dossiers.origin if domain_dossiers is not None else None,
                group_ids_by_line={
                    line_id: group.group_id
                    for group in classification_groups
                    for line_id in group.line_ids
                },
            )
        except Exception as exc:
            if not _is_expected_domain_failure(exc):
                raise
            failure = _domain_failure_from_exception(
                job,
                domain=DecisionDomain.ORIGIN,
                error=exc,
                affected_line_ids=[line.line_id for line in classified_lines],
            )
            _record_domain_failure(job, domain_failures, failure)
            origin_preferences = _origin_failure_preferences(
                classified_lines,
                job=job,
                bundle=document_bundle,
                failure=failure,
            )
        job.declaration_origin_preferences = origin_preferences
        processed_items = self._processed_items_from_declaration(
            classified_lines,
            workbenches=workbenches,
            origin_preferences=origin_preferences,
            job=job,
            prior_items=prior_origin_items,
            packet_default=packet_origin_default,
            source_origin_line_ids=frozenset(
                line.line_id for line in document_bundle.declaration_facts.goods.lines
                if line.origin_country is not None
            ),
        )
        set_preview_stage("valuation")
        try:
            valuation_worksheet = await self._value_declaration_lines(
                classified_lines,
                workbenches=workbenches,
                items=processed_items,
                job=job,
                bundle=document_bundle,
                valuation_provider=valuation_provider,
                regulatory_context=regulatory_context,
            )
        except Exception as exc:
            if not _is_expected_domain_failure(exc) and not (provisional and isinstance(exc, ValueError)):
                raise
            failure = _domain_failure_from_exception(
                job,
                domain=DecisionDomain.VALUATION,
                error=exc,
                affected_line_ids=[item.line_id for item in processed_items if item.line_id],
            )
            _record_domain_failure(job, domain_failures, failure)
            valuation_worksheet = None
            _mark_items_valuation_not_checked(processed_items, failure=failure)
        job.declaration_valuation_worksheet = valuation_worksheet
        valuation_by_line = _valuation_line_map(valuation_worksheet)
        for item in processed_items:
            valuation_line = valuation_by_line.get(item.line_id or "")
            if valuation_line is not None:
                self._apply_declaration_valuation_to_item(
                    item,
                    valuation_line,
                    job=job,
                    bundle=document_bundle,
                    language=language,
                )
            elif job.invoice_date is None:
                item.valuation_confidence = ConfidenceLevel.LOW
                item.error_message = "Invoice date is required before declaration valuation."
                _append_missing(item, "invoice_date")

        set_preview_stage("taric_enrichment")
        taric_lines = _taric_lines_with_reviewed_origins(
            classified_lines,
            processed_items,
            regulatory_context,
        )
        try:
            taric_enrichments = await self._enrich_taric_lines(
                taric_lines,
                workbenches=workbenches,
                job=job,
                bundle=document_bundle,
                taric_risk_provider=taric_risk_provider,
                regulatory_context=regulatory_context,
            )
        except Exception as exc:
            if not _is_expected_domain_failure(exc):
                raise
            failure = _domain_failure_from_exception(
                job,
                domain=DecisionDomain.TARIC_ENRICHMENT,
                error=exc,
                affected_line_ids=[line.line_id for line in taric_lines],
            )
            _record_domain_failure(job, domain_failures, failure)
            taric_enrichments = []
            _mark_items_taric_not_checked(processed_items, failure=failure)
        if any(enrichment.status == "lookup_failed" for enrichment in taric_enrichments):
            _record_domain_failure(
                job,
                domain_failures,
                DomainFailureOutcome(
                    domain=DecisionDomain.TARIC_ENRICHMENT,
                    code="taric_enrichment.provider_unavailable",
                    retryable=True,
                    safe_message=_DOMAIN_FAILURE_MESSAGES[DecisionDomain.TARIC_ENRICHMENT],
                    stage="decision_pipeline.taric_enrichment",
                    source_snapshot_id=(
                        job.packet_snapshot_ledger.current_snapshot.snapshot_id
                        if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots
                        else None
                    ),
                    source_snapshot_sha256=(
                        job.packet_snapshot_ledger.current_snapshot.content_sha256
                        if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots
                        else None
                    ),
                    affected_line_ids=sorted(
                        enrichment.line_id
                        for enrichment in taric_enrichments
                        if enrichment.status == "lookup_failed"
                    ),
                ),
            )
        job.declaration_taric_enrichments = taric_enrichments
        self._apply_taric_enrichments_to_items(
            processed_items,
            taric_enrichments,
            job=job,
            bundle=document_bundle,
        )
        _clear_duty_when_taric_enrichment_skipped(processed_items, taric_enrichments)
        _clear_unresolved_worksheet_duty(valuation_worksheet, processed_items)
        group_taric_statuses = build_group_taric_enrichment_statuses(
            line_groups,
            taric_enrichments,
        )
        job.declaration_group_taric_statuses = group_taric_statuses
        set_preview_stage("finalization")
        completeness_resolution = build_declaration_completeness_resolution(
            shipment_id=shipment_id,
            lines=classified_lines,
            classifications=workbenches,
            taric_enrichments=taric_enrichments,
            origin_preferences=origin_preferences,
            valuation_worksheet=valuation_worksheet,
        )
        self._finalize_item_statuses(
            processed_items,
            workbenches=workbenches,
            origin_preferences=origin_preferences,
            valuation_worksheet=valuation_worksheet,
            taric_enrichments=taric_enrichments,
            completeness_resolution=completeness_resolution,
        )
        line_set_integrity = pipeline_line_set_integrity_report(
            bundle=document_bundle,
            normalization=normalization,
            reviewed_rows=reviewed_rows,
            change_events=job.line_set_change_events,
            processed_items=processed_items,
        )
        job.line_set_integrity = line_set_integrity
        if line_set_integrity.status is LineSetIntegrityStatus.BLOCKED:
            approved = ledger is not None and ledger.active_approval is not None
            if not approved or not processed_items:
                raise LineSetIntegrityBlockedError(line_set_integrity)
        synthesis = build_batch_decision_synthesis(
            shipment_id=shipment_id,
            normalized_lines=classified_lines,
            document_facts=document_bundle.declaration_facts,
            processed_items=processed_items,
            classification_workbenches=workbenches,
            origin_preferences=origin_preferences,
            valuation_worksheet=valuation_worksheet,
            taric_enrichments=taric_enrichments,
            completeness_resolution=completeness_resolution,
        )
        _apply_synthesis_reasoning(processed_items, synthesis)
        if approved_handoff is not None:
            approved_handoff = approved_handoff.model_copy(
                update={
                    "domain_states": _completed_handoff_domain_states(
                        workbenches=workbenches,
                        origin_preferences=origin_preferences,
                        valuation_worksheet=valuation_worksheet,
                        taric_enrichments=taric_enrichments,
                        processed_items=processed_items,
                    )
                },
                deep=True,
            )
            job.approved_extraction_handoff = approved_handoff
            _upsert_snapshot_artifacts(
                job,
                handoff=approved_handoff,
                workbenches=workbenches,
                origin_preferences=origin_preferences,
                valuation_worksheet=valuation_worksheet,
                taric_enrichments=taric_enrichments,
                processed_items=processed_items,
            )
        return BatchDecisionPipelineResult(
            normalized_lines=classified_lines,
            classification_workbenches=workbenches,
            valuation_worksheet=valuation_worksheet,
            origin_preferences=origin_preferences,
            taric_enrichments=taric_enrichments,
            completeness_resolution=completeness_resolution,
            line_groups=line_groups,
            group_taric_statuses=group_taric_statuses,
            processed_items=processed_items,
            synthesis=synthesis,
            domain_failures=domain_failures,
            domain_dossiers=domain_dossiers,
            approved_snapshot_handoff=approved_handoff,
            derived_snapshot_artifacts=list(job.derived_snapshot_artifacts),
            line_set_integrity=line_set_integrity,
            provider_report=_provider_report(
                document_bundle,
                classifier=effective_classifier,
                valuation_provider=valuation_provider or self.default_valuation_provider,
                origin_provider=origin_rule_provider or self.origin_rule_provider,
                taric_provider=taric_risk_provider or self.default_taric_risk_provider,
                classification_checked=bool(workbenches),
                valuation_checked=valuation_worksheet is not None,
                origin_checked=bool(origin_preferences),
                taric_checked=bool(taric_enrichments),
            ),
        )

    async def _determine_origin_preferences(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        job: BatchJob,
        bundle: DocumentBundle,
        rule_provider: DeclarationOriginRuleProvider | None,
        origin_dossier: OriginDossier | None = None,
        group_ids_by_line: dict[str, str] | None = None,
    ) -> list[DeclarationOriginPreferenceResult]:
        contexts = [
            _origin_context_from_line(line, job=job, bundle=bundle) for line in lines if _digits(line.hs_code or "")
        ]
        if not contexts:
            return []
        provider = rule_provider or self.origin_rule_provider
        max_concurrency = max(1, get_config().origin_preference_max_concurrency)
        semaphore = asyncio.Semaphore(max_concurrency)

        async def _bounded(
            context: DeclarationOriginLineContext,
        ) -> DeclarationOriginPreferenceResult:
            async with semaphore:
                result = await determine_declaration_origin_preference(
                    context,
                    rule_provider=provider,
                )
                if origin_dossier is None:
                    return result
                line_id = context.line_id
                observation_evidence = [
                    OriginRecommendationEvidence(
                        evidence_id=observation_id,
                        kind="observation",
                        label=fact.field_key,
                        value=fact.value,
                        origin_evidence_kind=fact.evidence_kind,
                    )
                    for fact in origin_dossier.evidence
                    if not fact.line_ids or line_id in fact.line_ids
                    for observation_id in fact.observation_ids
                ]
                rule_evidence = [
                    OriginRecommendationEvidence(
                        evidence_id=f"rule:{index}",
                        kind="rule",
                        label=citation.source_type,
                        value=f"{citation.citation}: {citation.excerpt or citation.title}",
                    )
                    for index, citation in enumerate(result.treaty_citations)
                ]
                recommendation_request = BatchOriginRecommendationRequest(
                    snapshot_sha256=origin_dossier.snapshot_sha256,
                    current_snapshot_sha256=(
                        job.packet_snapshot_ledger.current_snapshot.content_sha256
                        if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots
                        else origin_dossier.snapshot_sha256
                    ),
                    line_id=line_id,
                    group_id=(group_ids_by_line or {}).get(line_id),
                    goods_description=context.description,
                    deterministic_status=result.status.value,
                    evidence=tuple([*observation_evidence, *rule_evidence]),
                )
                recommendation = await recommend_batch_origin(recommendation_request)
                active_snapshot_sha256 = (
                    job.packet_snapshot_ledger.current_snapshot.content_sha256
                    if job.packet_snapshot_ledger is not None and job.packet_snapshot_ledger.snapshots
                    else None
                )
                if active_snapshot_sha256 != recommendation_request.current_snapshot_sha256:
                    recommendation = BatchOriginRecommendation(
                        snapshot_sha256=active_snapshot_sha256 or recommendation_request.current_snapshot_sha256,
                        line_id=line_id,
                        group_id=recommendation_request.group_id,
                        status="not_checked",
                        missing_evidence=("The packet changed while origin recommendation was running.",),
                        reason="The packet changed while origin recommendation was running.",
                    )
                if (
                    recommendation.snapshot_sha256 != active_snapshot_sha256
                    or recommendation.line_id != line_id
                ):
                    return result
                return attach_batch_origin_recommendation(result, recommendation)

        return list(await asyncio.gather(*(_bounded(context) for context in contexts)))

    async def _value_declaration_lines(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        workbenches: list[DeclarationClassificationWorkbench],
        items: list[ProcessedLineItem],
        job: BatchJob,
        bundle: DocumentBundle,
        valuation_provider: DeclarationValuationProvider | None,
        regulatory_context: TaricRegulatoryContext,
    ) -> DeclarationValuationWorksheet | None:
        if not lines:
            return None
        declaration_currency = _declaration_currency_from_target_market(job.target_market)
        try:
            shipment = declaration_valuation_shipment_input_from_bundle(
                bundle,
                fallback_shipment_id=job.job_id,
                declaration_currency=declaration_currency,
            )
        except ValueError as exc:
            error_metadata = safe_content_metadata(exc, prefix="error")
            logger.warning(
                "batch.declaration_valuation_skipped",
                extra={
                    "event": "batch.declaration_valuation_skipped",
                    "error_class": type(exc).__name__,
                    **error_metadata,
                    "invoice_date_candidate_count": _invoice_date_candidate_count(bundle),
                },
            )
            # The pipeline owns the partial-result boundary.  Let it record a
            # safe, snapshot-bound valuation outcome rather than silently
            # treating an unusable valuation input as an absent worksheet.
            raise DomainInputUnavailableError(
                "Valuation inputs are incomplete or inconsistent."
            ) from exc
        job.invoice_date = job.invoice_date or shipment.invoice_date
        method_a_evidence = (
            build_method_a_evidence_profile(items=items, job=job) if items else None
        )
        if method_a_evidence is not None:
            shipment = shipment.model_copy(
                update={"method_a_evidence": method_a_evidence},
                deep=True,
            )
        provider = valuation_provider or self.default_valuation_provider
        valuation_lines = _valuation_lines_with_approved_taric_only(lines, workbenches)
        return await value_declaration_lines_from_bundle(
            valuation_lines,
            bundle,
            fallback_shipment_id=job.job_id,
            orchestrator=provider,
            duty_treatment_country=_duty_treatment_country_from_bundle(bundle),
            method_a_evidence=method_a_evidence,
            declaration_currency=declaration_currency,
            customs_date=regulatory_context.effective_date,
        )

    async def _enrich_taric_lines(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        workbenches: list[DeclarationClassificationWorkbench],
        job: BatchJob,
        bundle: DocumentBundle,
        taric_risk_provider: DeclarationTaricRiskProvider | None,
        regulatory_context: TaricRegulatoryContext,
    ) -> list[DeclarationTaricEnrichment]:
        provider = taric_risk_provider or self.default_taric_risk_provider
        preferential_agreements = [job.trade_agreement] if job.trade_agreement else []
        duty_treatment_country = _duty_treatment_country_from_bundle(bundle)
        return await enrich_approved_declaration_taric_lines(
            lines,
            workbenches,
            duty_service=provider,
            reference_date=regulatory_context.effective_date,
            destination_country=regulatory_context.destination_country,
            customs_procedure=regulatory_context.customs_procedure,
            preference=regulatory_context.preference,
            preferential_agreements=preferential_agreements,
            duty_treatment_country_by_line={
                line.line_id: duty_treatment_country for line in lines
            },
            include_provisional=True,
        )

    async def refresh_approved_taric_for_line(
        self,
        *,
        job: BatchJob,
        line_id: str,
        taric_risk_provider: DeclarationTaricRiskProvider | None = None,
    ) -> DeclarationTaricEnrichment | None:
        """Refresh official TARIC evidence after explicit classification approval.

        The method deliberately operates on the current persisted line and
        workbench only.  It cannot enrich a pending classification and replaces
        any older enrichment for the same line with the newly dated result.

        Args:
            job: Current batch job containing the approved workbench and packet.
            line_id: Declaration line whose classification was approved.
            taric_risk_provider: Optional provider override used by tests.

        Returns:
            The current enrichment, or ``None`` when the approved inputs are not
            available.
        """

        bundle = job.document_bundle
        line = next(
            (candidate for candidate in job.normalized_declaration_lines if candidate.line_id == line_id),
            None,
        )
        workbench = next(
            (
                candidate
                for candidate in job.declaration_classification_workbenches
                if candidate.line_id == line_id
            ),
            None,
        )
        item = next((candidate for candidate in job.items if candidate.line_id == line_id), None)
        if bundle is None or line is None or workbench is None or item is None:
            return None
        if workbench.decision.status is not DeclarationClassificationDecisionStatus.APPROVED:
            return None

        regulatory_context = job.regulatory_context
        enrichments = await self._enrich_taric_lines(
            [line],
            workbenches=[workbench],
            job=job,
            bundle=bundle,
            taric_risk_provider=taric_risk_provider,
            regulatory_context=regulatory_context,
        )
        if not enrichments:
            return None
        enrichment = enrichments[0]
        job.declaration_taric_enrichments = [
            candidate
            for candidate in job.declaration_taric_enrichments
            if candidate.line_id != line_id
        ] + [enrichment]
        self._apply_taric_enrichments_to_items(
            [item],
            [enrichment],
            job=job,
            bundle=bundle,
        )
        update_filing_readiness(item)
        return enrichment

    def _apply_taric_enrichments_to_items(
        self,
        items: list[ProcessedLineItem],
        taric_enrichments: list[DeclarationTaricEnrichment],
        *,
        job: BatchJob | None = None,
        bundle: DocumentBundle | None = None,
    ) -> None:
        """Copy checked TARIC enrichment facts onto displayed processed items."""

        enrichment_by_line = {enrichment.line_id: enrichment for enrichment in taric_enrichments}
        for item in items:
            enrichment = enrichment_by_line.get(item.line_id or "")
            if enrichment is None:
                continue
            item.duty_taric_snapshot = enrichment.model_copy(deep=True)
            item.measure_risks = list(enrichment.measure_risks)
            item.additional_codes = list(enrichment.additional_codes)
            action_reasons = [
                reason for action in enrichment.review_actions for reason in (action.label, action.reason) if reason
            ]
            item.regulatory_warnings = _dedupe_strings([*item.regulatory_warnings, *action_reasons])
            candidate_rate = _provisional_candidate_duty_rate(enrichment)
            item.candidate_duty_rate = float(candidate_rate) if candidate_rate is not None else None
            item.duty_lookup_failed = enrichment.status == "lookup_failed"
            if enrichment.status != "checked" or enrichment.applicability_status != "resolved":
                reason = (
                    "Approve the selected classification candidate before relying on duty."
                    if enrichment.status == "provisional_not_approved"
                    else enrichment.failure_reason or enrichment.regulatory_summary
                    or "Confirm the missing TARIC applicability evidence before relying on duty."
                )
                _mark_item_duty_not_checked(item, reason=reason)
                item.duty_review_reason = reason
                if item.duty_lookup_failed:
                    _append_missing(item, "taric_duty")
                _append_missing(item, "classification.approval" if enrichment.status == "provisional_not_approved" else "taric.applicability")
                enrichment.component_statuses.calculation = _calculation_component_status(
                    enrichment, status="not_checked", reason=reason,
                )
                continue
            item.duty_review_reason = None
            if job is not None and bundle is not None:
                _apply_taric_duty_treatment_resolution(
                    item,
                    enrichment,
                    job=job,
                    bundle=bundle,
                )
            stored = _store_official_duty_rate_from_enrichment(
                item,
                enrichment,
                note=(
                    f"MFN duty rate from TARIC enrichment: {enrichment.mfn_duty_rate}%."
                    if enrichment.mfn_duty_rate is not None
                    else "Official TARIC ad valorem duty rate."
                ),
            )
            _apply_mfn_fallback_to_duty_treatment(item, enrichment)
            if not stored and item.duty_rate is None:
                reason = enrichment.failure_reason or "TARIC duty determination is not checked."
                _mark_item_duty_not_checked(item, reason=reason)
                _append_missing(item, "taric_duty")
                enrichment.component_statuses.calculation = _calculation_component_status(
                    enrichment,
                    status="not_checked",
                    reason=reason,
                )
                continue
            enrichment.component_statuses.calculation = _calculation_component_status(
                enrichment,
                status="checked" if item.duty_amount is not None else "not_checked",
                reason=(
                    ""
                    if item.duty_amount is not None
                    else "A final customs value is not available for duty calculation."
                ),
            )

    def _processed_items_from_declaration(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        workbenches: list[DeclarationClassificationWorkbench],
        origin_preferences: list[DeclarationOriginPreferenceResult],
        job: BatchJob,
        prior_items: list[ProcessedLineItem] | None = None,
        packet_default: str | None = None,
        source_origin_line_ids: frozenset[str] | None = None,
    ) -> list[ProcessedLineItem]:
        workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
        origin_by_line = {origin.line_id: origin for origin in origin_preferences}
        return [
            _processed_item_from_declaration(
                line,
                workbench=workbench_by_line[line.line_id],
                origin=origin_by_line.get(line.line_id),
                line_number=index,
                job=job,
                prior_item=_prior_origin_item_for_line(line, prior_items or ()),
                packet_default=packet_default,
                source_origin_line_ids=source_origin_line_ids,
            )
            for index, line in enumerate(lines, 1)
        ]

    def _apply_declaration_valuation_to_item(
        self,
        item: ProcessedLineItem,
        valuation_line: DeclarationValuationLineWorksheet,
        *,
        job: BatchJob,
        bundle: DocumentBundle,
        language: str,
    ) -> None:
        result = valuation_line.valuation_result
        item.declaration_valuation_worksheet = valuation_line
        item.customs_value = (
            None if result.valuation_method in {"Requires More Information", "Failed"}
            or result.finality == "requires_input" else float(result.customs_value)
        )
        item.valuation_method_used = result.valuation_method
        item.valuation_confidence = result.confidence or ConfidenceLevel.MEDIUM
        item.valuation_decision_id = result.decision_id
        item.valuation_model_provider = result.model_provider
        item.valuation_model_id = result.model_id
        item.valuation_prompt_sha = result.prompt_sha
        item.valuation_taric_version = result.taric_version
        item.valuation_decided_at = result.decided_at
        item.valuation_correlation_id = result.correlation_id
        item.valuation_cascade_review = valuation_line.cascade_review
        apply_pending_freight_review_to_item(item, job)
        # The worksheet owns the adjusted valuation base. Preserve the reviewed
        # goods amount and currency, including when a credit changes the payable.
        item.valuation_review_required_assumptions = list(valuation_line.valuation_input.review_required_assumptions)
        if self.regulatory_context_extractor is not None:
            item.regulatory_warnings, item.regulatory_citations = self.regulatory_context_extractor(
                result,
                item,
                language=language,
            )
        if item.preference_eligible:
            item.duty_rate = 0.0
            item.duty_amount = 0.0
        else:
            item.duty_rate = float(result.duty_rate) if result.duty_rate is not None else None
            item.duty_amount = float(result.duty_amount) if result.duty_amount is not None else None
        if valuation_line.duty.status == "manual_required":
            item.duty_amount = None
        _apply_duty_treatment_resolution(
            item,
            result,
            job=job,
            bundle=bundle,
        )
        for action in valuation_line.review_actions:
            if action.blocking:
                if _duty_review_action_resolved_by_treatment(item, action):
                    continue
                _append_missing(item, action.field_path or action.action_id)
        for missing in result.missing_information:
            _append_missing(item, missing)
        if result.finality in {"blocked", "requires_input", "requires_review"} and result.fallback_reason:
            item.error_message = result.fallback_reason

    def _finalize_item_statuses(
        self,
        items: list[ProcessedLineItem],
        *,
        workbenches: list[DeclarationClassificationWorkbench],
        origin_preferences: list[DeclarationOriginPreferenceResult],
        valuation_worksheet: DeclarationValuationWorksheet | None,
        taric_enrichments: list[DeclarationTaricEnrichment],
        completeness_resolution: DeclarationCompletenessResolution | None,
    ) -> None:
        workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
        origin_by_line = {origin.line_id: origin for origin in origin_preferences}
        valuation_by_line = _valuation_line_map(valuation_worksheet)
        taric_by_line = {taric.line_id: taric for taric in taric_enrichments}
        completeness_by_line = {
            line.line_id: line for line in (completeness_resolution.lines if completeness_resolution else [])
        }
        for item in items:
            update_filing_readiness(item)
            line_id = item.line_id or ""
            has_blockers = _has_blocking_reviewer_actions(
                item,
                workbench=workbench_by_line.get(line_id),
                origin=origin_by_line.get(line_id),
                valuation_line=valuation_by_line.get(line_id),
                taric=taric_by_line.get(line_id),
                completeness_line=completeness_by_line.get(line_id),
            )
            item.status = ItemStatus.REQUIRES_INPUT if has_blockers else ItemStatus.SUCCESS


def _completed_handoff_domain_states(
    *,
    workbenches: list[DeclarationClassificationWorkbench],
    origin_preferences: list[DeclarationOriginPreferenceResult],
    valuation_worksheet: DeclarationValuationWorksheet | None,
    taric_enrichments: list[DeclarationTaricEnrichment],
    processed_items: list[ProcessedLineItem],
) -> HandoffDomainStates:
    """Summarize checked state without treating missing enrichment as success."""

    requires_review = any(item.status is not ItemStatus.SUCCESS for item in processed_items)
    duty_checked = any(item.duty_amount is not None or item.duty_rate is not None for item in processed_items)
    return HandoffDomainStates(
        declaration_lines="ready",
        classification=("needs_review" if requires_review else "ready") if workbenches else "not_checked",
        origin=("needs_review" if requires_review else "ready") if origin_preferences else "not_checked",
        valuation=("needs_review" if requires_review else "ready")
        if valuation_worksheet is not None
        else "not_checked",
        taric_ntm=("needs_review" if requires_review else "ready") if taric_enrichments else "not_checked",
        duty=("needs_review" if requires_review else "ready") if duty_checked else "not_checked",
        draft_export="needs_review" if requires_review else "ready",
    )


def _upsert_snapshot_artifacts(
    job: BatchJob,
    *,
    handoff: ApprovedExtractionSnapshotHandoff,
    workbenches: list[DeclarationClassificationWorkbench],
    origin_preferences: list[DeclarationOriginPreferenceResult],
    valuation_worksheet: DeclarationValuationWorksheet | None,
    taric_enrichments: list[DeclarationTaricEnrichment],
    processed_items: list[ProcessedLineItem],
) -> None:
    """Persist one idempotent artifact identity per checked downstream kind."""

    if handoff.line_set_sha256 is None:
        return
    kinds = {DerivedArtifactKind.DECLARATION_LINES, DerivedArtifactKind.READINESS}
    if workbenches:
        kinds.add(DerivedArtifactKind.CLASSIFICATION)
    if origin_preferences:
        kinds.add(DerivedArtifactKind.ORIGIN)
    if valuation_worksheet is not None:
        kinds.add(DerivedArtifactKind.VALUATION)
    if taric_enrichments:
        kinds.add(DerivedArtifactKind.TARIC_NTM)
    if any(item.duty_amount is not None or item.duty_rate is not None for item in processed_items):
        kinds.add(DerivedArtifactKind.DUTY)
    artifacts = {item.artifact_id: item for item in job.derived_snapshot_artifacts}
    for kind in sorted(kinds, key=lambda item: item.value):
        artifact = DerivedArtifact(
            artifact_id=f"{handoff.snapshot_id}:{handoff.line_set_sha256}:{kind.value}",
            kind=kind,
            input_snapshot_id=handoff.snapshot_id,
            input_snapshot_sha256=handoff.snapshot_sha256,
            dependency_sha256=handoff.line_set_sha256,
            algorithm_version=handoff.algorithm_version,
        )
        artifacts[artifact.artifact_id] = artifact
    job.derived_snapshot_artifacts = sorted(
        artifacts.values(),
        key=lambda item: (item.input_snapshot_id, item.kind.value, item.artifact_id),
    )


def _mark_snapshot_artifacts_not_checked(
    job: BatchJob,
    handoff: ApprovedExtractionSnapshotHandoff,
) -> None:
    """Fail closed on rollback or stale approval without reviving candidate data."""

    reason = handoff.issues[0].issue_id if handoff.issues else "approved_handoff.blocked"
    job.derived_snapshot_artifacts = [
        item.model_copy(
            update={"stale": True, "stale_reason": reason},
            deep=True,
        )
        for item in job.derived_snapshot_artifacts
    ]


def _approved_domain_dossiers(
    *,
    job: BatchJob,
    bundle: DocumentBundle,
    lines: list[NormalizedDeclarationLine],
    groups: list[DeclarationLineReviewGroup],
    source_line_ids_in_scope: tuple[str, ...] | None = None,
) -> SnapshotBoundDomainDossiers | None:
    """Build dossiers only when the current immutable packet revision is approved."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or ledger.active_approval is None:
        return None
    snapshot = ledger.current_snapshot
    normalized_scope = set(
        source_line_ids_in_scope if source_line_ids_in_scope is not None else (line.source_line_id for line in lines)
    )
    active_reviewed_row_ids = {row.line_id for row in snapshot.reviewed_rows}
    if job.packet_review_command_log is not None:
        normalized_scope.update(
            command.target_id
            for command in job.packet_review_command_log.commands
            if command.command_type is ReviewCommandType.ADD_GOODS_ROW and command.target_id in active_reviewed_row_ids
        )
    line_mapping: dict[str, list[str]] = {}
    for line in lines:
        line_mapping.setdefault(line.source_line_id, []).append(line.line_id)
    return build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=bundle,
        line_ids=[line.line_id for line in lines],
        group_ids=[group.group_id for group in groups],
        line_id_mapping={
            source_line_id: tuple(sorted(set(target_ids)))
            for source_line_id, target_ids in sorted(line_mapping.items())
        },
        source_line_ids_in_scope=tuple(sorted(normalized_scope)),
    )


def _apply_mfn_fallback_to_duty_treatment(
    item: ProcessedLineItem,
    enrichment: DeclarationTaricEnrichment,
) -> None:
    """Attach product-origin MFN lookup results to an existing treatment result."""

    treatment = item.duty_treatment_result
    if treatment is None or enrichment.mfn_duty_rate is None:
        return
    duty_rate_mfn = Decimal(str(enrichment.mfn_duty_rate))
    updates: dict[str, object] = {"duty_rate_mfn": duty_rate_mfn}
    if treatment.route in {"customs_union", "preferential_agreement"}:
        updates["duty_rate_preferential"] = treatment.duty_rate_preferential or Decimal("0")
        customs_value = _decimal_from_text(item.customs_value)
        if customs_value is not None:
            updates["duty_due_provisional"] = (customs_value * duty_rate_mfn / Decimal("100")).quantize(Decimal("0.01"))
    item.duty_treatment_result = treatment.model_copy(update=updates, deep=True)


def _calculation_component_status(
    enrichment: DeclarationTaricEnrichment,
    *,
    status: TaricReviewComponentState,
    reason: str = "",
) -> TaricReviewComponentStatus:
    """Return a calculation state carrying the TARIC source audit metadata."""

    source = enrichment.component_statuses.duty_expression
    return TaricReviewComponentStatus(
        status=status,
        source=source.source,
        source_version=source.source_version,
        source_retrieved_at=source.source_retrieved_at,
        reason=reason,
    )


def _clear_duty_when_taric_enrichment_skipped(
    items: list[ProcessedLineItem],
    taric_enrichments: list[DeclarationTaricEnrichment],
) -> None:
    """Keep origin/valuation duty from looking selected when TARIC did not run.

    Origin and valuation may still resolve a candidate A.TR/MFN rate; without a
    TARIC enrichment those rates must stay reviewable ``not_checked`` outputs.
    """

    enriched_line_ids = {enrichment.line_id for enrichment in taric_enrichments}
    for item in items:
        if not item.line_id or item.line_id in enriched_line_ids:
            continue
        _mark_item_duty_not_checked(
            item,
            reason=(
                "TARIC/NTM enrichment was not checked because classification "
                "is still pending review."
            ),
        )
        _append_missing(item, "taric_duty")


def _clear_unresolved_worksheet_duty(
    worksheet: DeclarationValuationWorksheet | None,
    items: list[ProcessedLineItem],
) -> None:
    """Keep exported worksheet duty consistent with the final applicability gate."""
    if worksheet is None:
        return
    by_line = {item.line_id: item for item in items}
    incomplete = False
    for line in worksheet.lines:
        item = by_line.get(line.line_id)
        if item is None or item.duty_rate is None:
            incomplete = True
            line.duty = line.duty.model_copy(update={
                "duty_rate": None, "duty_amount": None, "total_landed_cost": None,
                "status": "missing", "note": item.duty_review_reason if item and item.duty_review_reason else "Duty applicability is not checked.",
            })
            if line.declaration_currency_output is not None:
                line.declaration_currency_output = line.declaration_currency_output.model_copy(update={
                    "duty_amount": None, "total_landed_cost": None,
                })
            line.can_approve = False
            if item is not None:
                item.declaration_valuation_worksheet = line.model_copy(deep=True)
    if incomplete:
        worksheet.total_duty_amount_eur = None
        worksheet.total_duty_amount_declaration_currency = None
        worksheet.total_landed_cost_eur = None
        worksheet.total_landed_cost_declaration_currency = None
        worksheet.can_approve = False


def _provisional_candidate_duty_rate(enrichment: DeclarationTaricEnrichment) -> Decimal | None:
    """Return the looked-up TARIC rate for a pre-approval candidate, including 0%."""

    if enrichment.candidate_duty_rate is not None:
        return Decimal(str(enrichment.candidate_duty_rate))
    if enrichment.effective_duty_rate is not None:
        return Decimal(str(enrichment.effective_duty_rate))
    if enrichment.mfn_duty_rate is not None:
        return Decimal(str(enrichment.mfn_duty_rate))
    return None


def _provisional_enrichment_has_candidate_rate(enrichment: DeclarationTaricEnrichment) -> bool:
    """Return whether provisional TARIC lookup produced a reviewable duty rate."""

    return _provisional_candidate_duty_rate(enrichment) is not None


def _store_official_duty_rate_from_enrichment(
    item: ProcessedLineItem,
    enrichment: DeclarationTaricEnrichment,
    *,
    note: str,
) -> bool:
    """Store an official ad valorem % from enrichment, including 0.

    Returns:
        True when a rate is present on the line after this call.
    """

    if item.duty_rate is not None:
        _fill_duty_amount_from_rate(item)
        return True
    duty_rate = enrichment.effective_duty_rate if enrichment.effective_duty_rate is not None else enrichment.mfn_duty_rate
    if duty_rate is None:
        return False
    item.duty_rate = float(duty_rate)
    item.duty_breakdown = _append_sentence(item.duty_breakdown, note)
    _fill_duty_amount_from_rate(item)
    return True


def _apply_candidate_duty_rate_from_enrichment(
    item: ProcessedLineItem,
    enrichment: DeclarationTaricEnrichment,
) -> None:
    """Copy a looked-up candidate rate onto the line when treatment did not set one."""

    duty_rate = _provisional_candidate_duty_rate(enrichment)
    _store_official_duty_rate_from_enrichment(
        item,
        enrichment,
        note=(
            "Provisional TARIC duty rate before classification approval: "
            f"{duty_rate}%."
        ),
    )


def _fill_duty_amount_from_rate(item: ProcessedLineItem) -> None:
    """Compute duty amount when a rate exists and customs value is now available."""

    if item.duty_amount is not None or item.duty_rate is None or item.customs_value is None:
        return
    customs_value = _decimal_from_text(item.customs_value)
    if customs_value is None or customs_value <= 0:
        return
    item.duty_amount = float((customs_value * Decimal(str(item.duty_rate))) / Decimal("100"))


def _demote_provisional_duty_candidate(item: ProcessedLineItem, *, reason: str) -> None:
    """Keep a looked-up candidate rate while blocking filing until classification approval."""

    item.duty_treatment_review_required = True
    _append_missing(item, "classification.approval")
    treatment = item.duty_treatment_result
    if treatment is None:
        return
    item.duty_treatment_result = treatment.model_copy(
        update={
            "status": "requires_review",
            "review_required": True,
            "duty_due_final": None,
            "preference_needs_review": True,
            "required_actions": _dedupe_strings(
                [*treatment.required_actions, "classification_approval"]
            ),
            "notes": _dedupe_strings([*treatment.notes, reason]),
        },
        deep=True,
    )


def _mark_item_duty_not_checked(item: ProcessedLineItem, *, reason: str) -> None:
    """Clear non-final duty outputs while retaining reviewable comparison context."""

    item.duty_rate = None
    item.duty_amount = None
    item.duty_treatment_basis = UNRESOLVED_DUTY_RATE
    item.duty_treatment_review_required = True
    item.duty_measure_source = None
    treatment = item.duty_treatment_result
    if treatment is None:
        return
    item.duty_treatment_result = treatment.model_copy(
        update={
            "status": "requires_review",
            "duty_rate": None,
            "duty_amount": None,
            "duty_due_provisional": None,
            "duty_due_final": None,
            "treatment_basis": UNRESOLVED_DUTY_RATE,
            "measure_source": "",
            "review_required": True,
            "required_actions": _dedupe_strings(
                [*treatment.required_actions, "classification_approval"]
            ),
            "notes": _dedupe_strings([*treatment.notes, reason]),
        },
        deep=True,
    )


def _apply_duty_treatment_resolution(
    item: ProcessedLineItem,
    result: ValuationResult,
    *,
    job: BatchJob,
    bundle: DocumentBundle,
) -> None:
    """Resolve and apply explicit duty-treatment basis to a batch item."""

    treatment = resolve_duty_treatment(
        _duty_treatment_resolver_input(
            item,
            job=job,
            bundle=bundle,
            customs_value=result.customs_value,
            default_duty_rate=(None if item.preference_eligible else result.duty_rate),
            taric_measure_type_id=result.duty_measure_type_id,
            taric_measure_description=result.duty_measure_description,
            taric_measure_regulation_id=result.duty_measure_regulation_id,
            measure_source=_duty_measure_source(result),
        )
    )
    _apply_resolved_duty_treatment(item, treatment)


def _apply_taric_duty_treatment_resolution(
    item: ProcessedLineItem,
    enrichment: DeclarationTaricEnrichment,
    *,
    job: BatchJob,
    bundle: DocumentBundle,
) -> None:
    """Re-resolve duty treatment from the selected official TARIC measure."""

    selected_duty_rate = (
        enrichment.effective_duty_rate
        if enrichment.effective_duty_rate is not None
        else enrichment.mfn_duty_rate
    )
    if selected_duty_rate is None or (
        enrichment.selected_measure_type_id is None
        and not enrichment.selected_measure_description
    ):
        return
    treatment = resolve_duty_treatment(
        _duty_treatment_resolver_input(
            item,
            job=job,
            bundle=bundle,
            customs_value=_decimal_from_text(item.customs_value),
            default_duty_rate=(
                None
                if item.preference_eligible
                else Decimal(str(selected_duty_rate))
            ),
            taric_measure_type_id=enrichment.selected_measure_type_id,
            taric_measure_description=enrichment.selected_measure_description,
            taric_measure_regulation_id=enrichment.selected_measure_regulation_id,
            measure_source=enrichment.measure_source,
        )
    )
    _apply_resolved_duty_treatment(item, treatment)


def _duty_treatment_resolver_input(
    item: ProcessedLineItem,
    *,
    job: BatchJob,
    bundle: DocumentBundle,
    customs_value: Decimal | None,
    default_duty_rate: Decimal | None,
    taric_measure_type_id: int | None,
    taric_measure_description: str | None,
    taric_measure_regulation_id: str | None,
    measure_source: str,
) -> DutyTreatmentResolverInput:
    """Build the common, evidence-backed input for duty-treatment resolution."""

    origin_treatment = item.duty_treatment_result
    return DutyTreatmentResolverInput(
        line_id=item.line_id or str(item.line_number),
        taric_code=item.taric_code or "",
        declaration_date=(job.regulatory_context.effective_date or job.regulatory_effective_date),
        import_member_state=(job.regulatory_context.destination_country or job.target_market or "EU"),
        dispatch_country=_dispatch_country_from_bundle(bundle),
        non_preferential_origin=item.origin_country,
        proof_types=_dedupe_strings(
            [
                *_proof_types_for_duty_treatment(item),
                *_proof_types_from_bundle_for_duty_treatment(bundle),
            ]
        ),
        selected_agreement=item.preference_agreement,
        preference_eligible=item.preference_eligible is True,
        preferential_origin_country=(
            origin_treatment.preferential_origin_country if origin_treatment is not None else None
        ),
        preferential_origin_statement=(
            origin_treatment.preferential_origin_statement
            if origin_treatment is not None
            else item.proof_of_origin
        ),
        preference_claimed=(origin_treatment.preference_claimed if origin_treatment is not None else None),
        preference_available=(
            origin_treatment.preference_available if origin_treatment is not None else item.preference_eligible
        ),
        preference_needs_review=(
            origin_treatment.preference_needs_review if origin_treatment is not None else None
        ),
        customs_value=customs_value,
        default_duty_rate=default_duty_rate,
        taric_measure_type_id=taric_measure_type_id,
        taric_measure_description=taric_measure_description,
        taric_measure_regulation_id=taric_measure_regulation_id,
        measure_source=measure_source,
    )


def _apply_resolved_duty_treatment(
    item: ProcessedLineItem,
    treatment: DutyTreatmentResult,
) -> None:
    """Copy one resolved duty treatment to the persisted line item."""

    item.duty_treatment_result = treatment
    item.duty_treatment_basis = treatment.treatment_basis or None
    item.duty_measure_source = treatment.measure_source or None
    item.duty_evidence_used = list(treatment.evidence_used)
    item.duty_treatment_review_required = treatment.review_required
    item.why_not_preferential = treatment.why_not_preferential

    item.duty_rate = float(treatment.duty_rate) if treatment.duty_rate is not None else None
    item.duty_amount = float(treatment.duty_amount) if treatment.duty_amount is not None else None

    if treatment.treatment_basis:
        item.duty_breakdown = _append_sentence(
            item.duty_breakdown,
            f"Duty treatment basis: {treatment.treatment_basis}.",
        )
    if treatment.why_not_preferential:
        item.duty_breakdown = _append_sentence(
            item.duty_breakdown,
            treatment.why_not_preferential,
        )
    if treatment.review_required:
        _append_missing(item, "duty_treatment_review")
        if treatment.why_not_preferential:
            item.error_message = treatment.why_not_preferential
    else:
        _clear_resolved_duty_treatment_missing(item, treatment.route)


def _dispatch_country_from_bundle(bundle: DocumentBundle) -> str | None:
    countries = bundle.declaration_facts.countries
    candidates = [
        _fact_text(countries.dispatch_country),
        _fact_text(bundle.origin_evidence.dispatch_country),
        _fact_text(bundle.declaration_facts.transport.route_from),
        _fact_text(bundle.transport_evidence.route_from),
        _fact_text(bundle.declaration_facts.incoterms.named_place),
        _incoterm_named_place_from_text(_fact_text(bundle.declaration_facts.incoterms.incoterm)),
        _fact_text(bundle.declaration_facts.incoterms.incoterm),
    ]
    for candidate in candidates:
        country_code = _dispatch_country_code_from_text(candidate)
        if country_code:
            return country_code
    return None


def duty_lookup_context(
    *,
    bundle: DocumentBundle | None = None,
    item: ProcessedLineItem | None = None,
) -> tuple[str | None, list[str]]:
    """Return dispatch country and proof types for TARIC lookup geography.

    Args:
        bundle: Packet document bundle when available.
        item: Processed line whose origin attachments may add proofs.

    Returns:
        Dispatch ISO-2 (or ``None``) and de-duplicated proof labels. A.TR
        without extracted dispatch does not invent a CU partner.
    """

    dispatch_country = _dispatch_country_from_bundle(bundle) if bundle is not None else None
    proofs: list[str] = []
    if bundle is not None:
        proofs.extend(_proof_types_from_bundle_for_duty_treatment(bundle))
    if item is not None:
        proofs.extend(_proof_types_for_duty_treatment(item))
    return dispatch_country, _dedupe_strings(proofs)


def _duty_treatment_country_from_bundle(bundle: DocumentBundle) -> str | None:
    """Return the dispatch country for A.TR customs-union duty lookup."""

    dispatch_country, proof_types = duty_lookup_context(bundle=bundle)
    return customs_union_duty_lookup_country(
        dispatch_country=dispatch_country,
        proof_types=proof_types,
    )


def _dispatch_country_code_from_text(value: str | None) -> str | None:
    """Return an ISO code from dispatch, loading, route, or Incoterm text."""

    if not value:
        return None
    normalized = normalize_country_code(value)
    if normalized:
        return normalized
    text = value.casefold()
    if any(marker in text for marker in ("turkey", "turkiye", "türkiye", "istanbul")):
        return "TR"
    return None


def _proof_types_for_duty_treatment(item: ProcessedLineItem) -> list[str]:
    values: list[str] = []

    def append(value: str | None) -> None:
        if not value:
            return
        text = str(value).strip()
        if text and text not in values:
            values.append(text)
        if _is_atr_evidence_text(text) and "A.TR" not in values:
            values.append("A.TR")

    treatment = item.duty_treatment_result
    if treatment is not None and treatment.route == "customs_union":
        append("A.TR")
    if treatment is not None:
        for value in [*treatment.evidence, *treatment.evidence_used, *treatment.notes]:
            append(value)
    for attachment in item.origin_evidence_attachments:
        append(attachment.proof_type)
        append(attachment.filename)
        append(attachment.source_text_excerpt)
        for line in attachment.summary_lines:
            append(line)
        for warning in attachment.warnings:
            append(warning)
    for value in [*item.origin_evidence, *item.origin_citations, *item.duty_evidence_used]:
        append(value)
    if item.preference_origin_result is not None:
        for value in item.preference_origin_result.missing_evidence:
            append(value)
    return values


def _proof_types_from_bundle_for_duty_treatment(bundle: DocumentBundle) -> list[str]:
    """Return duty-treatment proof types from shipment-level document evidence."""

    values: list[str] = []
    for evidence in _origin_movement_evidence_from_bundle(bundle):
        if evidence.value:
            values.append(evidence.value)
        if evidence.notes:
            values.append(evidence.notes)
        if evidence.document_reference:
            values.append(evidence.document_reference)
    if bundle.origin_evidence.proofs:
        values.extend(
            proof.value
            for proof in bundle.origin_evidence.proofs
            if proof.status == "present" and _is_preferential_origin_proof(proof) and proof.value
        )
    else:
        proof_fact = bundle.origin_evidence.proof_type
        if proof_fact is not None and proof_fact.value:
            values.append(str(proof_fact.value))
    return _dedupe_strings(values)


def _clear_resolved_duty_treatment_missing(
    item: ProcessedLineItem,
    route: str,
) -> None:
    """Remove stale duty-treatment blockers after deterministic resolution."""

    resolved_keys = {
        "duty_treatment_review",
        "duty_rate_override",
        "atr_free_circulation_evidence",
        "manual_treatment_review",
    }
    if route == "customs_union":
        resolved_keys.add("agreement_selection")
    item.missing_information = [
        value for value in item.missing_information if _review_missing_key(value) not in resolved_keys
    ]


def _review_missing_key(value: object) -> str:
    """Normalize a missing-information value for stale-blocker filtering."""

    return (
        re.sub(r"\s+", " ", str(value or "").replace("_", " ").replace("-", " ")).strip().casefold().replace(" ", "_")
    )


def _is_atr_evidence_text(value: str) -> bool:
    """Return whether reviewer evidence text identifies an A.TR document."""

    return bool(_ATR_EVIDENCE_RE.search(value))


def _duty_review_action_resolved_by_treatment(
    item: ProcessedLineItem,
    action: object,
) -> bool:
    """Return whether a valuation duty blocker is stale after duty treatment."""

    if item.duty_rate is None:
        return False
    field_path = str(getattr(action, "field_path", "") or "").strip()
    if field_path in _RESOLVED_DUTY_REVIEW_FIELDS:
        return True
    action_text = " ".join(
        str(getattr(action, field, "") or "") for field in ("action_id", "label", "reason")
    ).casefold()
    return "duty" in action_text and ("rate" in action_text or "amount" in action_text or "landed cost" in action_text)


def _duty_measure_source(result: ValuationResult) -> str:
    if result.duty_measure_regulation_id:
        parts = [
            value
            for value in (
                result.duty_measure_description,
                result.duty_measure_regulation_id,
            )
            if value
        ]
        return "TARIC " + " / ".join(parts)
    for value in (
        result.taric_version,
        result.model_provider,
        result.valuation_method,
    ):
        if value:
            return str(value)
    return "valuation_result"


def _append_sentence(existing: str | None, sentence: str) -> str:
    if not existing:
        return sentence
    if sentence in existing:
        return existing
    separator = "\n" if "\n" in existing else " "
    return f"{existing.rstrip()}{separator}{sentence}"


def _declaration_evidence_ids(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    return [record.evidence_id for record in lineage]


def _declaration_source_types(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    return [record.source_type for record in lineage]


def _declaration_lineage_json(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    return [record.model_dump_json(by_alias=False, exclude_none=True) for record in lineage]


def _publish_normalized_line_progress(
    job: BatchJob,
    lines: list[NormalizedDeclarationLine],
) -> None:
    """Expose normalized document-bundle lines before slow decision work starts."""

    job.normalized_declaration_lines = lines
    job.declaration_line_groups = []
    job.total_items = len(lines)
    job.processed_items = 0
    job.items = [
        _pending_processed_item_from_declaration(line, line_number=index, job=job)
        for index, line in enumerate(lines, 1)
    ]


def _invoice_date_from_bundle(bundle: DocumentBundle) -> date | None:
    facts = getattr(bundle, "declaration_facts", None)
    invoice = getattr(facts, "invoice", None)
    fact = getattr(invoice, "invoice_date", None)
    raw_value = getattr(fact, "value", None)
    if isinstance(raw_value, date):
        return raw_value
    if isinstance(raw_value, dict):
        parsed = raw_value.get("parsed_date")
        if parsed:
            try:
                return date.fromisoformat(str(parsed))
            except ValueError:
                return None
        raw_value = raw_value.get("raw_date")
    if raw_value is None:
        return None
    parsed_date = parse_trade_document_date(str(raw_value))
    return parsed_date.parsed_date if parsed_date.is_reliable else None


def _lines_with_selected_classification(
    lines: list[NormalizedDeclarationLine],
    workbenches: list[DeclarationClassificationWorkbench],
) -> list[NormalizedDeclarationLine]:
    workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
    updated_lines: list[NormalizedDeclarationLine] = []
    for line in lines:
        workbench = workbench_by_line[line.line_id]
        selected = _selected_workbench_candidate(workbench)
        selected_code = _workbench_classification_code(workbench, line)
        updated_lines.append(
            line.model_copy(
                update={"hs_code": selected_code or None},
                deep=True,
            )
        )
    validate_classification_line_propagation(lines, updated_lines)
    return updated_lines


def _selected_workbench_candidate(
    workbench: DeclarationClassificationWorkbench,
) -> DeclarationClassificationCandidate | None:
    decision_code = _digits(workbench.decision.selected_taric_code or "")
    if decision_code:
        for candidate in workbench.candidates:
            if _digits(candidate.taric_code) == decision_code:
                return candidate
    for candidate in workbench.candidates:
        if candidate.selected:
            return candidate
    return workbench.candidates[0] if workbench.candidates else None


def _is_generic_taric_placeholder(code: str) -> bool:
    return len(code) == 10 and code[6:] == "0000"


def _line_classification_code(
    selected: DeclarationClassificationCandidate | None,
    line: NormalizedDeclarationLine,
) -> str:
    selected_digits = _digits(selected.taric_code) if selected is not None else ""
    source_digits = _digits(classification_eligible_line_hs_code(line) or "")
    if len(selected_digits) == 10:
        if _is_generic_taric_placeholder(selected_digits) and source_digits:
            return source_digits
        return selected_digits
    if source_digits:
        return source_digits
    return ""


def _workbench_classification_code(
    workbench: DeclarationClassificationWorkbench, line: NormalizedDeclarationLine,
) -> str:
    """Prevent an unverified source/parent from replacing a verified leaf."""
    selected = _selected_workbench_candidate(workbench)
    comparison = workbench.candidate_comparison.evidence_comparison
    if comparison is not None:
        verified = {candidate.code for candidate in comparison.official_candidates if candidate.declarable is True}
        if selected is not None and selected.selected and selected.taric_code in verified:
            return selected.taric_code
        return ""
    return _line_classification_code(selected, line)


def _origin_context_from_line(
    line: NormalizedDeclarationLine,
    *,
    job: BatchJob,
    bundle: DocumentBundle,
) -> DeclarationOriginLineContext:
    facts = getattr(bundle, "declaration_facts", None)
    countries = getattr(facts, "countries", None)
    transport = getattr(facts, "transport", None)
    source_country = line.origin_country or _fact_text(getattr(countries, "origin_country", None))
    destination_market = (
        job.target_market
        or _fact_text(getattr(countries, "destination_country", None))
        or ("EU" if job.trade_direction in {None, "import"} else None)
    )
    direct_transport_fact = _fact_text(getattr(transport, "direct_transport", None))
    direct_transport_evidence = [
        value
        for value in (
            direct_transport_fact,
            *(job.supporting_context.direct_transport_evidence if job.supporting_context else []),
        )
        if value
    ]
    direct_transport = None
    if direct_transport_fact or (job.supporting_context and job.supporting_context.direct_transport_hint is True):
        direct_transport = True
    proof_evidence = _origin_proof_evidence_from_bundle(bundle)
    movement_evidence = _origin_movement_evidence_from_bundle(bundle)
    first_proof = next(
        (proof for proof in proof_evidence if _is_preferential_origin_proof(proof)),
        None,
    )
    return DeclarationOriginLineContext(
        line_id=line.line_id,
        taric_code=_digits(line.hs_code or ""),
        description=line.description,
        source_country=source_country,
        destination_market=destination_market,
        agreement_slug=job.trade_agreement,
        product_value=_decimal_from_text(line.value),
        value_basis="exw",
        total_weight_kg=_decimal_from_text(line.net_mass),
        direct_transport=direct_transport,
        direct_transport_evidence=direct_transport_evidence,
        proof_available=(True if first_proof is not None and first_proof.status == "present" else None),
        proof_type=first_proof.value if first_proof is not None else None,
        proof_citation=first_proof.document_reference if first_proof is not None else None,
        proof_evidence=proof_evidence,
        movement_evidence=movement_evidence,
    )


def _taric_destination_country(job: BatchJob, bundle: DocumentBundle) -> str | None:
    """Return the explicit import destination used for TARIC context."""

    destination_fact = _fact_text(bundle.declaration_facts.countries.destination_country)
    for candidate in (job.target_market, destination_fact):
        normalized = normalize_country_code(candidate or "")
        if normalized:
            return normalized
    return None


def resolved_job_regulatory_context(job: BatchJob) -> TaricRegulatoryContext:
    """Return the persisted legal context with the existing legacy date fallback.

    The decision pipeline resolves and persists the complete context during its
    normal run. Draft refresh reuses this small shared portion so a legacy job
    with only ``regulatory_effective_date`` does not substitute an invoice date
    or a newly generated current date.
    """

    base = job.regulatory_context
    if base.effective_date is not None or job.regulatory_effective_date is None:
        return base
    return base.model_copy(
        update={"effective_date": job.regulatory_effective_date},
        deep=True,
    )


def _resolve_job_regulatory_context(
    job: BatchJob,
    bundle: DocumentBundle,
    *,
    lines: list[NormalizedDeclarationLine],
) -> TaricRegulatoryContext:
    """Resolve one persisted context without substituting the invoice date.

    Explicit UI values win. Verified packet facts may fill country fields, while
    legacy job fields remain compatibility inputs for existing stored jobs.
    """

    base = resolved_job_regulatory_context(job)
    derived_origins = {
        country
        for value in (
            *(line.origin_country for line in lines),
            _fact_text(bundle.declaration_facts.countries.origin_country),
        )
        if (country := normalize_country_code(value or ""))
    }
    derived_origin = next(iter(derived_origins)) if len(derived_origins) == 1 else None
    return base.model_copy(
        update={
            "effective_date": base.effective_date,
            "origin_country": base.origin_country or derived_origin,
            "destination_country": (base.destination_country or _taric_destination_country(job, bundle)),
            "customs_procedure": base.customs_procedure or job.customs_procedure,
            "preference": (base.preference or job.preference_claim or job.trade_agreement),
        },
        deep=True,
    )


def _taric_lines_with_reviewed_origins(
    lines: list[NormalizedDeclarationLine],
    items: list[ProcessedLineItem],
    regulatory_context: TaricRegulatoryContext,
) -> list[NormalizedDeclarationLine]:
    """Bind reviewed item origins to TARIC-only line copies and block conflicts."""

    item_by_line = {item.line_id: item for item in items if item.line_id}
    bound_lines: list[NormalizedDeclarationLine] = []
    for line in lines:
        item = item_by_line.get(line.line_id)
        line_origin = _normalized_origin_country(line.origin_country)
        item_origin = _normalized_origin_country(item.origin_country) if item else None
        context_origin = _normalized_origin_country(regulatory_context.origin_country)
        origins = {value for value in (line_origin, item_origin, context_origin) if value}
        if item is not None and item.origin_review_required:
            _append_missing(item, "regulatory_context.origin_country")
            bound_origin = None
        elif len(origins) > 1:
            if item is not None:
                _append_missing(item, "regulatory_context.origin_country_conflict")
            bound_origin = None
        else:
            bound_origin = item_origin or line_origin or context_origin
        bound_lines.append(line.model_copy(update={"origin_country": bound_origin}, deep=True))
    return bound_lines


def _origin_proof_evidence_from_bundle(bundle: DocumentBundle) -> list[OriginEvidence]:
    """Return product-origin proof evidence from a document bundle."""

    if bundle.origin_evidence.proofs:
        return [
            proof.model_copy(deep=True)
            for proof in bundle.origin_evidence.proofs
            if proof.evidence_type
            in {
                "eur1",
                "eur_med",
                "form_a",
                "statement_on_origin",
                "origin_declaration",
                "statement_on_invoice",
                "importer_knowledge",
                "rex",
                "exporter_authorization",
            }
        ]

    proofs: list[OriginEvidence] = []
    proof_fact = bundle.origin_evidence.proof_type
    if proof_fact is not None and not _is_atr_proof_value(str(proof_fact.value)):
        proof_type = _canonical_proof_type_from_fact(bundle, proof_fact)
        proofs.append(
            OriginEvidence(
                evidence_type=_proof_evidence_type(proof_type),
                status="needs_review" if proof_fact.requires_confirmation else "present",
                value=proof_type,
                country=_fact_text(bundle.declaration_facts.countries.origin_country),
                document_reference=_document_reference_from_fact(proof_fact),
                citation=_citation_from_fact(proof_fact, source_type="origin_proof"),
                notes=proof_fact.notes or "Proof of origin detected in supporting documents.",
            )
        )
        return proofs

    for record in bundle.documents:
        record_proof_type = _proof_type_from_document_record(record)
        if record_proof_type is None:
            continue
        proofs.append(
            OriginEvidence(
                evidence_type=_proof_evidence_type(record_proof_type),
                status="needs_review",
                value=record_proof_type,
                country=_fact_text(bundle.declaration_facts.countries.origin_country),
                document_reference=_document_reference_from_record(record, "origin.proof_type"),
                citation=_citation_from_document_record(
                    record,
                    source_type="origin_proof",
                    title="Certificate of origin",
                    field_path="origin.proof_type",
                ),
                notes="Certificate of origin document attached; reviewer validation required before filing.",
            )
        )
    return proofs


def _is_preferential_origin_proof(evidence: OriginEvidence) -> bool:
    """Return whether evidence is proof wording rather than authorization alone."""

    return evidence.evidence_type in {
        "eur1",
        "eur_med",
        "form_a",
        "statement_on_origin",
        "origin_declaration",
        "statement_on_invoice",
        "importer_knowledge",
    }


def _origin_movement_evidence_from_bundle(bundle: DocumentBundle) -> list[OriginEvidence]:
    """Return A.TR movement/free-circulation evidence from a document bundle."""

    movement: list[OriginEvidence] = []
    proof_fact = bundle.origin_evidence.proof_type
    if proof_fact is not None and _is_atr_proof_value(str(proof_fact.value)):
        movement.append(
            OriginEvidence(
                evidence_type="atr",
                status="needs_review" if proof_fact.requires_confirmation else "present",
                value="A.TR",
                document_reference=_document_reference_from_fact(proof_fact),
                citation=_citation_from_fact(proof_fact, source_type="origin_movement"),
                notes="A.TR movement/free-circulation evidence; not product-origin proof.",
            )
        )

    seen_references = {item.document_reference for item in movement if item.document_reference}
    for record in bundle.documents:
        if record.document_type is not DocumentType.ATR_MOVEMENT_CERTIFICATE and not _document_record_has_atr_evidence(
            record
        ):
            continue
        reference = _document_reference_from_record(record, "origin.movement_certificate_type")
        if reference in seen_references:
            continue
        movement.append(
            OriginEvidence(
                evidence_type="atr",
                status="needs_review",
                value="A.TR",
                document_reference=reference,
                citation=_citation_from_document_record(
                    record,
                    source_type="origin_movement",
                    title="A.TR movement certificate",
                    field_path="origin.movement_certificate_type",
                ),
                notes=record.legal_function or "A.TR movement/free-circulation evidence; not product-origin proof.",
            )
        )
        seen_references.add(reference)
    return movement


def _document_record_has_atr_evidence(record: DocumentRecord) -> bool:
    """Return whether a document record carries A.TR movement evidence text."""

    values: list[str] = [
        record.filename,
        record.title,
        record.legal_function,
        record.matched_alias or "",
        record.page_source_summary,
    ]
    values.extend(str(warning) for warning in record.warnings)
    for fact in record.facts:
        values.extend(str(getattr(fact, field, "") or "") for field in ("key", "value", "label", "notes"))
        values.extend(
            str(getattr(provenance, field, "") or "")
            for provenance in getattr(fact, "provenance", [])
            for field in ("field_path", "excerpt", "source_document")
        )
    for provenance in record.provenance:
        values.extend(
            str(getattr(provenance, field, "") or "") for field in ("field_path", "excerpt", "source_document")
        )
    return any(_is_atr_evidence_text(value) for value in values if value)


def _proof_type_from_document_record(record: DocumentRecord) -> str | None:
    """Return canonical product-origin proof type for a document record."""

    if record.document_type is DocumentType.CERTIFICATE_OF_ORIGIN:
        return "certificate_of_origin"
    if record.document_type is DocumentType.PROOF_OF_ORIGIN:
        return "proof_of_origin"
    return None


def _canonical_proof_type_from_fact(bundle: DocumentBundle, fact: EvidenceFact) -> str:
    """Return canonical proof type for a fact when its source document is typed."""

    if fact.provenance:
        source_document = fact.provenance[0].source_document
        for record in bundle.documents:
            if record.filename != source_document:
                continue
            proof_type = _proof_type_from_document_record(record)
            if proof_type is not None:
                return proof_type
    return str(fact.value)


def _proof_evidence_type(proof_type: str) -> str:
    """Return a valid OriginEvidence evidence_type for a proof value."""

    normalized = re.sub(r"[^a-z0-9]+", "_", proof_type.strip().lower()).strip("_")
    if normalized in {"eur_1", "eur1"}:
        return "eur1"
    if normalized in {"eur_med", "eurmed"}:
        return "eur_med"
    if normalized == "rex":
        return "rex"
    if normalized in {"statement_on_origin", "origin_statement"}:
        return "statement_on_origin"
    if normalized in {"origin_declaration", "declaration_of_origin"}:
        return "origin_declaration"
    if normalized == "form_a":
        return "form_a"
    if normalized == "supplier_declaration":
        return "supplier_declaration"
    if normalized == "long_term_supplier_declaration":
        return "long_term_supplier_declaration"
    return "other"


def _is_atr_proof_value(value: str) -> bool:
    """Return whether a proof-looking value is actually A.TR movement evidence."""

    return re.sub(r"[^a-z0-9]", "", value.lower()) == "atr"


def _document_reference_from_fact(fact: EvidenceFact) -> str | None:
    """Return filename/page/field reference for an evidence fact."""

    if not fact.provenance:
        return None
    provenance = fact.provenance[0]
    return _document_reference(
        provenance.source_document,
        page_number=provenance.page_number,
        field_path=provenance.field_path or fact.key,
    )


def _document_reference_from_record(record: DocumentRecord, field_path: str) -> str:
    """Return filename/page/field reference for a document record."""

    page_number = record.page_range[0] if record.page_range else None
    return _document_reference(record.filename, page_number=page_number, field_path=field_path)


def _document_reference(
    filename: str,
    *,
    page_number: int | None,
    field_path: str,
) -> str:
    """Return a compact reviewer-facing document anchor."""

    page_suffix = f"#pages={page_number}" if page_number is not None else ""
    field_suffix = f" field={field_path}" if field_path else ""
    return f"{filename}{page_suffix}{field_suffix}".strip()


def _citation_from_fact(fact: EvidenceFact, *, source_type: str) -> Citation | None:
    """Return a citation for an extracted evidence fact."""

    if not fact.provenance:
        return None
    provenance = fact.provenance[0]
    return Citation(
        source_type=source_type,
        title=fact.label or fact.key,
        citation=_document_reference_from_fact(fact) or provenance.source_document,
        excerpt=provenance.excerpt,
        confidence=provenance.confidence,
        legal_weight="document_evidence",
    )


def _citation_from_document_record(
    record: DocumentRecord,
    *,
    source_type: str,
    title: str,
    field_path: str,
) -> Citation:
    """Return a citation for a typed supporting document."""

    provenance = record.provenance[0] if record.provenance else None
    excerpt = provenance.excerpt if provenance is not None else record.title
    confidence = provenance.confidence if provenance is not None else record.confidence
    return Citation(
        source_type=source_type,
        title=title,
        citation=_document_reference_from_record(record, field_path),
        excerpt=excerpt,
        confidence=confidence,
        legal_weight="document_evidence",
    )


def _packet_origin_default(bundle: DocumentBundle) -> str | None:
    """Return the reviewed packet origin only as a fallback for line items."""

    facts = getattr(bundle, "declaration_facts", None)
    countries = getattr(facts, "countries", None)
    fact = getattr(countries, "origin_country", None)
    return _normalized_origin_country(getattr(fact, "value", None))


def _prior_origin_item_for_line(
    line: NormalizedDeclarationLine,
    prior_items: list[ProcessedLineItem] | tuple[ProcessedLineItem, ...],
) -> ProcessedLineItem | None:
    """Find one prior item by stable source identity before a pipeline refresh."""

    source_matches = [
        item
        for item in prior_items
        if item.source_line_id and item.source_line_id == line.source_line_id
    ]
    if len(source_matches) == 1:
        return source_matches[0]
    line_matches = [
        item for item in prior_items if item.line_id and item.line_id == line.line_id
    ]
    return line_matches[0] if len(line_matches) == 1 else None


def _apply_prior_line_origin_precedence(
    lines: list[NormalizedDeclarationLine],
    *,
    prior_items: list[ProcessedLineItem] | tuple[ProcessedLineItem, ...],
    packet_default: str | None,
) -> list[NormalizedDeclarationLine]:
    """Overlay persisted explicit/inherited origin choices before domain inputs.

    Source-backed rows deliberately remain unchanged.  Only a recorded explicit
    choice (including explicit unknown) or an item already marked as inheriting
    a packet default can alter the input line on a refresh.
    """

    projected: list[NormalizedDeclarationLine] = []
    for line in lines:
        prior = _prior_origin_item_for_line(line, prior_items)
        if prior is None:
            projected.append(line)
            continue
        explicit = (
            latest_explicit_origin_override(prior) is not None
            or prior.origin_country_source == "explicit"
        )
        inherited = prior.origin_country_source == "packet_default"
        if not explicit and not inherited:
            projected.append(line)
            continue
        resolved = effective_origin(prior, packet_default=packet_default)
        projected.append(
            line.model_copy(update={"origin_country": resolved.country}, deep=True)
        )
    return projected


def _line_origin_source(
    job: BatchJob,
    line: NormalizedDeclarationLine,
    packet_default: str | None,
    source_origin_line_ids: frozenset[str] | None,
) -> OriginCountrySource:
    """Distinguish eligible row evidence from a packet-normalized country."""

    if source_origin_line_ids is not None:
        return "source" if line.source_line_id in source_origin_line_ids else "packet_default"
    bundle = job.document_bundle
    ledger = job.packet_snapshot_ledger
    if bundle is not None and ledger is not None and ledger.snapshots:
        bundle = project_reviewed_packet_with_outcomes(bundle, ledger.current_snapshot).effective_bundle
    source = next(
        (row for row in bundle.declaration_facts.goods.lines if row.line_id == line.source_line_id),
        None,
    ) if bundle is not None else None
    if source is not None and source.origin_country is not None:
        return "source"
    return "packet_default" if line.origin_country == packet_default else "source"


def _processed_item_from_declaration(
    line: NormalizedDeclarationLine,
    *,
    workbench: DeclarationClassificationWorkbench,
    origin: DeclarationOriginPreferenceResult | None,
    line_number: int,
    job: BatchJob,
    prior_item: ProcessedLineItem | None = None,
    packet_default: str | None = None,
    source_origin_line_ids: frozenset[str] | None = None,
) -> ProcessedLineItem:
    selected = _selected_workbench_candidate(workbench)
    reviewer_candidate_code = _digits(selected.taric_code) if selected is not None else ""
    selected_code = _workbench_classification_code(workbench, line)
    display_candidate = next(
        (candidate for candidate in workbench.candidates if _digits(candidate.taric_code) == selected_code),
        selected,
    )
    prior_resolution = (
        effective_origin(prior_item, packet_default=packet_default)
        if prior_item is not None
        else None
    )
    item = ProcessedLineItem(
        line_number=line_number,
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        source_identity_sha256=_source_identity_sha256(line),
        description=line.description,
        extraction_confidence=line.confidence,
        source_provenance=[reference.to_provenance() for reference in line.document_references],
        invoice_value=_float_or_none(_decimal_from_text(line.value)),
        currency=line.currency,
        quantity=line.quantity,
        unit=line.unit,
        package_count=line.package_count,
        net_mass=line.net_mass,
        gross_mass=line.gross_mass,
        taric_code=_digits(line.hs_code or "") or None,
        incoterm=_display_incoterm(job),
        origin_country=line.origin_country,
        origin_country_source=(
            prior_resolution.source if prior_resolution is not None and prior_resolution.is_explicit
            else _line_origin_source(job, line, packet_default, source_origin_line_ids)
        ),
        origin_override_records=(
            list(prior_item.origin_override_records) if prior_item is not None else []
        ),
        missing_information=[warning.field_key for warning in line.missing_source_warnings],
        manual_signoff_required=any(control.blocking for control in line.controls),
        declaration_evidence_ids=_declaration_evidence_ids(job.declaration_evidence_lineage),
        declaration_source_types=_declaration_source_types(job.declaration_evidence_lineage),
        declaration_lineage_json=_declaration_lineage_json(job.declaration_evidence_lineage),
    )
    item.taric_code = selected_code or None
    item.taric_description = display_candidate.description if display_candidate is not None else ""
    item.classification_reasoning = workbench.gir_reasoning
    item.confidence_reasoning = workbench.confidence_reasoning
    item.missing_classification_attributes = list(workbench.missing_classification_attributes)
    item.classification_failure_code = workbench.classification_failure_code
    item.classification_confidence = workbench.confidence
    item.legal_notes = list(workbench.legal_notes)
    item.alternatives = [
        Alternative(
            code=candidate.taric_code,
            description=candidate.description,
            reason_rejected=candidate.reasoning,
        )
        for candidate in workbench.candidates
        if _digits(candidate.taric_code) != reviewer_candidate_code
    ]
    item.classification_candidate_confirmed = (
        workbench.decision.status is DeclarationClassificationDecisionStatus.APPROVED
    )
    item.reviewer_candidate_code = reviewer_candidate_code or selected_code or None
    item.reviewer_candidate_description = selected.description if selected is not None else None
    item.reviewer_candidate_reasoning = selected.reasoning if selected is not None else None
    if workbench.clarification_required and workbench.clarification_question:
        item.clarification_needed = workbench.clarification_question
    for action in workbench.review_actions:
        if action.blocking:
            _append_missing(item, action.action_id)
    if origin is not None:
        _apply_declaration_origin_to_item(item, origin)
    return item


def _pending_processed_item_from_declaration(
    line: NormalizedDeclarationLine,
    *,
    line_number: int,
    job: BatchJob,
) -> ProcessedLineItem:
    """Build a stable pending UI row while the hardened pipeline is still running."""

    source_origin = line.origin_country
    packet_default = _pending_origin_country_from_job(job)
    origin = source_origin or packet_default

    return ProcessedLineItem(
        line_number=line_number,
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        source_identity_sha256=_source_identity_sha256(line),
        description=line.description,
        extraction_confidence=line.confidence,
        source_provenance=[reference.to_provenance() for reference in line.document_references],
        invoice_value=_float_or_none(_decimal_from_text(line.value)),
        currency=line.currency,
        quantity=line.quantity,
        unit=line.unit,
        package_count=line.package_count,
        net_mass=line.net_mass,
        gross_mass=line.gross_mass,
        incoterm=_display_incoterm(job),
        origin_country=origin,
        origin_country_source=("source" if source_origin else "packet_default"),
        missing_information=[warning.field_key for warning in line.missing_source_warnings],
        manual_signoff_required=any(control.blocking for control in line.controls),
        declaration_evidence_ids=_declaration_evidence_ids(job.declaration_evidence_lineage),
        declaration_source_types=_declaration_source_types(job.declaration_evidence_lineage),
        declaration_lineage_json=_declaration_lineage_json(job.declaration_evidence_lineage),
        status=ItemStatus.PENDING,
        classification_reasoning=("Document-bundle decision pipeline is processing this normalized declaration line."),
    )


def _pending_origin_country_from_job(job: BatchJob) -> str | None:
    """Return reviewer-visible packet origin without treating it as approved."""

    bundle = job.document_bundle
    if bundle is None:
        return None
    facts = getattr(bundle, "declaration_facts", None)
    country = getattr(facts, "countries", None)
    fact = getattr(country, "origin_country", None)
    raw_value = getattr(fact, "value", None)
    if not raw_value:
        return None
    text = str(raw_value)
    normalized = normalize_country_code(text)
    if normalized is not None:
        return normalized
    parenthetical = re.search(r"\(([^)]+)\)", text)
    if parenthetical is not None:
        return normalize_country_code(parenthetical.group(1))
    return None


def _source_identity_sha256(line: NormalizedDeclarationLine) -> str:
    """Bind a processed row to its extracted content and document anchors."""

    payload = line.model_dump(mode="json", exclude={"line_id"})
    classification_evidence = payload.get("classification_evidence")
    if isinstance(classification_evidence, dict):
        classification_evidence.pop("line_id", None)
    payload["description"] = " ".join(line.description.split())
    payload = _canonical_source_identity_value(payload)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _canonical_source_identity_value(value: object) -> object:
    """Canonicalize unordered normalized-line evidence for stable hashing."""

    if isinstance(value, dict):
        return {str(key): _canonical_source_identity_value(item) for key, item in sorted(value.items())}
    if isinstance(value, list | tuple):
        items = [_canonical_source_identity_value(item) for item in value]
        return sorted(
            items,
            key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
        )
    return value


def _apply_declaration_origin_to_item(
    item: ProcessedLineItem,
    origin: DeclarationOriginPreferenceResult,
) -> None:
    item.country_of_origin_result = origin.country_of_origin_result
    item.duty_treatment_result = origin.duty_treatment_result
    item.preference_origin_result = origin.preference_origin_result
    item.preference_eligible = origin.preference_eligible
    item.preference_agreement = origin.agreement_name or origin.agreement_slug
    item.origin_rule = origin.selected_rule.rule_text if origin.selected_rule else None
    item.origin_reasoning = origin.explanation or origin.summary
    item.origin_recommendation = origin.batch_recommendation
    item.origin_recommendation_review_reasons = [
        action.reason for action in origin.review_actions
        if action.category == "recommendation_conflict"
    ]
    item.origin_flow_status = origin.status.value
    item.proof_of_origin = origin.proof_type or item.proof_of_origin
    item.origin_evidence = _origin_display_evidence(origin)
    origin_country_review_required = _apply_origin_country_mapping(item, origin)
    item.origin_citations = _origin_display_citations(origin)
    _apply_origin_proof_attachments(item, origin)
    for missing in [*origin.required_evidence, *origin.missing_evidence]:
        _append_missing(item, missing)
    # Preference setup questions do not invalidate an evidenced product country.
    item.origin_review_required = origin_country_review_required or bool(item.origin_recommendation_review_reasons)
    item.requires_proof_review = "proof_or_licence_present" in origin.required_evidence
    if origin.country_of_origin_result is not None:
        item.origin_confidence = origin.country_of_origin_result.confidence
    elif origin.finality == "final":
        item.origin_confidence = ConfidenceLevel.HIGH
    elif origin.required_evidence or origin.blocking_reasons:
        item.origin_confidence = ConfidenceLevel.LOW
    else:
        item.origin_confidence = ConfidenceLevel.MEDIUM


def _origin_display_evidence(origin: DeclarationOriginPreferenceResult) -> list[str]:
    """Return reviewer-facing Origin evidence from separated result states."""

    values: list[str] = []
    values.extend(value for value in (origin.summary, origin.explanation) if value)
    if origin.country_of_origin_result is not None:
        values.extend(origin.country_of_origin_result.evidence)
        values.extend(origin.country_of_origin_result.conflicts)
    if origin.duty_treatment_result is not None:
        values.extend(origin.duty_treatment_result.evidence)
        values.extend(origin.duty_treatment_result.notes)
    return _dedupe_strings(values)


def _origin_display_citations(origin: DeclarationOriginPreferenceResult) -> list[str]:
    """Return Origin citations including document-derived country evidence."""

    values = [citation.citation for citation in origin.treaty_citations if citation.citation]
    if origin.country_of_origin_result is not None:
        values.extend(origin.country_of_origin_result.citations)
    if origin.duty_treatment_result is not None:
        values.extend(_document_like_values(origin.duty_treatment_result.evidence))
    return _dedupe_strings(values)


def _apply_origin_proof_attachments(
    item: ProcessedLineItem,
    origin: DeclarationOriginPreferenceResult,
) -> None:
    """Populate digital proof metadata from document-bundle origin results."""

    country_result = origin.country_of_origin_result
    if country_result is not None:
        proof_type = origin.proof_type or item.proof_of_origin
        proof_citations = _document_like_values(country_result.citations)
        if proof_type or proof_citations:
            summary_lines = _dedupe_strings(country_result.evidence)
            for index, citation in enumerate(
                proof_citations or country_result.citations or [],
                start=1,
            ):
                filename = _filename_from_document_reference(citation)
                if not filename:
                    continue
                if any(attachment.filename == filename for attachment in item.origin_evidence_attachments):
                    continue
                digest = hashlib.sha256(
                    f"{origin.line_id}|{filename}|{citation}|{proof_type or ''}".encode()
                ).hexdigest()
                item.origin_evidence_attachments.append(
                    OriginEvidenceAttachment(
                        attachment_id=f"document-origin-proof-{origin.line_id}-{index}",
                        filename=filename,
                        sha256=digest,
                        mime_type="application/octet-stream",
                        size_bytes=0,
                        extraction_status="extracted"
                        if country_result.country_code or proof_type
                        else "no_structured_facts",
                        extracted_origin_country=country_result.country_code,
                        proof_type=proof_type,
                        summary_lines=summary_lines,
                        source_text_excerpt="; ".join(summary_lines)[:2000],
                        applied_to_row_indices=[max(item.line_number - 1, 0)],
                    )
                )

    treatment = origin.duty_treatment_result
    if treatment is None or treatment.route != "customs_union":
        return
    movement_citations = _document_like_values(treatment.evidence)
    movement_summary = _dedupe_strings(
        [
            *treatment.evidence,
            *treatment.evidence_used,
            *treatment.notes,
            "A.TR movement/free-circulation evidence; not product-origin proof.",
        ]
    )
    for index, citation in enumerate(movement_citations or treatment.evidence, start=1):
        filename = _filename_from_document_reference(citation)
        if not filename:
            continue
        if any(attachment.filename == filename for attachment in item.origin_evidence_attachments):
            continue
        digest = hashlib.sha256(f"{origin.line_id}|{filename}|{citation}|A.TR".encode()).hexdigest()
        item.origin_evidence_attachments.append(
            OriginEvidenceAttachment(
                attachment_id=f"document-origin-movement-{origin.line_id}-{index}",
                filename=filename,
                sha256=digest,
                mime_type="application/octet-stream",
                size_bytes=0,
                extraction_status="extracted",
                extracted_origin_country=None,
                proof_type="A.TR",
                summary_lines=movement_summary,
                source_text_excerpt="; ".join(movement_summary)[:2000],
                applied_to_row_indices=[max(item.line_number - 1, 0)],
            )
        )


def _document_like_values(values: list[str]) -> list[str]:
    """Return citation-like strings that contain a source filename."""

    return [value for value in values if _filename_from_document_reference(value) is not None]


def _filename_from_document_reference(value: str) -> str | None:
    """Return a source filename from a document reference string."""

    cleaned = value.strip()
    if not cleaned:
        return None
    token = cleaned.split("#", 1)[0].split(" field=", 1)[0].strip()
    if not token or "." not in token:
        return None
    return token


def _dedupe_strings(values: list[str]) -> list[str]:
    """Return non-empty strings once, preserving source order."""

    deduped: list[str] = []
    for value in values:
        cleaned = str(value or "").strip()
        if cleaned and cleaned not in deduped:
            deduped.append(cleaned)
    return deduped


def _apply_origin_country_mapping(
    item: ProcessedLineItem,
    origin: DeclarationOriginPreferenceResult,
) -> bool:
    """Normalize and repair the final item origin country.

    Args:
        item: Processed line item being assembled for the UI/export surface.
        origin: Deterministic origin result for the same declaration line.

    Returns:
        True when missing or invalid origin country still requires review.
    """

    explicit_origin = effective_origin(item)
    if explicit_origin.is_explicit:
        item.origin_country = explicit_origin.country
        item.origin_country_source = "explicit"
        if explicit_origin.country is not None:
            return False
        _append_missing(item, "source_country")
        _append_origin_evidence(
            item,
            "Origin country was explicitly marked unknown by the reviewer.",
        )
        return True

    existing_value = item.origin_country
    existing_normalized = _normalized_origin_country(existing_value)
    source_value = origin.source_country
    source_normalized = _normalized_origin_country(source_value)
    if source_normalized and (
        existing_normalized is None
        or (_is_iso_origin_country(source_value) and str(existing_value or "").strip().upper() != existing_normalized)
    ):
        item.origin_country = source_normalized
        item.origin_country_source = "source"
        logger.info(
            "origin.normalized_origin_country country=%s source=origin_result",
            source_normalized,
        )
        if existing_value and existing_value != source_normalized:
            _append_origin_evidence(
                item,
                (
                    f"Origin country value replaced from {existing_value!r} "
                    f"with {source_normalized!r} after deterministic origin mapping."
                ),
            )
        return False
    if existing_normalized is not None:
        item.origin_country = existing_normalized
        logger.info(
            "origin.normalized_origin_country country=%s source=line",
            existing_normalized,
        )
        return False

    item.origin_country = None
    _append_missing(item, "source_country")
    _append_origin_evidence(
        item,
        "Origin country requires review because neither the line value nor origin result normalized to a country.",
    )
    return True


def _is_valid_origin_country(value: str | None) -> bool:
    """Return whether a value is a supported ISO country code or country name.

    Args:
        value: Candidate origin country text.

    Returns:
        True when the shared country normalizer resolves the value.
    """

    return _normalized_origin_country(value) is not None


def _normalized_origin_country(value: str | None) -> str | None:
    return normalize_country_code(value)


def _is_iso_origin_country(value: str | None) -> bool:
    text = (value or "").strip()
    return len(text) == 2 and text.upper() == text and normalize_country_code(text) == text


def _append_origin_evidence(item: ProcessedLineItem, note: str) -> None:
    if note and note not in item.origin_evidence:
        item.origin_evidence.append(note)


def _apply_synthesis_reasoning(
    items: list[ProcessedLineItem],
    synthesis: BatchDecisionSynthesis,
) -> None:
    summary_by_line = {summary.line_id: summary for summary in synthesis.line_summaries}
    for item in items:
        summary = summary_by_line.get(item.line_id or "")
        if summary is not None and summary.classification_reasoning:
            item.classification_reasoning = summary.classification_reasoning


def _has_blocking_reviewer_actions(
    item: ProcessedLineItem,
    *,
    workbench: DeclarationClassificationWorkbench | None,
    origin: DeclarationOriginPreferenceResult | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
    taric: DeclarationTaricEnrichment | None,
    completeness_line: object | None,
) -> bool:
    if workbench is not None and any(action.blocking for action in workbench.review_actions):
        return True
    if origin is not None and (origin.blocking_reasons or any(action.blocking for action in origin.review_actions)):
        return True
    if valuation_line is not None and any(action.blocking for action in valuation_line.review_actions):
        return True
    if taric is not None and any(action.blocking for action in taric.review_actions):
        return True
    if completeness_line is not None:
        fields = getattr(completeness_line, "fields", [])
        if any(bool(getattr(field, "blocking", False)) for field in fields):
            return True
    if item.filing_readiness is not None and item.filing_readiness.blockers:
        return True
    return item.manual_signoff_required and not item.manual_signoff_completed


def _declaration_currency_from_target_market(target_market: str | None) -> str | None:
    """Return declaration currency implied by the import member state."""

    normalized = (target_market or "").strip().casefold()
    if normalized in {"bg", "bgr", "bulgaria", "republic of bulgaria", "българия"}:
        return "BGN"
    return None


def _invoice_date_candidate_count(bundle: DocumentBundle) -> int:
    """Return count of retained invoice-date facts without logging values."""

    count = 1 if bundle.declaration_facts.invoice.invoice_date is not None else 0
    count += sum(1 for fact in bundle.declaration_facts.alternatives if fact.key == "invoice.invoice_date")
    return count


def _valuation_line_map(
    valuation_worksheet: DeclarationValuationWorksheet | None,
) -> dict[str, DeclarationValuationLineWorksheet]:
    if valuation_worksheet is None:
        return {}
    return {line.line_id: line for line in valuation_worksheet.lines}


def _append_missing(item: ProcessedLineItem, key: str | None) -> None:
    if key and key not in item.missing_information:
        item.missing_information.append(key)


def _fact_text(fact: DeclarationFact | None) -> str | None:
    value = getattr(fact, "value", None)
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("raw_value") or value.get("raw_date") or value.get("parsed_date") or value
    text = str(value).strip()
    return text or None


def _display_incoterm(job: BatchJob) -> str | None:
    if job.document_bundle is None:
        return None
    facts = job.document_bundle.declaration_facts
    incoterm = _incoterm_code(_fact_text(facts.incoterms.incoterm))
    named_place = _fact_text(facts.incoterms.named_place) or _incoterm_named_place_from_text(
        _fact_text(facts.incoterms.incoterm)
    )
    if incoterm and named_place:
        return f"{incoterm} {named_place}"
    return incoterm or named_place


def _incoterm_code(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().split()[0].upper()
    return token[:3] if len(token) >= 3 else token


def _incoterm_named_place_from_text(value: str | None) -> str | None:
    if not value:
        return None
    parts = value.strip().split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else None


def _decimal_from_text(value: object | None) -> Decimal | None:
    if value is None:
        return None
    text = str(value)
    match = re.search(r"\d[\d\s.,]*", text)
    if match is None:
        return None
    raw = match.group(0).replace(" ", "")
    if "," in raw and "." in raw:
        raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError):
        return None


def _float_or_none(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _valuation_lines_with_approved_taric_only(
    lines: list[NormalizedDeclarationLine],
    workbenches: list[DeclarationClassificationWorkbench],
) -> list[NormalizedDeclarationLine]:
    """Remove duty-lookup context until classification is explicitly approved.

    Customs valuation itself can run before classification approval, but the
    valuation provider must not use a provisional TARIC candidate to query or
    calculate duty.  Line identity and all non-classification valuation facts
    remain unchanged.
    """

    workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
    return [
        line
        if (
            (workbench := workbench_by_line.get(line.line_id)) is not None
            and workbench.decision.status is DeclarationClassificationDecisionStatus.APPROVED
        )
        else line.model_copy(update={"hs_code": None}, deep=True)
        for line in lines
    ]


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
