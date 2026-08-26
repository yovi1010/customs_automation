"""Acceptance coverage for durable packet finalization handoff."""

from __future__ import annotations

import asyncio
import json
import re
import time
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from app.i18n import set_lang
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentObjectExtractionAgent,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
)
from customs_assistant.batch.models import (
    JobStatus,
    PacketFinalizationStage,
    PacketFinalizationStatus,
    UploadedInvoice,
)
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from tests.batch_session_scope import bind_job_to_client


def test_packet_finalization_reservation_is_durable_and_idempotent(tmp_path) -> None:
    """The same owner-scoped input key must resume one durable job."""

    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    processor = BatchProcessor(job_repository=repository)

    first = processor.reserve_job(
        owner_id="owner-1",
        tenant_id="tenant-1",
        language="en",
        intake_idempotency_key="confirm-hash",
        packet_input_hash="packet-hash",
    )
    restarted = BatchProcessor(
        job_repository=BatchJobRepository(tmp_path / "jobs.sqlite")
    )
    second = restarted.reserve_job(
        owner_id="owner-1",
        tenant_id="tenant-1",
        language="en",
        intake_idempotency_key="confirm-hash",
        packet_input_hash="packet-hash",
    )

    assert first.created is True
    assert second.created is False
    assert second.job_id == first.job_id
    job = restarted.get_job(
        first.job_id, owner_id="owner-1", tenant_id="tenant-1"
    )
    assert job is not None
    assert job.packet_finalization.status == PacketFinalizationStatus.QUEUED
    assert job.packet_finalization.input_hash == "packet-hash"


def test_finalization_timeout_becomes_reviewable_blocker() -> None:
    """A timed-out pre-decision stage must not leave a processing job forever."""

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="owner-1",
        intake_idempotency_key="timeout-key",
        packet_input_hash="packet-hash",
    )

    processor.mark_packet_finalization_blocked(
        reservation.job_id,
        stage=PacketFinalizationStage.TRIAGE,
        status=PacketFinalizationStatus.TIMED_OUT,
        safe_message="Document triage timed out. Review the packet and retry.",
    )

    job = processor.get_job(reservation.job_id, owner_id="owner-1")
    assert job is not None
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.packet_finalization.status == PacketFinalizationStatus.TIMED_OUT
    assert job.document_validation_report is not None
    assert job.document_validation_report.can_process is False
    issue = job.document_validation_report.issues[0]
    assert issue.issue_id == "packet-finalization-timeout-triage"
    assert issue.field_key == "packet.finalization.triage"


def test_finalization_validation_block_with_bundle_initializes_snapshot() -> None:
    """Validation blockers that keep a bundle must still create a review snapshot."""

    from tests.fixtures.golden_packet_fixtures import build_blocked_golden_packet

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="owner-1",
        intake_idempotency_key="validation-block-key",
        packet_input_hash="packet-hash",
    )
    fixture = build_blocked_golden_packet()

    processor.mark_packet_finalization_blocked(
        reservation.job_id,
        stage=PacketFinalizationStage.VALIDATION,
        status=PacketFinalizationStatus.FAILED,
        safe_message=(
            "Packet validation needs reviewer confirmation before customs "
            "decisions can start."
        ),
        document_bundle=fixture.document_bundle,
        validation_report=fixture.validation_report,
    )

    job = processor.get_job(reservation.job_id, owner_id="owner-1")
    assert job is not None
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.document_bundle is not None
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.snapshots
    assert job.packet_review_command_log is not None


def test_attach_packet_artifacts_keeps_classified_bundle_before_invoice_build() -> None:
    """Validation success must leave the classified packet on the job."""

    from tests.fixtures.golden_packet_fixtures import build_blocked_golden_packet

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="owner-1",
        intake_idempotency_key="attach-artifacts-key",
        packet_input_hash="packet-hash",
    )
    fixture = build_blocked_golden_packet()
    assert fixture.document_bundle is not None

    processor.attach_packet_artifacts(
        reservation.job_id,
        document_bundle=fixture.document_bundle,
        validation_report=fixture.validation_report,
    )
    processor.mark_packet_finalization_blocked(
        reservation.job_id,
        stage=PacketFinalizationStage.INVOICE_BUILD,
        status=PacketFinalizationStatus.FAILED,
        safe_message="Packet invoice build could not be completed. Review the packet and retry.",
    )

    job = processor.get_job(reservation.job_id, owner_id="owner-1")
    assert job is not None
    assert job.document_bundle is fixture.document_bundle
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.snapshots
    assert job.packet_finalization.stage == PacketFinalizationStage.INVOICE_BUILD


def test_authoritative_finalization_trace_reaches_persisted_batch_job(
    monkeypatch,
    tmp_path,
) -> None:
    """The final reviewed packet—not only preview cache—persists the run trace."""

    import app.main as app_main

    ocr_text = (
        "Commercial invoice INV-SAFE-1\n"
        "Date 2026-07-01\nSeller Synthetic Seller\n"
        "Buyer Synthetic Buyer\nCurrency EUR\n"
        "Goods value 20.00 EUR\nInvoice total 20.00 EUR\n"
        "Synthetic goods | 2 EA | 10.00 EUR | 20.00 EUR"
    )

    class FinalizationProvider:
        model = "finalization-fake-model"

        async def generate(self, **_kwargs: object) -> str:
            return json.dumps(
                {
                    "document_type": "commercial_invoice",
                    "role": "primary_goods_invoice",
                    "fields": [
                        {
                            "key": "invoice.invoice_number",
                            "value": "INV-SAFE-1",
                            "source_excerpt": "Commercial invoice INV-SAFE-1",
                            "confidence": 0.9,
                        },
                        {
                            "key": "invoice.invoice_date",
                            "value": "2026-07-01",
                            "source_excerpt": "Date 2026-07-01",
                            "confidence": 0.9,
                        },
                        {
                            "key": "party.seller",
                            "value": "Synthetic Seller",
                            "source_excerpt": "Seller Synthetic Seller",
                            "confidence": 0.9,
                        },
                        {
                            "key": "party.buyer",
                            "value": "Synthetic Buyer",
                            "source_excerpt": "Buyer Synthetic Buyer",
                            "confidence": 0.9,
                        },
                        {
                            "key": "currency.transaction_currency",
                            "value": "EUR",
                            "source_excerpt": "Currency EUR",
                            "confidence": 0.9,
                        },
                    ],
                    "totals": [
                        {
                            "key": "invoice.goods_value",
                            "value": "20.00 EUR",
                            "source_excerpt": "Goods value 20.00 EUR",
                            "confidence": 0.9,
                        },
                        {
                            "key": "invoice.total_amount",
                            "value": "20.00 EUR",
                            "source_excerpt": "Invoice total 20.00 EUR",
                            "confidence": 0.9,
                        },
                    ],
                    "line_items": [
                        {
                            "description": "Synthetic goods",
                            "quantity": "2",
                            "unit": "EA",
                            "unit_price": "10.00",
                            "line_value": "20.00",
                            "currency": "EUR",
                            "not_found_keys": [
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
                            ],
                            "source_excerpt": (
                                "Synthetic goods | 2 EA | 10.00 EUR | 20.00 EUR"
                            ),
                            "confidence": 0.9,
                        }
                    ],
                    "not_found_keys": [
                        "incoterm.code",
                        "incoterm.named_place",
                        "country.origin_country",
                        "invoice.tax_amount",
                        "invoice.discount_amount",
                        "valuation.freight_amount",
                        "valuation.insurance_amount",
                    ],
                    "confidence": 0.9,
                }
            )

        async def generate_with_image(self, **_kwargs: object) -> str:
            raise AssertionError("unexpected image call")

    file_id = 99101
    file_row = {
        "id": file_id,
        "filename": "synthetic.pdf",
        "is_primary": True,
        "content": b"%PDF-1.4 synthetic",
        "mime_type": "application/pdf",
    }
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id="reserved-trace-job",
        session_id="owner-trace",
        files=(file_row,),
        form={
            "document_file_id": str(file_id),
            "document_filename": "synthetic.pdf",
        },
        ocr_text=ocr_text,
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="trace-packet",
    )
    base_bundle = DocumentBundle(
        bundle_id="packet-trace",
        documents=[
            DocumentRecord(
                document_id="doc-trace",
                source_file_id=file_id,
                filename="synthetic.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="synthetic.pdf",
        primary_goods_document_id="doc-trace",
    )
    agent = DocumentObjectExtractionAgent(
        llm_provider=FinalizationProvider(),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    )
    monkeypatch.setattr(app_main, "DocumentObjectExtractionAgent", lambda: agent)
    monkeypatch.setattr(
        app_main,
        "_primary_verified_invoice_text",
        lambda *_args, **_kwargs: ocr_text,
    )
    monkeypatch.setattr(
        app_main,
        "_linked_supporting_verified_text",
        lambda *_args, **_kwargs: "",
    )

    enriched = asyncio.run(
        app_main._enrich_finalized_shipment_bundle(
            request,
            active_file_id=file_id,
            shipment_bundle=base_bundle,
        )
    )
    invoice = app_main._build_finalized_uploaded_invoice(
        request,
        active_file_id=file_id,
        shipment_bundle=enriched,
        validation_report=DocumentValidationReport(),
    )
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    processor = BatchProcessor(job_repository=repository)
    reservation = processor.reserve_job(
        owner_id="owner-trace",
        intake_idempotency_key="trace-key",
        packet_input_hash="trace-packet",
    )
    with patch("customs_assistant.batch.processor.threading.Thread.start"):
        assert processor.start_reserved_job(reservation.job_id, invoice) is True

    restored = BatchJobRepository(tmp_path / "jobs.sqlite")[reservation.job_id]
    assert restored.document_bundle is not None
    traces = restored.document_bundle.extraction_run_traces
    assert len(traces) == 1
    assert traces[0].terminal_status == ExtractionRunStatus.COMPLETE
    assert traces[0].provider == "FinalizationProvider"
    assert traces[0].prompt_version
    assert traces[0].extractor_version


def test_reserved_job_starts_existing_packet_pipeline_once() -> None:
    """Finalization must attach the invoice without creating a second job ID."""

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="owner-1",
        intake_idempotency_key="start-key",
        packet_input_hash="packet-hash",
    )
    invoice = UploadedInvoice(filename="invoice.pdf", file_type="pdf", raw_content=b"x")

    with patch("customs_assistant.batch.processor.threading.Thread.start") as start:
        assert processor.start_reserved_job(reservation.job_id, invoice) is True
        assert processor.start_reserved_job(reservation.job_id, invoice) is False

    job = processor.get_job(reservation.job_id, owner_id="owner-1")
    assert job is not None
    assert job.packet_finalization.status == PacketFinalizationStatus.COMPLETE
    assert job.packet_pipeline_started is True
    start.assert_called_once()


def test_twenty_document_confirmation_returns_202_before_finalization(
    monkeypatch,
) -> None:
    """Slow triage/reconciliation must not execute inside the confirmation request."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    import app.main as app_main

    processor = BatchProcessor()
    files = [
        {
            "id": 83000 + index,
            "filename": "commercial_invoice.pdf" if index == 0 else f"support_{index}.pdf",
            "is_primary": index == 0,
            "content": b"%PDF-1.4\nsynthetic",
            "mime_type": "application/pdf",
        }
        for index in range(20)
    ]
    review_state = {
        str(row["id"]): {
            "field_document_review_confirmed": "true",
            **(
                {"field_goods_candidate_1": "Synthetic goods"}
                if index == 0
                else {}
            ),
        }
        for index, row in enumerate(files)
    }

    async def slow_triage(*_args: object, **_kwargs: object) -> None:
        await asyncio.sleep(0.11)

    launched: list[app_main._ConfirmedBatchFinalizationRequest] = []

    def capture_launch(request: app_main._ConfirmedBatchFinalizationRequest) -> None:
        launched.append(request)

    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", slow_triage)
    monkeypatch.setattr(app_main, "_launch_confirmed_batch_finalization", capture_launch)

    touched_ids = [int(row["id"]) for row in files]
    for row in files:
        app_main._ocr_cache[int(row["id"])] = f"OCR TEXT FOR {row['filename']}"

    try:
        with TestClient(app_main.app) as client:
            payload = {
                "document_file_id": str(files[0]["id"]),
                "document_filename": str(files[0]["filename"]),
                "ocr_text": "COMMERCIAL INVOICE\nSynthetic goods",
                "field_review_state_json": json.dumps(review_state),
            }
            started = time.perf_counter()
            first = client.post("/batch/process/confirmed", data=payload)
            elapsed = time.perf_counter() - started
            second = client.post("/batch/process/confirmed", data=payload)
            status_match = re.search(r"/batch/status/([0-9a-f-]+)", first.text)
            assert status_match is not None
            status_response = client.get(status_match.group(0))
    finally:
        for file_id in touched_ids:
            app_main._ocr_cache.pop(file_id, None)

    assert first.status_code == 202
    assert elapsed < 2.0
    match = re.search(r"/batch/status/([0-9a-f-]+)", first.text)
    assert match is not None
    job_id = match.group(1)
    assert job_id in first.text
    assert job_id in second.text
    assert second.status_code == 202
    assert status_response.status_code == 200
    assert "Packet finalization is queued." in status_response.text
    assert [request.job_id for request in launched] == [job_id]
    launched_review_state = json.loads(
        str(launched[0].form["field_review_state_json"])
    )
    assert (
        launched_review_state[str(files[0]["id"])]["field_goods_candidates_reviewed"]
        == "true"
    )
    job = processor.snapshot_jobs()[0]
    assert job.job_id == job_id
    assert job.packet_finalization.status == PacketFinalizationStatus.QUEUED


def test_background_stage_timeout_persists_reviewable_issue(monkeypatch) -> None:
    """The worker timeout guard must persist a blocker on the reserved job."""

    import app.main as app_main

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="owner-1",
        intake_idempotency_key="worker-timeout",
        packet_input_hash="packet-timeout",
    )
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id="owner-1",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="packet-timeout",
    )

    async def slow_triage(_request: object) -> None:
        await asyncio.sleep(0.1)

    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(app_main, "_triage_confirmed_packet", slow_triage)
    monkeypatch.setattr(app_main, "_BATCH_FINALIZATION_STAGE_TIMEOUT_SECONDS", 0.01)

    try:
        asyncio.run(app_main._finalize_confirmed_batch_job(request))
    except app_main._PacketFinalizationStopped:
        pass
    else:
        raise AssertionError("timed-out finalization did not stop")

    job = processor.get_job(reservation.job_id, owner_id="owner-1")
    assert job is not None
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.packet_finalization.status == PacketFinalizationStatus.TIMED_OUT
    assert job.document_validation_report is not None
    assert job.document_validation_report.issues[0].field_key == "packet.finalization.triage"


def test_unchanged_packet_hash_reuses_cached_finalization(monkeypatch) -> None:
    """A new legal-context job should reuse unchanged packet artifacts."""

    import app.main as app_main

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="owner-1",
        intake_idempotency_key="cache-job",
        packet_input_hash="same-packet",
    )
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id="owner-1",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="same-packet",
    )
    cached = UploadedInvoice(
        filename="invoice.pdf", file_type="pdf", raw_content=b"synthetic"
    )
    packet_cache_key = app_main._confirmed_packet_cache_key(request)
    app_main._finalized_packet_invoice_cache[packet_cache_key] = cached
    monkeypatch.setattr(app_main, "batch_processor", processor)

    try:
        with patch("customs_assistant.batch.processor.threading.Thread.start") as start:
            asyncio.run(app_main._finalize_confirmed_batch_job(request))
    finally:
        app_main._finalized_packet_invoice_cache.pop(packet_cache_key, None)

    job = processor.get_job(reservation.job_id, owner_id="owner-1")
    assert job is not None
    assert job.packet_finalization.cache_reused is True
    assert job.packet_finalization.status == PacketFinalizationStatus.COMPLETE
    start.assert_called_once()


def test_finalization_timeout_is_visible_on_status_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Polling must show the issue without linking to an unavailable surface."""

    import app.main as app_main

    set_lang("en")
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    reservation = processor.reserve_job(
        owner_id="placeholder",
        intake_idempotency_key="visible-timeout",
        packet_input_hash="visible-packet",
    )
    processor.mark_packet_finalization_blocked(
        reservation.job_id,
        stage=PacketFinalizationStage.TRIAGE,
        status=PacketFinalizationStatus.TIMED_OUT,
        safe_message="Document triage timed out. Review the packet and retry.",
    )
    job = processor.get_job(reservation.job_id, owner_id="placeholder")
    assert job is not None

    with TestClient(app_main.app) as client:
        app_main.batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)
        response = client.get(f"/batch/status/{job.job_id}")

    assert response.status_code == 200
    assert 'data-packet-queue-issue-id="packet-finalization-timeout-triage"' in response.text
    assert 'data-packet-queue-field="packet.finalization.triage"' in response.text
    assert "vibe-empty-state-card" not in response.text
    assert f"/batch/packet-review/{job.job_id}/surface" not in response.text
    assert "Open the source-grounded review workspace" not in response.text
    assert 'hx-get="/batch/ocr/run"' not in response.text
