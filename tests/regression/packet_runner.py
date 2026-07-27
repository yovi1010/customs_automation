"""Replay, shadow-live, and protected-live batch packet runner."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import hashlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import date  # noqa: TC003
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.main import (
    _batch_origin_config_from_form,
    _build_verified_documents_context,
    _linked_supporting_verified_text,
    _primary_verified_invoice_text,
    _review_state_from_form,
)
from app.pages.batch.fasthtml_routes import review_grid_row_payload
from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.action_readiness import (
    BatchWorkflowAction,
    build_action_readiness,
)
from customs_assistant.batch.customs_decision_table import build_customs_decision_table
from customs_assistant.batch.declaration_origin import (
    ContentRepositoryDeclarationOriginRuleProvider,
    DeclarationOriginPsrRule,
)
from customs_assistant.batch.document_intelligence import (
    DocumentObjectExtractionAgent,
    DocumentTriageClassifier,
)
from customs_assistant.batch.document_intelligence.approval_gate import (
    build_material_approval_gate,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    ExtractionRunStatus,
    ExtractionStage,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.batch.models import BatchJob, JobStatus, SupportingDocContext, UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_quality import OcrPageResult
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.workflow_navigation import build_batch_workflow_navigation
from customs_assistant.core.config import (
    ModelConfig,
    get_classification_config,
    get_config,
    get_valuation_config,
)
from customs_assistant.core.content.repository import ContentRepository
from customs_assistant.core.duty_service import DutyResult, TaricDutyService
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    ValuationResult,
)
from customs_assistant.costs import usage_recorder
from customs_assistant.costs.per_decision_estimator import PerDecisionCostEstimator
from customs_assistant.testing.document_ai_eval import MetricResult

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from customs_assistant.batch.declaration_classification import (
        DocumentCodeCandidateExpansion,
    )

JsonValue = object
JsonDict = dict[str, object]

LIVE_PROVIDER_ENV_VAR = "CUSTOMS_PACKET_REGRESSION_LIVE"
LIVE_LLM_REGRESSION_ENV_VAR = "LIVE_LLM_REGRESSION"
UPDATE_SNAPSHOTS_ENV_VAR = "CUSTOMS_PACKET_REGRESSION_UPDATE_SNAPSHOTS"
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
REQUIRED_LIVE_STAGES = (
    "ocr",
    "triage",
    "verifier",
    "classification",
    "origin",
    "valuation",
    "taric",
)

_T = TypeVar("_T")


class PacketRunMode(StrEnum):
    """Named packet-runner modes with distinct safety semantics."""

    REPLAY = "replay"
    SHADOW_LIVE = "shadow-live"
    PROTECTED_LIVE = "protected-live"


class LiveExecutionSource(StrEnum):
    """Whether a stage used runtime adapters or saved replay evidence."""

    RUNTIME = "runtime"
    REPLAY = "replay"


class LivePopulation(StrEnum):
    """Approved populations accepted by the local raw-document map."""

    AUTHORIZED_PRIVATE_PILOT = "authorized_private_pilot"
    APPROVED_REDACTED_LIVE = "approved_redacted_live"


class SafeErrorCategory(StrEnum):
    """Low-cardinality provider failure categories safe for reports."""

    NONE = "none"
    TIMEOUT = "timeout"
    VALIDATION = "validation"
    PROVIDER = "provider"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LiveRawDocument(_StrictModel):
    """One content-addressed local document reference kept outside Git."""

    file_id: int = Field(ge=1)
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PacketLiveRawMap(_StrictModel):
    """External path map authorizing one shadow/protected live packet run."""

    schema_version: Literal["packet_live_map.v1"] = "packet_live_map.v1"
    packet_id: str = Field(min_length=1)
    corpus_version: str = Field(min_length=1)
    population: LivePopulation
    documents: list[LiveRawDocument] = Field(min_length=1)
    ocr_cost_per_page_usd: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_unique_file_ids(self) -> PacketLiveRawMap:
        """Reject ambiguous mappings before reading any protected bytes."""

        file_ids = [document.file_id for document in self.documents]
        if len(file_ids) != len(set(file_ids)):
            raise ValueError("live raw document file_id values must be unique")
        return self


class LiveStageTelemetry(_StrictModel):
    """PII-safe execution and cost evidence for one required live stage."""

    stage: str
    execution_source: LiveExecutionSource
    provider: str
    model: str
    version: str
    adapter_invocation_count: int = Field(ge=0)
    provider_call_count: int = Field(ge=0)
    provider_call_count_scope: Literal[
        "provider_boundary",
        "adapter_boundary",
        "not_applicable",
    ] = "provider_boundary"
    success_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    latency_total_ms: float | None = Field(default=None, ge=0)
    latency_p95_ms: float | None = Field(default=None, ge=0)
    error_category: SafeErrorCategory = SafeErrorCategory.NONE
    cost_estimate_usd: Decimal | None = Field(default=None, ge=0)
    cost_basis: Literal[
        "actual_usage",
        "configured_per_page",
        "not_available",
        "not_applicable",
    ] = "not_available"


class ExtractionRunReference(_StrictModel):
    """PII-safe identity and outcome for one persisted extraction attempt."""

    run_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    schema_document_type: DocumentType
    terminal_status: ExtractionRunStatus
    first_failing_stage: ExtractionStage | None = None
    prompt_version: str = Field(min_length=1)
    extractor_version: str = Field(min_length=1)


class PacketLiveEvaluationReport(_StrictModel):
    """Content-free shadow/protected report suitable for local retention."""

    schema_version: Literal["packet_live_report.v1"] = "packet_live_report.v1"
    run_id: str
    packet_ref: str
    corpus_ref: str
    mode: Literal["shadow-live", "protected-live"]
    population: LivePopulation
    stages: list[LiveStageTelemetry]
    extraction_run_refs: list[ExtractionRunReference] = Field(default_factory=list)
    metrics: dict[str, MetricResult]
    critical_silent_error_count: int = Field(ge=0)
    can_promote: bool = False


def live_failure_payload(
    mode: PacketRunMode,
    exc: BaseException,
) -> dict[str, str]:
    """Return a content-free terminal failure payload for live CLIs."""

    return {
        "schema_version": "packet_live_failure.v1",
        "run_id": uuid.uuid4().hex,
        "mode": mode.value,
        "status": "failed",
        "error_category": _safe_error_category(exc).value,
    }


@dataclass
class _LiveStageAccumulator:
    """Mutable local collector that emits only the safe stage contract."""

    stage: str
    provider: str
    model: str
    version: str
    execution_source: LiveExecutionSource = LiveExecutionSource.RUNTIME
    adapter_invocation_count: int = 0
    provider_call_count: int = 0
    provider_call_count_scope: Literal[
        "provider_boundary",
        "adapter_boundary",
        "not_applicable",
    ] = "provider_boundary"
    success_count: int = 0
    error_count: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    error_category: SafeErrorCategory = SafeErrorCategory.NONE
    cost_estimate_usd: Decimal | None = None
    cost_basis: Literal[
        "actual_usage",
        "configured_per_page",
        "not_available",
        "not_applicable",
    ] = "not_available"
    observed_providers: set[str] = field(default_factory=set)

    async def measure(
        self,
        operation: Callable[[], Awaitable[_T]],
        *,
        provider_call: bool = True,
    ) -> _T:
        """Measure one adapter invocation without retaining inputs or outputs."""

        self.adapter_invocation_count += 1
        if provider_call:
            self.provider_call_count += 1
        provider_calls_start = self.provider_call_count
        usage_start = len(usage_recorder.records())
        started = time.perf_counter()
        try:
            result = await operation()
        except BaseException as exc:
            self.error_count += 1
            self.error_category = _safe_error_category(exc)
            raise
        else:
            self.success_count += 1
            return result
        finally:
            if provider_call or self.provider_call_count == provider_calls_start:
                self.latencies_ms.append((time.perf_counter() - started) * 1000)
            if provider_call:
                self._add_actual_usage_cost(usage_start)

    async def measure_provider_call(
        self,
        operation: Callable[[], Awaitable[_T]],
    ) -> _T:
        """Measure one external provider call nested inside a runtime adapter."""

        self.provider_call_count += 1
        usage_start = len(usage_recorder.records())
        started = time.perf_counter()
        try:
            result = await operation()
        except BaseException as exc:
            self.error_count += 1
            self.error_category = _safe_error_category(exc)
            raise
        else:
            self.success_count += 1
            return result
        finally:
            self.latencies_ms.append((time.perf_counter() - started) * 1000)
            self._add_actual_usage_cost(usage_start)

    def record_provider_calls(self, count: int) -> None:
        """Record provider attempts exposed by a runtime adapter result."""

        self.provider_call_count += max(count, 0)

    def observe_provider(self, provider: str) -> None:
        """Record a trusted low-cardinality provider identity from runtime output."""

        if provider:
            self.observed_providers.add(provider)

    def record_partial_provider_error(self) -> None:
        """Record a typed partial provider failure returned as a normal result."""

        self.error_count += 1
        self.error_category = SafeErrorCategory.PROVIDER

    def add_configured_cost(self, amount: Decimal) -> None:
        """Add an explicitly versioned non-token provider cost assumption."""

        self.cost_estimate_usd = (self.cost_estimate_usd or Decimal("0")) + amount
        self.cost_basis = "configured_per_page"

    def to_telemetry(self) -> LiveStageTelemetry:
        """Freeze this accumulator into the PII-safe public contract."""

        ordered = sorted(self.latencies_ms)
        p95 = ordered[min(max(round(len(ordered) * 0.95) - 1, 0), len(ordered) - 1)] if ordered else 0.0
        return LiveStageTelemetry(
            stage=self.stage,
            execution_source=self.execution_source,
            provider=(
                "+".join(sorted(self.observed_providers))
                if self.observed_providers
                else self.provider
            ),
            model=self.model,
            version=self.version,
            adapter_invocation_count=self.adapter_invocation_count,
            provider_call_count=self.provider_call_count,
            provider_call_count_scope=self.provider_call_count_scope,
            success_count=self.success_count,
            error_count=self.error_count,
            latency_total_ms=round(sum(self.latencies_ms), 3) if ordered else None,
            latency_p95_ms=round(p95, 3) if ordered else None,
            error_category=self.error_category,
            cost_estimate_usd=self.cost_estimate_usd,
            cost_basis=self.cost_basis,
        )

    def _add_actual_usage_cost(self, start_index: int) -> None:
        records = usage_recorder.records()[start_index:]
        if not records:
            return
        estimator = PerDecisionCostEstimator()
        amount = Decimal("0")
        for record in records:
            rate = estimator.rate_for(record.provider, record.model_id)
            amount += (
                Decimal(record.input_tokens)
                * Decimal(str(rate.input_usd_per_1m))
                / Decimal("1000000")
            )
            amount += (
                Decimal(record.output_tokens)
                * Decimal(str(rate.output_usd_per_1m))
                / Decimal("1000000")
            )
        self.cost_estimate_usd = (self.cost_estimate_usd or Decimal("0")) + amount
        self.cost_basis = "actual_usage"


class _MeasuredClassificationProvider:
    """Runtime classifier proxy with content-free telemetry."""

    def __init__(self, target: object, stage: _LiveStageAccumulator) -> None:
        self._target = target
        self._stage = stage
        self._model_provider = stage.provider
        self._model_id = stage.model

    async def classify(self, item: object) -> ClassificationResult:
        method = self._target.classify  # type: ignore[attr-defined]
        return await self._stage.measure(
            lambda: method(item),
            provider_call=False,
        )


class _MeasuredLLMProvider(BaseLLMProvider):
    """LLM proxy that counts calls without retaining prompts or responses."""

    def __init__(
        self,
        target: BaseLLMProvider,
        stage: _LiveStageAccumulator,
    ) -> None:
        self._target = target
        self._stage = stage

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Delegate one text generation through content-free measurement."""

        return await self._stage.measure_provider_call(
            lambda: self._target.generate(
                prompt,
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                tools=tools,
            )
        )

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Delegate one image generation through content-free measurement."""

        return await self._stage.measure_provider_call(
            lambda: self._target.generate_with_image(
                prompt,
                image_base64,
                system=system,
                temperature=temperature,
                json_mode=json_mode,
            )
        )


class _MeasuredValuationProvider:
    """Runtime valuation proxy with content-free telemetry."""

    def __init__(self, target: object, stage: _LiveStageAccumulator) -> None:
        self._target = target
        self._stage = stage
        self._model_provider = stage.provider
        self._model_id = stage.model

    async def calculate(self, input_data: object, item_info: object) -> ValuationResult:
        method = self._target.calculate  # type: ignore[attr-defined]
        return await self._stage.measure(
            lambda: method(input_data, item_info),
            provider_call=False,
        )


class _MeasuredOriginProvider:
    """Runtime origin-rule proxy with content-free telemetry."""

    def __init__(self, target: object, stage: _LiveStageAccumulator) -> None:
        self._target = target
        self._stage = stage

    async def get_origin_rules(
        self,
        agreement_slug: str,
        hs_code: str,
    ) -> list[DeclarationOriginPsrRule]:
        method = self._target.get_origin_rules  # type: ignore[attr-defined]
        return await self._stage.measure(
            lambda: method(agreement_slug, hs_code),
            provider_call=False,
        )


class _MeasuredTaricProvider:
    """Runtime TARIC proxy with content-free telemetry."""

    def __init__(self, target: object, stage: _LiveStageAccumulator) -> None:
        self._target = target
        self._stage = stage

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        method = self._target.get_duty_rate_with_warnings  # type: ignore[attr-defined]
        result = await self._stage.measure(
            lambda: method(
                taric_code,
                origin_country,
                reference_date=reference_date,
            )
        )
        if result.fallbacks or str(result.lookup_outcome or "").endswith(
            "upstream_failure"
        ):
            self._stage.record_partial_provider_error()
        return result


def _safe_error_category(exc: BaseException) -> SafeErrorCategory:
    """Map an exception type to a non-sensitive report category."""

    if isinstance(exc, asyncio.CancelledError):
        return SafeErrorCategory.CANCELLED
    if isinstance(exc, TimeoutError):
        return SafeErrorCategory.TIMEOUT
    if isinstance(exc, (ValueError, TypeError)):
        return SafeErrorCategory.VALIDATION
    if isinstance(exc, (ConnectionError, OSError, RuntimeError)):
        return SafeErrorCategory.PROVIDER
    return SafeErrorCategory.UNKNOWN


class PacketPageFixture(BaseModel):
    """Saved OCR snapshot for one packet page."""

    page_number: int
    text: str
    source: str = "embedded_text"
    quality_score: float = Field(default=0.95, ge=0.0, le=1.0)
    preprocessing_actions: list[str] = Field(default_factory=list)


class PacketTriageGroupFixture(BaseModel):
    """Saved document-triage grouping for one or more packet pages."""

    document_type: str
    role: str
    page_range: list[int]
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)
    needs_human_review: bool = False
    rationale: str = "Saved offline packet regression triage."
    evidence_snippets: list[str] = Field(default_factory=list)


class PacketDocumentFixture(BaseModel):
    """Uploaded packet document fixture with saved OCR and review state."""

    model_config = ConfigDict(extra="forbid")

    file_id: int
    filename: str
    is_primary: bool = False
    mime_type: str = "application/pdf"
    pages: list[PacketPageFixture]
    triage_groups: list[PacketTriageGroupFixture]
    review_fields: dict[str, object] = Field(default_factory=dict)


class ClassificationReplayFixture(BaseModel):
    """Replay classification decision keyed by product-description text."""

    match: str
    taric_code: str
    description: str
    confidence: Literal["high", "medium", "low"] = "high"
    reasoning: str = "Offline packet regression replay decision."
    alternatives: list[dict[str, str]] = Field(default_factory=list)


class ValuationReplayFixture(BaseModel):
    """Replay valuation result keyed by product-description text."""

    match: str
    transaction_value: str
    currency: str
    customs_value: str
    valuation_method: str = "Transaction Value (Article 70)"
    confidence: Literal["high", "medium", "low"] = "high"
    finality: Literal["final", "requires_input", "requires_review", "blocked", "provisional"] = "final"
    duty_rate: str | None = None
    duty_amount: str | None = None
    total_landed_cost: str | None = None
    exchange_rate_used: str | None = None
    duty_measure_type_id: int | None = None
    duty_measure_description: str | None = None
    duty_measure_regulation_id: str | None = None
    notes: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    review_required: bool = False
    use_input_base_price: bool = False


class TaricReplayFixture(BaseModel):
    """Replay TARIC duty/risk response for approved-line enrichment."""

    taric_code: str
    origin_country: str | None = None
    rate: float | None = None


class PacketRegressionManifest(BaseModel):
    """Packet-level fixture manifest for the batch regression harness."""

    packet_id: str
    schema_version: int = 1
    documents: list[PacketDocumentFixture]
    origin_config: dict[str, object] = Field(default_factory=dict)
    classifications: list[ClassificationReplayFixture]
    valuations: list[ValuationReplayFixture]
    taric: list[TaricReplayFixture] = Field(default_factory=list)
    regulatory_effective_date: date | None = None
    expected_snapshot: str = "expected_snapshot.json"
    local_raw_document_note: str | None = None


@dataclass(frozen=True)
class PacketRegressionResult:
    """Result returned by the packet regression runner."""

    packet_id: str
    job_id: str
    snapshot: JsonDict
    mode: PacketRunMode = PacketRunMode.REPLAY
    stage_telemetry: tuple[LiveStageTelemetry, ...] = ()
    live_report: PacketLiveEvaluationReport | None = None


class PacketComparisonReport(BaseModel):
    """Stable comparison report for one packet regression snapshot."""

    packet_id: str
    matches: bool
    mismatch_count: int
    added_paths: list[str] = Field(default_factory=list)
    removed_paths: list[str] = Field(default_factory=list)
    changed_paths: list[str] = Field(default_factory=list)
    diff: str = ""


class _RegressionForm(dict[str, object]):
    """Small Starlette-form compatible mapping for route-helper calls."""

    def getlist(self, key: str) -> list[object]:
        """Return form values as a list for helpers that expect multi-values."""

        value = self.get(key)
        if value is None:
            return []
        if isinstance(value, list):
            return list(value)
        return [value]


class _ReplayClassificationProvider:
    def __init__(self, decisions: list[ClassificationReplayFixture]) -> None:
        self._decisions = decisions

    async def classify(self, item) -> ClassificationResult:
        """Return the saved classification decision for a normalized line."""

        decision = _match_fixture(self._decisions, item.description)
        alternatives = [
            {"code": item["code"], "description": item["description"], "reason_rejected": item["reason_rejected"]}
            for item in decision.alternatives
        ]
        return ClassificationResult(
            taric_code=decision.taric_code,
            taric_code_formatted=_format_taric(decision.taric_code),
            description=decision.description,
            confidence=ConfidenceLevel(decision.confidence),
            reasoning=decision.reasoning,
            alternatives=alternatives,
            selection_decision_source="offline_packet_regression_replay",
            decision_id=f"{_digits(decision.taric_code)}-packet-replay",
            model_provider="offline_replay",
            model_id="packet-regression",
            prompt_sha="offline",
            taric_version="offline",
        )


class _ReplayDocumentCodeExpansionProvider:
    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
        reference_date: date | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return no live TARIC expansions in offline regression runs."""

        _ = code, language, reference_date
        return []


class _ReplayValuationProvider:
    def __init__(self, decisions: list[ValuationReplayFixture]) -> None:
        self._decisions = decisions

    async def calculate(self, input_data, item_info) -> ValuationResult:
        """Return the saved valuation decision for a normalized line."""

        decision = _match_fixture(self._decisions, item_info.description)
        exchange_rate = _decimal_or_none(decision.exchange_rate_used)
        transaction_value = (
            Decimal(str(input_data.base_price))
            if decision.use_input_base_price
            else Decimal(decision.transaction_value)
        )
        customs_value = (
            transaction_value
            if decision.use_input_base_price
            else Decimal(decision.customs_value)
        )
        result_currency = decision.currency
        if (
            decision.use_input_base_price
            and decision.currency.upper() != "EUR"
            and exchange_rate is not None
        ):
            transaction_value *= exchange_rate
            customs_value *= exchange_rate
            result_currency = "EUR"
        duty_rate = _decimal_or_none(decision.duty_rate)
        duty_amount = (
            customs_value * duty_rate / Decimal("100")
            if decision.use_input_base_price and duty_rate is not None
            else _decimal_or_none(decision.duty_amount)
        )
        total_landed_cost = (
            customs_value + duty_amount
            if decision.use_input_base_price and duty_amount is not None
            else _decimal_or_none(decision.total_landed_cost)
        )
        return ValuationResult(
            transaction_value=transaction_value,
            currency=result_currency,
            customs_value=customs_value,
            valuation_method=decision.valuation_method,
            confidence=ConfidenceLevel(decision.confidence),
            finality=decision.finality,
            notes=list(decision.notes),
            missing_information=list(decision.missing_information),
            review_required=decision.review_required,
            duty_rate=duty_rate,
            duty_amount=duty_amount,
            total_landed_cost=total_landed_cost,
            exchange_rate_used=exchange_rate,
            duty_measure_type_id=decision.duty_measure_type_id,
            duty_measure_description=decision.duty_measure_description,
            duty_measure_regulation_id=decision.duty_measure_regulation_id,
            decision_id=f"{_slug(decision.match)}-valuation-replay",
            model_provider="offline_replay",
            model_id="packet-regression",
            prompt_sha="offline",
            taric_version="offline",
        )


class _ReplayTaricRiskProvider:
    def __init__(self, decisions: list[TaricReplayFixture]) -> None:
        self._by_key = {
            (_digits(decision.taric_code), (decision.origin_country or "").upper()): decision
            for decision in decisions
        }

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Return the saved TARIC risk response for approved-line enrichment."""

        _ = reference_date
        key = (_digits(taric_code), (origin_country or "").upper())
        fallback = (_digits(taric_code), "")
        decision = self._by_key.get(key) or self._by_key.get(fallback)
        if decision is None:
            return DutyResult(rate=None)
        return DutyResult(rate=decision.rate)


def _resolve_run_mode(
    *,
    mode: PacketRunMode | str,
    live_provider_mode: bool,
) -> PacketRunMode:
    """Resolve the deprecated live boolean without accepting ambiguous modes."""

    resolved_mode = PacketRunMode(mode)
    if live_provider_mode:
        if resolved_mode is not PacketRunMode.REPLAY:
            raise ValueError("live_provider_mode cannot be combined with an explicit mode")
        return PacketRunMode.PROTECTED_LIVE
    return resolved_mode


async def run_packet_regression(
    packet_dir: str | Path,
    *,
    review_override_file: str | Path | None = None,
    live_provider_mode: bool = False,
    mode: PacketRunMode | str = PacketRunMode.REPLAY,
    raw_path_map: str | Path | None = None,
) -> PacketRegressionResult:
    """Run one packet fixture through upload/review/validation/decision helpers."""

    packet_path = Path(packet_dir)
    manifest = _load_manifest(packet_path)
    resolved_mode = _resolve_run_mode(
        mode=mode,
        live_provider_mode=live_provider_mode,
    )
    live_mode = resolved_mode is not PacketRunMode.REPLAY
    live_raw_map: PacketLiveRawMap | None = None
    stages: dict[str, _LiveStageAccumulator] = {}
    if live_mode:
        _assert_live_provider_mode_allowed(manifest)
        if raw_path_map is None:
            raise ValueError("live packet modes require an external --raw-path-map")
        live_raw_map, raw_paths = _load_live_raw_map(
            raw_path_map,
            manifest,
            mode=resolved_mode,
        )
    if review_override_file is not None:
        manifest = _apply_review_overrides(manifest, Path(review_override_file))

    if live_mode:
        stages = _live_stage_accumulators()
        files, ocr_cache, page_text_cache, page_result_cache, triage_cache = (
            await _live_fixture_caches(
                manifest,
                raw_paths,
                stages,
                ocr_cost_per_page_usd=(
                    live_raw_map.ocr_cost_per_page_usd
                    if live_raw_map is not None
                    else None
                ),
            )
        )
    else:
        files, ocr_cache, page_text_cache, page_result_cache, triage_cache = (
            _fixture_caches(manifest)
        )
    form = _review_form(manifest)
    primary_files = [file for file in files if bool(file.get("is_primary"))]
    if len(primary_files) != 1:
        raise ValueError("packet regression requires exactly one explicit primary file")
    primary_file = primary_files[0]
    active_file_id = int(primary_file["id"])
    active_ocr_text = ocr_cache[active_file_id]
    full_context, active_id, bundle = _build_verified_documents_context(
        files,
        form,
        active_ocr_text,
        ocr_cache,
        triage_cache,
        page_text_cache,
        page_result_cache,
    )
    if live_mode:
        verifier_provider = _MeasuredLLMProvider(
            get_llm_provider(get_valuation_config()),
            stages["verifier"],
        )
        verifier = DocumentObjectExtractionAgent(llm_provider=verifier_provider)
        bundle = await stages["verifier"].measure(
            lambda: verifier.enrich_bundle(
                ocr_text=full_context,
                base_bundle=bundle,
                filename=str(primary_file["filename"]),
                source_type="protected_live",
                language="en",
            ),
            provider_call=False,
        )
    review_state = _review_state_from_form(form)
    primary_context = _primary_verified_invoice_text(
        files,
        active_file_id=active_id,
        active_ocr_text=active_ocr_text,
        ocr_cache=ocr_cache,
        shipment_bundle=bundle,
        review_state=review_state,
        submitted_summary=[],
        ocr_page_text_cache=page_text_cache,
        ocr_page_result_cache=page_result_cache,
        triage_cache=triage_cache,
        form=form,
    )
    supporting_context_text = _linked_supporting_verified_text(
        files,
        active_file_id=active_id,
        active_ocr_text=active_ocr_text,
        ocr_cache=ocr_cache,
        shipment_bundle=bundle,
        ocr_page_text_cache=page_text_cache,
        ocr_page_result_cache=page_result_cache,
        triage_cache=triage_cache,
        review_state=review_state,
        form=form,
    )
    validation_report = DocumentValidationEngine().validate(bundle)
    invoice = UploadedInvoice(
        filename=str(primary_file["filename"]),
        file_type="pdf",
        raw_content=bytes(primary_file["content"]),
        language="en",
        additional_context=primary_context or full_context,
        supporting_docs_context=supporting_context_text,
        supporting_context=SupportingDocContext.model_validate(
            bundle.origin_supporting_context_for_primary()
        ),
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=validation_report,
    )
    origin_config = _batch_origin_config_from_form(form, manifest.origin_config)
    processor = _live_packet_processor(stages) if live_mode else _packet_processor(manifest)
    job_id = manifest.packet_id
    job = BatchJob(job_id=job_id, status=JobStatus.PROCESSING, language="en")
    job.check_origin = bool(origin_config.get("check_origin"))
    job.trade_direction = origin_config.get("trade_direction")  # type: ignore[assignment]
    job.target_market = _string_or_none(origin_config.get("target_market"))
    job.trade_agreement = _string_or_none(origin_config.get("trade_agreement"))
    job.manufacturing_location = _string_or_none(origin_config.get("manufacturing_location"))
    job.customs_procedure = _string_or_none(manifest.origin_config.get("customs_procedure"))
    job.preference_claim = _string_or_none(manifest.origin_config.get("preference_claim"))
    job.regulatory_effective_date = manifest.regulatory_effective_date
    processor.jobs[job_id] = job
    await processor._process_job(job_id, invoice)
    await _complete_synthetic_review_cycle(processor, job_id=job_id, invoice=invoice)
    completed = processor.jobs[job_id].model_copy(deep=True)
    snapshot = _sanitize_packet_snapshot(manifest, completed)
    stage_telemetry: tuple[LiveStageTelemetry, ...] = ()
    live_report: PacketLiveEvaluationReport | None = None
    if live_mode:
        stage_telemetry = tuple(
            stages[stage].to_telemetry() for stage in REQUIRED_LIVE_STAGES
        )
        _assert_required_live_stages(stage_telemetry, completed)
        if live_raw_map is None:
            raise RuntimeError("live raw map was not retained for report metadata")
        live_report = _build_live_evaluation_report(
            manifest,
            mode=resolved_mode,
            raw_map=live_raw_map,
            stage_telemetry=stage_telemetry,
            actual=snapshot,
            expected=load_expected_snapshot(packet_path),
            job=completed,
        )
    return PacketRegressionResult(
        packet_id=manifest.packet_id,
        job_id=job_id,
        # Live results expose only the deliberately content-free evaluation report.
        # The full snapshot exists long enough to calculate metrics, then is dropped
        # at this public boundary so callers cannot accidentally persist customer data.
        snapshot={} if live_mode else snapshot,
        mode=resolved_mode,
        stage_telemetry=stage_telemetry,
        live_report=live_report,
    )


async def _complete_synthetic_review_cycle(
    processor: BatchProcessor,
    *,
    job_id: str,
    invoice: UploadedInvoice,
) -> None:
    """Exercise approval, decision conflict correction, and exact reapproval."""

    for _ in range(4):
        pending = processor.jobs[job_id]
        if pending.status is not JobStatus.AWAITING_REVIEW:
            return
        ledger = pending.packet_snapshot_ledger
        command_log = pending.packet_review_command_log
        if ledger is None or command_log is None:
            raise RuntimeError("packet regression review state was not initialized")

        if ledger.active_approval is not None:
            decision_blockers = tuple(
                blocker
                for blocker in build_material_approval_gate(pending).blockers
                if blocker.blocks_stage == "decision"
            )
            if not decision_blockers:
                raise RuntimeError("approved synthetic packet remained awaiting review without a decision blocker")
            for blocker in decision_blockers:
                snapshot = pending.packet_snapshot_ledger.current_snapshot
                selected_value = snapshot.reviewed_values.get(blocker.field_key)
                if not blocker.field_key or selected_value is None:
                    raise RuntimeError(
                        f"synthetic packet requires an explicit fixture correction for {blocker.issue_id}"
                    )
                append_packet_review_command(
                    pending,
                    actor_id="synthetic-regression-reviewer",
                    expected_revision=pending.packet_review_command_log.revision,
                    command_type=ReviewCommandType.CORRECT_FACT,
                    target_id=blocker.field_key,
                    after_value=selected_value,
                    reason="Selected the reviewed primary-source value for this synthetic conflict.",
                )

        if pending.packet_snapshot_ledger.active_approval is None:
            append_packet_review_command(
                pending,
                actor_id="synthetic-regression-reviewer",
                expected_revision=pending.packet_review_command_log.revision,
                command_type=ReviewCommandType.APPROVE_DOMAIN,
                target_id="packet",
                reason="Approved synthetic golden packet for downstream regression coverage.",
            )
        await processor._process_job(job_id, invoice)
    raise RuntimeError("synthetic packet review cycle did not reach a terminal processing state")


def load_expected_snapshot(packet_dir: str | Path) -> JsonDict:
    """Load the committed expected snapshot for a packet fixture."""

    packet_path = Path(packet_dir)
    manifest = _load_manifest(packet_path)
    path = packet_path / manifest.expected_snapshot
    return json.loads(path.read_text(encoding="utf-8"))


async def run_packet_regression_report(
    packet_dir: str | Path,
    *,
    review_override_file: str | Path | None = None,
    live_provider_mode: bool = False,
    mode: PacketRunMode | str = PacketRunMode.REPLAY,
    raw_path_map: str | Path | None = None,
) -> PacketComparisonReport:
    """Run one packet fixture and compare it with its expected snapshot."""

    resolved_mode = _resolve_run_mode(
        mode=mode,
        live_provider_mode=live_provider_mode,
    )
    if resolved_mode is not PacketRunMode.REPLAY:
        raise ValueError(
            "snapshot comparison reports are replay-only; live modes return a "
            "content-free PacketLiveEvaluationReport"
        )

    result = await run_packet_regression(
        packet_dir,
        review_override_file=review_override_file,
        mode=resolved_mode,
        raw_path_map=raw_path_map,
    )
    expected = load_expected_snapshot(packet_dir)
    return build_packet_comparison_report(
        result.snapshot,
        expected,
        packet_id=result.packet_id,
    )


def build_packet_comparison_report(
    actual: JsonDict,
    expected: JsonDict,
    *,
    packet_id: str | None = None,
) -> PacketComparisonReport:
    """Build a deterministic report describing actual versus expected output."""

    added_paths: list[str] = []
    removed_paths: list[str] = []
    changed_paths: list[str] = []
    _collect_snapshot_differences(
        actual,
        expected,
        path="",
        added_paths=added_paths,
        removed_paths=removed_paths,
        changed_paths=changed_paths,
    )
    matches = not added_paths and not removed_paths and not changed_paths
    diff = "" if matches else _snapshot_diff(actual, expected)
    return PacketComparisonReport(
        packet_id=packet_id or _packet_id_from_snapshots(actual, expected),
        matches=matches,
        mismatch_count=len(added_paths) + len(removed_paths) + len(changed_paths),
        added_paths=added_paths,
        removed_paths=removed_paths,
        changed_paths=changed_paths,
        diff=diff,
    )


def assert_packet_snapshot_matches(actual: JsonDict, expected: JsonDict) -> None:
    """Assert a packet snapshot with a compact unified diff on mismatch."""

    report = build_packet_comparison_report(actual, expected)
    if report.matches:
        return
    raise AssertionError(
        "Packet regression snapshot mismatch:\n"
        f"changed_paths={report.changed_paths}\n"
        f"added_paths={report.added_paths}\n"
        f"removed_paths={report.removed_paths}\n"
        f"{report.diff}"
    )


def _collect_snapshot_differences(
    actual: object,
    expected: object,
    *,
    path: str,
    added_paths: list[str],
    removed_paths: list[str],
    changed_paths: list[str],
) -> None:
    if isinstance(actual, dict) and isinstance(expected, dict):
        actual_keys = set(actual)
        expected_keys = set(expected)
        for key in sorted(actual_keys - expected_keys, key=str):
            added_paths.append(_dict_path(path, str(key)))
        for key in sorted(expected_keys - actual_keys, key=str):
            removed_paths.append(_dict_path(path, str(key)))
        for key in sorted(actual_keys & expected_keys, key=str):
            _collect_snapshot_differences(
                actual[key],
                expected[key],
                path=_dict_path(path, str(key)),
                added_paths=added_paths,
                removed_paths=removed_paths,
                changed_paths=changed_paths,
            )
        return
    if isinstance(actual, list) and isinstance(expected, list):
        common_length = min(len(actual), len(expected))
        for index in range(common_length):
            _collect_snapshot_differences(
                actual[index],
                expected[index],
                path=_list_path(path, index),
                added_paths=added_paths,
                removed_paths=removed_paths,
                changed_paths=changed_paths,
            )
        for index in range(common_length, len(actual)):
            added_paths.append(_list_path(path, index))
        for index in range(common_length, len(expected)):
            removed_paths.append(_list_path(path, index))
        return
    if actual != expected:
        changed_paths.append(path or "$")


def _dict_path(parent: str, key: str) -> str:
    return key if not parent else f"{parent}.{key}"


def _list_path(parent: str, index: int) -> str:
    return f"{parent}[{index}]" if parent else f"[{index}]"


def _snapshot_diff(actual: JsonDict, expected: JsonDict) -> str:
    actual_text = json.dumps(actual, indent=2, sort_keys=True)
    expected_text = json.dumps(expected, indent=2, sort_keys=True)
    return "\n".join(
        difflib.unified_diff(
            expected_text.splitlines(),
            actual_text.splitlines(),
            fromfile="expected_snapshot.json",
            tofile="actual_snapshot",
            lineterm="",
        )
    )


def _packet_id_from_snapshots(actual: JsonDict, expected: JsonDict) -> str:
    for snapshot in (actual, expected):
        value = snapshot.get("packet_id")
        if isinstance(value, str):
            return value
    return ""


def _load_manifest(packet_path: Path) -> PacketRegressionManifest:
    manifest_path = packet_path / "manifest.json"
    return PacketRegressionManifest.model_validate_json(
        manifest_path.read_text(encoding="utf-8")
    )


def _apply_review_overrides(
    manifest: PacketRegressionManifest,
    override_path: Path,
) -> PacketRegressionManifest:
    raw = json.loads(override_path.read_text(encoding="utf-8"))
    updates: dict[str, object] = {}
    if isinstance(raw, dict):
        if isinstance(raw.get("origin_config"), dict):
            updates["origin_config"] = {**manifest.origin_config, **raw["origin_config"]}
        document_overrides = raw.get("documents")
        if isinstance(document_overrides, dict):
            documents: list[PacketDocumentFixture] = []
            for document in manifest.documents:
                override = document_overrides.get(str(document.file_id), {})
                if not isinstance(override, dict):
                    documents.append(document)
                    continue
                review_fields = {
                    **document.review_fields,
                    **override.get("review_fields", {}),
                }
                documents.append(document.model_copy(update={"review_fields": review_fields}, deep=True))
            updates["documents"] = documents
    return manifest.model_copy(update=updates, deep=True)


def _fixture_caches(
    manifest: PacketRegressionManifest,
) -> tuple[
    list[dict[str, object]],
    dict[int, str],
    dict[int, list[str]],
    dict[int, list[OcrPageResult]],
    dict[int, DocumentTriageResult],
]:
    files: list[dict[str, object]] = []
    ocr_cache: dict[int, str] = {}
    page_text_cache: dict[int, list[str]] = {}
    page_result_cache: dict[int, list[OcrPageResult]] = {}
    triage_cache: dict[int, DocumentTriageResult] = {}

    for document in manifest.documents:
        page_texts = [page.text for page in document.pages]
        full_text = "\n\n".join(page_texts)
        files.append(
            {
                "id": document.file_id,
                "filename": document.filename,
                "content": _fixture_content(document),
                "is_primary": document.is_primary,
                "mime_type": document.mime_type,
            }
        )
        ocr_cache[document.file_id] = full_text
        page_text_cache[document.file_id] = page_texts
        page_result_cache[document.file_id] = [
            OcrPageResult(
                page_number=page.page_number,
                source=page.source,
                text=page.text,
                quality_score=page.quality_score,
                preprocessing_actions=list(page.preprocessing_actions),
                source_decision=page.source
                if page.source in {"embedded_text", "ocr", "hybrid", "review_override"}
                else "",
            )
            for page in document.pages
        ]
        triage_cache[document.file_id] = DocumentTriageResult(
            filename=document.filename,
            groups=[
                DocumentTriageGroup(
                    filename=document.filename,
                    document_type=group.document_type,
                    role=group.role,
                    page_range=list(group.page_range),
                    confidence=group.confidence,
                    evidence_snippets=list(group.evidence_snippets),
                    needs_human_review=group.needs_human_review,
                    rationale=group.rationale,
                )
                for group in document.triage_groups
            ],
        )
    return files, ocr_cache, page_text_cache, page_result_cache, triage_cache


def _live_stage_accumulators() -> dict[str, _LiveStageAccumulator]:
    """Build required runtime stage collectors from configured identities."""

    settings = get_config()
    classification = get_classification_config()
    valuation = get_valuation_config()
    return {
        "ocr": _LiveStageAccumulator(
            stage="ocr",
            provider="document_ocr_router",
            model=settings.ocr_provider_config_version,
            version=settings.ocr_provider_config_version,
        ),
        "triage": _stage_from_model_config(
            "triage",
            valuation,
            version=settings.taric_version,
        ),
        "verifier": _stage_from_model_config(
            "verifier",
            valuation,
            version="document-review-schema.v1",
        ),
        "classification": _stage_from_model_config(
            "classification",
            classification,
            version=settings.taric_version,
        ),
        "origin": _LiveStageAccumulator(
            stage="origin",
            provider="DeclarationOriginWorkflow",
            model="content-repository-psr-adapter",
            version=settings.taric_version,
            provider_call_count_scope="not_applicable",
            cost_basis="not_applicable",
        ),
        "valuation": _stage_from_model_config(
            "valuation",
            valuation,
            version=settings.taric_version,
        ),
        "taric": _LiveStageAccumulator(
            stage="taric",
            provider="TaricDutyService",
            model="eu-taric-measures",
            version=settings.taric_version,
            provider_call_count_scope="adapter_boundary",
            cost_basis="not_applicable",
        ),
    }


def _stage_from_model_config(
    stage: str,
    config: ModelConfig,
    *,
    version: str,
) -> _LiveStageAccumulator:
    """Create one configured LLM/runtime stage identity."""

    return _LiveStageAccumulator(
        stage=stage,
        provider=config.provider.value,
        model=config.model,
        version=version,
    )


def _load_live_raw_map(
    path: str | Path,
    manifest: PacketRegressionManifest,
    *,
    mode: PacketRunMode,
) -> tuple[PacketLiveRawMap, dict[int, Path]]:
    """Validate an external content-addressed path map before provider calls."""

    map_path = Path(path).expanduser().resolve()
    if _is_within_repository(map_path):
        raise ValueError("live raw path maps must be stored outside the Git worktree")
    if not map_path.is_file():
        raise ValueError("live raw path map is missing")
    raw_map = PacketLiveRawMap.model_validate_json(map_path.read_text(encoding="utf-8"))
    if raw_map.packet_id != manifest.packet_id:
        raise ValueError("live raw path map packet_id does not match the manifest")
    if (
        mode is PacketRunMode.PROTECTED_LIVE
        and raw_map.population is not LivePopulation.APPROVED_REDACTED_LIVE
    ):
        raise ValueError(
            "protected-live requires an approved_redacted_live raw population"
        )
    expected_ids = {document.file_id for document in manifest.documents}
    mapped_ids = {document.file_id for document in raw_map.documents}
    if mapped_ids != expected_ids:
        raise ValueError("live raw path map must contain every manifest file_id exactly once")
    paths: dict[int, Path] = {}
    for document in raw_map.documents:
        raw_path = Path(document.path).expanduser()
        if not raw_path.is_absolute():
            raise ValueError("live raw document paths must be absolute")
        resolved = raw_path.resolve()
        if _is_within_repository(resolved):
            raise ValueError("live raw documents must be stored outside the Git worktree")
        if not resolved.is_file():
            raise ValueError("mapped live raw document is missing")
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        if digest != document.sha256:
            raise ValueError("mapped live raw document checksum does not match")
        paths[document.file_id] = resolved
    if (
        mode is PacketRunMode.PROTECTED_LIVE
        and raw_map.ocr_cost_per_page_usd is None
    ):
        raise ValueError(
            "protected-live requires an explicit OCR per-page cost assumption"
        )
    return raw_map, paths


def _is_within_repository(path: Path) -> bool:
    """Return whether a resolved path is inside the current Git worktree."""

    return path == REPOSITORY_ROOT or REPOSITORY_ROOT in path.parents


def _safe_ocr_provider_identity(result: OcrResult) -> str:
    """Return a low-cardinality identity from trusted OCR routing metadata."""

    providers: list[str] = []
    routing = result.routing_summary
    if routing is not None:
        if routing.embedded_text_pages:
            providers.append("pypdf_embedded_text")
        if routing.mistral_ocr_pages:
            providers.append("mistral_ocr")
        if routing.manual_review_pages:
            providers.append("manual_review")
        if routing.unsupported_pages:
            providers.append("unsupported")
    identity = f"{result.provider} {result.source}".casefold()
    if not providers and "mistral" in identity:
        providers.append("mistral_ocr")
    if not providers and ("pypdf" in identity or "embedded" in identity):
        providers.append("pypdf_embedded_text")
    return "+".join(providers) or "ocr_router_unknown"


async def _live_fixture_caches(
    manifest: PacketRegressionManifest,
    raw_paths: dict[int, Path],
    stages: dict[str, _LiveStageAccumulator],
    *,
    ocr_cost_per_page_usd: Decimal | None,
) -> tuple[
    list[dict[str, object]],
    dict[int, str],
    dict[int, list[str]],
    dict[int, list[OcrPageResult]],
    dict[int, DocumentTriageResult],
]:
    """Build packet caches only from runtime OCR and triage adapters."""

    files: list[dict[str, object]] = []
    ocr_cache: dict[int, str] = {}
    page_text_cache: dict[int, list[str]] = {}
    page_result_cache: dict[int, list[OcrPageResult]] = {}
    triage_cache: dict[int, DocumentTriageResult] = {}
    extractor = DocumentExtractor()
    triage_provider = _MeasuredLLMProvider(
        get_llm_provider(get_valuation_config()),
        stages["triage"],
    )
    triage_classifier = DocumentTriageClassifier(provider=triage_provider)

    for document in manifest.documents:
        content = raw_paths[document.file_id].read_bytes()
        row = {
            "id": document.file_id,
            "filename": document.filename,
            "content": content,
            "is_primary": document.is_primary,
            "mime_type": document.mime_type,
        }
        files.append(row)
        suffix = Path(document.filename).suffix.lstrip(".").lower() or "pdf"
        ocr_result = await stages["ocr"].measure(
            lambda content=content, suffix=suffix, mime=document.mime_type: (
                extractor.extract_ocr_preview_result(
                    content,
                    file_type=suffix,
                    mime_type=mime,
                )
            ),
            provider_call=False,
        )
        if not isinstance(ocr_result, OcrResult) or not ocr_result.text.strip():
            raise RuntimeError("live OCR returned no usable text")
        page_texts = list(ocr_result.page_texts) or [ocr_result.text]
        page_results = list(ocr_result.page_results)
        if not page_results:
            page_results = [
                OcrPageResult(
                    page_number=index,
                    source=ocr_result.source or "ocr",
                    source_decision="ocr",
                    text=text,
                    quality_score=1.0,
                )
                for index, text in enumerate(page_texts, 1)
            ]
        routing = ocr_result.routing_summary
        provider_page_count = routing.mistral_ocr_pages if routing is not None else 0
        if provider_page_count == 0 and "mistral" in ocr_result.source.casefold():
            provider_page_count = len(page_texts)
        provider_call_count = (
            max(provider_page_count, ocr_result.attempts)
            if provider_page_count
            else 0
        )
        stages["ocr"].record_provider_calls(provider_call_count)
        stages["ocr"].observe_provider(_safe_ocr_provider_identity(ocr_result))
        if ocr_cost_per_page_usd is not None:
            stages["ocr"].add_configured_cost(
                ocr_cost_per_page_usd * Decimal(provider_page_count)
            )
        triage_source = ocr_result.source or "ocr"
        triage = await stages["triage"].measure(
            lambda page_texts=page_texts, filename=document.filename, source=triage_source: (
                triage_classifier.classify_pages(
                    page_texts,
                    filename=filename,
                    source_type=source,
                    language="en",
                )
            ),
            provider_call=False,
        )
        ocr_cache[document.file_id] = ocr_result.text
        page_text_cache[document.file_id] = page_texts
        page_result_cache[document.file_id] = page_results
        triage_cache[document.file_id] = triage
    return files, ocr_cache, page_text_cache, page_result_cache, triage_cache


def _fixture_content(document: PacketDocumentFixture) -> bytes:
    _ = document
    return b"%PDF-1.4\n% synthetic packet regression placeholder\n"


def _review_form(manifest: PacketRegressionManifest) -> _RegressionForm:
    primary_documents = [document for document in manifest.documents if document.is_primary]
    if len(primary_documents) != 1:
        raise ValueError("packet regression requires exactly one explicit primary document")
    active = primary_documents[0]
    review_state = {
        str(document.file_id): {
            "field_document_review_confirmed": "true",
            **document.review_fields,
        }
        for document in manifest.documents
    }
    form: _RegressionForm = _RegressionForm(
        {
            "document_file_id": str(active.file_id),
            "document_filename": active.filename,
            "ocr_text": "\n\n".join(page.text for page in active.pages),
            "field_document_review_confirmed": "true",
            "field_review_state_json": json.dumps(review_state, sort_keys=True),
        }
    )
    for key, value in manifest.origin_config.items():
        form[key] = value
    return form


def _packet_processor(manifest: PacketRegressionManifest) -> BatchProcessor:
    """Return the deterministic replay-only packet processor."""

    processor = BatchProcessor(
        requests_per_minute=1000,
        declaration_classifier=_ReplayClassificationProvider(manifest.classifications),
        document_code_expansion_provider=_ReplayDocumentCodeExpansionProvider(),
        declaration_valuation_provider=_ReplayValuationProvider(manifest.valuations),
        declaration_taric_risk_provider=_ReplayTaricRiskProvider(manifest.taric),
    )
    return processor


def _live_packet_processor(
    stages: dict[str, _LiveStageAccumulator],
) -> BatchProcessor:
    """Return a processor wired only to runtime classification/customs adapters."""

    processor = BatchProcessor(requests_per_minute=1000)
    classification_provider = _MeasuredLLMProvider(
        processor.assistant.classifier.llm,
        stages["classification"],
    )
    processor.assistant.classifier.llm = classification_provider
    processor.assistant.classifier.context_engine._llm_provider = (
        classification_provider
    )
    classifier = _MeasuredClassificationProvider(
        processor.assistant.classifier,
        stages["classification"],
    )
    valuation_orchestrator = processor.valuator.valuation_orchestrator
    valuation_provider = _MeasuredLLMProvider(
        valuation_orchestrator.llm_provider,
        stages["valuation"],
    )
    valuation_orchestrator._llm_provider = valuation_provider
    valuation = _MeasuredValuationProvider(
        valuation_orchestrator,
        stages["valuation"],
    )
    settings = get_config()
    repository = ContentRepository(
        settings.regulatory_content_db_path,
        settings.regulatory_content_manifest_path,
    )
    origin = _MeasuredOriginProvider(
        ContentRepositoryDeclarationOriginRuleProvider(repository),
        stages["origin"],
    )
    taric = _MeasuredTaricProvider(TaricDutyService(), stages["taric"])
    processor.declaration_classifier = classifier
    processor.declaration_origin_rule_provider = origin
    processor.declaration_valuation_provider = valuation
    processor.declaration_taric_risk_provider = taric
    processor.decision_pipeline.origin_rule_provider = origin
    processor.decision_pipeline.default_valuation_provider = valuation
    processor.decision_pipeline.default_taric_risk_provider = taric
    origin_workflow = processor.decision_pipeline._determine_origin_preferences

    async def measured_origin_workflow(*args: object, **kwargs: object) -> object:
        return await stages["origin"].measure(
            lambda: origin_workflow(*args, **kwargs),
            provider_call=False,
        )

    processor.decision_pipeline._determine_origin_preferences = (  # type: ignore[method-assign]
        measured_origin_workflow
    )
    return processor


def _sanitize_packet_snapshot(
    manifest: PacketRegressionManifest,
    job: BatchJob,
) -> JsonDict:
    bundle = job.document_bundle
    validation = job.document_validation_report
    return {
        "packet_id": manifest.packet_id,
        "job_status": job.status.value if hasattr(job.status, "value") else str(job.status),
        "primary_invoice_segments": _primary_invoice_segments(bundle),
        "document_types_roles": _document_types_roles(bundle),
        "extracted_invoice_facts": _invoice_facts(bundle),
        "goods_line_candidates": _goods_line_candidates(bundle),
        "normalized_declaration_lines": _normalized_lines(job),
        "classification_workbench_candidates": _classification_workbenches(job),
        "selected_taric": _selected_taric(job),
        "origin_result": _origin_results(job),
        "duty_treatment": _duty_treatments(job),
        "valuation_worksheet": _valuation_worksheet(job),
        "taric_enrichment_state": _taric_enrichment_state(job),
        "canonical_readiness": _canonical_readiness(job),
        "blocking_review_issues": _blocking_review_issues(job, validation),
        "workflow": _workflow_snapshot(job),
        "decision_rows": _decision_rows(job),
    }


_WORKFLOW_DOMAIN_NAMES = ("classification", "origin", "valuation", "regulatory")
_WORKFLOW_ACTIONS = (
    BatchWorkflowAction.CONFIRM_CLASSIFICATION,
    BatchWorkflowAction.CONFIRM_ORIGIN,
    BatchWorkflowAction.CONFIRM_VALUATION,
    BatchWorkflowAction.APPROVE_FOR_DECLARATION,
    BatchWorkflowAction.CREATE_BG415A_SNAPSHOT,
)
_DOMAIN_STATUS_FROM_CELL = {
    "confirmed": "ready",
    "proposed": "needs_review",
    "needs_review": "needs_review",
    "requires_input": "needs_review",
    "blocked": "blocked",
    "failed": "blocked",
    "stale": "not_checked",
    "not_checked": "not_checked",
}


def _workflow_snapshot(job: BatchJob) -> JsonDict:
    """Return deterministic, metadata-only workflow state for a packet snapshot."""

    navigation = build_batch_workflow_navigation(job)
    decision_table = build_customs_decision_table(job)
    line_ids = [row.line_id for row in decision_table.rows]
    if not line_ids:
        line_ids = [str(item.line_id) for item in job.items if item.line_id]

    allowed_actions: list[str] = []
    blocked_actions: dict[str, list[str]] = {}
    for action in _WORKFLOW_ACTIONS:
        allowed, reason_codes = _workflow_action_state(job, action=action, line_ids=line_ids)
        if allowed:
            allowed_actions.append(action.value)
        else:
            blocked_actions[action.value] = reason_codes

    return {
        "visible_stage": navigation.stage.value,
        "allowed_actions": allowed_actions,
        "blocked_actions": blocked_actions,
        "manual_review_document_count": _manual_review_document_count(job),
        "domain_statuses": _workflow_domain_statuses(job, decision_table=decision_table),
        "bg415a_status": _bg415a_workflow_status(
            allowed=BatchWorkflowAction.CREATE_BG415A_SNAPSHOT.value in allowed_actions,
            blocker_codes=blocked_actions.get(
                BatchWorkflowAction.CREATE_BG415A_SNAPSHOT.value,
                [],
            ),
        ),
    }


def _workflow_action_state(
    job: BatchJob,
    *,
    action: BatchWorkflowAction,
    line_ids: list[str],
) -> tuple[bool, list[str]]:
    """Project one workflow action without recording reviewer-facing messages."""

    if action in {
        BatchWorkflowAction.CONFIRM_CLASSIFICATION,
        BatchWorkflowAction.CONFIRM_ORIGIN,
        BatchWorkflowAction.CONFIRM_VALUATION,
    }:
        readiness = [
            build_action_readiness(job, action, line_id=line_id)
            for line_id in line_ids
        ]
        if any(item.allowed for item in readiness):
            return True, []
    else:
        readiness = [build_action_readiness(job, action)]
        if readiness[0].allowed:
            return True, []
    return False, sorted(
        {
            blocker.reason_code
            for item in readiness
            for blocker in item.blockers
            if blocker.reason_code
        }
    )


def _manual_review_document_count(job: BatchJob) -> int:
    """Count unresolved review documents without carrying queue prose or snippets."""

    queue = getattr(job, "packet_review_queue", None)
    items = tuple(getattr(queue, "items", ()) or ())
    documents: set[str] = set()
    unresolved_without_document = 0
    for item in items:
        if str(getattr(item, "status", "open")) not in {"open", "accepted", "corrected"}:
            continue
        if str(getattr(item, "severity", "")) not in {"blocking", "review_required"}:
            continue
        affected = {
            str(document)
            for document in tuple(getattr(item, "affected_documents", ()) or ())
            if str(document)
        }
        if affected:
            documents.update(affected)
        else:
            unresolved_without_document += 1
    return len(documents) + unresolved_without_document


def _workflow_domain_statuses(job: BatchJob, *, decision_table: object) -> JsonDict:
    """Return canonical domain state when available, otherwise table-cell state."""

    readiness = getattr(job, "domain_readiness", None)
    readiness_by_dimension = {
        _enum_value(getattr(state, "dimension", "")): _enum_value(getattr(state, "status", ""))
        for state in tuple(getattr(readiness, "dimensions", ()) or ())
    }
    rows = tuple(getattr(decision_table, "rows", ()) or ())
    cell_attributes = {
        "classification": "taric",
        "origin": "origin",
        "valuation": "customs_value",
    }
    statuses: JsonDict = {}
    for domain in _WORKFLOW_DOMAIN_NAMES:
        status = readiness_by_dimension.get(domain)
        if status:
            statuses[domain] = status
            continue
        cell_name = cell_attributes.get(domain)
        if cell_name is None:
            statuses[domain] = "not_checked"
            continue
        cell_states = [
            _enum_value(getattr(getattr(row, cell_name), "state", "not_checked"))
            for row in rows
        ]
        if not cell_states:
            statuses[domain] = "not_checked"
        elif any(state in {"blocked", "failed"} for state in cell_states):
            statuses[domain] = "blocked"
        elif any(state in {"needs_review", "requires_input", "proposed"} for state in cell_states):
            statuses[domain] = "needs_review"
        elif all(state == "confirmed" for state in cell_states):
            statuses[domain] = "ready"
        else:
            statuses[domain] = _DOMAIN_STATUS_FROM_CELL.get(cell_states[0], "not_checked")
    return statuses


def _bg415a_workflow_status(*, allowed: bool, blocker_codes: list[str]) -> str:
    """Keep BG415A state explicit without serializing export messages or metadata."""

    _ = blocker_codes
    if allowed:
        return "ready"
    return "blocked"


def _decision_rows(job: BatchJob) -> list[JsonDict]:
    """Serialize only the four decision cells needed by the workflow release gate."""

    projection = build_customs_decision_table(job)
    if len(projection.rows) == len(job.normalized_declaration_lines):
        return [_decision_row_from_table(row) for row in projection.rows]
    return _decision_rows_from_completed_job(job)


def _decision_row_from_table(row: object) -> JsonDict:
    """Serialize a current authoritative table row without its descriptive fields."""

    return {
        "line_id": row.line_id,
        "taric_code": row.taric.code,
        "classification_state": _enum_value(row.taric.state),
        "origin_country_code": row.origin.country_code,
        "origin_state": _enum_value(row.origin.state),
        "duty_rate_percent": _decimal_text(row.duty.rate_percent),
        "duty_amount": _decimal_text(row.duty.amount),
        "duty_currency": row.duty.currency,
        "duty_state": _enum_value(row.duty.state),
        "customs_value": _decimal_text(row.customs_value.amount),
        "customs_value_currency": row.customs_value.currency,
        "customs_value_state": _enum_value(row.customs_value.state),
        "declaration_status": row.declaration_status,
    }


def _decision_rows_from_completed_job(job: BatchJob) -> list[JsonDict]:
    """Bridge completed replay jobs that predate the table-handoff persistence seam.

    The packet runner can replay historical SET fixtures whose completed jobs
    do not retain the approved extraction handoff required by the UI table
    projection. This adapter is deliberately local to regression snapshots and
    uses the same persisted decision-domain outputs; it never creates values,
    turns missing amounts into zero, or surfaces text/provenance fields.
    """

    items = {item.line_id: item for item in job.items if item.line_id}
    workbenches = {
        item.line_id: item
        for item in (job.declaration_classification_workbenches or job.classification_workbenches)
    }
    origins = {item.line_id: item for item in job.declaration_origin_preferences}
    valuation_lines = {
        item.line_id: item
        for item in tuple(getattr(job.declaration_valuation_worksheet, "lines", ()) or ())
    }
    rows: list[JsonDict] = []
    for line in job.normalized_declaration_lines:
        item = items.get(line.line_id)
        workbench = workbenches.get(line.line_id)
        origin = origins.get(line.line_id)
        valuation_line = valuation_lines.get(line.line_id)
        valuation = getattr(valuation_line, "valuation_result", None)
        duty = getattr(valuation_line, "duty", None)
        treatment = getattr(origin, "duty_treatment_result", None) or getattr(
            item,
            "duty_treatment_result",
            None,
        )
        taric_code = _digits(
            getattr(getattr(workbench, "decision", None), "selected_taric_code", None)
            or (_selected_workbench_taric(workbench) if workbench is not None else None)
            or getattr(item, "taric_code", None)
            or line.hs_code
            or ""
        )
        origin_country = (
            getattr(getattr(origin, "country_of_origin_result", None), "country_code", None)
            or getattr(origin, "non_preferential_origin_country", None)
            or getattr(item, "origin_country", None)
        )
        value_amount = _first_present(
            getattr(valuation, "customs_value", None),
            getattr(item, "customs_value", None),
        )
        value_currency = (
            getattr(valuation, "currency", None)
            or getattr(item, "currency", None)
            or getattr(line, "currency", None)
        )
        rate = _first_present(
            getattr(treatment, "duty_rate", None),
            getattr(duty, "duty_rate", None),
            getattr(item, "duty_rate", None),
        )
        amount = _first_present(
            getattr(treatment, "duty_due_final", None),
            getattr(treatment, "duty_amount", None),
            getattr(duty, "duty_amount", None),
            getattr(item, "duty_amount", None),
        )
        if value_amount is None:
            amount = None
        rows.append(
            {
                "line_id": line.line_id,
                "taric_code": taric_code if len(taric_code) == 10 else None,
                "classification_state": _fallback_classification_state(
                    code=taric_code,
                    item=item,
                    workbench=workbench,
                ),
                "origin_country_code": str(origin_country).upper() if origin_country else None,
                "origin_state": _fallback_domain_state(
                    getattr(origin, "finality", None),
                    has_value=bool(origin_country),
                ),
                "duty_rate_percent": _decimal_text(rate),
                "duty_amount": _decimal_text(amount),
                "duty_currency": str(value_currency).upper() if value_currency else None,
                "duty_state": _fallback_duty_state(rate=rate, amount=amount, treatment=treatment),
                "customs_value": _decimal_text(value_amount),
                "customs_value_currency": str(value_currency).upper() if value_currency else None,
                "customs_value_state": _fallback_domain_state(
                    getattr(valuation, "finality", None),
                    has_value=value_amount is not None,
                ),
                "declaration_status": _fallback_declaration_status(item),
            }
        )
    return rows


def _fallback_classification_state(*, code: str, item: object, workbench: object) -> str:
    """Map retained classification output to the table's stable cell states."""

    if getattr(item, "classification_failure_code", None):
        return "blocked"
    if len(code) != 10:
        return "not_checked"
    if bool(getattr(item, "classification_candidate_confirmed", False)):
        return "confirmed"
    if _enum_value(getattr(getattr(workbench, "decision", None), "status", "")) == "approved":
        return "confirmed"
    return "proposed"


def _fallback_domain_state(finality: object, *, has_value: bool) -> str:
    """Translate retained finality to the table-state vocabulary."""

    if not has_value:
        return "not_checked"
    return {
        "final": "confirmed",
        "provisional": "proposed",
        "requires_review": "needs_review",
        "requires_input": "requires_input",
        "blocked": "blocked",
    }.get(_enum_value(finality), "proposed")


def _fallback_duty_state(*, rate: object, amount: object, treatment: object) -> str:
    """Keep unavailable duty distinct from a resolved zero rate or amount."""

    if rate is None:
        return "not_checked"
    if amount is None:
        return "requires_input"
    if _enum_value(getattr(treatment, "status", "")) == "selected":
        return "confirmed"
    if treatment is not None:
        return "needs_review"
    return "proposed"


def _fallback_declaration_status(item: object) -> str:
    """Use the retained aggregate readiness without inferring filing success."""

    filing = getattr(item, "filing_readiness", None)
    if filing is not None:
        return _enum_value(getattr(filing, "status", "not_checked"))
    return _enum_value(getattr(item, "status", "not_checked"))


def _first_present(*values: object) -> object | None:
    """Return the first supplied value while preserving a genuine numeric zero."""

    return next((value for value in values if value is not None), None)


def _primary_invoice_segments(bundle) -> list[JsonDict]:
    if bundle is None:
        return []
    scope = getattr(bundle, "primary_invoice_scope", None)
    if scope is not None:
        return [
            {
                "parent_filename": scope.parent_filename,
                "selected_primary_document": scope.selected_primary_document,
                "included_segments": [
                    {
                        "filename": segment.filename,
                        "parent_filename": segment.parent_filename,
                        "page_range": list(segment.page_range),
                        "document_type": _enum_value(segment.document_type),
                        "role": _enum_value(segment.role),
                        "included_for": segment.included_for,
                    }
                    for segment in scope.included_segments
                ],
            }
        ]
    return [
        {
            "filename": document.filename,
            "parent_filename": document.parent_filename,
            "page_range": list(document.page_range),
            "source": document.page_source_summary,
            "quality_score": _round_or_none(document.quality_score),
        }
        for document in bundle.documents
        if document.filename == bundle.primary_goods_document
    ]


def _document_types_roles(bundle) -> list[JsonDict]:
    if bundle is None:
        return []
    return [
        {
            "filename": document.filename,
            "document_type": _enum_value(document.document_type),
            "role": _enum_value(document.role),
            "page_range": list(document.page_range),
            "is_primary": document.filename == bundle.primary_goods_document,
            "triage_confidence": _round_or_none(document.confidence),
            "triage_disagreement_scope": list(document.triage_disagreement_scope),
            "triage_final_reason": _triage_final_reason(document),
            "triage_evidence_tokens": _triage_evidence_tokens(document),
        }
        for document in bundle.documents
    ]


def _triage_final_reason(document) -> str:
    reasons = []
    for audit in getattr(document, "triage_audits", []) or []:
        reason = getattr(audit, "final_decision_reason", "")
        if reason and reason not in reasons:
            reasons.append(reason)
    return ";".join(reasons)


def _triage_evidence_tokens(document) -> list[str]:
    excerpts = [
        getattr(provenance, "excerpt", "")
        for provenance in getattr(document, "provenance", []) or []
        if getattr(provenance, "excerpt", "")
    ]
    if not excerpts and getattr(document, "title", ""):
        excerpts = [document.title]
    tokens: list[str] = []
    for excerpt in excerpts[:3]:
        for raw in re.findall(r"[A-Za-z][A-Za-z0-9./-]*|\d+(?:[.,]\d+)?", excerpt):
            token = _triage_token(raw)
            if token and token not in tokens:
                tokens.append(token)
            if len(tokens) >= 8:
                return tokens
    return tokens


def _triage_token(value: str) -> str:
    token = value.casefold().strip(".,:;()[]{}")
    if not token:
        return ""
    if re.fullmatch(r"\d+(?:[.,]\d+)?", token):
        return "<number>"
    if len(token) == 1:
        return ""
    return token[:40]


def _invoice_facts(bundle) -> JsonDict:
    if bundle is None:
        return {}
    facts = bundle.declaration_facts
    return {
        "invoice_number": _fact_value(facts.invoice.invoice_number),
        "invoice_date": _fact_value(facts.invoice.invoice_date),
        "goods_value": _fact_value(facts.invoice.goods_value),
        "total_amount": _fact_value(facts.invoice.total_amount),
        "transaction_currency": _fact_value(facts.currencies.transaction_currency),
        "freight_currency": _fact_value(facts.currencies.freight_currency),
        "incoterm": _fact_value(facts.incoterms.incoterm),
        "incoterm_named_place": _fact_value(facts.incoterms.named_place),
        "origin_country": _fact_value(facts.countries.origin_country),
        "dispatch_country": _fact_value(facts.countries.dispatch_country),
        "destination_country": _fact_value(facts.countries.destination_country),
        "freight_amounts": [
            _fact_value(fact) for fact in bundle.valuation_evidence.freight_amounts
        ],
        "origin_proof_type": _fact_value(bundle.origin_evidence.proof_type),
    }


def _goods_line_candidates(bundle) -> list[JsonDict]:
    if bundle is None:
        return []
    return [
        {
            "line_id": line.line_id,
            "description": _clean_description(_fact_value(line.description)),
            "quantity": _fact_value(line.quantity),
            "unit": _fact_value(line.unit),
            "value": _fact_value(line.value),
            "currency": _fact_value(line.currency),
            "origin_country": _fact_value(line.origin_country),
            "hs_code": _fact_value(line.hs_code),
            "source_document_type": _enum_value(line.source_document_type),
        }
        for line in bundle.declaration_facts.goods.lines
    ]


def _normalized_lines(job: BatchJob) -> list[JsonDict]:
    return [
        {
            "line_id": line.line_id,
            "source_line_id": line.source_line_id,
            "description": _clean_description(line.description),
            "quantity": line.quantity,
            "unit": line.unit,
            "value": line.value,
            "currency": line.currency,
            "origin_country": line.origin_country,
            "hs_code": line.hs_code,
            "confidence": _round_or_none(line.confidence),
        }
        for line in job.normalized_declaration_lines
    ]


def _classification_workbenches(job: BatchJob) -> list[JsonDict]:
    return [
        {
            "line_id": workbench.line_id,
            "decision_status": _enum_value(workbench.decision.status),
            "can_advance_to_taric_enrichment": workbench.can_advance_to_taric_enrichment,
            "selected_candidate": _selected_workbench_taric(workbench),
            "candidates": [
                _classification_candidate_snapshot(candidate)
                for candidate in workbench.candidates
            ],
            "review_actions": [
                {
                    "action_id": action.action_id,
                    "blocking": action.blocking,
                    "field_path": getattr(action, "field_path", None),
                }
                for action in workbench.review_actions
            ],
        }
        for workbench in job.classification_workbenches
    ]


def _classification_candidate_snapshot(candidate) -> JsonDict:
    payload: JsonDict = {
        "rank": candidate.rank,
        "taric_code": _digits(candidate.taric_code),
        "source": _enum_value(candidate.source),
        "selected": candidate.selected,
        "description": candidate.description,
    }
    reasoning = _taric_child_gate_reasoning(candidate.reasoning)
    if reasoning:
        payload["reasoning"] = reasoning
    return payload


def _taric_child_gate_reasoning(reasoning: str) -> str:
    if "TARIC child evidence gate" not in reasoning:
        return ""
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=\.)\s+", reasoning)
        if "TARIC child evidence gate" in sentence
    ]
    return _clean_description(" ".join(sentences))


def _selected_taric(job: BatchJob) -> list[JsonDict]:
    return [
        {
            "line_id": line.line_id,
            "taric_code": _digits(line.hs_code or ""),
            "description": _clean_description(line.description),
        }
        for line in job.normalized_declaration_lines
    ]


def _origin_results(job: BatchJob) -> list[JsonDict]:
    return [
        {
            "line_id": origin.line_id,
            "taric_code": _digits(origin.taric_code),
            "source_country": origin.source_country,
            "destination_market": origin.destination_market,
            "agreement_slug": origin.agreement_slug,
            "status": _enum_value(origin.status),
            "non_preferential_origin_country": origin.non_preferential_origin_country,
            "preferential_origin_country": origin.preferential_origin_country,
            "preferential_origin_statement": origin.preferential_origin_statement,
            "movement_free_circulation_document": origin.movement_free_circulation_document,
            "preference_claimed": origin.preference_claimed,
            "preference_available": origin.preference_available,
            "preference_needs_review": origin.preference_needs_review,
            "preference_eligible": origin.preference_eligible,
            "proof_type": origin.proof_type,
            "finality": origin.finality,
            "required_evidence": list(origin.required_evidence),
            "blocking_reasons": list(origin.blocking_reasons),
            "duty_treatment_route": (
                origin.duty_treatment_result.route
                if origin.duty_treatment_result is not None
                else None
            ),
            "duty_treatment_status": (
                origin.duty_treatment_result.status
                if origin.duty_treatment_result is not None
                else None
            ),
            "country_of_origin_status": (
                origin.country_of_origin_result.status
                if origin.country_of_origin_result is not None
                else None
            ),
        }
        for origin in job.declaration_origin_preferences
    ]


def _duty_treatments(job: BatchJob) -> list[JsonDict]:
    treatments: list[JsonDict] = []
    for item in job.items:
        treatment = item.duty_treatment_result
        treatments.append(
            {
                "line_id": item.line_id,
                "route": treatment.route if treatment is not None else None,
                "status": treatment.status if treatment is not None else None,
                "treatment_basis": item.duty_treatment_basis,
                "duty_rate": item.duty_rate,
                "duty_amount": item.duty_amount,
                "duty_rate_mfn": (
                    _decimal_text(treatment.duty_rate_mfn)
                    if treatment is not None
                    else None
                ),
                "duty_rate_preferential": (
                    _decimal_text(treatment.duty_rate_preferential)
                    if treatment is not None
                    else None
                ),
                "duty_due_provisional": (
                    _decimal_text(treatment.duty_due_provisional)
                    if treatment is not None
                    else None
                ),
                "duty_due_final": (
                    _decimal_text(treatment.duty_due_final)
                    if treatment is not None
                    else None
                ),
                "non_preferential_origin_country": (
                    treatment.non_preferential_origin_country
                    if treatment is not None
                    else None
                ),
                "preferential_origin_country": (
                    treatment.preferential_origin_country
                    if treatment is not None
                    else None
                ),
                "preferential_origin_statement": (
                    treatment.preferential_origin_statement
                    if treatment is not None
                    else None
                ),
                "movement_free_circulation_document": (
                    treatment.movement_free_circulation_document
                    if treatment is not None
                    else None
                ),
                "preference_claimed": (
                    treatment.preference_claimed if treatment is not None else None
                ),
                "preference_available": (
                    treatment.preference_available if treatment is not None else None
                ),
                "preference_needs_review": (
                    treatment.preference_needs_review if treatment is not None else None
                ),
                "review_required": item.duty_treatment_review_required,
                "why_not_preferential": item.why_not_preferential,
            }
        )
    return treatments


def _valuation_worksheet(job: BatchJob) -> JsonDict | None:
    worksheet = job.declaration_valuation_worksheet
    if worksheet is None:
        return None
    return {
        "shipment_id": worksheet.shipment_id,
        "currency": worksheet.shipment.currency,
        "incoterm": worksheet.shipment.incoterm,
        "total_customs_value_eur": _decimal_text(worksheet.total_customs_value_eur),
        "total_duty_amount_eur": _decimal_text(worksheet.total_duty_amount_eur),
        "total_landed_cost_eur": _decimal_text(worksheet.total_landed_cost_eur),
        "declaration_currency": worksheet.declaration_currency,
        "total_customs_value_declaration_currency": _decimal_text(
            worksheet.total_customs_value_declaration_currency
        ),
        "total_duty_amount_declaration_currency": _decimal_text(
            worksheet.total_duty_amount_declaration_currency
        ),
        "total_landed_cost_declaration_currency": _decimal_text(
            worksheet.total_landed_cost_declaration_currency
        ),
        "declaration_exchange_rate": _decimal_text(worksheet.declaration_exchange_rate),
        "declaration_exchange_rate_source": worksheet.declaration_exchange_rate_source,
        "can_approve": worksheet.can_approve,
        "review_actions": [
            {
                "action_id": action.action_id,
                "blocking": action.blocking,
                "field_path": getattr(action, "field_path", None),
            }
            for action in worksheet.review_actions
        ],
        "lines": [
            {
                "line_id": line.line_id,
                "description": _clean_description(line.description),
                "transaction_value": _decimal_text(line.valuation_result.transaction_value),
                "currency": line.valuation_result.currency,
                "customs_value": _decimal_text(line.valuation_result.customs_value),
                "duty_rate": _decimal_text(line.valuation_result.duty_rate),
                "duty_amount": _decimal_text(line.duty.duty_amount),
                "duty_status": line.duty.status,
                "exchange_rate_used": _decimal_text(line.valuation_result.exchange_rate_used),
                "declaration_currency_output": _declaration_currency_output_snapshot(
                    line.declaration_currency_output
                ),
                "finality": line.valuation_result.finality,
                "notes": list(line.valuation_result.notes),
                "review_actions": [
                    {
                        "action_id": action.action_id,
                        "blocking": action.blocking,
                        "field_path": getattr(action, "field_path", None),
                    }
                    for action in line.review_actions
                ],
            }
            for line in worksheet.lines
        ],
    }


def _declaration_currency_output_snapshot(output) -> JsonDict | None:
    if output is None:
        return None
    return {
        "currency": output.currency,
        "customs_value": _decimal_text(output.customs_value),
        "duty_amount": _decimal_text(output.duty_amount),
        "total_landed_cost": _decimal_text(output.total_landed_cost),
        "exchange_rate": _decimal_text(output.exchange_rate),
        "exchange_rate_source": output.exchange_rate_source,
        "review_required": output.review_required,
        "notes": list(output.notes),
    }


def _taric_enrichment_state(job: BatchJob) -> list[JsonDict]:
    enrichments = {enrichment.line_id: enrichment for enrichment in job.declaration_taric_enrichments}
    states: list[JsonDict] = []
    for line in job.normalized_declaration_lines:
        enrichment = enrichments.get(line.line_id)
        if enrichment is None:
            states.append(
                {
                    "line_id": line.line_id,
                    "taric_code": _digits(line.hs_code or ""),
                    "status": "not_checked",
                    "reason": "classification_review_pending",
                }
            )
            continue
        states.append(
            {
                "line_id": line.line_id,
                "taric_code": _digits(enrichment.taric_code),
                "status": enrichment.status,
                "discovery_status": enrichment.discovery_status,
                "applicability_status": enrichment.applicability_status,
                "mfn_duty_rate": enrichment.mfn_duty_rate,
                "base_duty_rate": enrichment.base_duty_rate,
                "candidate_duty_rate": enrichment.candidate_duty_rate,
                "effective_duty_rate": enrichment.effective_duty_rate,
                "blocking_action_count": enrichment.blocking_action_count,
                "failure_reason": enrichment.failure_reason,
                "component_statuses": enrichment.component_statuses.model_dump(
                    mode="json"
                ),
                "alternative_candidate_codes": [
                    _digits(code) for code in enrichment.alternative_candidate_codes
                ],
            }
        )
    return states


def _canonical_readiness(job: BatchJob) -> JsonDict:
    """Return the fail-closed job readiness without source payload content."""

    readiness = job.domain_readiness
    if readiness is None:
        return {"status": "not_checked", "dimensions": {}, "issue_ids": []}
    return {
        "status": _enum_value(readiness.status),
        "dimensions": {
            _enum_value(state.dimension): _enum_value(state.status)
            for state in readiness.dimensions
        },
        "issue_ids": [issue.issue_id for issue in readiness.issues],
    }


def _blocking_review_issues(job: BatchJob, validation) -> JsonDict:
    validation_issues = []
    if validation is not None:
        validation_issues = [
            {
                "issue_id": issue.issue_id,
                "severity": _enum_value(issue.severity),
                "field_key": issue.field_key,
                "document": issue.document,
            }
            for issue in validation.issues
        ]
    line_missing = [
        {
            "line_id": item.line_id,
            "missing_information": list(item.missing_information),
            "status": _enum_value(item.status),
        }
        for item in job.items
        if item.missing_information
    ]
    return {
        "validation": validation_issues,
        "line_missing_information": line_missing,
    }


def _selected_workbench_taric(workbench) -> str | None:
    if workbench.decision.selected_taric_code:
        return _digits(workbench.decision.selected_taric_code)
    for candidate in workbench.candidates:
        if candidate.selected:
            return _digits(candidate.taric_code)
    if workbench.candidates:
        return _digits(workbench.candidates[0].taric_code)
    return None


def _match_fixture(fixtures: list[ClassificationReplayFixture] | list[ValuationReplayFixture], text: str):
    text_key = _clean_description(text).casefold()
    for fixture in fixtures:
        if fixture.match.casefold() in text_key:
            return fixture
    raise AssertionError(f"No replay fixture matched line description: {text!r}")


def _assert_required_live_stages(
    telemetry: tuple[LiveStageTelemetry, ...],
    job: BatchJob,
) -> None:
    """Fail closed when a required stage is missing, replayed, mocked, or unversioned."""

    by_stage = {record.stage: record for record in telemetry}
    if set(by_stage) != set(REQUIRED_LIVE_STAGES):
        raise RuntimeError("live stage ledger is incomplete")
    forbidden = ("offline", "replay", "fixture", "mock", "not_checked")
    for stage in REQUIRED_LIVE_STAGES:
        record = by_stage[stage]
        identity = " ".join(
            (record.provider, record.model, record.version)
        ).casefold()
        if record.execution_source is not LiveExecutionSource.RUNTIME:
            raise RuntimeError(f"required live stage {stage} used replay execution")
        if record.adapter_invocation_count <= 0:
            raise RuntimeError(f"required live stage {stage} was not exercised")
        if not record.provider.strip() or not record.model.strip() or not record.version.strip():
            raise RuntimeError(f"required live stage {stage} has incomplete identity")
        if any(token in identity for token in forbidden):
            raise RuntimeError(f"required live stage {stage} has a replay/mock identity")
    for identity in job.provider_report:
        value = f"{identity.provider} {identity.model}".casefold()
        if any(token in value for token in ("offline_replay", "packet-regression", "fixture")):
            raise RuntimeError("runtime job provider report contains replay identity")


def _build_live_evaluation_report(
    manifest: PacketRegressionManifest,
    *,
    mode: PacketRunMode,
    raw_map: PacketLiveRawMap,
    stage_telemetry: tuple[LiveStageTelemetry, ...],
    actual: JsonDict,
    expected: JsonDict,
    job: BatchJob,
) -> PacketLiveEvaluationReport:
    """Build metrics without serializing snapshots, paths, names, or OCR text."""

    metrics, critical_silent_error_count = _protected_metrics(
        actual,
        expected,
        job,
    )
    all_checked_and_exact = all(
        metric.status == "ready" and metric.value == 1.0
        for metric in metrics.values()
    )
    return PacketLiveEvaluationReport(
        run_id=uuid.uuid4().hex,
        packet_ref=hashlib.sha256(manifest.packet_id.encode("utf-8")).hexdigest()[:16],
        corpus_ref=hashlib.sha256(raw_map.corpus_version.encode("utf-8")).hexdigest()[:16],
        mode=mode.value,
        population=raw_map.population,
        stages=list(stage_telemetry),
        extraction_run_refs=_extraction_run_references(job),
        metrics=metrics,
        critical_silent_error_count=critical_silent_error_count,
        can_promote=(
            mode is PacketRunMode.PROTECTED_LIVE
            and critical_silent_error_count == 0
            and all_checked_and_exact
        ),
    )


def _extraction_run_references(job: BatchJob) -> list[ExtractionRunReference]:
    """Return content-free references to persisted extraction traces in order."""

    if job.document_bundle is None:
        return []
    return [
        ExtractionRunReference(
            run_id=trace.run_id,
            document_id=trace.document_id,
            schema_document_type=trace.schema_document_type,
            terminal_status=trace.terminal_status,
            first_failing_stage=trace.first_failing_stage,
            prompt_version=trace.prompt_version,
            extractor_version=trace.extractor_version,
        )
        for trace in job.document_bundle.extraction_run_traces
    ]


def _protected_metrics(
    actual: JsonDict,
    expected: JsonDict,
    job: BatchJob,
) -> tuple[dict[str, MetricResult], int]:
    """Calculate the protected live metric set with exact denominators."""

    actual_by_key, actual_id_to_key = _indexed_protected_lines(
        _snapshot_dict_rows(actual, "normalized_declaration_lines")
    )
    expected_by_key, expected_id_to_key = _indexed_protected_lines(
        _snapshot_dict_rows(expected, "normalized_declaration_lines")
    )
    expected_keys = set(expected_by_key)
    actual_keys = set(actual_by_key)
    line_matches = len(expected_keys & actual_keys)

    money_total = money_matches = 0
    for line_key, expected_line in expected_by_key.items():
        if expected_line.get("value") is None and expected_line.get("currency") is None:
            continue
        money_total += 1
        actual_line = actual_by_key.get(line_key, {})
        if _money_value_currency(actual_line) == _money_value_currency(expected_line):
            money_matches += 1

    expected_taric = _rows_by_protected_line_key(
        _snapshot_dict_rows(expected, "selected_taric"),
        expected_id_to_key,
    )
    actual_taric = _rows_by_protected_line_key(
        _snapshot_dict_rows(actual, "selected_taric"),
        actual_id_to_key,
    )
    if not expected_taric:
        expected_taric = {
            key: {"taric_code": row.get("taric_code") or row.get("hs_code")}
            for key, row in expected_by_key.items()
            if str(row.get("taric_code") or row.get("hs_code") or "").strip()
        }
    taric_code_matches = sum(
        _digits(str(actual_taric.get(key, {}).get("taric_code") or ""))
        == _digits(str(expected_row.get("taric_code") or ""))
        for key, expected_row in expected_taric.items()
    )
    actual_taric_states = _rows_by_protected_line_key(
        _snapshot_dict_rows(actual, "taric_enrichment_state"),
        actual_id_to_key,
    )
    expected_taric_states = _rows_by_protected_line_key(
        _snapshot_dict_rows(expected, "taric_enrichment_state"),
        expected_id_to_key,
    )
    rate_matches = sum(
        row.get("effective_duty_rate") is not None
        and str(row.get("status") or "") in {"checked", "resolved", "ready"}
        for key in expected_taric
        if (row := actual_taric_states.get(key)) is not None
    )
    expected_rates = {
        key: _decimal_or_none_from_object(row.get("effective_duty_rate"))
        for key, row in expected_taric_states.items()
        if row.get("effective_duty_rate") is not None
    }
    duty_rate_matches = sum(
        _decimal_or_none_from_object(
            actual_taric_states.get(key, {}).get("effective_duty_rate")
        )
        == expected_rate
        for key, expected_rate in expected_rates.items()
    )
    expected_origin = _rows_by_protected_line_key(
        _snapshot_dict_rows(expected, "origin_result"),
        expected_id_to_key,
    )
    actual_origin = _rows_by_protected_line_key(
        _snapshot_dict_rows(actual, "origin_result"),
        actual_id_to_key,
    )
    origin_matches = sum(
        _material_origin_result(actual_origin.get(key, {}))
        == _material_origin_result(expected_row)
        for key, expected_row in expected_origin.items()
    )
    valuation_matches, valuation_total = _valuation_reconciliation_counts(actual)
    ui_matches, ui_total = _ui_backend_agreement_counts(job)

    metrics = {
        "line_item_recall": MetricResult.from_counts(line_matches, len(expected_keys)),
        "exact_money_currency_match": MetricResult.from_counts(
            money_matches,
            money_total,
        ),
        "taric_code_accuracy": MetricResult.from_counts(
            taric_code_matches,
            len(expected_taric),
        ),
        "rate_retrieval_coverage": MetricResult.from_counts(
            rate_matches,
            len(expected_taric),
        ),
        "duty_rate_accuracy": MetricResult.from_counts(
            duty_rate_matches,
            len(expected_rates),
        ),
        "origin_accuracy": MetricResult.from_counts(
            origin_matches,
            len(expected_origin),
        ),
        "valuation_reconciliation": MetricResult.from_counts(
            valuation_matches,
            valuation_total,
        ),
        "ui_backend_agreement": MetricResult.from_counts(ui_matches, ui_total),
    }
    readiness = actual.get("canonical_readiness")
    ready = isinstance(readiness, dict) and readiness.get("status") == "ready"
    critical_silent_error_count = 0
    if ready:
        critical_silent_error_count = (
            len(expected_keys - actual_keys)
            + (money_total - money_matches)
            + (len(expected_taric) - taric_code_matches)
            + (len(expected_taric) - rate_matches)
            + (len(expected_rates) - duty_rate_matches)
            + (len(expected_origin) - origin_matches)
            + (valuation_total - valuation_matches)
            + (ui_total - ui_matches)
        )
    return metrics, critical_silent_error_count


def _indexed_protected_lines(
    rows: list[dict[str, object]],
) -> tuple[dict[str, dict[str, object]], dict[str, str]]:
    """Index declaration lines by stable source/content identity and occurrence."""

    by_key: dict[str, dict[str, object]] = {}
    id_to_key: dict[str, str] = {}
    occurrences: dict[str, int] = {}
    for row in rows:
        identity = _protected_line_identity(row)
        occurrence = occurrences.get(identity, 0) + 1
        occurrences[identity] = occurrence
        key = f"{identity}#{occurrence}"
        by_key[key] = row
        line_id = str(row.get("line_id") or "").strip()
        if line_id:
            id_to_key[line_id] = key
    return by_key, id_to_key


def _protected_line_identity(row: dict[str, object]) -> str:
    """Return a stable identity that does not depend on ordinal declaration IDs."""

    source_line_id = str(row.get("source_line_id") or "").strip().casefold()
    description = _clean_description(row.get("description")).casefold()
    quantity = _decimal_or_none_from_object(row.get("quantity"))
    unit = str(row.get("unit") or "").strip().upper()
    stable_parts = (
        source_line_id,
        description,
        _canonical_decimal_identity(quantity),
        unit,
    )
    if any(stable_parts):
        return "|".join(stable_parts)
    return f"fallback:{str(row.get('line_id') or '').strip()}"


def _canonical_decimal_identity(value: Decimal | None) -> str:
    """Return a scale-insensitive decimal identity component."""

    if value is None:
        return ""
    return format(value.normalize(), "f")


def _rows_by_protected_line_key(
    rows: list[dict[str, object]],
    id_to_key: dict[str, str],
) -> dict[str, dict[str, object]]:
    """Map line-scoped snapshot rows onto stable protected line keys."""

    mapped: dict[str, dict[str, object]] = {}
    for row in rows:
        key = id_to_key.get(str(row.get("line_id") or "").strip())
        if key:
            mapped[key] = row
    return mapped


def _money_value_currency(
    row: dict[str, object],
) -> tuple[Decimal | None, str]:
    """Return normalized Decimal amount and independently normalized currency."""

    value = str(row.get("value") or "").strip()
    currency = str(row.get("currency") or "").strip().upper()
    if not currency:
        currency_match = re.search(r"\b[A-Za-z]{3}\b", value)
        currency = currency_match.group(0).upper() if currency_match else ""
    amount_match = re.search(r"[-+]?\d[\d\s.,]*", value)
    amount = (
        _decimal_from_localized_text(
            amount_match.group(0),
            minor_units=_currency_minor_units(currency),
        )
        if amount_match is not None
        else None
    )
    return amount, currency


def _currency_minor_units(currency: str) -> int | None:
    """Return the ISO-style currency exponent needed for safe money parsing."""

    if not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    if currency in {"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"}:
        return 3
    if currency in {
        "BIF",
        "CLP",
        "DJF",
        "GNF",
        "ISK",
        "JPY",
        "KMF",
        "KRW",
        "PYG",
        "RWF",
        "UGX",
        "VND",
        "VUV",
        "XAF",
        "XOF",
        "XPF",
    }:
        return 0
    return 2


def _decimal_from_localized_text(
    value: str,
    *,
    minor_units: int | None,
) -> Decimal | None:
    """Parse one localized decimal without floating-point comparison."""

    normalized = re.sub(r"\s+", "", value)
    if "," in normalized and "." in normalized:
        decimal_separator = "," if normalized.rfind(",") > normalized.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        normalized = normalized.replace(thousands_separator, "")
        normalized = normalized.replace(decimal_separator, ".")
    elif "," in normalized:
        normalized = _normalize_single_money_separator(
            normalized,
            ",",
            minor_units=minor_units,
        )
    elif "." in normalized:
        normalized = _normalize_single_money_separator(
            normalized,
            ".",
            minor_units=minor_units,
        )
    try:
        return Decimal(normalized)
    except Exception:
        return None


def _normalize_single_money_separator(
    value: str,
    separator: str,
    *,
    minor_units: int | None,
) -> str:
    """Normalize one decimal/thousands separator using money-scale heuristics."""

    parts = value.split(separator)
    tail = parts[-1]
    if len(parts) > 2:
        if minor_units and len(tail) == minor_units:
            return "".join(parts[:-1]) + "." + tail
        return "".join(parts)
    if minor_units is None:
        return parts[0] + "." + tail
    if minor_units and len(tail) == minor_units:
        return parts[0] + "." + tail
    if len(tail) == 3 and minor_units != 3:
        return "".join(parts)
    if minor_units == 0:
        return "".join(parts)
    return parts[0] + "." + tail


def _material_origin_result(row: dict[str, object]) -> tuple[object, ...]:
    """Return material legal-origin fields used by the promotion gate."""

    return tuple(
        row.get(key)
        for key in (
            "taric_code",
            "source_country",
            "destination_market",
            "agreement_slug",
            "status",
            "non_preferential_origin_country",
            "preferential_origin_country",
            "preferential_origin_statement",
            "movement_free_circulation_document",
            "preference_claimed",
            "preference_available",
            "preference_eligible",
            "proof_type",
            "finality",
            "duty_treatment_route",
            "duty_treatment_status",
            "country_of_origin_status",
        )
    )


def _valuation_reconciliation_counts(snapshot: JsonDict) -> tuple[int, int]:
    """Return exact Decimal reconciliation counts for the declaration worksheet."""

    worksheet = snapshot.get("valuation_worksheet")
    if not isinstance(worksheet, dict):
        return 0, 0
    lines = worksheet.get("lines")
    if not isinstance(lines, list) or not lines:
        return 0, 0
    outputs = [
        line.get("declaration_currency_output")
        for line in lines
        if isinstance(line, dict)
    ]
    if outputs and all(isinstance(output, dict) for output in outputs):
        total = _decimal_or_none_from_object(
            worksheet.get("total_customs_value_declaration_currency")
        )
        line_values = [
            _decimal_or_none_from_object(output.get("customs_value"))
            for output in outputs
            if isinstance(output, dict)
        ]
    elif str(worksheet.get("currency") or "").upper() == "EUR":
        total = _decimal_or_none_from_object(worksheet.get("total_customs_value_eur"))
        line_values = [
            _decimal_or_none_from_object(line.get("customs_value"))
            for line in lines
            if isinstance(line, dict)
        ]
    else:
        return 0, 0
    if total is None or not line_values or any(value is None for value in line_values):
        return 0, 1
    return (int(sum(value for value in line_values if value is not None) == total), 1)


def _ui_backend_agreement_counts(job: BatchJob) -> tuple[int, int]:
    """Compare the canonical batch item with the exact UI/SSE row DTO."""

    matches = 0
    for index, item in enumerate(job.items):
        row = review_grid_row_payload(index, item)
        expected = {
            "description": item.description,
            "taric_code_raw": item.taric_code,
            "origin_country": item.origin_country or "—",
            "invoice_value": item.invoice_value,
            "currency": item.currency,
            "customs_value": item.customs_value,
            "duty_amount": item.duty_amount,
        }
        if all(_same_scalar(row.get(key), value) for key, value in expected.items()):
            matches += 1
    return matches, len(job.items)


def _snapshot_dict_rows(snapshot: JsonDict, key: str) -> list[dict[str, object]]:
    value = snapshot.get(key)
    if not isinstance(value, list):
        return []
    return [dict(row) for row in value if isinstance(row, dict)]


def _decimal_or_none_from_object(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _same_scalar(left: object, right: object) -> bool:
    if left is None or right is None:
        return left is right
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except Exception:
        return str(left) == str(right)


def _assert_live_provider_mode_allowed(manifest: PacketRegressionManifest) -> None:
    _ = manifest
    if not _live_provider_mode_enabled():
        raise RuntimeError(
            "Live packet regression mode requires "
            f"{LIVE_LLM_REGRESSION_ENV_VAR}=1 or {LIVE_PROVIDER_ENV_VAR}=1."
        )
    if os.getenv("CUSTOMS_USE_MOCK_LLM", "").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        raise RuntimeError(
            "Live packet regression mode cannot run with CUSTOMS_USE_MOCK_LLM enabled."
        )


def _live_provider_mode_enabled() -> bool:
    return (
        os.getenv(LIVE_LLM_REGRESSION_ENV_VAR) == "1"
        or os.getenv(LIVE_PROVIDER_ENV_VAR) == "1"
    )


def _format_taric(code: str) -> str:
    digits = _digits(code)
    if len(digits) == 10:
        return f"{digits[:4]}.{digits[4:6]}.{digits[6:8]}.{digits[8:]}"
    if len(digits) == 8:
        return f"{digits[:4]}.{digits[4:6]}.{digits[6:]}"
    return code


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-") or "line"


def _decimal_or_none(value: str | None) -> Decimal | None:
    return Decimal(value) if value is not None else None


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _fact_value(fact) -> JsonValue:
    if fact is None:
        return None
    value = getattr(fact, "value", None)
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, dict):
        return {
            str(key): str(val) if isinstance(val, Decimal) else val
            for key, val in value.items()
        }
    return value


def _enum_value(value) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _round_or_none(value: float | None) -> float | None:
    return None if value is None else round(float(value), 3)


def _string_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _clean_description(value: object) -> str:
    text = str(value or "").strip()
    text = re.sub(r"\s+", " ", text)
    text = text.replace("85 pct", "85%")
    text = re.sub(r"\s+\.$", "", text)
    return text


async def _main_async(args: argparse.Namespace) -> int:
    mode = _resolved_cli_mode(args)
    live_mode = mode is not PacketRunMode.REPLAY
    if live_mode and (args.write_snapshot or args.comparison_report):
        raise ValueError(
            "live modes cannot write or emit raw snapshot comparison artifacts"
        )
    result = await run_packet_regression(
        args.packet_dir,
        review_override_file=args.review_override,
        mode=mode,
        raw_path_map=args.raw_path_map,
    )
    if live_mode:
        if result.live_report is None:
            raise RuntimeError("live packet run did not produce a protected report")
        report_text = result.live_report.model_dump_json(indent=2)
        if args.report_output:
            report_path = Path(args.report_output).expanduser().resolve()
            if _is_within_repository(report_path):
                raise ValueError("live reports must be written outside the Git worktree")
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(report_text + "\n", encoding="utf-8")
        print(report_text)
        if mode is PacketRunMode.SHADOW_LIVE:
            return 0
        return 0 if result.live_report.can_promote else 1
    packet_dir = Path(args.packet_dir)
    expected_path = packet_dir / _load_manifest(packet_dir).expected_snapshot
    if args.write_snapshot or os.getenv(UPDATE_SNAPSHOTS_ENV_VAR) == "1":
        expected_path.write_text(
            json.dumps(result.snapshot, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote {expected_path}")
        return 0
    if args.comparison_report:
        expected = (
            json.loads(expected_path.read_text(encoding="utf-8"))
            if expected_path.exists()
            else {}
        )
        report = build_packet_comparison_report(
            result.snapshot,
            expected,
            packet_id=result.packet_id,
        )
        print(report.model_dump_json(indent=2))
        return 0 if report.matches else 1
    print(json.dumps(result.snapshot, indent=2, sort_keys=True))
    if expected_path.exists():
        assert_packet_snapshot_matches(
            result.snapshot,
            json.loads(expected_path.read_text(encoding="utf-8")),
        )
    return 0


def _resolved_cli_mode(args: argparse.Namespace) -> PacketRunMode:
    """Resolve deprecated live flags without allowing ambiguous mode selection."""

    mode = PacketRunMode(args.mode)
    live_alias = bool(args.live or args.live_provider)
    if live_alias and mode is not PacketRunMode.REPLAY:
        raise ValueError("--live cannot be combined with a non-replay --mode")
    return PacketRunMode.PROTECTED_LIVE if live_alias else mode


def main() -> int:
    """Run packet regression from the command line."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet_dir", help="Packet fixture directory containing manifest.json.")
    parser.add_argument("--review-override", help="Optional review override JSON file.")
    parser.add_argument(
        "--mode",
        choices=[mode.value for mode in PacketRunMode],
        default=PacketRunMode.REPLAY.value,
        help="Run saved replay, non-promoting shadow live, or protected live.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Deprecated alias for --mode protected-live.",
    )
    parser.add_argument("--live-provider", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--raw-path-map",
        help="External packet_live_map.v1 JSON required by live modes.",
    )
    parser.add_argument(
        "--report-output",
        help="Optional live report path outside the Git worktree.",
    )
    parser.add_argument("--write-snapshot", action="store_true", help="Update expected_snapshot.json.")
    parser.add_argument(
        "--comparison-report",
        action="store_true",
        help="Print a stable JSON comparison report instead of the full snapshot.",
    )
    args = parser.parse_args()
    mode = _resolved_cli_mode(args)
    if mode is not PacketRunMode.REPLAY:
        logging.disable(logging.CRITICAL)
    try:
        return asyncio.run(_main_async(args))
    except Exception as exc:
        if mode is PacketRunMode.REPLAY:
            raise
        print(json.dumps(live_failure_payload(mode, exc), sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
