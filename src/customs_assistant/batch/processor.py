"""
Batch processing orchestration.
"""

import asyncio
import logging
import os
import re
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from customs_assistant.observability.journey import traced_job

from customs_assistant.batch.aggregator import ResultAggregator
from customs_assistant.batch.approved_snapshot_handoff import (
    ApprovedSnapshotHandoffBlockedError,
    build_approved_extraction_snapshot_handoff,
    requires_approved_extraction_handoff,
)
from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.batch.decision_pipeline import (
    BatchDecisionPipeline,
    BatchDecisionPipelineResult,
)
from customs_assistant.batch.decision_trace import build_packet_decision_trace
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationProvider,
    DeclarationDocumentCodeExpansionProvider,
    TaricDocumentCodeExpansionProvider,
)
from customs_assistant.batch.declaration_lines import (
    DeclarationLineNormalizationResult,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginRuleProvider,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.document_intelligence.packet_consistency import (
    review_packet_consistency,
    SemanticPacketReviewer,
)
from customs_assistant.core.extraction_profiles import resolve_extraction_profile
from customs_assistant.batch.document_intelligence.packet_profile import (
    infer_expected_document_keys,
)
from customs_assistant.batch.document_intelligence.packet_readiness import (
    PacketReadinessState,
    build_packet_readiness_state,
)
from customs_assistant.batch.document_intelligence.review_commands import (
    ReviewRevisionConflict,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    build_review_queue,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.document_intelligence.review_summary import (
    build_packet_review_summary,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
)
from customs_assistant.batch.domain_failures import DomainFailureOutcome
from customs_assistant.batch.domain_readiness import build_batch_job_readiness
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityBlockedError,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import (
    ApprovedStageResumeRequest,
    ApprovedStageResumeResult,
    ApprovedStageResumeStatus,
    BatchJob,
    BatchJobReservation,
    ConfidenceLevel,
    ItemStatus,
    JobStatus,
    PacketFinalizationProgress,
    PacketFinalizationStage,
    PacketFinalizationStatus,
    ProcessedLineItem,
    SupportingDocContext,
    UploadedInvoice,
)
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.orchestration import (
    ApprovalChangedError,
    BatchJobRepository,
    DurableStageOrchestrator,
    LeaseLostError,
    StageAttempt,
    StageState,
)
from customs_assistant.batch.rate_limiter import RateLimiter
from customs_assistant.batch.retention import BatchRetentionService
from customs_assistant.batch.taric_enrichment import DeclarationTaricRiskProvider
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.core.config import get_config, get_settings
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.declaration_intake import DeclarationEvidenceLineage
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.observability.document_ai import (
    document_packet_metadata,
    emit_packet_readiness_resolved,
    emit_packet_review_queue_built,
    validation_report_metadata,
)
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationProvider,
)

logger = logging.getLogger(__name__)


def _pending_origin_country_from_bundle(document_bundle: object | None) -> str | None:
    """Return reviewer-visible origin evidence for blocked pending rows."""

    if document_bundle is None:
        return None
    facts = getattr(document_bundle, "declaration_facts", None)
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


_NO_NORMALIZED_LINES_MESSAGE = (
    "Document bundle was present but no normalized declaration lines could be produced; "
    "reviewer action required."
)
_STAGE_LEASE_SECONDS = 3600
_STAGE_HEARTBEAT_INTERVAL_SECONDS = 300.0
_STAGE_PREPARATION_LEASE_SECONDS = 5.0
_APPROVED_DECISION_STAGE = "approved_decision_pipeline"
_APPROVED_DECISION_STAGE_VERSION = "approved_decision_pipeline.v1"
_APPROVED_DECISION_FAILURE_MESSAGE = (
    "Approved decision processing failed. Saved inputs are preserved; retry the calculation."
)
_PARTIAL_DECISION_REVIEW_MESSAGE = (
    "Some customs decision checks require review. Completed results are preserved."
)


def _merge_domain_failure_history(
    job: BatchJob,
    failures: list[DomainFailureOutcome],
) -> list[DomainFailureOutcome]:
    """Preserve one failure audit record per domain and immutable packet snapshot."""

    history = {
        _domain_failure_identity(item): item
        for item in job.domain_failure_history
    }
    for failure in failures:
        history[_domain_failure_identity(failure)] = failure
    return sorted(
        history.values(),
        key=lambda item: (
            str(getattr(item, "source_snapshot_id", "") or ""),
            str(getattr(getattr(item, "domain", ""), "value", getattr(item, "domain", ""))),
            str(getattr(item, "code", "")),
            str(getattr(item, "group_id", "") or ""),
            tuple(getattr(item, "affected_line_ids", ()) or ()),
        ),
    )


def _domain_failure_identity(failure: DomainFailureOutcome) -> tuple[object, ...]:
    """Return a retry-stable identity for a persisted failure audit record."""

    return (
        failure.source_snapshot_id,
        failure.source_snapshot_sha256,
        failure.domain.value,
        failure.code,
        failure.group_id,
        tuple(failure.affected_line_ids),
    )


class ApprovedStageResumeBlockedError(RuntimeError):
    """Raised before provider work when approved-stage resume cannot proceed."""

    def __init__(self, issue_id: str, reason: str) -> None:
        super().__init__(reason)
        self.issue_id = issue_id


async def _wait_for_thread_event(event: threading.Event) -> None:
    """Bridge a cooperative thread cancellation event into an async worker."""

    while not event.is_set():
        await asyncio.sleep(0.05)


@dataclass(frozen=True)
class _DecisionPipelineEvidenceCounts:
    """Evidence counts emitted with batch decision path selection logs."""

    normalized_line_count: int = 0
    document_hs_codes_count: int = 0
    primary_form_indicators_count: int = 0
    density_present_count: int = 0

    def as_log_extra(self, value: str) -> dict[str, int | str]:
        """Return structured log fields for a decision-pipeline selection.

        Args:
            value: Selected batch decision path.

        Returns:
            LogRecord ``extra`` fields with the route and evidence counts.
        """

        return {
            "event": "batch.decision_pipeline.selected",
            "value": value,
            "normalized_line_count": self.normalized_line_count,
            "document_hs_codes_count": self.document_hs_codes_count,
            "primary_form_indicators_count": self.primary_form_indicators_count,
            "density_present_count": self.density_present_count,
        }


_SUPPORTING_CONTEXT_LIST_FIELDS = (
    "origin_certificates",
    "supplier_declarations",
    "bom_components",
    "input_hs_codes",
    "origin_evidence",
    "origin_citations",
    "direct_transport_evidence",
    "material_specs",
    "technical_details",
    "intended_use_notes",
    "suppressed_context",
)


def _ensure_packet_review_state(job: BatchJob) -> None:
    """Initialize immutable review state once a reconciled bundle is available."""

    if job.document_bundle is None:
        return
    ledger = job.packet_snapshot_ledger
    if ledger is not None and ledger.snapshots:
        return
    ledger, command_log = initialize_packet_review_state(
        packet_id=job.job_id,
        owner_id=job.owner_id,
        bundle=job.document_bundle,
        validation_report=job.document_validation_report,
        reviewed_ocr_draft=job.reviewed_ocr_draft,
        reviewed_ocr_rows=job.reviewed_ocr_rows,
    )
    job.packet_snapshot_ledger = ledger
    job.packet_review_command_log = command_log


def _approve_ocr_verified_packet(job: BatchJob, invoice: UploadedInvoice) -> bool:
    """Bind final OCR confirmation to the exact ready packet snapshot.

    The Batch UI's final OCR action is an explicit reviewer confirmation. When
    that confirmed packet has no material approval blockers, reuse the same
    confirmation at the immutable packet boundary instead of forcing a second,
    hidden approval before classification.
    """

    ledger = job.packet_snapshot_ledger
    if (
        not invoice.ocr_verified
        or ledger is None
        or not requires_approved_extraction_handoff(ledger)
        or ledger.active_approval is not None
    ):
        return False
    snapshot = ledger.current_snapshot
    if snapshot.unresolved_blocking_issue_ids:
        return False
    if not build_material_approval_gate(job).can_approve:
        return False

    job.packet_snapshot_ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id=job.owner_id,
        owner_id=job.owner_id,
        reason="Reviewer confirmed the finalized OCR packet.",
        approved_at=datetime.now(UTC),
    )
    _refresh_job_domain_readiness(job)
    return True


def _refresh_job_domain_readiness(job: BatchJob) -> None:
    """Rebuild the canonical aggregate for the current immutable packet snapshot."""

    ledger = job.packet_snapshot_ledger
    if ledger is None or not ledger.snapshots:
        return
    job.domain_readiness = build_batch_job_readiness(job, ledger.current_snapshot)

_SUPPORTING_CONTEXT_SCALAR_FIELDS = (
    "seller_country",
    "exporter_country",
    "manufacturer_country",
    "country_of_dispatch",
    "country_of_origin",
    "claimed_origin_country",
    "exw_price",
    "shipping_route",
    "direct_transport_hint",
    "incoterm_mentioned",
    "incoterm_named_place",
    "freight_to_eu_border",
    "freight_internal_eu",
    "freight_total",
    "freight_split_detected",
    "insurance_cost",
    "buyer_seller_related",
    "royalties_or_license_fees",
    "assists_or_tooling",
)


def merge_supporting_context(
    extracted: SupportingDocContext | None,
    deterministic: SupportingDocContext | None,
) -> SupportingDocContext | None:
    """Merge deterministic document evidence into LLM-extracted context.

    Args:
        extracted: Context extracted by the LLM from verified document text.
        deterministic: Context extracted by the document reconciler.

    Returns:
        Merged supporting context, or None when both inputs are absent.
    """

    if extracted is None:
        return deterministic
    if deterministic is None:
        return extracted

    merged = extracted.model_dump(mode="python")
    deterministic_data = deterministic.model_dump(mode="python", exclude_none=True)

    for field_name in _SUPPORTING_CONTEXT_LIST_FIELDS:
        existing_values = list(merged.get(field_name) or [])
        seen = {repr(item) for item in existing_values}
        for item in deterministic_data.get(field_name) or []:
            key = repr(item)
            if key not in seen:
                existing_values.append(item)
                seen.add(key)
        merged[field_name] = existing_values

    for field_name in _SUPPORTING_CONTEXT_SCALAR_FIELDS:
        value = deterministic_data.get(field_name)
        if value is not None and merged.get(field_name) in (None, "", []):
            merged[field_name] = value

    raw_parts = [
        deterministic.raw_summary or "",
        extracted.raw_summary or "",
    ]
    merged["raw_summary"] = "\n\n".join(part for part in raw_parts if part)[:3000] or None
    return SupportingDocContext.model_validate(merged)


def _declaration_evidence_ids(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    """Return stable declaration evidence IDs for audit handoff.

    Args:
        lineage: Validated declaration evidence records from upload intake.

    Returns:
        Evidence IDs in upload order.
    """

    return [record.evidence_id for record in lineage]


def _declaration_source_types(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    """Return declaration source types for audit handoff.

    Args:
        lineage: Validated declaration evidence records from upload intake.

    Returns:
        Source type values in upload order.
    """

    return [record.source_type for record in lineage]


def _declaration_lineage_json(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    """Serialize declaration lineage for result/export audit fields.

    Args:
        lineage: Validated declaration evidence records from upload intake.

    Returns:
        Compact JSON payloads in upload order.
    """

    return [
        record.model_dump_json(by_alias=False, exclude_none=True)
        for record in lineage
    ]


def _blocking_validation_message(report: DocumentValidationReport) -> str:
    """Return reviewer-facing text for a blocking document validation report.

    Args:
        report: Validation report attached to a batch invoice.

    Returns:
        First blocking issue message, or a conservative fallback.
    """

    issue = next(
        (
            issue
            for issue in report.issues
            if issue.severity == DocumentValidationSeverity.BLOCKING
        ),
        None,
    )
    if issue is not None:
        action = (
            f" Suggested action: {issue.suggested_action}"
            if issue.suggested_action
            else ""
        )
        prefix = (
            "Primary invoice required"
            if issue.field_key == "document.primary_goods_document"
            else "Packet blocked before decision"
        )
        return f"{prefix}: {issue.message}{action}"
    return "Batch processing requires one confirmed primary goods commercial invoice."


def _packet_review_observability_metadata(
    *,
    document_bundle: object | None,
    validation_report: DocumentValidationReport | None,
) -> dict[str, object]:
    """Return safe scalar metadata for packet review observability."""

    metadata: dict[str, object] = {}
    metadata.update(document_packet_metadata(document_bundle))
    metadata.update(validation_report_metadata(validation_report))
    return metadata


def _build_observed_packet_review_queue(
    validation_report: DocumentValidationReport,
    *,
    document_bundle: object | None,
) -> ReviewQueue:
    """Build a packet review queue and emit safe scalar counts."""

    queue = build_review_queue(validation_report)
    emit_packet_review_queue_built(
        queue,
        extra_metadata=_packet_review_observability_metadata(
            document_bundle=document_bundle,
            validation_report=validation_report,
        ),
    )
    return queue


def _build_observed_packet_readiness(
    review_queue: ReviewQueue,
    *,
    required_documents_present: bool,
    document_bundle: object | None,
    validation_report: DocumentValidationReport | None,
) -> PacketReadinessState:
    """Build packet readiness and emit safe scalar status counts."""

    readiness = build_packet_readiness_state(
        review_queue,
        required_documents_present=required_documents_present,
    )
    emit_packet_readiness_resolved(
        readiness,
        extra_metadata=_packet_review_observability_metadata(
            document_bundle=document_bundle,
            validation_report=validation_report,
        ),
    )
    return readiness


def _decision_pipeline_evidence_counts(
    lines: list[NormalizedDeclarationLine],
) -> _DecisionPipelineEvidenceCounts:
    """Count document-bundle evidence surfaced to the decision pipeline.

    Args:
        lines: Normalized declaration lines produced by the hardened path.

    Returns:
        Structured evidence counts for route-selection logging.
    """

    document_hs_codes_count = 0
    primary_form_indicators_count = 0
    density_present_count = 0
    for line in lines:
        evidence = line.classification_evidence
        if evidence is None:
            continue
        document_hs_codes_count += len(evidence.document_hs_codes)
        primary_form_indicators_count += len(evidence.primary_form_indicators)
        if evidence.density_value is not None:
            density_present_count += 1
    return _DecisionPipelineEvidenceCounts(
        normalized_line_count=len(lines),
        document_hs_codes_count=document_hs_codes_count,
        primary_form_indicators_count=primary_form_indicators_count,
        density_present_count=density_present_count,
    )


def _log_decision_pipeline_selected(
    value: str,
    counts: _DecisionPipelineEvidenceCounts,
) -> None:
    """Emit the structured batch decision path selection log.

    Args:
        value: Selected path name.
        counts: Evidence counts associated with the selected path.

    Returns:
        None.
    """

    logger.info(
        (
            "batch.decision_pipeline.selected value=%s normalized_lines=%s "
            "document_hs_codes=%s primary_form_indicators=%s density_present=%s"
        ),
        value,
        counts.normalized_line_count,
        counts.document_hs_codes_count,
        counts.primary_form_indicators_count,
        counts.density_present_count,
        extra=counts.as_log_extra(value),
    )


class BatchProcessor:
    """Run batch jobs and adapt decision outputs for the batch UI.

    BatchProcessor is the orchestration boundary, not the authoritative
    classification engine for document packs. When an UploadedInvoice carries a
    validated DocumentBundle, the hardened BatchDecisionPipeline owns the
    declaration decision and this class maps its outputs back to UI-compatible
    ProcessedLineItem rows. The legacy extraction/classification path remains
    only for simple uploads without a document bundle.
    """

    def __init__(
        self,
        requests_per_minute: int | None = None,
        *,
        assistant: CustomsAssistant | None = None,
        declaration_classifier: DeclarationClassificationProvider | None = None,
        document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None = None,
        declaration_origin_rule_provider: DeclarationOriginRuleProvider | None = None,
        declaration_valuation_provider: DeclarationValuationProvider | None = None,
        declaration_taric_risk_provider: DeclarationTaricRiskProvider | None = None,
        job_repository: BatchJobRepository | None = None,
        retention_service: BatchRetentionService | None = None,
    ):
        """
        Initialize batch processor.

        Args:
            requests_per_minute: API rate limit. If None, reads from config
                                 (CUSTOMS_BATCH_RPM env var, default 30).
                                 Increase for paid API tiers.
            assistant: Optional legacy assistant instance. When omitted, the
                assistant is created lazily only if the legacy path or default
                declaration classifier needs it.
            declaration_classifier: Optional declaration-line classifier provider.
            document_code_expansion_provider: Optional provider for expanding
                document-supplied CN codes to TARIC candidates.
            declaration_origin_rule_provider: Optional deterministic origin PSR
                provider for declaration-origin decisions.
            declaration_valuation_provider: Optional declaration valuation
                provider for tests or custom valuation wiring.
            declaration_taric_risk_provider: Optional TARIC duty/risk provider
                for tests or custom TARIC enrichment wiring.
        """
        self.jobs: dict[str, BatchJob] | BatchJobRepository = (
            job_repository if job_repository is not None else {}
        )
        self.job_repository = job_repository
        self.retention_service = retention_service
        self.stage_orchestrator = (
            DurableStageOrchestrator(job_repository)
            if job_repository is not None
            else None
        )
        self._lock = threading.Lock()
        self._active_job_cancellations: dict[
            str, tuple[str, str, threading.Event]
        ] = {}
        self._active_job_condition = threading.Condition(self._lock)
        self._active_approved_resume_threads: dict[str, threading.Thread] = {}
        self._assistant = assistant

        self.extractor = DocumentExtractor()
        self.classifier = BatchClassifier(assistant)
        self.valuator = BatchValuator()
        self.aggregator = ResultAggregator()
        self.declaration_classifier = declaration_classifier
        self.document_code_expansion_provider = (
            document_code_expansion_provider or TaricDocumentCodeExpansionProvider()
        )
        self.declaration_origin_rule_provider = declaration_origin_rule_provider
        self.declaration_valuation_provider = declaration_valuation_provider
        self.declaration_taric_risk_provider = declaration_taric_risk_provider

        # Use provided RPM or fall back to config
        rpm = requests_per_minute or get_settings().batch_requests_per_minute
        self.rate_limiter = RateLimiter(rpm)
        self.decision_pipeline = BatchDecisionPipeline(
            default_taric_risk_provider=self.declaration_taric_risk_provider
        )
        self.decision_pipeline.origin_rule_provider = self.declaration_origin_rule_provider
        self.decision_pipeline.default_valuation_provider = self.valuator.valuation_orchestrator
        self.decision_pipeline.rate_limiter = self.rate_limiter
        self.decision_pipeline.regulatory_context_extractor = self.valuator._extract_regulatory_context
        logger.info(f"BatchProcessor initialized with {rpm} RPM limit")

    @property
    def assistant(self) -> CustomsAssistant:
        """Return the legacy customs assistant, constructing it only when needed.

        Returns:
            Shared assistant used by the legacy batch classifier and default
            declaration classifier fallback.
        """

        if self._assistant is None:
            classifier_assistant = getattr(self.classifier, "_assistant", None)
            if classifier_assistant is not None:
                self._assistant = classifier_assistant
            else:
                self._assistant = CustomsAssistant()
                self.classifier.assistant = self._assistant
        return self._assistant

    @assistant.setter
    def assistant(self, value: CustomsAssistant) -> None:
        """Set the shared legacy customs assistant.

        Args:
            value: Assistant instance used by legacy batch classification.

        Returns:
            None.
        """

        self._assistant = value
        self.classifier.assistant = value

    def _cleanup_stale_jobs(self, max_age_minutes: int = 120):
        """Remove jobs older than max_age_minutes."""
        retention_service = getattr(self, "retention_service", None)
        if retention_service is not None:
            retention_service.cleanup_expired()
            return
        cutoff_time = datetime.now(UTC) - timedelta(minutes=max_age_minutes)
        with self._lock:
            if self.job_repository is not None:
                self.job_repository.cleanup_expired(cutoff_time)
                return
            stale_keys = [
                jid for jid, job in self.jobs.items() if job.last_accessed < cutoff_time
            ]
            for jid in stale_keys:
                del self.jobs[jid]
            if stale_keys:
                logger.info(f"Cleaned up {len(stale_keys)} stale batch jobs.")

    def clear_jobs(self):
        """Clear all active and completed jobs from the processor's memory."""
        with self._lock:
            if self.job_repository is not None:
                self.job_repository.clear_unprotected()
            else:
                self.jobs.clear()
            logger.info("Cleared all batch jobs manually.")

    def clear_owner_jobs(self, *, owner_id: str, tenant_id: str = "default") -> int:
        """Clear unprotected jobs belonging to exactly one owner scope."""
        retention_service = getattr(self, "retention_service", None)
        if retention_service is not None:
            return retention_service.clear_owner(
                owner_id=owner_id,
                tenant_id=tenant_id,
            ).deleted_count
        with self._lock:
            if self.job_repository is not None:
                return self.job_repository.clear_owner(owner_id=owner_id, tenant_id=tenant_id)
            keys = [
                key for key, job in self.jobs.items()
                if job.owner_id == owner_id and job.tenant_id == tenant_id
            ]
            for key in keys:
                del self.jobs[key]
            return len(keys)

    def submit_job(
        self,
        invoice: UploadedInvoice,
        origin_config: dict | None = None,
        language: str = "en",
        owner_id: str = "legacy",
        tenant_id: str = "default",
        regulatory_context: TaricRegulatoryContext | None = None,
        source_file_ids: tuple[int, ...] | None = None,
    ) -> str:
        """
        Submit an invoice for batch processing.
        Returns job_id.
        """
        retention_service = getattr(self, "retention_service", None)
        coordination = (
            retention_service.coordinated_operation()
            if retention_service is not None
            else nullcontext()
        )
        with coordination:
            reservation = self.reserve_job(
                origin_config=origin_config,
                language=language,
                owner_id=owner_id,
                tenant_id=tenant_id,
                regulatory_context=regulatory_context,
                source_file_ids=source_file_ids,
            )
            self.start_reserved_job(reservation.job_id, invoice)
        return reservation.job_id

    def reserve_job(
        self,
        *,
        origin_config: dict | None = None,
        language: str = "en",
        owner_id: str = "legacy",
        tenant_id: str = "default",
        regulatory_context: TaricRegulatoryContext | None = None,
        intake_idempotency_key: str = "",
        packet_input_hash: str = "",
        source_file_ids: tuple[int, ...] | None = None,
    ) -> BatchJobReservation:
        """Reserve and persist a job before packet finalization starts.

        Args:
            origin_config: Optional origin workflow settings.
            language: Processing language.
            owner_id: Session-scoped owner identifier.
            tenant_id: Tenant boundary.
            regulatory_context: Typed TARIC legal context.
            intake_idempotency_key: Stable confirmation request key.
            packet_input_hash: Hash of packet content and reviewer state.
            source_file_ids: Exact raw source IDs in the confirmed packet snapshot,
                or None for the legacy owner-packet linkage behavior.

        Returns:
            Reservation identifying whether a new job was created.

        Raises:
            ValueError: If an existing idempotency key is reused for other input.
            PermissionError: If a deterministic job ID crosses an ownership boundary.
        """

        self._cleanup_stale_jobs()
        job_id = (
            str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"customs-batch:{tenant_id}:{owner_id}:{intake_idempotency_key}",
                )
            )
            if intake_idempotency_key
            else str(uuid.uuid4())
        )
        retention_service = getattr(self, "retention_service", None)
        coordination = (
            retention_service.coordinated_operation()
            if retention_service is not None
            else nullcontext()
        )
        created = False
        with coordination:
            if retention_service is not None:
                retention_service.assert_owner_mutation_allowed(
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                )
            with self._lock:
                existing = self.jobs.get(job_id)
                if existing is not None:
                    if existing.owner_id != owner_id or existing.tenant_id != tenant_id:
                        raise PermissionError("batch job is not accessible")
                    if (
                        packet_input_hash
                        and existing.packet_finalization.input_hash
                        and packet_input_hash != existing.packet_finalization.input_hash
                    ):
                        raise ValueError("batch confirmation key was reused for different input")
                else:
                    now = datetime.now()
                    extraction_profile = get_config().active_extraction_profile
                    job = BatchJob(
                        job_id=job_id,
                        owner_id=owner_id,
                        tenant_id=tenant_id,
                        extraction_profile_name=extraction_profile.name,
                        extraction_profile_version=extraction_profile.version,
                        status=JobStatus.PROCESSING,
                        language=language,
                        regulatory_context=regulatory_context or TaricRegulatoryContext(),
                        packet_finalization=PacketFinalizationProgress(
                            stage=PacketFinalizationStage.QUEUED,
                            status=PacketFinalizationStatus.QUEUED,
                            percent=0,
                            idempotency_key=intake_idempotency_key,
                            input_hash=packet_input_hash,
                            safe_message="Packet finalization is queued.",
                            updated_at=now,
                        ),
                    )
                    self._apply_submission_context(job, origin_config)
                    self.jobs[job_id] = job
                    created = True
            if retention_service is not None:
                requested_file_ids = (
                    None
                    if source_file_ids is None
                    else tuple(sorted(set(source_file_ids)))
                )
                try:
                    linked = retention_service.link_owner_packet(
                        owner_id=owner_id,
                        tenant_id=tenant_id,
                        job_id=job_id,
                        file_ids=requested_file_ids,
                    )
                except Exception:
                    if created:
                        self._compensate_unlinked_reservation(
                            job_id=job_id,
                            owner_id=owner_id,
                            tenant_id=tenant_id,
                            retention_service=retention_service,
                        )
                    raise
                if requested_file_ids is not None and linked != len(requested_file_ids):
                    if created:
                        self._compensate_unlinked_reservation(
                            job_id=job_id,
                            owner_id=owner_id,
                            tenant_id=tenant_id,
                            retention_service=retention_service,
                        )
                    raise RuntimeError("confirmed packet source linkage is incomplete")
        return BatchJobReservation(job_id=job_id, created=created)

    def _compensate_unlinked_reservation(
        self,
        *,
        job_id: str,
        owner_id: str,
        tenant_id: str,
        retention_service: BatchRetentionService,
    ) -> None:
        """Remove a new durable reservation after source linkage fails."""

        try:
            with self._lock:
                if self.job_repository is not None:
                    self.job_repository.delete_unlinked_reservation(
                        job_id,
                        owner_id=owner_id,
                        tenant_id=tenant_id,
                    )
                else:
                    self.jobs.pop(job_id, None)
        finally:
            retention_service.raw_repository.unlink_job(job_id)

    @staticmethod
    def _apply_submission_context(job: BatchJob, origin_config: dict | None) -> None:
        """Apply origin and typed regulatory context to a reserved job."""

        if origin_config:
            job.check_origin = origin_config.get("check_origin", False)
            job.target_market = origin_config.get("target_market")
            job.trade_agreement = origin_config.get("trade_agreement")
            job.manufacturing_location = origin_config.get("manufacturing_location")
            job.trade_direction = origin_config.get("trade_direction")
        # Keep legacy consumers readable while the typed context remains the
        # authoritative persisted contract for new batch submissions.
        job.regulatory_effective_date = job.regulatory_context.effective_date
        job.customs_procedure = job.regulatory_context.customs_procedure
        job.preference_claim = job.regulatory_context.preference
        if job.target_market is None:
            job.target_market = job.regulatory_context.destination_country

    def start_reserved_job(self, job_id: str, invoice: UploadedInvoice) -> bool:
        """Attach finalized packet data and start the existing decision pipeline once.

        Args:
            job_id: Reserved durable job identifier.
            invoice: Finalized, verified invoice packet.

        Returns:
            True when this call started the pipeline; False for an idempotent retry.

        Raises:
            KeyError: If the reserved job no longer exists.
        """

        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job.packet_pipeline_started:
                return False
            invoice.language = job.language
            job.declaration_evidence_lineage = invoice.declaration_evidence_lineage
            if invoice.transport_data:
                job.transport_data = invoice.transport_data
            if invoice.document_bundle is not None:
                job.document_bundle = invoice.document_bundle
            job.reviewed_ocr_draft = invoice.reviewed_ocr_draft
            job.reviewed_ocr_rows = invoice.reviewed_ocr_rows
            if invoice.document_validation_report is not None:
                job.document_validation_report = invoice.document_validation_report
                job.packet_review_summary = build_packet_review_summary(
                    invoice.document_validation_report
                )
                job.packet_review_queue = _build_observed_packet_review_queue(
                    invoice.document_validation_report,
                    document_bundle=invoice.document_bundle,
                )
                job.packet_readiness = _build_observed_packet_readiness(
                    job.packet_review_queue,
                    required_documents_present=invoice.document_validation_report.can_process,
                    document_bundle=invoice.document_bundle,
                    validation_report=invoice.document_validation_report,
                )
            _ensure_packet_review_state(job)
            _refresh_job_domain_readiness(job)
            now = datetime.now()
            job.packet_finalization.stage = PacketFinalizationStage.COMPLETE
            job.packet_finalization.status = PacketFinalizationStatus.COMPLETE
            job.packet_finalization.percent = 100
            job.packet_finalization.safe_message = "Packet finalization completed."
            job.packet_finalization.updated_at = now
            job.packet_finalization.completed_at = now
            job.packet_pipeline_started = True
            self.jobs[job_id] = job
            stage_orchestrator = getattr(self, "stage_orchestrator", None)
            if stage_orchestrator is not None:
                stage_orchestrator.enqueue(job_id, "packet_pipeline", invoice)
            cancellation = threading.Event()
            self._active_job_cancellations[job_id] = (
                job.owner_id,
                job.tenant_id,
                cancellation,
            )

        # Start processing in background thread
        thread = threading.Thread(
            target=self._run_async_job,
            args=(job_id, invoice),
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            self._unregister_job_cancellation(job_id, cancellation)
            raise
        return True

    def update_packet_finalization(
        self,
        job_id: str,
        *,
        stage: PacketFinalizationStage,
        status: PacketFinalizationStatus = PacketFinalizationStatus.PROCESSING,
        percent: int,
        safe_message: str,
        cache_reused: bool | None = None,
    ) -> None:
        """Persist a PII-safe finalization progress checkpoint."""

        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            now = datetime.now()
            job.packet_finalization.stage = stage
            job.packet_finalization.status = status
            job.packet_finalization.percent = percent
            job.packet_finalization.safe_message = safe_message
            job.packet_finalization.started_at = (
                job.packet_finalization.started_at or now
            )
            job.packet_finalization.updated_at = now
            if cache_reused is not None:
                job.packet_finalization.cache_reused = cache_reused
            self.jobs[job_id] = job

    def attach_packet_artifacts(
        self,
        job_id: str,
        *,
        document_bundle: DocumentBundle,
        validation_report: DocumentValidationReport | None = None,
    ) -> None:
        """Keep classified packet state on the job before invoice-build."""

        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            job.document_bundle = document_bundle
            if validation_report is not None:
                job.document_validation_report = validation_report
                job.packet_review_summary = build_packet_review_summary(validation_report)
                job.packet_review_queue = _build_observed_packet_review_queue(
                    validation_report, document_bundle=document_bundle
                )
                job.packet_readiness = _build_observed_packet_readiness(
                    job.packet_review_queue,
                    required_documents_present=validation_report.can_process,
                    document_bundle=document_bundle,
                    validation_report=validation_report,
                )
            _ensure_packet_review_state(job)
            self.jobs[job_id] = job

    def mark_packet_finalization_blocked(
        self,
        job_id: str,
        *,
        stage: PacketFinalizationStage,
        status: PacketFinalizationStatus,
        safe_message: str,
        document_bundle: DocumentBundle | None = None,
        validation_report: DocumentValidationReport | None = None,
    ) -> None:
        """Convert a finalization blocker into preserved packet review state.

        Args:
            job_id: Durable batch job identifier.
            stage: Finalization stage that stopped processing.
            status: Failed or timed-out finalization status.
            safe_message: PII-safe reviewer-facing status message.
            document_bundle: Reconciled packet bundle when validation completed.
            validation_report: Exact validation report to preserve for review.
        """

        if status not in {
            PacketFinalizationStatus.TIMED_OUT,
            PacketFinalizationStatus.FAILED,
        }:
            raise ValueError("finalization blocker status must be timed_out or failed")
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if validation_report is None:
                issue_kind = "timeout" if status == PacketFinalizationStatus.TIMED_OUT else "failure"
                report = DocumentValidationReport(
                    status=DocumentValidationStatus.BLOCKED,
                    issues=[
                        DocumentValidationIssue(
                            issue_id=f"packet-finalization-{issue_kind}-{stage.value}",
                            severity=DocumentValidationSeverity.BLOCKING,
                            field_key=f"packet.finalization.{stage.value}",
                            message=safe_message,
                            suggested_action=(
                                "Review the uploaded packet and retry packet finalization."
                            ),
                        )
                    ],
                    blocking_issue_count=1,
                    can_process=False,
                )
            else:
                report = validation_report
            now = datetime.now()
            if document_bundle is not None:
                job.document_bundle = document_bundle
            job.document_validation_report = report
            job.packet_review_summary = build_packet_review_summary(report)
            job.packet_review_queue = _build_observed_packet_review_queue(
                report, document_bundle=job.document_bundle
            )
            job.packet_readiness = _build_observed_packet_readiness(
                job.packet_review_queue,
                required_documents_present=False,
                document_bundle=job.document_bundle,
                validation_report=report,
            )
            job.packet_finalization.stage = stage
            job.packet_finalization.status = status
            job.packet_finalization.safe_message = safe_message
            job.packet_finalization.updated_at = now
            job.packet_finalization.completed_at = now
            job.status = JobStatus.BLOCKED_BEFORE_DECISION
            job.error = safe_message
            if job.document_bundle is not None:
                _ensure_packet_review_state(job)
            self.jobs[job_id] = job

    def recover_pending_jobs(self) -> int:
        """Relaunch persisted packet stages left recoverable by a prior process.

        Returns:
            Number of background workers relaunched.
        """
        if self.stage_orchestrator is None:
            return 0
        retention_service = getattr(self, "retention_service", None)
        if retention_service is not None:
            retention_service.cleanup_expired()
        launched = 0
        for stage in self.stage_orchestrator.recoverable():
            if stage.stage == "packet_pipeline":
                invoice = UploadedInvoice.model_validate(
                    self.stage_orchestrator.input_value(stage)
                )
                cancellation = self._register_job_cancellation(stage.job_id)
                if cancellation is None:
                    continue
                thread = threading.Thread(
                    target=self._run_async_job,
                    args=(stage.job_id, invoice),
                    daemon=True,
                )
                try:
                    thread.start()
                except Exception:
                    self._unregister_job_cancellation(stage.job_id, cancellation)
                    raise
                launched += 1
                continue
            if stage.stage != _APPROVED_DECISION_STAGE:
                continue
            try:
                request = ApprovedStageResumeRequest.model_validate(
                    self.stage_orchestrator.input_value(stage)
                )
                job = self.job_repository.get_scoped(
                    request.job_id,
                    owner_id=request.owner_id,
                    tenant_id=request.tenant_id,
                )
                if job is None:
                    continue
                if job.status is JobStatus.COMPLETE:
                    approval = (
                        job.packet_snapshot_ledger.active_approval
                        if job.packet_snapshot_ledger is not None
                        else None
                    )
                    handoff = job.approved_extraction_handoff
                    if (
                        approval is None
                        or (
                            handoff is not None
                            and handoff.approval_id == approval.approval_id
                            and handoff.snapshot_id == approval.snapshot_id
                            and handoff.snapshot_sha256 == approval.snapshot_sha256
                        )
                    ):
                        continue
                if job.status not in {
                    JobStatus.AWAITING_REVIEW,
                    JobStatus.BLOCKED_BEFORE_DECISION,
                    JobStatus.PROCESSING,
                    JobStatus.COMPLETE,
                }:
                    continue
                self._assert_resume_approval_matches(job, request)
            except (ApprovedStageResumeBlockedError, ValueError, PermissionError):
                continue
            if self._launch_approved_job_resume(request):
                launched += 1
        return launched

    def _run_async_job(
        self,
        job_id: str,
        invoice: UploadedInvoice,
        cancellation: threading.Event | None = None,
    ) -> None:
        """Run async processing in a new event loop (for thread safety)."""
        if cancellation is None:
            with self._lock:
                registered = self._active_job_cancellations.get(job_id)
                cancellation = registered[2] if registered is not None else None
        cancellation = cancellation or self._register_job_cancellation(job_id)
        if cancellation is None:
            return
        attempt: StageAttempt | None = None
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            if self.stage_orchestrator is not None:
                queued = self.stage_orchestrator.enqueue(
                    job_id, "packet_pipeline", invoice
                )
                attempt = self.stage_orchestrator.claim(
                    job_id,
                    "packet_pipeline",
                    queued.input_key,
                    f"thread-{threading.get_ident()}",
                    lease_seconds=_STAGE_LEASE_SECONDS,
                )
                if attempt is None:
                    return
            loop.run_until_complete(
                self._process_job_with_lease(
                    job_id,
                    invoice,
                    attempt,
                    cancellation,
                )
            )
            if attempt is not None and self.stage_orchestrator is not None:
                job = self.jobs[job_id]
                if job.status == JobStatus.ERROR:
                    self.stage_orchestrator.fail(attempt, "internal failure")
                else:
                    self.stage_orchestrator.commit(
                        attempt,
                        {"job_id": job_id, "status": job.status.value},
                        job=job,
                    )
        except (LeaseLostError, asyncio.CancelledError):
            logger.warning(
                "Stopped batch job %s after lease loss or retention cancellation",
                job_id,
            )
        finally:
            cancellation.set()
            # Properly clean up async resources before closing loop
            try:
                # Shutdown async generators
                loop.run_until_complete(loop.shutdown_asyncgens())

                # Give pending tasks a chance to complete
                pending = asyncio.all_tasks(loop)
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            except Exception as e:
                log_safe_event(logger, logging.DEBUG, "batch.event_loop_cleanup_failed", error=e)
            finally:
                loop.close()
                self._unregister_job_cancellation(job_id, cancellation)

    async def _process_job_with_lease(
        self,
        job_id: str,
        invoice: UploadedInvoice,
        attempt: StageAttempt | None,
        cancellation: threading.Event,
    ) -> None:
        """Run processing while renewing and enforcing durable lease ownership."""

        processing = asyncio.create_task(
            self._process_job(job_id, invoice, stage_attempt=attempt)
        )
        cancel_wait = asyncio.create_task(_wait_for_thread_event(cancellation))
        if attempt is None or self.stage_orchestrator is None:
            try:
                completed, _ = await asyncio.wait(
                    {processing, cancel_wait}, return_when=asyncio.FIRST_COMPLETED
                )
                if cancel_wait in completed and not processing.done():
                    processing.cancel()
                await processing
            finally:
                if not processing.done():
                    processing.cancel()
                await asyncio.gather(processing, return_exceptions=True)
                cancel_wait.cancel()
                await asyncio.gather(cancel_wait, return_exceptions=True)
            return

        stop_heartbeat = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._renew_stage_lease(attempt, stop_heartbeat)
        )
        try:
            completed, _ = await asyncio.wait(
                {processing, heartbeat, cancel_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_wait in completed and not processing.done():
                processing.cancel()
            if heartbeat in completed:
                await heartbeat
                if not processing.done():
                    raise LeaseLostError("stage lease heartbeat stopped unexpectedly")
            await processing
        finally:
            stop_heartbeat.set()
            if not processing.done():
                processing.cancel()
            await asyncio.gather(processing, return_exceptions=True)
            await asyncio.gather(heartbeat, return_exceptions=True)
            cancel_wait.cancel()
            await asyncio.gather(cancel_wait, return_exceptions=True)

    def cancel_owner_work(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        job_ids: tuple[str, ...] = (),
        wait_timeout_seconds: float = 2.0,
    ) -> int:
        """Cancel active packet workers and wait briefly for them to unwind."""

        requested = set(job_ids)
        cancelled = 0
        targets: set[str] = set()
        deadline = time.monotonic() + max(0.0, wait_timeout_seconds)
        with self._active_job_condition:
            for job_id, (job_owner, job_tenant, event) in tuple(
                self._active_job_cancellations.items()
            ):
                if job_owner != owner_id or job_tenant != tenant_id:
                    continue
                if requested and job_id not in requested:
                    continue
                targets.add(job_id)
                if not event.is_set():
                    event.set()
                    cancelled += 1
            while targets.intersection(self._active_job_cancellations):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._active_job_condition.wait(timeout=min(0.05, remaining))
        return cancelled

    def _register_job_cancellation(
        self,
        job_id: str,
    ) -> threading.Event | None:
        """Register one active worker unless its durable job was already deleted."""

        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            event = threading.Event()
            self._active_job_cancellations[job_id] = (
                job.owner_id,
                job.tenant_id,
                event,
            )
            return event

    def owner_work_active(
        self,
        *,
        owner_id: str,
        tenant_id: str,
        job_ids: tuple[str, ...] = (),
    ) -> bool:
        """Return whether matching processor work remains registered."""

        requested = set(job_ids)
        with self._active_job_condition:
            return any(
                job_owner == owner_id
                and job_tenant == tenant_id
                and (not requested or job_id in requested)
                for job_id, (job_owner, job_tenant, _event) in (
                    self._active_job_cancellations.items()
                )
            )

    def _unregister_job_cancellation(
        self,
        job_id: str,
        event: threading.Event,
    ) -> None:
        """Remove one worker generation without clobbering a newer retry."""

        with self._active_job_condition:
            current = self._active_job_cancellations.get(job_id)
            if current is not None and current[2] is event:
                self._active_job_cancellations.pop(job_id, None)
                self._active_job_condition.notify_all()

    async def _renew_stage_lease(
        self,
        attempt: StageAttempt,
        stop: asyncio.Event,
    ) -> None:
        """Renew one exact stage lease until processing ends or ownership is lost."""

        heartbeat_interval = min(
            _STAGE_HEARTBEAT_INTERVAL_SECONDS,
            max(float(_STAGE_LEASE_SECONDS) / 3.0, 0.001),
        )
        while not stop.is_set():
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=heartbeat_interval
                )
            except TimeoutError:
                if self.stage_orchestrator is None:
                    raise LeaseLostError(
                        "durable stage orchestrator is unavailable"
                    ) from None
                self.stage_orchestrator.heartbeat(
                    attempt, lease_seconds=_STAGE_LEASE_SECONDS
                )

    def get_job(
        self,
        job_id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str = "default",
    ) -> BatchJob | None:
        """Get job status and results."""
        if owner_id is None and os.getenv("CUSTOMS_USE_MOCK_LLM", "").lower() != "true":
            return None
        retention_service = getattr(self, "retention_service", None)
        if (
            owner_id is not None
            and self.job_repository is not None
            and retention_service is not None
        ):
            job = retention_service.touch_job(
                owner_id=owner_id,
                tenant_id=tenant_id,
                job_id=job_id,
                accessed_at=datetime.now(UTC),
            )
            if job is not None:
                job.ensure_decision_outputs_current()
                job.restore_failed_draft_inputs()
            return job
        with self._lock:
            if owner_id is not None and self.job_repository is not None:
                job = self.job_repository.touch_scoped(
                    job_id,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    accessed_at=datetime.now(UTC),
                )
            else:
                job = self.jobs.get(job_id)
            if job and owner_id is not None and (
                job.owner_id != owner_id or job.tenant_id != tenant_id
            ):
                job = None
            if job and self.job_repository is None:
                job.last_accessed = datetime.now(UTC)
        if job and owner_id is not None and retention_service is not None:
            retention_service.touch_job_sources(
                owner_id=owner_id,
                tenant_id=tenant_id,
                job_id=job_id,
                accessed_at=job.last_accessed,
            )
        if job is not None:
            job.ensure_decision_outputs_current()
            job.restore_failed_draft_inputs()
        return job

    @traced_job("approved_decision")
    async def resume_approved_job(
        self,
        job_id: str,
        *,
        owner_id: str,
        tenant_id: str = "default",
    ) -> ApprovedStageResumeResult:
        """Run the durable decision stage for the current approved packet once.

        Args:
            job_id: Durable batch job identifier.
            owner_id: Owner authorization scope.
            tenant_id: Tenant authorization scope.

        Returns:
            Content-bound outcome for the idempotent resume request.

        Raises:
            RuntimeError: If durable orchestration is unavailable.
            PermissionError: If the scoped job does not exist.
            ApprovedStageResumeBlockedError: If approval is missing or stale.
        """

        repository = self.job_repository
        orchestrator = self.stage_orchestrator
        if repository is None or orchestrator is None:
            raise RuntimeError("approved-stage resume requires durable batch storage")
        job = repository.get_scoped(
            job_id,
            owner_id=owner_id,
            tenant_id=tenant_id,
        )
        if job is None:
            raise PermissionError("batch job is not accessible")
        try:
            request = self._approved_stage_resume_request(job)
        except ApprovedStageResumeBlockedError as exc:
            self._mark_unresumable_job_reviewable(repository, job, str(exc))
            raise
        stage = orchestrator.enqueue(
            job_id,
            _APPROVED_DECISION_STAGE,
            request,
            stage_version=_APPROVED_DECISION_STAGE_VERSION,
        )
        stage = self._requeue_approved_decision_if_waiting(orchestrator, stage)
        if stage.state is StageState.COMPLETED:
            persisted = repository.get_scoped(
                job_id,
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
            if persisted is None:
                raise PermissionError("batch job is not accessible")
            return self._approved_stage_resume_result(
                request,
                status=ApprovedStageResumeStatus.ALREADY_COMPLETED,
                job_status=persisted.status,
            )
        if job.status not in {
            JobStatus.AWAITING_REVIEW,
            JobStatus.BLOCKED_BEFORE_DECISION,
            JobStatus.PROCESSING,
            JobStatus.COMPLETE,
        }:
            raise ApprovedStageResumeBlockedError(
                "approved_resume.invalid_job_status",
                "Only an awaiting-review packet can enter the approved decision stage.",
            )
        attempt = orchestrator.claim(
            job_id,
            _APPROVED_DECISION_STAGE,
            stage.input_key,
            f"approved-resume-{uuid.uuid4().hex}",
            lease_seconds=max(
                _STAGE_LEASE_SECONDS,
                _STAGE_PREPARATION_LEASE_SECONDS,
            ),
        )
        if attempt is None:
            current = orchestrator.get(
                job_id,
                _APPROVED_DECISION_STAGE,
                stage.input_key,
            )
            if current.state is StageState.COMPLETED:
                persisted = repository.get_scoped(
                    job_id,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                )
                if persisted is None:
                    raise PermissionError("batch job is not accessible")
                return self._approved_stage_resume_result(
                    request,
                    status=ApprovedStageResumeStatus.ALREADY_COMPLETED,
                    job_status=persisted.status,
                )
            if current.state in {
                StageState.QUEUED,
                StageState.RUNNING,
                StageState.RETRYABLE_FAILURE,
            }:
                return self._approved_stage_resume_result(
                    request,
                    status=ApprovedStageResumeStatus.IN_PROGRESS,
                    job_status=job.status,
                )
            raise ApprovedStageResumeBlockedError(
                "approved_resume.stage_not_runnable",
                "The approved decision stage requires operator review before retry.",
            )

        try:
            current = repository.get_scoped(
                job_id,
                owner_id=owner_id,
                tenant_id=tenant_id,
            )
            if current is None:
                raise PermissionError("batch job is not accessible")
            self._assert_resume_approval_matches(current, request)
            bundle = current.document_bundle
            if bundle is None:
                raise ApprovedStageResumeBlockedError(
                    "approved_resume.document_bundle_missing",
                    "The approved packet document bundle is unavailable.",
                )
            current.status = JobStatus.PROCESSING
            current.error = None
            orchestrator.save_job_with_lease(attempt, current)
            current.processing_start_time = current.processing_start_time or datetime.now()
            result = await self._run_approved_decision_with_lease(
                attempt,
                job=current,
                document_bundle=bundle,
            )
            self._validate_approved_resume_handoff(result, request)
            self._apply_approved_resume_result(current, result)
            orchestrator.heartbeat(
                attempt,
                lease_seconds=max(
                    _STAGE_LEASE_SECONDS,
                    _STAGE_PREPARATION_LEASE_SECONDS,
                ),
            )
            orchestrator.commit_approved_decision(
                attempt,
                {
                    "job_id": current.job_id,
                    "status": current.status.value,
                    "snapshot_sha256": request.snapshot_sha256,
                    "approval_id": request.approval_id,
                },
                job=current,
                approval_id=request.approval_id,
                snapshot_id=request.snapshot_id,
                snapshot_sha256=request.snapshot_sha256,
            )
            return self._approved_stage_resume_result(
                request,
                status=ApprovedStageResumeStatus.COMPLETED,
                job_status=current.status,
            )
        except ApprovalChangedError as exc:
            self._mark_changed_approval_reviewable(request)
            orchestrator.wait_for_review(attempt)
            raise ApprovedStageResumeBlockedError(
                "approved_resume.stale_approval",
                "The approved packet revision changed before decisions were committed.",
            ) from exc
        except ApprovedSnapshotHandoffBlockedError as exc:
            self._mark_approved_resume_reviewable(
                request,
                "The approved snapshot handoff requires review before decisions resume.",
            )
            orchestrator.wait_for_review(attempt)
            issue_id = (
                exc.handoff.issues[0].issue_id
                if exc.handoff.issues
                else "approved_resume.handoff_not_ready"
            )
            raise ApprovedStageResumeBlockedError(
                issue_id,
                "The approved snapshot handoff requires review before decisions resume.",
            ) from exc
        except LineSetIntegrityBlockedError as exc:
            self._mark_approved_resume_reviewable(
                request,
                "Line-set integrity requires review before decisions resume.",
                integrity_report=exc.report,
            )
            orchestrator.wait_for_review(attempt)
            issue_id = (
                exc.report.blocking_issue_ids[0]
                if exc.report.blocking_issue_ids
                else "approved_resume.line_set_blocked"
            )
            raise ApprovedStageResumeBlockedError(
                issue_id,
                "Line-set integrity requires review before decisions resume.",
            ) from exc
        except ApprovedStageResumeBlockedError as exc:
            if exc.issue_id == "approved_resume.stale_approval":
                self._mark_changed_approval_reviewable(request)
            else:
                self._mark_approved_resume_reviewable(request, str(exc))
            orchestrator.wait_for_review(attempt)
            raise
        except LeaseLostError:
            raise
        except Exception:
            self._mark_approved_resume_reviewable(
                request,
                _APPROVED_DECISION_FAILURE_MESSAGE,
            )
            orchestrator.fail(attempt, "approved decision stage failed")
            raise

    async def _run_approved_decision_with_lease(
        self,
        attempt: StageAttempt,
        *,
        job: BatchJob,
        document_bundle: DocumentBundle,
    ) -> BatchDecisionPipelineResult:
        """Run approved provider work while renewing and enforcing its lease."""

        processing = asyncio.create_task(
            self.decision_pipeline.run(
                job=job,
                document_bundle=document_bundle,
                language=job.language,
                classifier=self.declaration_classifier,
                document_code_expansion_provider=self.document_code_expansion_provider,
                valuation_provider=(
                    self.declaration_valuation_provider
                    or self.valuator.valuation_orchestrator
                ),
                origin_rule_provider=self.declaration_origin_rule_provider,
                taric_risk_provider=self.declaration_taric_risk_provider,
            )
        )
        stop_heartbeat = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._renew_stage_lease(attempt, stop_heartbeat)
        )
        try:
            completed, _pending = await asyncio.wait(
                {processing, heartbeat},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if heartbeat in completed:
                await heartbeat
                raise LeaseLostError("approved-stage lease heartbeat stopped unexpectedly")
            return await processing
        finally:
            stop_heartbeat.set()
            if not processing.done():
                processing.cancel()
            await asyncio.gather(processing, return_exceptions=True)
            await asyncio.gather(heartbeat, return_exceptions=True)

    def schedule_approved_job_resume(
        self,
        job_id: str,
        *,
        owner_id: str,
        tenant_id: str = "default",
    ) -> ApprovedStageResumeResult:
        """Durably enqueue and asynchronously run the current approved snapshot."""

        repository = self.job_repository
        orchestrator = self.stage_orchestrator
        if repository is None or orchestrator is None:
            raise RuntimeError("approved-stage resume requires durable batch storage")
        job = repository.get_scoped(
            job_id,
            owner_id=owner_id,
            tenant_id=tenant_id,
        )
        if job is None:
            raise PermissionError("batch job is not accessible")
        try:
            request = self._approved_stage_resume_request(job)
        except ApprovedStageResumeBlockedError as exc:
            self._mark_unresumable_job_reviewable(repository, job, str(exc))
            raise
        stage = orchestrator.enqueue(
            job_id,
            _APPROVED_DECISION_STAGE,
            request,
            stage_version=_APPROVED_DECISION_STAGE_VERSION,
        )
        stage = self._requeue_approved_decision_if_waiting(orchestrator, stage)
        if stage.state is StageState.COMPLETED:
            return self._approved_stage_resume_result(
                request,
                status=ApprovedStageResumeStatus.ALREADY_COMPLETED,
                job_status=job.status,
            )
        if stage.state in {
            StageState.BLOCKED,
            StageState.CANCELLED,
        }:
            raise ApprovedStageResumeBlockedError(
                "approved_resume.stage_not_runnable",
                "The approved decision stage requires operator review before retry.",
            )
        if job.status not in {
            JobStatus.AWAITING_REVIEW,
            JobStatus.BLOCKED_BEFORE_DECISION,
            JobStatus.PROCESSING,
            JobStatus.COMPLETE,
        }:
            raise ApprovedStageResumeBlockedError(
                "approved_resume.invalid_job_status",
                "Only an awaiting-review packet can enter the approved decision stage.",
            )
        self._launch_approved_job_resume(request)
        return self._approved_stage_resume_result(
            request,
            status=ApprovedStageResumeStatus.IN_PROGRESS,
            job_status=job.status,
        )

    def _launch_approved_job_resume(
        self,
        request: ApprovedStageResumeRequest,
    ) -> bool:
        """Launch at most one local worker for an approval-bound stage input."""

        worker_key = request.approval_id
        with self._lock:
            existing = self._active_approved_resume_threads.get(worker_key)
            if existing is not None and existing.is_alive():
                return False
            thread = threading.Thread(
                target=self._run_approved_job_resume,
                args=(request,),
                daemon=True,
                name=f"batch-approved-{request.job_id[:8]}",
            )
            self._active_approved_resume_threads[worker_key] = thread
            try:
                thread.start()
            except Exception:
                self._active_approved_resume_threads.pop(worker_key, None)
                raise
        return True

    @staticmethod
    def _requeue_approved_decision_if_waiting(
        orchestrator: DurableStageOrchestrator,
        stage: StageAttempt,
    ) -> StageAttempt:
        """Move a parked approved-decision stage back onto the runnable queue."""

        if stage.state is not StageState.REVIEW_WAIT:
            return stage
        return orchestrator.resume(stage.job_id, stage.stage, stage.input_key)

    def _run_approved_job_resume(self, request: ApprovedStageResumeRequest) -> None:
        """Run one approved decision resume in an isolated event loop."""

        async def run_and_close() -> None:
            from customs_assistant.core.llm_providers import close_current_loop_openai_clients
            try:
                await self.resume_approved_job(
                    request.job_id,
                    owner_id=request.owner_id,
                    tenant_id=request.tenant_id,
                )
            finally:
                await close_current_loop_openai_clients()

        try:
            asyncio.run(run_and_close())
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "batch.approved_resume_worker_stopped",
                error=exc,
            )
            if exc.__cause__ is not None:
                log_safe_event(logger, logging.WARNING, "batch.approved_resume_transport_cause",
                               error=exc.__cause__)
        finally:
            with self._lock:
                if self._active_approved_resume_threads.get(
                    request.approval_id
                ) is threading.current_thread():
                    self._active_approved_resume_threads.pop(request.approval_id, None)

    def _mark_approved_resume_reviewable(
        self,
        request: ApprovedStageResumeRequest,
        safe_message: str,
        *,
        integrity_report: LineSetIntegrityReport | None = None,
    ) -> None:
        """Persist a retryable reviewer-visible error without reviving stale approval."""

        repository = self.job_repository
        if repository is None:
            return
        latest = repository.get_scoped(
            request.job_id,
            owner_id=request.owner_id,
            tenant_id=request.tenant_id,
        )
        if latest is None:
            return
        try:
            self._assert_resume_approval_matches(latest, request)
        except ApprovedStageResumeBlockedError:
            return
        latest.status = JobStatus.AWAITING_REVIEW
        latest.error = safe_message
        if integrity_report is not None:
            latest.line_set_integrity = integrity_report
        latest.restore_failed_draft_inputs(overlay_existing=True)
        self._save_reviewable_job(repository, latest)

    def _mark_changed_approval_reviewable(
        self,
        request: ApprovedStageResumeRequest,
    ) -> None:
        """Return a concurrently reopened approval to an explicit review state."""

        repository = self.job_repository
        if repository is None:
            return
        latest = repository.get_scoped(
            request.job_id,
            owner_id=request.owner_id,
            tenant_id=request.tenant_id,
        )
        if latest is None:
            return
        ledger = latest.packet_snapshot_ledger
        if ledger is not None and ledger.active_approval is not None:
            # A later approved revision is already responsible for its own
            # stage. The older worker must not replace its pending state or
            # reviewer-visible error while it exits as stale.
            return
        latest.status = JobStatus.AWAITING_REVIEW
        latest.error = "The approved packet revision changed; review is required."
        self._save_reviewable_job(repository, latest)

    @staticmethod
    def _mark_unresumable_job_reviewable(
        repository: BatchJobRepository,
        job: BatchJob,
        safe_message: str,
    ) -> None:
        """Repair a pre-claim processing state when approval is no longer resumable."""

        if job.status is not JobStatus.PROCESSING:
            return
        job.status = JobStatus.AWAITING_REVIEW
        job.error = safe_message
        BatchProcessor._save_reviewable_job(repository, job)

    @staticmethod
    def _save_reviewable_job(
        repository: BatchJobRepository,
        job: BatchJob,
    ) -> None:
        """Save a review-state transition without overwriting newer commands."""

        expected_revision = (
            job.packet_review_command_log.revision
            if job.packet_review_command_log is not None
            else 0
        )
        try:
            repository.save_reviewed(job, expected_revision=expected_revision)
        except ReviewRevisionConflict:
            return

    @staticmethod
    def _approved_stage_resume_request(job: BatchJob) -> ApprovedStageResumeRequest:
        """Build a durable request from the exact active packet approval."""

        ledger = job.packet_snapshot_ledger
        if ledger is None or not ledger.snapshots:
            raise ApprovedStageResumeBlockedError(
                "approved_resume.review_state_missing",
                "Packet review state is unavailable.",
            )
        approval = ledger.active_approval
        if approval is None:
            issue_id = (
                "approved_resume.stale_approval"
                if ledger.approvals
                else "approved_resume.snapshot_not_approved"
            )
            raise ApprovedStageResumeBlockedError(
                issue_id,
                "The current packet snapshot does not have an active approval.",
            )
        return ApprovedStageResumeRequest(
            job_id=job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
            snapshot_id=approval.snapshot_id,
            snapshot_sha256=approval.snapshot_sha256,
            approval_id=approval.approval_id,
        )

    @staticmethod
    def _assert_resume_approval_matches(
        job: BatchJob,
        request: ApprovedStageResumeRequest,
    ) -> None:
        """Fail closed when the persisted approval changed after stage enqueue."""

        ledger = job.packet_snapshot_ledger
        approval = ledger.active_approval if ledger is not None else None
        if (
            approval is None
            or approval.approval_id != request.approval_id
            or approval.snapshot_id != request.snapshot_id
            or approval.snapshot_sha256 != request.snapshot_sha256
        ):
            raise ApprovedStageResumeBlockedError(
                "approved_resume.stale_approval",
                "The approved packet revision changed before decisions started.",
            )

    @staticmethod
    def _validate_approved_resume_handoff(
        result: BatchDecisionPipelineResult,
        request: ApprovedStageResumeRequest,
    ) -> None:
        """Require the decision result to remain bound to the requested approval."""

        handoff = result.approved_snapshot_handoff
        if (
            handoff is None
            or handoff.status != "ready"
            or handoff.approval_id != request.approval_id
            or handoff.snapshot_id != request.snapshot_id
            or handoff.snapshot_sha256 != request.snapshot_sha256
        ):
            raise ApprovedStageResumeBlockedError(
                "approved_resume.handoff_not_ready",
                "The decision pipeline did not consume the active approved snapshot.",
            )

    def _apply_approved_resume_result(
        self,
        job: BatchJob,
        result: BatchDecisionPipelineResult,
    ) -> None:
        """Project one approved decision result onto its durable batch job."""

        bundle = job.document_bundle
        if bundle is None:
            raise ApprovedStageResumeBlockedError(
                "approved_resume.document_bundle_missing",
                "The approved packet document bundle is unavailable.",
            )
        job.normalized_declaration_lines = result.normalized_lines
        job.declaration_line_groups = result.line_groups
        job.classification_workbenches = result.classification_workbenches
        job.declaration_classification_workbenches = result.classification_workbenches
        job.declaration_origin_preferences = result.origin_preferences
        job.declaration_taric_enrichments = result.taric_enrichments
        job.declaration_group_taric_statuses = result.group_taric_statuses
        job.declaration_valuation_worksheet = result.valuation_worksheet
        job.declaration_completeness_resolution = result.completeness_resolution
        job.decision_synthesis = result.synthesis
        job.domain_failures = result.domain_failures
        job.domain_failure_history = _merge_domain_failure_history(job, result.domain_failures)
        job.provider_report = result.provider_report
        job.line_set_integrity = result.line_set_integrity
        job.approved_extraction_handoff = result.approved_snapshot_handoff
        if result.approved_snapshot_handoff is not None:
            job.decision_output_snapshot_id = result.approved_snapshot_handoff.snapshot_id
            job.decision_output_snapshot_sha256 = result.approved_snapshot_handoff.snapshot_sha256
        job.decision_outputs_stale = False
        job.derived_snapshot_artifacts = result.derived_snapshot_artifacts
        job.items = result.processed_items
        job.total_items = len(result.normalized_lines)
        job.processed_items = len(result.processed_items)
        integrity_blocked = (
            result.line_set_integrity is not None
            and result.line_set_integrity.status is LineSetIntegrityStatus.BLOCKED
        )
        if not result.normalized_lines:
            job.status = JobStatus.BLOCKED_BEFORE_DECISION
            job.error = _NO_NORMALIZED_LINES_MESSAGE
            outcome = "blocked"
            blocker_reason = _NO_NORMALIZED_LINES_MESSAGE
        elif result.domain_failures or integrity_blocked:
            job.status = JobStatus.AWAITING_REVIEW
            job.error = (
                _PARTIAL_DECISION_REVIEW_MESSAGE if result.domain_failures else None
            )
            outcome = "partial"
            blocker_reason = job.error
        else:
            job.status = JobStatus.COMPLETE
            job.error = None
            outcome = "complete"
            blocker_reason = None
        if result.normalized_lines:
            if job.packet_finalization.status is PacketFinalizationStatus.FAILED:
                job.packet_finalization_history.append(job.packet_finalization.model_copy(deep=True))
            now = datetime.now()
            job.packet_finalization.stage = PacketFinalizationStage.COMPLETE
            job.packet_finalization.status = PacketFinalizationStatus.COMPLETE
            job.packet_finalization.percent = 100
            job.packet_finalization.safe_message = "Packet finalization completed after review."
            job.packet_finalization.updated_at = now
            job.packet_finalization.completed_at = now
        job.packet_decision_trace = build_packet_decision_trace(
            job_id=job.job_id,
            status=job.status.value,
            language=job.language,
            document_bundle=bundle,
            validation_report=job.document_validation_report,
            outcome=outcome,
            blocker_reason=blocker_reason,
            domain_failures=result.domain_failures,
            normalized_lines=result.normalized_lines,
            classification_dossiers=result.classification_workbenches,
            taric_enrichments=result.taric_enrichments,
            valuation_worksheet=result.valuation_worksheet,
            origin_workbench=result.origin_preferences,
            decision_synthesis=result.synthesis,
            regulatory_context=job.regulatory_context,
        )
        _refresh_job_domain_readiness(job)

    @staticmethod
    def _approved_stage_resume_result(
        request: ApprovedStageResumeRequest,
        *,
        status: ApprovedStageResumeStatus,
        job_status: JobStatus,
    ) -> ApprovedStageResumeResult:
        """Return a typed response bound to the approved stage input."""

        return ApprovedStageResumeResult(
            job_id=request.job_id,
            owner_id=request.owner_id,
            tenant_id=request.tenant_id,
            snapshot_id=request.snapshot_id,
            snapshot_sha256=request.snapshot_sha256,
            approval_id=request.approval_id,
            status=status,
            job_status=job_status,
        )

    def snapshot_jobs(self) -> list[BatchJob]:
        """Return deep-copied jobs for read-only operations dashboards.

        Returns:
            Batch job snapshots copied while holding the processor lock.
        """

        with self._lock:
            if isinstance(self.jobs, BatchJobRepository):
                # Historical schemas may no longer validate. Keep the payload
                # for recovery while allowing readable jobs onto the dashboard.
                jobs = [self.jobs.try_get(job_id) for job_id in self.jobs]
                unreadable_count = sum(job is None for job in jobs)
                if unreadable_count:
                    logger.warning("batch.operations.unreadable_jobs count=%d", unreadable_count)
                return [job.model_copy(deep=True) for job in jobs if job is not None]
            return [job.model_copy(deep=True) for job in self.jobs.values()]

    def save_reviewed_job(self, job: BatchJob, *, expected_revision: int) -> None:
        """Persist an already owner-authorized reviewed job update."""

        with self._lock:
            if self.job_repository is not None:
                self.job_repository.save_reviewed(job, expected_revision=expected_revision)
            else:
                commands = job.packet_review_command_log.commands if job.packet_review_command_log else []
                current = self.jobs.get(job.job_id)
                if (commands and commands[-1].reason == "explicit_draft_review_confirmation"
                        and current is not None
                        and current.provisional_decision_preview != job.provisional_decision_preview):
                    raise ValueError("revision_changed")
                self.jobs[job.job_id] = job

        from customs_assistant.observability.journey import journey_context
        from customs_assistant.observability.logger import emit_event
        from customs_assistant.observability.models import TelemetryStatus
        command_log = job.packet_review_command_log
        if command_log and command_log.revision > expected_revision:
            with journey_context(session_id=job.owner_id, job_id=job.job_id):
                emit_event("batch.review.saved", status=TelemetryStatus.SUCCESS,
                           safe_details={"revision": command_log.revision, "expected_revision": expected_revision})

    def save_authorized_job(self, job: BatchJob) -> None:
        """Persist a non-command route mutation after scoped authorization."""

        with self._lock:
            if self.job_repository is not None:
                current = self.job_repository.get_scoped(
                    job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id
                )
                if current is None:
                    raise PermissionError("batch job is not accessible")
                self.job_repository.save(job)
            else:
                self.jobs[job.job_id] = job

    def save_authorized_item(
        self, job: BatchJob, *, item_index: int,
        expected_item: ProcessedLineItem | None = None,
    ) -> bool:
        """Persist an item, optionally checking the lookup's original input state."""

        with self._lock:
            from customs_assistant.batch.declaration_classification import synchronize_manual_classification
            synchronize_manual_classification(job, item_index=item_index)
            if self.job_repository is not None:
                return self.job_repository.save_item(
                    job, item_index=item_index, expected_item=expected_item,
                )
            from customs_assistant.batch.provisional_decision import preview_view, retain_preview_edits
            stored = self.jobs.get(job.job_id)
            persisted = preview_view(stored) if stored is not None else None
            if expected_item is not None and (
                persisted is None
                or item_index >= len(persisted.items)
                or persisted.items[item_index].model_dump() != expected_item.model_dump()
                or persisted.regulatory_context != job.regulatory_context
                or persisted.regulatory_effective_date != job.regulatory_effective_date
                or persisted.packet_snapshot_ledger != job.packet_snapshot_ledger
            ):
                return False
            if persisted is not None:
                persisted.items[item_index] = job.items[item_index].model_copy(deep=True)
                synchronize_manual_classification(persisted, item_index=item_index)
                self.jobs[job.job_id] = retain_preview_edits(stored, persisted)
            else:
                self.jobs[job.job_id] = job
            return True

    def save_authorized_draft_values(self, job: BatchJob, *, expected_job: BatchJob) -> bool:
        """Save a header amount allocation atomically after scoped authorization."""
        with self._lock:
            if self.job_repository is not None:
                return self.job_repository.save_draft_values(job, expected_job=expected_job)
            from customs_assistant.batch.provisional_decision import preview_view, retain_preview_edits
            stored = self.jobs.get(job.job_id)
            persisted = preview_view(stored) if stored is not None else None
            if (persisted is None or persisted.items != expected_job.items
                    or persisted.regulatory_context != expected_job.regulatory_context
                    or persisted.regulatory_effective_date != expected_job.regulatory_effective_date
                    or persisted.packet_snapshot_ledger != expected_job.packet_snapshot_ledger):
                return False
            if len(persisted.items) != len(job.items) or any(
                (before.source_line_id, before.line_id, before.line_number) != (after.source_line_id, after.line_id, after.line_number)
                for before, after in zip(persisted.items, job.items)
            ):
                raise ValueError("batch item identity changed")
            for before, after in zip(persisted.items, job.items):
                before.draft_valuation_state = after.draft_valuation_state.model_copy(deep=True) if after.draft_valuation_state else None
                before.draft_valuation_override_records = list(after.draft_valuation_override_records)
                before.customs_value = after.customs_value
                before.duty_amount = after.duty_amount
                before.user_edited = after.user_edited
            self.jobs[job.job_id] = retain_preview_edits(stored, persisted)
            return True

    def update_item(self, job_id: str, line_number: int, updates: dict) -> bool:
        """Update a specific line item (user edit)."""
        with self._lock:
            job = self.jobs.get(job_id)
            if not job:
                return False

            for item in job.items:
                if item.line_number == line_number:
                    # Update fields
                    item.user_edited = True
                    for k, v in updates.items():
                        if hasattr(item, k):
                            # Convert string confidence values to enum
                            if k in (
                                "classification_confidence",
                                "origin_confidence",
                                "valuation_confidence",
                            ) and isinstance(v, str):
                                try:
                                    v = ConfidenceLevel(v.lower())
                                except ValueError:
                                    log_safe_event(
                                        logger,
                                        logging.WARNING,
                                        "batch.invalid_confidence_update",
                                        content=f"{k}|{v}",
                                    )
                                    continue
                            setattr(item, k, v)
                    if self.job_repository is not None:
                        self.job_repository.save(job)
                    return True
            return False

    def _update_eta(self, job: BatchJob):
        """Update estimated completion time based on processing progress."""
        if not job.processing_start_time or job.processed_items == 0:
            return

        elapsed = datetime.now() - job.processing_start_time
        if job.processed_items > 0 and job.total_items > job.processed_items:
            avg_time_per_item = elapsed / job.processed_items
            remaining_items = job.total_items - job.processed_items
            estimated_remaining = avg_time_per_item * remaining_items
            job.estimated_completion_time = datetime.now() + estimated_remaining

    def _checkpoint_progress(self, job: BatchJob) -> None:
        """Persist one atomic, monotonic in-flight checkpoint when durable."""

        if self.job_repository is not None:
            self.job_repository.save_progress(job)

    def _reset_extraction_progress(
        self,
        job: BatchJob,
        *,
        stage_attempt: StageAttempt | None = None,
    ) -> bool:
        """Persist a retry reset even when counters move backward."""

        if self.job_repository is not None:
            return self.job_repository.reset_extraction_progress(
                job, stage_attempt=stage_attempt
            )
        return True

    @traced_job("batch_processing")
    async def _process_job(
        self,
        job_id: str,
        invoice: UploadedInvoice,
        *,
        stage_attempt: StageAttempt | None = None,
    ) -> None:
        """Main processing pipeline with progressive updates."""
        with self._lock:
            job = self.jobs[job_id]
        language = job.language
        persist_final = True

        try:
            validation_report = invoice.document_validation_report
            validation_engine = DocumentValidationEngine()
            packet_consistency_report = job.packet_consistency_report
            if invoice.document_bundle is not None and packet_consistency_report is None:
                packet_consistency_report = await review_packet_consistency(
                    invoice.document_bundle,
                    language=language,
                    semantic_reviewer=SemanticPacketReviewer(deployment_profile=resolve_extraction_profile(job.extraction_profile_name)),
                )
            if validation_report is None and invoice.document_bundle is not None:
                expected_document_keys = infer_expected_document_keys(
                    invoice.document_bundle,
                    workflow=job.trade_direction or "import",
                )
                validation_report = validation_engine.validate(
                    invoice.document_bundle,
                    expected_document_keys=expected_document_keys,
                    packet_consistency_report=packet_consistency_report,
                )
            if validation_report is not None and packet_consistency_report is not None:
                validation_report = validation_engine.merge_packet_consistency_report(
                    validation_report,
                    packet_consistency_report,
                )
            if validation_report is not None and invoice.document_bundle is not None:
                validation_report = validation_engine.validate_pre_decision(
                    invoice.document_bundle,
                    existing_report=validation_report,
                )
            if validation_report is not None:
                packet_review_summary = build_packet_review_summary(validation_report)
                packet_review_queue = _build_observed_packet_review_queue(
                    validation_report,
                    document_bundle=invoice.document_bundle,
                )
                packet_readiness = _build_observed_packet_readiness(
                    packet_review_queue,
                    required_documents_present=validation_report.can_process,
                    document_bundle=invoice.document_bundle,
                    validation_report=validation_report,
                )
                with self._lock:
                    job.document_bundle = invoice.document_bundle
                    job.document_validation_report = validation_report
                    job.packet_consistency_report = packet_consistency_report
                    job.packet_review_summary = packet_review_summary
                    job.packet_review_queue = packet_review_queue
                    job.packet_readiness = packet_readiness
                    _ensure_packet_review_state(job)
                    _refresh_job_domain_readiness(job)
                    self._checkpoint_progress(job)
                    if invoice.supporting_context is not None:
                        job.supporting_context = invoice.supporting_context
                if (
                    validation_report.status == DocumentValidationStatus.BLOCKED
                    or not validation_report.can_process
                ) and not requires_approved_extraction_handoff(
                    job.packet_snapshot_ledger
                ):
                    message = _blocking_validation_message(validation_report)
                    packet_decision_trace = (
                        build_packet_decision_trace(
                            job_id=job_id,
                            status=JobStatus.BLOCKED_BEFORE_DECISION.value,
                            language=language,
                            document_bundle=invoice.document_bundle,
                            validation_report=validation_report,
                            outcome="blocked",
                            blocker_reason=message,
                            regulatory_context=job.regulatory_context,
                        )
                        if invoice.document_bundle is not None
                        else None
                    )
                    log_safe_event(
                        logger,
                        logging.WARNING,
                        "batch.job_blocked_before_processing",
                        content=message,
                    )
                    with self._lock:
                        job.status = JobStatus.BLOCKED_BEFORE_DECISION
                        job.error = message
                        job.total_items = 0
                        job.processed_items = 0
                        job.packet_decision_trace = packet_decision_trace
                        _refresh_job_domain_readiness(job)
                    return

            # DocumentBundle is authoritative for multi-document customs packs. Do not
            # route document-bundle jobs through legacy ProcessedLineItem classification.
            # BatchProcessor remains the job runner and UI compatibility adapter here.
            if invoice.document_bundle is not None:
                with self._lock:
                    job.document_bundle = invoice.document_bundle
                    if validation_report is not None:
                        job.document_validation_report = validation_report
                        job.packet_review_summary = build_packet_review_summary(
                            validation_report
                        )
                        job.packet_review_queue = _build_observed_packet_review_queue(
                            validation_report,
                            document_bundle=invoice.document_bundle,
                        )
                        job.packet_readiness = _build_observed_packet_readiness(
                            job.packet_review_queue,
                            required_documents_present=(
                                validation_report.can_process
                            ),
                            document_bundle=invoice.document_bundle,
                            validation_report=validation_report,
                        )
                    if invoice.supporting_context is not None:
                        job.supporting_context = invoice.supporting_context
                    job.processing_start_time = datetime.now()
                    _ensure_packet_review_state(job)
                    _refresh_job_domain_readiness(job)
                    _approve_ocr_verified_packet(job, invoice)
                    self._checkpoint_progress(job)

                    ledger = job.packet_snapshot_ledger
                    if (
                        requires_approved_extraction_handoff(ledger)
                        and ledger is not None
                        and ledger.active_approval is None
                    ):
                        job.approved_extraction_handoff = (
                            build_approved_extraction_snapshot_handoff(
                                ledger=ledger,
                                normalization=DeclarationLineNormalizationResult(),
                                bundle=invoice.document_bundle,
                                command_log=job.packet_review_command_log,
                                change_events=job.line_set_change_events,
                            )
                        )
                        job.status = JobStatus.AWAITING_REVIEW
                        job.error = None
                        job.total_items = len(ledger.current_snapshot.reviewed_rows)
                        job.processed_items = 0
                        self._checkpoint_progress(job)
                        return

                    decision_gate = build_material_approval_gate(job)
                    decision_blocker = next(
                        (
                            blocker
                            for blocker in decision_gate.blockers
                            if blocker.blocks_stage == "decision"
                        ),
                        None,
                    )
                    if decision_blocker is not None:
                        job.status = JobStatus.AWAITING_REVIEW
                        job.error = (
                            "Resolve the highlighted packet inconsistency before "
                            "classification."
                        )
                        self._checkpoint_progress(job)
                        return

                try:
                    result = await self.decision_pipeline.run(
                        job=job,
                        document_bundle=invoice.document_bundle,
                        language=language,
                        classifier=self.declaration_classifier,
                        document_code_expansion_provider=self.document_code_expansion_provider,
                        valuation_provider=(
                            self.declaration_valuation_provider
                            or self.valuator.valuation_orchestrator
                        ),
                        origin_rule_provider=self.declaration_origin_rule_provider,
                        taric_risk_provider=self.declaration_taric_risk_provider,
                    )
                except (LineSetIntegrityBlockedError, ApprovedSnapshotHandoffBlockedError) as exc:
                    with self._lock:
                        if isinstance(exc, LineSetIntegrityBlockedError):
                            job.line_set_integrity = exc.report
                        job.status = JobStatus.BLOCKED_BEFORE_DECISION
                        job.error = str(exc)
                        for item in job.items:
                            if item.origin_country is None:
                                item.origin_country = _pending_origin_country_from_bundle(
                                    invoice.document_bundle
                                )
                        job.total_items = len(job.normalized_declaration_lines)
                        job.processed_items = 0
                        job.packet_decision_trace = build_packet_decision_trace(
                            job_id=job_id,
                            status=JobStatus.BLOCKED_BEFORE_DECISION.value,
                            language=language,
                            document_bundle=invoice.document_bundle,
                            validation_report=job.document_validation_report,
                            outcome="blocked",
                            blocker_reason=str(exc),
                            normalized_lines=job.normalized_declaration_lines,
                            regulatory_context=job.regulatory_context,
                        )
                        _refresh_job_domain_readiness(job)
                        self._checkpoint_progress(job)
                    return
                _log_decision_pipeline_selected(
                    "hardened_document_bundle",
                    _decision_pipeline_evidence_counts(result.normalized_lines),
                )
                with self._lock:
                    job.normalized_declaration_lines = result.normalized_lines
                    job.declaration_line_groups = result.line_groups
                    job.classification_workbenches = result.classification_workbenches
                    job.declaration_classification_workbenches = result.classification_workbenches
                    job.declaration_origin_preferences = result.origin_preferences
                    job.declaration_taric_enrichments = result.taric_enrichments
                    job.declaration_group_taric_statuses = result.group_taric_statuses
                    job.declaration_valuation_worksheet = result.valuation_worksheet
                    job.declaration_completeness_resolution = result.completeness_resolution
                    job.decision_synthesis = result.synthesis
                    job.domain_failures = result.domain_failures
                    job.domain_failure_history = _merge_domain_failure_history(job, result.domain_failures)
                    job.provider_report = result.provider_report
                    job.line_set_integrity = result.line_set_integrity
                    job.items = result.processed_items
                    if result.approved_snapshot_handoff is not None:
                        job.decision_output_snapshot_id = result.approved_snapshot_handoff.snapshot_id
                        job.decision_output_snapshot_sha256 = result.approved_snapshot_handoff.snapshot_sha256
                    job.decision_outputs_stale = False
                    job.total_items = len(result.normalized_lines)
                    job.processed_items = len(result.processed_items)
                    if not result.normalized_lines:
                        if job.document_validation_report is not None:
                            job.document_validation_report = validation_engine.validate_pre_decision(
                                invoice.document_bundle,
                                existing_report=job.document_validation_report,
                            )
                            job.packet_review_summary = build_packet_review_summary(
                                job.document_validation_report
                            )
                            job.packet_review_queue = _build_observed_packet_review_queue(
                                job.document_validation_report,
                                document_bundle=invoice.document_bundle,
                            )
                            job.packet_readiness = _build_observed_packet_readiness(
                                job.packet_review_queue,
                                required_documents_present=job.document_validation_report.can_process,
                                document_bundle=invoice.document_bundle,
                                validation_report=job.document_validation_report,
                            )
                        job.status = JobStatus.BLOCKED_BEFORE_DECISION
                        job.error = _NO_NORMALIZED_LINES_MESSAGE
                        job.packet_decision_trace = build_packet_decision_trace(
                            job_id=job_id,
                            status=JobStatus.BLOCKED_BEFORE_DECISION.value,
                            language=language,
                            document_bundle=invoice.document_bundle,
                            validation_report=job.document_validation_report,
                            outcome="blocked",
                            blocker_reason=_NO_NORMALIZED_LINES_MESSAGE,
                            normalized_lines=result.normalized_lines,
                            classification_dossiers=result.classification_workbenches,
                            taric_enrichments=result.taric_enrichments,
                            valuation_worksheet=result.valuation_worksheet,
                            origin_workbench=result.origin_preferences,
                            decision_synthesis=result.synthesis,
                            regulatory_context=job.regulatory_context,
                        )
                        _refresh_job_domain_readiness(job)
                        return
                    if result.domain_failures:
                        job.status = JobStatus.AWAITING_REVIEW
                        job.error = _PARTIAL_DECISION_REVIEW_MESSAGE
                        outcome = "partial"
                        blocker_reason = _PARTIAL_DECISION_REVIEW_MESSAGE
                    else:
                        job.status = JobStatus.COMPLETE
                        job.error = None
                        outcome = "complete"
                        blocker_reason = None
                    job.packet_decision_trace = build_packet_decision_trace(
                        job_id=job_id,
                        status=job.status.value,
                        language=language,
                        document_bundle=invoice.document_bundle,
                        validation_report=job.document_validation_report,
                        outcome=outcome,
                        blocker_reason=blocker_reason,
                        domain_failures=result.domain_failures,
                        normalized_lines=result.normalized_lines,
                        classification_dossiers=result.classification_workbenches,
                        taric_enrichments=result.taric_enrichments,
                        valuation_worksheet=result.valuation_worksheet,
                        origin_workbench=result.origin_preferences,
                        decision_synthesis=result.synthesis,
                        regulatory_context=job.regulatory_context,
                    )
                    _refresh_job_domain_readiness(job)
                    self._update_eta(job)
                return

            _log_decision_pipeline_selected(
                "legacy_invoice_extraction",
                _DecisionPipelineEvidenceCounts(),
            )

            # 1. Extract Items (OCR/LLM)
            logger.info("Extracting items from uploaded invoice")
            raw_items, invoice_date = await self.extractor.extract_items(
                invoice,
                rate_limiter=self.rate_limiter,
                language=language,
            )

            # Store invoice date on job only when reliably extracted.
            with self._lock:
                job.invoice_date = invoice_date
                self._checkpoint_progress(job)
            if not invoice_date:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "batch.invoice_date_missing",
                    content=invoice.filename,
                )

            # 1b. Extract structured context from linked supporting documents.
            # ``supporting_docs_context`` is scoped before submission so unrelated
            # uploads cannot add freight/origin/classification evidence.
            # Legacy supporting context is scoped to simple uploads only; it must not
            # become classification evidence for DocumentBundle packs.
            ctx_for_support = (
                invoice.supporting_docs_context or invoice.additional_context
            )
            if ctx_for_support and len(ctx_for_support.strip()) > 20:
                logger.info(
                    f"Extracting structured context from supporting docs ({len(ctx_for_support)} chars)"
                )
                job_supporting_context = await self.valuator.extract_supporting_context(
                    ctx_for_support,
                    language=language,
                )
                job_supporting_context = merge_supporting_context(
                    job_supporting_context,
                    invoice.supporting_context,
                )
                with self._lock:
                    job.supporting_context = job_supporting_context
                    self._checkpoint_progress(job)
            elif invoice.supporting_context is not None:
                with self._lock:
                    job.supporting_context = invoice.supporting_context
                    self._checkpoint_progress(job)

            with self._lock:
                # Extraction recovery always rebuilds this attempt's deterministic
                # item projection. Persisted partial appends from a crashed attempt
                # must never become input to the next attempt.
                job.items = []
                job.processed_items = 0
                job.total_items = len(raw_items)
                job.processing_start_time = datetime.now()
                if not self._reset_extraction_progress(
                    job, stage_attempt=stage_attempt
                ):
                    persist_final = False
                    logger.info("Skipped stale extraction retry for terminal job %s", job_id)
                    return
            logger.info(f"Extracted {job.total_items} items")

            # Create initial ProcessedLineItems
            for i, raw in enumerate(raw_items, 1):
                item = ProcessedLineItem(
                    line_number=i,
                    description=raw.get("description", "Unknown Item"),
                    extraction_confidence=raw.get("extraction_confidence"),
                    source_provenance=list(raw.get("source_provenance", []) or []),
                    invoice_value=raw.get("value"),
                    currency=raw.get("currency") or "",
                    quantity=raw.get("quantity"),
                    unit=raw.get("unit"),
                    incoterm=raw.get("incoterm"),
                    origin_country=raw.get("origin_country"),
                    missing_information=list(raw.get("missing_information", []) or []),
                    manual_signoff_required=bool(
                        raw.get("manual_signoff_required", False)
                    ),
                    declaration_evidence_ids=_declaration_evidence_ids(
                        invoice.declaration_evidence_lineage
                    ),
                    declaration_source_types=_declaration_source_types(
                        invoice.declaration_evidence_lineage
                    ),
                    declaration_lineage_json=_declaration_lineage_json(
                        invoice.declaration_evidence_lineage
                    ),
                )
                logger.debug(
                    f"Extracted item {i}: desc='{item.description[:80]}', "
                    f"value={item.invoice_value}, currency={item.currency}, "
                    f"incoterm={item.incoterm}, origin={item.origin_country}"
                )
                with self._lock:
                    job.items.append(item)
                    self._checkpoint_progress(job)

            # 2. Process each item with rate limiting and bounded concurrency
            # Use a semaphore to limit concurrent in-flight items
            concurrency_limit = 10
            semaphore = asyncio.Semaphore(concurrency_limit)
            completed_count = 0

            async def process_with_limit_and_notify(
                idx: int, item: ProcessedLineItem
            ) -> ProcessedLineItem | Exception:
                """Process item and update progress incrementally."""
                logger.info(
                    f"Processing item {idx + 1}/{len(job.items)}: {item.description[:50]}..."
                )
                await self.rate_limiter.acquire()
                async with semaphore:
                    try:
                        result = await self._process_single_item(item, job=job)
                        # Update processed count incrementally
                        nonlocal completed_count
                        with self._lock:
                            completed_count += 1
                            job.processed_items = completed_count
                            # Update ETA based on progress
                            self._update_eta(job)
                            # Update item status based on result
                            if isinstance(result, ProcessedLineItem):
                                if result.taric_code == "0000000000":
                                    result.status = ItemStatus.WARNING
                                    result.error_message = (
                                        "Classification failed - placeholder TARIC code"
                                    )
                                elif result.status == ItemStatus.REQUIRES_INPUT:
                                    pass
                                else:
                                    result.status = ItemStatus.SUCCESS
                            self._checkpoint_progress(job)
                        logger.info(
                            f"Completed item {idx + 1}/{len(job.items)} ({completed_count} total)"
                        )
                        return result
                    except Exception as e:
                        log_safe_event(
                            logger,
                            logging.ERROR,
                            "batch.item_processing_failed",
                            error=e,
                            metrics={"item_index": idx + 1},
                        )
                        with self._lock:
                            completed_count += 1
                            job.processed_items = completed_count
                            item.status = ItemStatus.ERROR
                            item.error_message = str(e)
                            self._checkpoint_progress(job)
                        return e

            # Process all items concurrently and aggregate results
            tasks = [
                process_with_limit_and_notify(idx, item)
                for idx, item in enumerate(job.items)
            ]
            results = await asyncio.gather(*tasks)

            # Final aggregation and status update
            with self._lock:
                self.aggregator.aggregate(job, results)
                self._checkpoint_progress(job)

        except asyncio.CancelledError:
            persist_final = False
            raise
        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "batch.job_processing_failed",
                error=e,
            )
            with self._lock:
                job.status = JobStatus.ERROR
                job.error = str(e)
        finally:
            if self.job_repository is not None and persist_final:
                if stage_attempt is None:
                    self.job_repository.save(job)
                elif self.stage_orchestrator is None:
                    raise LeaseLostError("durable stage orchestrator is unavailable")
                else:
                    self.stage_orchestrator.save_job_with_lease(stage_attempt, job)

    async def _process_single_item(
        self,
        item: ProcessedLineItem,
        job: BatchJob | None = None,
        language: str | None = None,
    ):
        """Process a single line item: Classify -> ECJ -> Origin -> Valuation."""
        # Note: the `assistant` object passed to inner classifiers is created
        # and managed inside BatchClassifier.

        # 1. Classification & Origin
        item = await self.classifier.classify_item(item, job=job, language=language)

        # 2. Valuation
        item = await self.valuator.valuate_item(item, job=job, language=language)

        return item
