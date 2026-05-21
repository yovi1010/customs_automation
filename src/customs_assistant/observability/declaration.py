"""Step-level telemetry helpers for the declaration workflow."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import TYPE_CHECKING, Self, TypeAlias

from pydantic import BaseModel, Field, field_validator, model_validator

from customs_assistant.observability.logger import build_event, emit_event
from customs_assistant.observability.metrics import metrics_registry
from customs_assistant.observability.models import (
    TelemetryContext,
    TelemetryEvent,
    TelemetrySeverity,
    TelemetryStatus,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

TelemetryMetadataValue: TypeAlias = str | int | float | bool | None
SOURCE_KEY_PATTERN = re.compile(r"[^a-z0-9]+")
ALLOWED_RETRIEVAL_SOURCE_KEYS = frozenset(
    {
        "audit",
        "bti",
        "classification",
        "content_repository",
        "declaration",
        "document",
        "ecj",
        "origin",
        "taric",
        "treaty",
        "valuation",
        "other",
    }
)
RETRIEVAL_SOURCE_KEY_ALIASES = {
    "bti_cache": "bti",
    "bti_decisions": "bti",
    "classification_rules": "classification",
    "declaration_context": "declaration",
    "document_evidence": "document",
    "ecj_rulings": "ecj",
    "origin_rules": "origin",
    "origin_treaties": "treaty",
    "taric_content": "taric",
    "taric_measures": "taric",
    "valuation_rules": "valuation",
}
SENSITIVE_SOURCE_PARTS = frozenset(
    {
        "address",
        "amount",
        "company",
        "customer",
        "invoice",
        "name",
        "raw",
        "supplier",
        "value",
    }
)


class DeclarationWorkflowStep(StrEnum):
    """Stable identifiers for the ideal declaration workflow steps."""

    DOCUMENT_INTAKE = "document_intake"
    FACT_EXTRACTION = "fact_extraction"
    LINE_NORMALIZATION = "line_normalization"
    CLASSIFICATION_WORKBENCH = "classification_workbench"
    TARIC_ENRICHMENT = "taric_enrichment"
    ORIGIN_PREFERENCE = "origin_preference"
    VALUATION_WORKSHEET = "valuation_worksheet"
    COMPLETENESS_RESOLVER = "completeness_resolver"
    HUMAN_APPROVAL = "human_approval"
    DECLARATION_EXPORT = "declaration_export"
    FILING_HANDOFF = "filing_handoff"


class DeclarationConfidenceBand(StrEnum):
    """Coarse confidence bands safe for operational telemetry."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    UNKNOWN = "unknown"


class DeclarationWorkflowStepDefinition(BaseModel):
    """Typed definition for one ideal declaration workflow step.

    Args:
        number: One-based ideal-flow step number.
        step: Stable step identifier.
        title: Human-readable step title.

    Returns:
        A validated declaration workflow step definition.

    Raises:
        pydantic.ValidationError: If the step definition is invalid.
    """

    number: int = Field(ge=1, le=11)
    step: DeclarationWorkflowStep
    title: str


DECLARATION_WORKFLOW_STEP_DEFINITIONS: tuple[DeclarationWorkflowStepDefinition, ...] = (
    DeclarationWorkflowStepDefinition(
        number=1,
        step=DeclarationWorkflowStep.DOCUMENT_INTAKE,
        title="Declaration document intake",
    ),
    DeclarationWorkflowStepDefinition(
        number=2,
        step=DeclarationWorkflowStep.FACT_EXTRACTION,
        title="Shipment fact extraction",
    ),
    DeclarationWorkflowStepDefinition(
        number=3,
        step=DeclarationWorkflowStep.LINE_NORMALIZATION,
        title="Normalize declaration line items",
    ),
    DeclarationWorkflowStepDefinition(
        number=4,
        step=DeclarationWorkflowStep.CLASSIFICATION_WORKBENCH,
        title="Classify lines with reviewer workbench",
    ),
    DeclarationWorkflowStepDefinition(
        number=5,
        step=DeclarationWorkflowStep.TARIC_ENRICHMENT,
        title="Enrich lines with TARIC measures",
    ),
    DeclarationWorkflowStepDefinition(
        number=6,
        step=DeclarationWorkflowStep.ORIGIN_PREFERENCE,
        title="Origin preference determination",
    ),
    DeclarationWorkflowStepDefinition(
        number=7,
        step=DeclarationWorkflowStep.VALUATION_WORKSHEET,
        title="Valuation and duty worksheet",
    ),
    DeclarationWorkflowStepDefinition(
        number=8,
        step=DeclarationWorkflowStep.COMPLETENESS_RESOLVER,
        title="Declaration completeness resolver",
    ),
    DeclarationWorkflowStepDefinition(
        number=9,
        step=DeclarationWorkflowStep.HUMAN_APPROVAL,
        title="Human approval and exception queue",
    ),
    DeclarationWorkflowStepDefinition(
        number=10,
        step=DeclarationWorkflowStep.DECLARATION_EXPORT,
        title="Declaration-ready export",
    ),
    DeclarationWorkflowStepDefinition(
        number=11,
        step=DeclarationWorkflowStep.FILING_HANDOFF,
        title="Filing handoff adapters",
    ),
)

DECLARATION_WORKFLOW_STEPS: tuple[DeclarationWorkflowStep, ...] = (
    DeclarationWorkflowStep.DOCUMENT_INTAKE,
    DeclarationWorkflowStep.FACT_EXTRACTION,
    DeclarationWorkflowStep.LINE_NORMALIZATION,
    DeclarationWorkflowStep.CLASSIFICATION_WORKBENCH,
    DeclarationWorkflowStep.TARIC_ENRICHMENT,
    DeclarationWorkflowStep.ORIGIN_PREFERENCE,
    DeclarationWorkflowStep.VALUATION_WORKSHEET,
    DeclarationWorkflowStep.COMPLETENESS_RESOLVER,
    DeclarationWorkflowStep.HUMAN_APPROVAL,
    DeclarationWorkflowStep.DECLARATION_EXPORT,
    DeclarationWorkflowStep.FILING_HANDOFF,
)

DECLARATION_STEP_NUMBERS: dict[DeclarationWorkflowStep, int] = {
    definition.step: definition.number for definition in DECLARATION_WORKFLOW_STEP_DEFINITIONS
}

DECLARATION_STEP_EVENT_STATUSES: tuple[TelemetryStatus, ...] = (
    TelemetryStatus.STARTED,
    TelemetryStatus.SUCCESS,
    TelemetryStatus.RETRY,
    TelemetryStatus.FALLBACK,
    TelemetryStatus.BLOCKED,
    TelemetryStatus.HUMAN_REVIEW,
    TelemetryStatus.EXPORTED,
    TelemetryStatus.FAILURE,
)

DECLARATION_STATUS_STEP_RESTRICTIONS: dict[TelemetryStatus, frozenset[DeclarationWorkflowStep]] = {
    TelemetryStatus.EXPORTED: frozenset({DeclarationWorkflowStep.DECLARATION_EXPORT}),
    TelemetryStatus.HUMAN_REVIEW: frozenset(
        {
            DeclarationWorkflowStep.CLASSIFICATION_WORKBENCH,
            DeclarationWorkflowStep.TARIC_ENRICHMENT,
            DeclarationWorkflowStep.ORIGIN_PREFERENCE,
            DeclarationWorkflowStep.VALUATION_WORKSHEET,
            DeclarationWorkflowStep.COMPLETENESS_RESOLVER,
            DeclarationWorkflowStep.HUMAN_APPROVAL,
        }
    ),
}


class DeclarationStepTelemetry(BaseModel):
    """Typed metadata for one declaration workflow step event.

    Args:
        step: Ideal-flow step identifier.
        status: Step outcome or lifecycle status.
        llm_provider: LLM provider name used during the step, when relevant.
        model_family: Model family used during the step, when relevant.
        retrieval_source_counts: Low-cardinality source counts by source family.
        taric_content_version: TARIC content bundle or publication version.
        confidence_band: Coarse confidence band for the step result.
        latency_ms: Step latency in milliseconds.
        input_tokens: Estimated prompt/input token count.
        output_tokens: Estimated completion/output token count.
        total_tokens: Estimated total token count.
        cost_estimate_usd: Estimated step cost in USD.
        exception_class: Exception class name for failure events.
        extra: Additional low-cardinality scalar metadata.

    Returns:
        A validated telemetry metadata model.

    Raises:
        pydantic.ValidationError: If metadata cannot be validated.
    """

    step: DeclarationWorkflowStep
    status: TelemetryStatus
    llm_provider: str | None = None
    model_family: str | None = None
    retrieval_source_counts: dict[str, int] = Field(default_factory=dict)
    taric_content_version: str | None = None
    confidence_band: DeclarationConfidenceBand = DeclarationConfidenceBand.UNKNOWN
    latency_ms: float | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    cost_estimate_usd: float | None = Field(default=None, ge=0)
    exception_class: str | None = None
    extra: dict[str, TelemetryMetadataValue] = Field(default_factory=dict)

    @field_validator("status")
    @classmethod
    def _validate_status(cls, status: TelemetryStatus) -> TelemetryStatus:
        """Validate that the status is allowed for declaration step telemetry.

        Args:
            status: Candidate telemetry status.

        Returns:
            The validated status.

        Raises:
            ValueError: If the status is not part of the step-level event set.
        """

        if status not in DECLARATION_STEP_EVENT_STATUSES:
            allowed = ", ".join(item.value for item in DECLARATION_STEP_EVENT_STATUSES)
            raise ValueError(f"unsupported declaration step status: {status}; allowed: {allowed}")
        return status

    @field_validator("retrieval_source_counts")
    @classmethod
    def _validate_source_counts(cls, counts: dict[str, int]) -> dict[str, int]:
        """Validate retrieval source counts.

        Args:
            counts: Source counts keyed by source family.

        Returns:
            The validated source counts.

        Raises:
            ValueError: If a source count is negative.
        """

        for source, count in counts.items():
            if count < 0:
                raise ValueError(f"retrieval source count cannot be negative: {source}")
        return counts

    @model_validator(mode="after")
    def _validate_step_semantics(self) -> Self:
        """Validate step/status semantics and token totals.

        Returns:
            The validated telemetry model.

        Raises:
            ValueError: If the status does not apply to the step or token
                totals conflict with component estimates.
        """

        allowed_steps = DECLARATION_STATUS_STEP_RESTRICTIONS.get(self.status)
        if allowed_steps is not None and self.step not in allowed_steps:
            allowed = ", ".join(sorted(step.value for step in allowed_steps))
            raise ValueError(f"{self.status.value} is not valid for {self.step.value}; allowed steps: {allowed}")
        if self.input_tokens is not None and self.output_tokens is not None:
            expected_total = self.input_tokens + self.output_tokens
            if self.total_tokens is None:
                self.total_tokens = expected_total
            elif self.total_tokens != expected_total:
                raise ValueError(
                    "total_tokens must equal input_tokens + output_tokens "
                    f"({expected_total}) when both component estimates are present"
                )
        return self

    def metadata(self) -> dict[str, object]:
        """Build redaction-ready scalar metadata.

        Args:
            None.

        Returns:
            Scalar metadata suitable for ``build_event``/``emit_event``.
        """

        payload: dict[str, object] = dict(self.extra)
        payload.update({
            "declaration_step": self.step.value,
            "declaration_step_number": DECLARATION_STEP_NUMBERS[self.step],
            "llm_provider": self.llm_provider,
            "model_family": self.model_family,
            "taric_content_version": self.taric_content_version,
            "confidence_band": self.confidence_band,
            "latency_ms": self.latency_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "cost_estimate_usd": self.cost_estimate_usd,
            "exception_class": self.exception_class,
        })
        for source, count in _safe_retrieval_source_counts(self.retrieval_source_counts).items():
            payload[f"retrieval_source_count_{source}"] = count
        return {key: value for key, value in payload.items() if value is not None}


def build_declaration_step_event(
    step: DeclarationWorkflowStep,
    status: TelemetryStatus,
    *,
    context: TelemetryContext | None = None,
    llm_provider: str | None = None,
    model_family: str | None = None,
    retrieval_source_counts: Mapping[str, int] | None = None,
    taric_content_version: str | None = None,
    confidence_band: DeclarationConfidenceBand | str = DeclarationConfidenceBand.UNKNOWN,
    latency_ms: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    total_tokens: int | None = None,
    cost_estimate_usd: float | None = None,
    estimated_cost_usd: float | None = None,
    exception: BaseException | type[BaseException] | None = None,
    exception_class: str | None = None,
    metadata: Mapping[str, TelemetryMetadataValue] | None = None,
) -> TelemetryEvent:
    """Build a redacted declaration step telemetry event.

    Args:
        step: Ideal-flow step identifier.
        status: Step outcome or lifecycle status.
        context: Optional correlation context.
        llm_provider: LLM provider name used during the step.
        model_family: Model family used during the step.
        retrieval_source_counts: Source counts by retrieval/content family.
        taric_content_version: TARIC content bundle or publication version.
        confidence_band: Coarse confidence band for the step result.
        latency_ms: Step latency in milliseconds.
        input_tokens: Estimated prompt/input token count.
        output_tokens: Estimated completion/output token count.
        total_tokens: Estimated total token count.
        cost_estimate_usd: Estimated step cost in USD.
        estimated_cost_usd: Backward-compatible alias for ``cost_estimate_usd``.
        exception: Exception instance or class used to derive ``exception_class``.
        exception_class: Exception class name for failure events.
        metadata: Additional scalar metadata.

    Returns:
        A redacted structured telemetry event.

    Raises:
        ValueError: If the event name is invalid.
        pydantic.ValidationError: If telemetry metadata is invalid.
    """

    telemetry = DeclarationStepTelemetry(
        step=step,
        status=status,
        llm_provider=llm_provider,
        model_family=model_family,
        retrieval_source_counts=dict(retrieval_source_counts or {}),
        taric_content_version=taric_content_version,
        confidence_band=confidence_band,
        latency_ms=latency_ms,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cost_estimate_usd=_resolve_cost_estimate(cost_estimate_usd, estimated_cost_usd),
        exception_class=_exception_class_name(exception, exception_class),
        extra=dict(metadata or {}),
    )
    return build_event(
        _event_name(status),
        context=context,
        severity=_severity_for_status(status),
        status=status,
        duration_ms=latency_ms,
        metadata=telemetry.metadata(),
    )


def emit_declaration_step_event(
    step: DeclarationWorkflowStep,
    status: TelemetryStatus,
    *,
    context: TelemetryContext | None = None,
    llm_provider: str | None = None,
    model_family: str | None = None,
    retrieval_source_counts: Mapping[str, int] | None = None,
    taric_content_version: str | None = None,
    confidence_band: DeclarationConfidenceBand | str = DeclarationConfidenceBand.UNKNOWN,
    latency_ms: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    total_tokens: int | None = None,
    cost_estimate_usd: float | None = None,
    estimated_cost_usd: float | None = None,
    exception: BaseException | type[BaseException] | None = None,
    exception_class: str | None = None,
    metadata: Mapping[str, TelemetryMetadataValue] | None = None,
) -> TelemetryEvent:
    """Emit and count one declaration workflow step event.

    Args:
        step: Ideal-flow step identifier.
        status: Step outcome or lifecycle status.
        context: Optional correlation context.
        llm_provider: LLM provider name used during the step.
        model_family: Model family used during the step.
        retrieval_source_counts: Source counts by retrieval/content family.
        taric_content_version: TARIC content bundle or publication version.
        confidence_band: Coarse confidence band for the step result.
        latency_ms: Step latency in milliseconds.
        input_tokens: Estimated prompt/input token count.
        output_tokens: Estimated completion/output token count.
        total_tokens: Estimated total token count.
        cost_estimate_usd: Estimated step cost in USD.
        estimated_cost_usd: Backward-compatible alias for ``cost_estimate_usd``.
        exception: Exception instance or class used to derive ``exception_class``.
        exception_class: Exception class name for failure events.
        metadata: Additional scalar metadata.

    Returns:
        The structured telemetry event that was emitted.

    Raises:
        ValueError: If the event name is invalid.
        pydantic.ValidationError: If telemetry metadata is invalid.
    """

    event = emit_event(
        _event_name(status),
        context=context,
        severity=_severity_for_status(status),
        status=status,
        duration_ms=latency_ms,
        metadata=DeclarationStepTelemetry(
            step=step,
            status=status,
            llm_provider=llm_provider,
            model_family=model_family,
            retrieval_source_counts=dict(retrieval_source_counts or {}),
            taric_content_version=taric_content_version,
            confidence_band=confidence_band,
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_estimate_usd=_resolve_cost_estimate(cost_estimate_usd, estimated_cost_usd),
            exception_class=_exception_class_name(exception, exception_class),
            extra=dict(metadata or {}),
        ).metadata(),
    )
    metrics_registry.increment(f"declaration.step.{step.value}.{status.value}")
    if latency_ms is not None:
        metrics_registry.observe_duration(f"declaration.step.{step.value}.duration", latency_ms)
    return event


def _event_name(status: TelemetryStatus) -> str:
    if status not in DECLARATION_STEP_EVENT_STATUSES:
        allowed = ", ".join(item.value for item in DECLARATION_STEP_EVENT_STATUSES)
        raise ValueError(f"unsupported declaration step status: {status}; allowed: {allowed}")
    return f"declaration.step.{status.value}"


def _severity_for_status(status: TelemetryStatus) -> TelemetrySeverity:
    if status == TelemetryStatus.FAILURE:
        return TelemetrySeverity.ERROR
    if status in {
        TelemetryStatus.BLOCKED,
        TelemetryStatus.FALLBACK,
        TelemetryStatus.HUMAN_REVIEW,
        TelemetryStatus.RETRY,
    }:
        return TelemetrySeverity.WARNING
    return TelemetrySeverity.INFO


def _resolve_cost_estimate(
    cost_estimate_usd: float | None,
    estimated_cost_usd: float | None,
) -> float | None:
    if cost_estimate_usd is not None:
        return cost_estimate_usd
    return estimated_cost_usd


def _exception_class_name(
    exception: BaseException | type[BaseException] | None,
    exception_class: str | None,
) -> str | None:
    if exception_class is not None:
        return exception_class
    if exception is None:
        return None
    if isinstance(exception, type):
        return exception.__name__
    return exception.__class__.__name__


def _safe_retrieval_source_counts(counts: Mapping[str, int]) -> dict[str, int]:
    safe_counts: dict[str, int] = {}
    for source, count in counts.items():
        safe_source = _safe_source_key(source)
        safe_counts[safe_source] = safe_counts.get(safe_source, 0) + count
    return dict(sorted(safe_counts.items()))


def _safe_source_key(source: str) -> str:
    normalized = SOURCE_KEY_PATTERN.sub("_", source.lower()).strip("_")
    if not normalized:
        return "other"
    if any(part in normalized for part in SENSITIVE_SOURCE_PARTS):
        return "other"
    if normalized in ALLOWED_RETRIEVAL_SOURCE_KEYS:
        return normalized
    return RETRIEVAL_SOURCE_KEY_ALIASES.get(normalized, "other")
