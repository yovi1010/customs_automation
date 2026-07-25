"""Tests for persisted, stage-level document extraction run traces."""

from __future__ import annotations

import hashlib
import json

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentObjectExtractionAgent,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
    ExtractionStage,
    ExtractionStageEvent,
    GoodsLineCandidate,
)
from customs_assistant.batch.document_intelligence.extraction_candidates import (
    CandidateChunkResponse,
)
from customs_assistant.batch.document_intelligence.review_state import (
    _base_artifact_hashes,
)

OCR_TEXT = """
Commercial invoice INV-SYNTH-100
Date 2026-07-01
Seller Synthetic Exporter
Buyer Synthetic Importer
Currency EUR
Goods value 240.00 EUR
Invoice total 240.00 EUR
Synthetic widgets | 2 EA | 120.00 EUR | 240.00 EUR
"""

_EXPLICIT_HEADER_NOT_FOUND = [
    "incoterm.code",
    "incoterm.named_place",
    "country.origin_country",
    "invoice.tax_amount",
    "invoice.discount_amount",
    "valuation.freight_amount",
    "valuation.insurance_amount",
]
_EXPLICIT_ROW_NOT_FOUND = [
    "document_hs_code",
    "trade_name",
    "material_family",
    "polymer_type",
    "product_form",
    "grade_or_application",
    "package_form",
    "article_dimensions_present",
    "finished_article_indicators",
    "primary_form_indicators",
]


def _payload(*, include_line: bool = True) -> str:
    """Return a source-cited synthetic commercial-invoice response."""

    line_items = (
        [
            {
                "description": "Synthetic widgets",
                "quantity": "2",
                "unit": "EA",
                "unit_price": "120.00",
                "line_value": "240.00",
                "currency": "EUR",
                "not_found_keys": _EXPLICIT_ROW_NOT_FOUND,
                "source_excerpt": "Synthetic widgets | 2 EA | 120.00 EUR | 240.00 EUR",
                "confidence": 0.91,
            }
        ]
        if include_line
        else []
    )
    return json.dumps(
        {
            "document_type": "commercial_invoice",
            "role": "primary_goods_invoice",
            "fields": [
                {
                    "key": "invoice.invoice_number",
                    "value": "INV-SYNTH-100",
                    "source_excerpt": "Commercial invoice INV-SYNTH-100",
                    "confidence": 0.93,
                },
                {
                    "key": "invoice.invoice_date",
                    "value": "2026-07-01",
                    "source_excerpt": "Date 2026-07-01",
                    "confidence": 0.93,
                },
                {
                    "key": "party.seller",
                    "value": "Synthetic Exporter",
                    "source_excerpt": "Seller Synthetic Exporter",
                    "confidence": 0.93,
                },
                {
                    "key": "party.buyer",
                    "value": "Synthetic Importer",
                    "source_excerpt": "Buyer Synthetic Importer",
                    "confidence": 0.93,
                },
                {
                    "key": "currency.transaction_currency",
                    "value": "EUR",
                    "source_excerpt": "Currency EUR",
                    "confidence": 0.93,
                },
            ],
            "totals": [
                {
                    "key": "invoice.goods_value",
                    "value": "240.00 EUR",
                    "source_excerpt": "Goods value 240.00 EUR",
                    "confidence": 0.93,
                },
                {
                    "key": "invoice.total_amount",
                    "value": "240.00 EUR",
                    "source_excerpt": "Invoice total 240.00 EUR",
                    "confidence": 0.93,
                },
            ],
            "line_items": line_items,
            "alternatives": [],
            "not_found_keys": _EXPLICIT_HEADER_NOT_FOUND,
            "source_notes": [],
            "confidence": 0.92,
        }
    )


class FixedProvider:
    """Fake provider returning one configured response without network calls."""

    model = "fake-schema-model"

    def __init__(self, response: str) -> None:
        self.response = response
        self.calls = 0

    async def generate(self, **_kwargs: object) -> str:
        """Return the configured response."""

        self.calls += 1
        return self.response

    async def generate_with_image(self, **_kwargs: object) -> str:
        """Reject image calls in this text-only test."""

        raise AssertionError("unexpected image call")


class FailingProvider(FixedProvider):
    """Fake provider raising a safe-to-classify runtime error."""

    async def generate(self, **_kwargs: object) -> str:
        """Raise without making an external call."""

        self.calls += 1
        raise TimeoutError("synthetic provider timeout")


class LegacyWholePayloadRepairTrapProvider(FixedProvider):
    """Fake provider exposing any obsolete pre-identity repair call."""

    def __init__(self, legacy_repair_response: str) -> None:
        super().__init__(self._invalid_total_payload())
        self.legacy_repair_response = legacy_repair_response
        self.legacy_repair_calls = 0

    @staticmethod
    def _invalid_total_payload() -> str:
        """Return a payload whose goods value conflicts with its source excerpt."""

        payload = json.loads(_payload())
        payload["totals"][0]["value"] = "300.00 EUR"
        return json.dumps(payload)

    async def generate(self, **kwargs: object) -> str:
        """Return the initial failure and expose any legacy retry."""

        self.calls += 1
        prompt = str(kwargs.get("prompt", ""))
        if "Repair the schema extraction JSON" not in prompt:
            return self.response
        self.legacy_repair_calls += 1
        return self.legacy_repair_response


def _base_bundle() -> DocumentBundle:
    return DocumentBundle(
        bundle_id="packet-synthetic",
        documents=[
            DocumentRecord(
                document_id="document-synthetic-1",
                segment_id="segment-synthetic-1",
                filename="synthetic-invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
                source_artifact_ids=["artifact-synthetic-1"],
            )
        ],
    )


def test_extraction_trace_contract_rejects_unknown_or_negative_count_keys() -> None:
    """Candidate counts are low-cardinality and cannot become a content channel."""

    common = {
        "sequence": 1,
        "stage": ExtractionStage.GENERATION,
        "status": ExtractionRunStatus.COMPLETE,
        "reason_codes": ["provider_completed"],
        "started_at": "2026-07-15T10:00:00Z",
        "completed_at": "2026-07-15T10:00:01Z",
        "duration_ms": 1000,
    }
    with pytest.raises(ValidationError):
        ExtractionStageEvent(**common, candidate_counts={"supplier_name": 1})
    with pytest.raises(ValidationError):
        ExtractionStageEvent(**common, candidate_counts={"generated_rows": -1})
    event = ExtractionStageEvent(**common, candidate_counts={})
    with pytest.raises(ValidationError):
        ExtractionRunTrace(
            run_id="run-out-of-order",
            document_id="doc-out-of-order",
            schema_document_type=DocumentType.COMMERCIAL_INVOICE,
            schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            prompt_version="prompt-v1",
            extractor_version="extractor-v1",
            terminal_status=ExtractionRunStatus.COMPLETE,
            events=[event.model_copy(update={"sequence": 2})],
        )


def test_extraction_trace_contract_rejects_unexpected_sensitive_fields() -> None:
    """Trace contracts cannot persist raw OCR or provider response content."""

    common = {
        "run_id": "run-sensitive-field",
        "document_id": "doc-sensitive-field",
        "schema_document_type": DocumentType.COMMERCIAL_INVOICE,
        "schema_role": DocumentRole.PRIMARY_GOODS_INVOICE,
        "prompt_version": "prompt-v1",
        "extractor_version": "extractor-v1",
        "terminal_status": ExtractionRunStatus.COMPLETE,
    }
    with pytest.raises(ValidationError):
        ExtractionRunTrace(**common, raw_ocr=OCR_TEXT)
    with pytest.raises(ValidationError):
        ExtractionStageEvent(
            sequence=1,
            stage=ExtractionStage.GENERATION,
            status=ExtractionRunStatus.COMPLETE,
            reason_codes=["provider_completed"],
            started_at="2026-07-15T10:00:00Z",
            completed_at="2026-07-15T10:00:01Z",
            duration_ms=1000,
            provider_response=_payload(),
        )


@pytest.mark.asyncio
async def test_disabled_empty_and_truncated_inputs_have_conservative_statuses() -> None:
    """Not-run, unusable, and truncated inputs never masquerade as complete."""

    disabled = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=False,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    assert disabled.extraction_run_traces[0].terminal_status == (
        ExtractionRunStatus.NOT_CHECKED
    )
    assert disabled.extraction_run_traces[0].first_failing_stage == (
        ExtractionStage.ELIGIBILITY
    )

    empty = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text="  ",
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    assert empty.extraction_run_traces[0].terminal_status == ExtractionRunStatus.BLOCKED
    assert "input_empty" in empty.extraction_run_traces[0].issue_codes

    agent = DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )
    agent.max_chars = 20
    truncated = await agent.enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    trace = truncated.extraction_run_traces[0]
    assert trace.truncated is True
    assert trace.terminal_status == ExtractionRunStatus.NEEDS_REVIEW
    assert trace.first_failing_stage == ExtractionStage.EVIDENCE_PACK
    assert "input_truncated" in trace.issue_codes


@pytest.mark.asyncio
async def test_successful_enrichment_persists_ordered_terminal_trace() -> None:
    """A successful run records every entered stage and one terminal status."""

    provider = FixedProvider(_payload())
    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
        language="en",
    )

    assert provider.calls == 1
    assert len(bundle.extraction_run_traces) == 1
    trace = bundle.extraction_run_traces[0]
    assert trace.document_id.startswith("doc-")
    assert trace.document_id != "document-synthetic-1"
    assert trace.segment_id is not None
    assert trace.segment_id.startswith("segment-")
    assert trace.segment_id != "segment-synthetic-1"
    assert len(trace.input_artifact_ids) == 1
    assert trace.input_artifact_ids[0].startswith("artifact-")
    assert trace.input_artifact_ids[0] != "artifact-synthetic-1"
    assert trace.terminal_status == ExtractionRunStatus.COMPLETE
    assert trace.first_failing_stage is None
    assert trace.provider == "FixedProvider"
    assert trace.model_id == "fake-schema-model"
    assert trace.prompt_version
    assert trace.extractor_version
    assert len(bundle.schema_extraction_results) == 1
    result = bundle.schema_extraction_results[0]
    assert result.run_id == trace.run_id
    assert result.status == ExtractionRunStatus.COMPLETE
    assert set(_EXPLICIT_HEADER_NOT_FOUND) <= set(result.not_found_keys)
    row = result.line_items[0]
    assert row.not_found_keys == _EXPLICIT_ROW_NOT_FOUND
    assert {
        f"line_items[{row.candidate_id}].{key}"
        for key in _EXPLICIT_ROW_NOT_FOUND
    } <= set(result.not_found_keys)
    assert not set(result.not_found_keys) & set(result.unresolved_keys)
    assert [event.sequence for event in trace.events] == list(
        range(1, len(trace.events) + 1)
    )
    assert [event.stage for event in trace.events] == [
        ExtractionStage.ELIGIBILITY,
        ExtractionStage.EVIDENCE_PACK,
        ExtractionStage.GENERATION,
        ExtractionStage.PARSE,
        ExtractionStage.VALIDATION,
        ExtractionStage.FUSION,
        ExtractionStage.PROMOTION,
    ]
    assert trace.events[-1].candidate_counts["accepted_rows"] == 1
    generation = next(
        event for event in trace.events if event.stage is ExtractionStage.GENERATION
    )
    parse = next(event for event in trace.events if event.stage is ExtractionStage.PARSE)
    expected_bytes = _payload().encode("utf-8")
    assert generation.response_sha256 == hashlib.sha256(expected_bytes).hexdigest()
    assert generation.response_byte_count == len(expected_bytes)
    assert parse.response_sha256 == generation.response_sha256
    assert _payload() not in trace.model_dump_json()


@pytest.mark.asyncio
async def test_provider_success_with_zero_rows_names_validation_failure() -> None:
    """A completed provider call is not extraction success when no row is promotable."""

    bundle = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload(include_line=False)),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    trace = bundle.extraction_run_traces[0]
    assert trace.terminal_status == ExtractionRunStatus.BLOCKED
    assert trace.first_failing_stage == ExtractionStage.VALIDATION
    assert "all_candidates_rejected" in trace.issue_codes
    assert any(
        event.stage == ExtractionStage.VALIDATION
        and "all_candidates_rejected" in event.reason_codes
        for event in trace.events
    )


@pytest.mark.asyncio
async def test_fused_existing_row_counts_as_accepted_promotion() -> None:
    """A deduplicated row is accepted even when candidate-list length is stable."""

    base = _base_bundle()
    base.goods_candidates = [
        GoodsLineCandidate(
            description="Synthetic widgets",
            quantity=2,
            unit="EA",
            unit_price=120,
            value=240,
            currency="EUR",
        )
    ]
    bundle = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=base,
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    trace = bundle.extraction_run_traces[0]
    assert len(bundle.goods_candidates) == 1
    assert trace.terminal_status == ExtractionRunStatus.COMPLETE
    assert trace.events[-1].candidate_counts["accepted_rows"] == 1
    assert "no_candidates_promoted" not in trace.issue_codes


@pytest.mark.asyncio
async def test_text_only_validation_failure_does_not_enter_repair_stage() -> None:
    """Text-only extraction defers repair until stable post-fusion evidence exists."""

    provider = LegacyWholePayloadRepairTrapProvider(_payload())
    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=True,
        repair_max_attempts=1,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    trace = bundle.extraction_run_traces[0]
    repair_events = [
        event for event in trace.events if event.stage == ExtractionStage.REPAIR
    ]
    assert provider.calls == 1
    assert provider.legacy_repair_calls == 0
    assert trace.repair_attempt_count == 0
    assert trace.terminal_status == ExtractionRunStatus.BLOCKED
    assert repair_events == []
    assert "validation_failed" in trace.issue_codes
    assert "coverage_failed" in trace.issue_codes


@pytest.mark.asyncio
async def test_text_only_extraction_preserves_unrepaired_review_state() -> None:
    """A legacy full-payload response cannot replace the original review state."""

    provider = LegacyWholePayloadRepairTrapProvider(_payload())
    bundle = await DocumentObjectExtractionAgent(
        llm_provider=provider,
        enabled=True,
        repair_enabled=True,
        repair_max_attempts=1,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    trace = bundle.extraction_run_traces[0]
    repair_events = [
        event for event in trace.events if event.stage == ExtractionStage.REPAIR
    ]
    assert provider.calls == 1
    assert provider.legacy_repair_calls == 0
    assert trace.repair_attempt_count == 0
    assert trace.terminal_status == ExtractionRunStatus.BLOCKED
    assert repair_events == []
    result = bundle.schema_extraction_results[0]
    assert next(
        total.value
        for total in result.totals
        if total.key == "invoice.goods_value"
    ) == "300.00 EUR"
    assert any(
        issue.field_key == "invoice.total_reconciliation"
        for issue in result.validation_issues
    )


@pytest.mark.asyncio
async def test_parse_and_provider_failures_return_reviewable_terminal_traces() -> None:
    """Provider and parse failures are persisted instead of silent success."""

    parse_bundle = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider("not-json"),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    parse_trace = parse_bundle.extraction_run_traces[0]
    assert parse_trace.terminal_status == ExtractionRunStatus.FAILED
    assert parse_trace.first_failing_stage == ExtractionStage.PARSE
    assert "parse_failed" in parse_trace.issue_codes
    parse_event = next(
        event for event in parse_trace.events if event.stage is ExtractionStage.PARSE
    )
    assert parse_event.response_sha256 == hashlib.sha256(b"not-json").hexdigest()
    assert parse_event.response_byte_count == len(b"not-json")
    assert parse_event.validation_error_paths == ("response_json",)
    assert "not-json" not in parse_trace.model_dump_json()

    provider_bundle = await DocumentObjectExtractionAgent(
        llm_provider=FailingProvider(""),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    provider_trace = provider_bundle.extraction_run_traces[0]
    assert provider_trace.terminal_status == ExtractionRunStatus.FAILED
    assert provider_trace.first_failing_stage == ExtractionStage.GENERATION
    assert provider_trace.failure_error_class == "TimeoutError"
    assert "provider_failed" in provider_trace.issue_codes
    assert provider_bundle.missing_information


@pytest.mark.asyncio
async def test_unexpected_validation_and_fusion_errors_have_failed_stage_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internal failures still return one terminal trace naming their stage."""

    validation_agent = DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )

    def fail_validation(*_args: object, **_kwargs: object) -> object:
        raise ValueError("synthetic validation failure")

    monkeypatch.setattr(
        validation_agent,
        "_validated_extraction",
        fail_validation,
    )
    validation_bundle = await validation_agent.enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    validation_trace = validation_bundle.extraction_run_traces[0]
    assert validation_trace.terminal_status == ExtractionRunStatus.FAILED
    assert validation_trace.first_failing_stage == ExtractionStage.VALIDATION
    assert validation_trace.events[-1].status == ExtractionRunStatus.FAILED
    assert validation_trace.events[-1].reason_codes == ["validation_failed"]

    fusion_agent = DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )

    def fail_fusion(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("synthetic fusion failure")

    monkeypatch.setattr(
        fusion_agent,
        "_apply_extraction_with_metrics",
        fail_fusion,
    )
    fusion_bundle = await fusion_agent.enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    fusion_trace = fusion_bundle.extraction_run_traces[0]
    assert fusion_trace.terminal_status == ExtractionRunStatus.FAILED
    assert fusion_trace.first_failing_stage == ExtractionStage.FUSION
    assert fusion_trace.events[-1].status == ExtractionRunStatus.FAILED
    assert fusion_trace.events[-1].reason_codes == ["candidate_fusion_failed"]
    assert len(fusion_bundle.schema_extraction_results) == 1
    failed_result = fusion_bundle.schema_extraction_results[0]
    assert failed_result.run_id == fusion_trace.run_id
    assert failed_result.status == ExtractionRunStatus.FAILED
    assert failed_result.coverage.status == ExtractionRunStatus.FAILED
    assert "candidate_fusion_failed" in failed_result.coverage.unresolved_gap_codes


@pytest.mark.asyncio
async def test_retry_links_to_prior_trace_without_overwriting_it() -> None:
    """A retry appends a new run and points to the previous immutable run."""

    failed = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider("not-json"),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=_base_bundle(),
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    first_run_id = failed.extraction_run_traces[0].run_id

    retried = await DocumentObjectExtractionAgent(
        llm_provider=FixedProvider(_payload()),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=OCR_TEXT,
        base_bundle=failed,
        filename="synthetic-invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    assert len(retried.extraction_run_traces) == 2
    assert retried.extraction_run_traces[0].run_id == first_run_id
    assert retried.extraction_run_traces[1].prior_run_id == first_run_id
    assert retried.extraction_run_traces[1].run_id != first_run_id


def test_trace_round_trip_has_one_terminal_status() -> None:
    """Trace JSON round-trips without converting status or event ordering."""

    event = ExtractionStageEvent(
        sequence=1,
        stage=ExtractionStage.ELIGIBILITY,
        status=ExtractionRunStatus.NOT_CHECKED,
        reason_codes=["extraction_disabled"],
        started_at="2026-07-15T10:00:00Z",
        completed_at="2026-07-15T10:00:00Z",
        duration_ms=0,
        candidate_counts={},
    )
    trace = ExtractionRunTrace(
        run_id="run-synthetic",
        document_id="document-synthetic",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=0,
        input_page_count=0,
        terminal_status=ExtractionRunStatus.NOT_CHECKED,
        first_failing_stage=ExtractionStage.ELIGIBILITY,
        events=[event],
    )

    restored = ExtractionRunTrace.model_validate_json(trace.model_dump_json())
    assert restored == trace
    assert restored.events[0].status == restored.terminal_status

    with pytest.raises(ValidationError):
        DocumentBundle(extraction_run_traces=[trace, trace])


@pytest.mark.parametrize("historical_attempts", [2, 3])
def test_historical_multi_attempt_trace_remains_readable(
    historical_attempts: int,
) -> None:
    """The new one-attempt runtime policy does not invalidate persisted v1 traces."""

    trace = ExtractionRunTrace(
        run_id=f"run-historical-{historical_attempts}",
        document_id="document-historical",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        terminal_status=ExtractionRunStatus.NEEDS_REVIEW,
        repair_attempt_count=historical_attempts,
    )

    restored = ExtractionRunTrace.model_validate_json(trace.model_dump_json())

    assert restored.repair_attempt_count == historical_attempts


def test_packet_reconciliation_preserves_child_extraction_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Packet reconciliation concatenates trace history from child bundles."""

    trace = ExtractionRunTrace(
        run_id="run-child",
        document_id="doc-child",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=10,
        input_page_count=1,
        terminal_status=ExtractionRunStatus.COMPLETE,
    )
    child = DocumentBundle(
        bundle_id="child",
        documents=[
            DocumentRecord(
                document_id="doc-child",
                filename="synthetic.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        extraction_run_traces=[trace],
    )
    reconciler = DocumentReconciler()
    monkeypatch.setattr(
        reconciler,
        "_reconcile_child_documents",
        lambda _documents: [child],
    )

    packet = reconciler.reconcile_documents(
        [DocumentInput(filename="synthetic.pdf", text="Commercial invoice")]
    )

    assert packet.extraction_run_traces == [trace]


def test_trace_timestamps_do_not_change_source_artifact_fallback_hash() -> None:
    """Run attempts are audit state, not source-content identity."""

    bundle = _base_bundle()
    before = _base_artifact_hashes(bundle)
    trace = ExtractionRunTrace(
        run_id="run-after-hash",
        document_id="document-synthetic-1",
        segment_id="segment-synthetic-1",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        input_character_count=10,
        input_page_count=1,
        terminal_status=ExtractionRunStatus.COMPLETE,
    )
    bundle.extraction_run_traces.append(trace)

    assert _base_artifact_hashes(bundle) == before


def test_validation_diagnostics_redact_unknown_model_property_names() -> None:
    """Safe parse diagnostics expose schema locations, never authored key text."""

    malicious_key = "private_customer_name"
    with pytest.raises(ValidationError) as caught:
        CandidateChunkResponse.model_validate({malicious_key: "sensitive value"})

    paths = DocumentObjectExtractionAgent._validation_error_paths(caught.value)

    assert any("$unknown_field" in path for path in paths)
    assert all(malicious_key not in path for path in paths)
