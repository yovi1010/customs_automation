"""Offline packet regression runner for batch declaration workflows."""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import os
import re
from dataclasses import dataclass
from datetime import date  # noqa: TC003
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.main import (
    _batch_origin_config_from_form,
    _build_verified_documents_context,
    _linked_supporting_verified_text,
    _primary_verified_invoice_text,
    _review_state_from_form,
)
from customs_assistant.batch.declaration_classification import DocumentCodeCandidateExpansion
from customs_assistant.batch.document_intelligence.models import (
    DocumentTriageGroup,
    DocumentTriageResult,
)
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.batch.models import BatchJob, JobStatus, SupportingDocContext, UploadedInvoice
from customs_assistant.batch.ocr_quality import OcrPageResult
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, ValuationResult

JsonValue = object
JsonDict = dict[str, object]

LIVE_PROVIDER_ENV_VAR = "CUSTOMS_PACKET_REGRESSION_LIVE"
LIVE_LLM_REGRESSION_ENV_VAR = "LIVE_LLM_REGRESSION"
UPDATE_SNAPSHOTS_ENV_VAR = "CUSTOMS_PACKET_REGRESSION_UPDATE_SNAPSHOTS"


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

    file_id: int
    filename: str
    is_primary: bool = False
    mime_type: str = "application/pdf"
    pages: list[PacketPageFixture]
    triage_groups: list[PacketTriageGroupFixture]
    review_fields: dict[str, object] = Field(default_factory=dict)
    local_path_env: str | None = None
    local_path: str | None = None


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


async def run_packet_regression(
    packet_dir: str | Path,
    *,
    review_override_file: str | Path | None = None,
    live_provider_mode: bool = False,
) -> PacketRegressionResult:
    """Run one packet fixture through upload/review/validation/decision helpers."""

    packet_path = Path(packet_dir)
    manifest = _load_manifest(packet_path)
    if live_provider_mode:
        _assert_live_provider_mode_allowed(manifest)
    if review_override_file is not None:
        manifest = _apply_review_overrides(manifest, Path(review_override_file))

    files, ocr_cache, page_text_cache, page_result_cache, triage_cache = _fixture_caches(manifest)
    form = _review_form(manifest)
    active_file_id = int(files[0]["id"])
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
        filename=str(files[0]["filename"]),
        file_type="pdf",
        raw_content=bytes(files[0]["content"]),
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
    processor = _packet_processor(manifest)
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
    completed = processor.jobs[job_id].model_copy(deep=True)
    return PacketRegressionResult(
        packet_id=manifest.packet_id,
        job_id=job_id,
        snapshot=_sanitize_packet_snapshot(manifest, completed),
    )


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
) -> PacketComparisonReport:
    """Run one packet fixture and compare it with its expected snapshot."""

    result = await run_packet_regression(
        packet_dir,
        review_override_file=review_override_file,
        live_provider_mode=live_provider_mode,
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


def _fixture_content(document: PacketDocumentFixture) -> bytes:
    local_path = _local_path_for_document(document)
    if local_path and local_path.exists():
        return local_path.read_bytes()
    return b"%PDF-1.4\n% synthetic packet regression placeholder\n"


def _local_path_for_document(document: PacketDocumentFixture) -> Path | None:
    if document.local_path_env:
        value = os.getenv(document.local_path_env)
        if value:
            return Path(value)
    if document.local_path:
        return Path(document.local_path)
    return None


def _review_form(manifest: PacketRegressionManifest) -> _RegressionForm:
    active = manifest.documents[0]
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
    processor = BatchProcessor(
        requests_per_minute=1000,
        declaration_classifier=_ReplayClassificationProvider(manifest.classifications),
        document_code_expansion_provider=_ReplayDocumentCodeExpansionProvider(),
        declaration_valuation_provider=_ReplayValuationProvider(manifest.valuations),
        declaration_taric_risk_provider=_ReplayTaricRiskProvider(manifest.taric),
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
    }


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


def _assert_live_provider_mode_allowed(manifest: PacketRegressionManifest) -> None:
    if not _live_provider_mode_enabled():
        raise RuntimeError(
            "Live packet regression mode requires "
            f"{LIVE_LLM_REGRESSION_ENV_VAR}=1 or {LIVE_PROVIDER_ENV_VAR}=1."
        )
    missing = [
        document.filename
        for document in manifest.documents
        if _local_path_for_document(document) is None
    ]
    if missing:
        joined = ", ".join(missing)
        raise RuntimeError(
            "Live packet regression mode requires local raw document paths "
            f"or env vars in the manifest; missing: {joined}."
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
    result = await run_packet_regression(
        args.packet_dir,
        review_override_file=args.review_override,
        live_provider_mode=args.live_provider,
    )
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


def main() -> int:
    """Run packet regression from the command line."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet_dir", help="Packet fixture directory containing manifest.json.")
    parser.add_argument("--review-override", help="Optional review override JSON file.")
    parser.add_argument("--live-provider", action="store_true", help="Require live-provider gating.")
    parser.add_argument("--write-snapshot", action="store_true", help="Update expected_snapshot.json.")
    parser.add_argument(
        "--comparison-report",
        action="store_true",
        help="Print a stable JSON comparison report instead of the full snapshot.",
    )
    return asyncio.run(_main_async(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
