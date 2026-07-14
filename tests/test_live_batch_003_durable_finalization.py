"""Acceptance coverage for durable packet finalization handoff."""

from __future__ import annotations

import asyncio
import json
import re
import time
from unittest.mock import patch

from starlette.testclient import TestClient

from app.i18n import set_lang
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
        str(row["id"]): {"field_document_review_confirmed": "true"}
        for row in files
    }

    async def slow_triage(*_args: object, **_kwargs: object) -> None:
        await asyncio.sleep(0.11)

    launched: list[str] = []

    def capture_launch(request: app_main._ConfirmedBatchFinalizationRequest) -> None:
        launched.append(request.job_id)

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
    assert launched == [job_id]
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


def test_finalization_timeout_is_visible_on_status_route() -> None:
    """Polling must replace the disabled progress state with a review issue."""

    import app.main as app_main

    set_lang("en")
    app_main.batch_processor.clear_jobs()
    processor = BatchProcessor()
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
    assert 'hx-get="/batch/ocr/run"' in response.text
