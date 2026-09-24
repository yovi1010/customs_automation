"""Acceptance coverage for LIVE-BATCH-009 primary and OCR orchestration gates."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.pages.batch.fasthtml_routes import (
    BatchSubmitButton,
    OcrLoadingContainer,
    OcrVerificationPanel,
)
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentRecord,
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    DocumentValidationReport,
    FieldVerificationBatch,
    FieldVerificationResult,
    FieldVerificationVerdict,
)
from customs_assistant.batch.ocr import OcrResult
from customs_assistant.batch.ocr_quality import OcrPageResult
from customs_assistant.batch.ocr_queue import (
    BoundedOcrQueue,
    OcrNonRetryableFailureError,
    OcrQueueRequest,
    OcrTerminalFailureError,
)
from customs_assistant.batch.sse_events import (
    OcrExecutionStatus,
    OcrFileExecutionState,
)
from customs_assistant.core.regulatory_context import TaricRegulatoryContext


def _row(file_id: int, *, primary: bool = False, content: bytes | None = None) -> dict[str, object]:
    """Return one synthetic owner-scoped PDF row."""

    return {
        "id": file_id,
        "filename": f"document-{file_id}.pdf",
        "content": content or f"%PDF synthetic {file_id}".encode(),
        "mime_type": "application/pdf",
        "is_primary": primary,
        "session_id": "ticket-009",
        "review_state_json": "",
    }


def test_ocr_entry_routes_allow_post_triage_primary_resolution(monkeypatch) -> None:
    """Packet OCR may start before primary selection, without reserving a job."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    files = [_row(99001), _row(99002)]
    calls: list[str] = []

    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _sid: files)
    monkeypatch.setattr(
        app_main,
        "_start_ocr_batch_tasks",
        lambda *_args, **_kwargs: calls.append("start_ocr") or {},
    )
    monkeypatch.setattr(
        app_main.batch_processor,
        "reserve_job",
        lambda **_kwargs: calls.append("reserve"),
        raising=False,
    )

    with TestClient(app_main.app) as client:
        process = client.post("/batch/process", data={})
        run = client.get("/batch/ocr/run")
        verify = client.get("/batch/verify/99001")
        evidence_preview = client.post(
            "/batch/document-evidence/preview",
            data={"ocr_text": "must not be processed"},
        )
        draft = client.post(
            "/batch/ocr/draft",
            data={"document_file_id": "99001", "ocr_text": "must not persist"},
        )
        confirmed = client.post("/batch/process/confirmed", data={})

    assert "start_ocr" in calls
    assert "reserve" not in calls
    assert process.status_code == 200
    assert run.status_code == 200
    assert verify.status_code == 425
    assert "primary-invoice-unresolved" not in process.text
    assert "primary-invoice-unresolved" not in evidence_preview.text
    assert "primary-invoice-unresolved" not in draft.text
    assert "primary-invoice-unresolved" not in confirmed.text


def test_final_invoice_builder_never_falls_back_to_first_upload(monkeypatch) -> None:
    """An unresolved reviewed bundle fails instead of borrowing arbitrary bytes."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id="ticket-009-job",
        session_id="ticket-009",
        files=(_row(99011), _row(99012, primary=True)),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=TaricRegulatoryContext(),
        language="en",
        packet_input_hash="synthetic-hash",
    )

    try:
        app_main._build_finalized_uploaded_invoice(
            request,
            active_file_id=None,
            shipment_bundle=DocumentBundle(),
            validation_report=DocumentValidationReport(),
        )
    except ValueError as exc:
        assert "no resolved primary commercial invoice" in str(exc)
    else:
        raise AssertionError("unresolved primary must not fall back to the first upload")


def test_bounded_queue_applies_backpressure_and_coalesces_duplicate_work() -> None:
    """A large packet never exceeds the configured worker or waiting limits."""

    async def scenario() -> None:
        active = 0
        max_active = 0
        provider_calls: dict[int, int] = {}
        states: dict[int, OcrFileExecutionState] = {}

        async def operation(file_id: int) -> str:
            nonlocal active, max_active
            provider_calls[file_id] = provider_calls.get(file_id, 0) + 1
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            return f"text-{file_id}"

        queue = BoundedOcrQueue(
            max_concurrency=2,
            max_queue_depth=3,
            timeout_seconds=1.0,
            max_attempts=1,
            retry_backoff_seconds=0.0,
            state_callback=lambda state: states.__setitem__(state.file_id, state),
        )
        requests = [
            OcrQueueRequest(file_id=file_id, operation=lambda fid=file_id: operation(fid))
            for file_id in range(1, 21)
        ]
        futures = queue.submit_many(requests)
        duplicate = queue.submit_many([requests[0]])
        assert duplicate[1] is futures[1]
        observed_max_depth = 0
        while not all(future.done() for future in futures.values()):
            observed_max_depth = max(observed_max_depth, queue.pending_depth)
            await asyncio.sleep(0.002)
        await asyncio.gather(*futures.values())
        assert max_active == 2
        assert observed_max_depth <= 3
        assert provider_calls[1] == 1
        assert all(
            state.status == OcrExecutionStatus.COMPLETED
            for state in states.values()
        )
        await queue.shutdown()

    asyncio.run(scenario())


def test_bounded_queue_exposes_retry_and_timeout_terminal_state() -> None:
    """Transient failures retry while exhausted timeouts remain visibly timed out."""

    async def scenario() -> None:
        calls = 0
        transitions: list[tuple[int, OcrExecutionStatus, int]] = []

        async def flaky() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ConnectionError("synthetic")
            return "recovered"

        async def hung() -> str:
            await asyncio.sleep(0.05)
            return "late"

        queue = BoundedOcrQueue(
            max_concurrency=1,
            max_queue_depth=1,
            timeout_seconds=0.005,
            max_attempts=2,
            retry_backoff_seconds=0.0,
            state_callback=lambda state: transitions.append(
                (state.file_id, state.status, state.attempts)
            ),
        )
        futures = queue.submit_many(
            [
                OcrQueueRequest(file_id=1, operation=flaky),
                OcrQueueRequest(file_id=2, operation=hung),
            ]
        )
        assert await futures[1] == "recovered"
        with pytest.raises(OcrTerminalFailureError) as timed_out:
            await futures[2]
        assert timed_out.value.timed_out is True
        assert (1, OcrExecutionStatus.RETRYING, 1) in transitions
        assert transitions[-1] == (2, OcrExecutionStatus.TIMED_OUT, 2)
        await queue.shutdown()

    asyncio.run(scenario())


def test_bounded_queue_does_not_retry_permanent_provider_failure() -> None:
    """Permanent provider responses surface immediately for manual review."""

    async def scenario() -> None:
        calls = 0

        async def permanent_failure() -> str:
            nonlocal calls
            calls += 1
            raise OcrNonRetryableFailureError("http_401")

        queue = BoundedOcrQueue(
            max_concurrency=1,
            max_queue_depth=1,
            timeout_seconds=1.0,
            max_attempts=3,
            retry_backoff_seconds=0.0,
            state_callback=lambda _state: None,
        )
        future = queue.submit_many(
            [OcrQueueRequest(file_id=99101, operation=permanent_failure)]
        )[99101]
        with pytest.raises(OcrNonRetryableFailureError):
            await future
        assert calls == 1
        await queue.shutdown()

    asyncio.run(scenario())


def test_bounded_queue_cancellation_stops_running_operation_and_terminal_publish() -> None:
    """Deleting a running file cancels its provider coroutine and terminal state."""

    async def scenario() -> None:
        started = asyncio.Event()
        finished = False
        transitions: list[OcrExecutionStatus] = []

        async def slow_operation() -> str:
            nonlocal finished
            started.set()
            await asyncio.sleep(0.1)
            finished = True
            return "too late"

        queue = BoundedOcrQueue(
            max_concurrency=1,
            max_queue_depth=1,
            timeout_seconds=1.0,
            max_attempts=1,
            retry_backoff_seconds=0.0,
            state_callback=lambda state: transitions.append(state.status),
        )
        future = queue.submit_many(
            [OcrQueueRequest(file_id=31, operation=slow_operation)]
        )[31]
        await started.wait()
        queue.cancel(31)
        await asyncio.sleep(0.12)

        assert future.cancelled()
        assert not finished
        assert OcrExecutionStatus.COMPLETED not in transitions
        await queue.shutdown()

    asyncio.run(scenario())


def test_failed_partial_ocr_cache_is_retried_not_marked_complete(monkeypatch) -> None:
    """Text cached before enrichment failure must not bypass explicit retry."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    file_id = 99031
    row = _row(file_id, primary=True)
    calls = 0

    async def finish_derived_work(_row_value: object, _session_id: str) -> str:
        nonlocal calls
        calls += 1
        app_main._ocr_verified_file_ids.add(file_id)
        return "cached OCR text"

    app_main._ocr_cache[file_id] = "cached OCR text"
    app_main._ocr_verified_file_ids.discard(file_id)
    app_main._ocr_execution_state[file_id] = app_main.OcrFileExecutionState(
        file_id=file_id,
        status=OcrExecutionStatus.FAILED,
        attempts=2,
        max_attempts=2,
        error_category="enrichment_failure",
    )
    monkeypatch.setattr(app_main, "_ocr_and_triage_batch_file", finish_derived_work)

    async def scenario() -> None:
        submitted = app_main._start_ocr_batch_tasks(
            [row],
            "ticket-009",
            retry_failed=True,
        )
        assert file_id in submitted
        await submitted[file_id]

    asyncio.run(scenario())
    assert calls == 1
    assert app_main._ocr_execution_state[file_id].status == OcrExecutionStatus.COMPLETED


def test_failure_after_ocr_reuses_text_but_rebuilds_missing_enrichment(monkeypatch) -> None:
    """Partial OCR text is reusable input, never proof that derived work completed."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    file_id = 99041
    provider_calls = 0
    bundle_calls = 0

    class Extractor:
        async def extract_ocr_preview_result(
            self,
            content: bytes,
            file_type: str,
            mime_type: str | None = None,
        ) -> OcrResult:
            nonlocal provider_calls
            provider_calls += 1
            return OcrResult(
                text="COMMERCIAL INVOICE",
                source="synthetic",
                success=True,
                page_texts=["COMMERCIAL INVOICE"],
            )

    async def no_triage(*_args: object, **_kwargs: object) -> None:
        return None

    async def flaky_bundle(*_args: object, **_kwargs: object) -> DocumentBundle:
        nonlocal bundle_calls
        bundle_calls += 1
        if bundle_calls == 1:
            raise RuntimeError("synthetic enrichment failure")
        return DocumentBundle()

    monkeypatch.setattr(app_main, "DocumentExtractor", Extractor)
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", no_triage)
    monkeypatch.setattr(app_main, "_build_review_document_bundle", flaky_bundle)
    app_main._clear_session_ocr_cache("partial-009")

    async def scenario() -> None:
        try:
            await app_main._ocr_and_triage_batch_file(
                _row(file_id, primary=True),
                "partial-009",
            )
        except RuntimeError:
            pass
        else:
            raise AssertionError("synthetic enrichment failure must propagate")
        assert file_id in app_main._ocr_cache
        assert file_id not in app_main._ocr_verified_file_ids
        await app_main._ocr_and_triage_batch_file(
            _row(file_id, primary=True),
            "partial-009",
        )

    asyncio.run(scenario())
    assert provider_calls == 1
    assert bundle_calls == 2
    assert file_id in app_main._ocr_verified_file_ids
    app_main._clear_session_ocr_cache("partial-009")


def test_content_hash_and_provider_version_cache_avoids_repeat_ocr(monkeypatch) -> None:
    """Identical bytes reuse OCR only while the routing/provider version matches."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    shared_content = b"%PDF identical packet document"
    calls = 0

    class Extractor:
        async def extract_ocr_preview_result(
            self,
            content: bytes,
            file_type: str,
            mime_type: str | None = None,
        ) -> OcrResult:
            nonlocal calls
            calls += 1
            return OcrResult(
                text="PACKING LIST",
                source="synthetic",
                provider="synthetic",
                success=True,
                attempts=1,
                page_texts=["PACKING LIST"],
            )

    async def no_triage(*_args: object, **_kwargs: object) -> None:
        return None

    async def no_bundle(*_args: object, **_kwargs: object) -> DocumentBundle:
        return DocumentBundle()

    monkeypatch.setattr(app_main, "DocumentExtractor", Extractor)
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", no_triage)
    monkeypatch.setattr(app_main, "_build_review_document_bundle", no_bundle)
    app_main._clear_session_ocr_cache("ticket-009")

    async def scenario() -> None:
        await app_main._ocr_and_triage_batch_file(
            _row(99101, primary=True, content=shared_content), "ticket-009"
        )
        await app_main._ocr_and_triage_batch_file(
            _row(99102, content=shared_content), "ticket-009"
        )
        assert calls == 1
        monkeypatch.setattr(
            app_main,
            "_ocr_provider_config_version",
            lambda: "new-routing-version",
        )
        await app_main._ocr_and_triage_batch_file(
            _row(99103, content=shared_content), "ticket-009"
        )
        assert calls == 2

    asyncio.run(scenario())
    app_main._clear_session_ocr_cache("ticket-009")


def test_parallel_identical_content_uses_one_provider_call(monkeypatch) -> None:
    """Content-addressed cache uses single-flight coalescing under parallel workers."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    calls = 0
    shared_content = b"%PDF concurrent identical content"

    class SlowExtractor:
        async def extract_ocr_preview_result(
            self,
            content: bytes,
            file_type: str,
            mime_type: str | None = None,
        ) -> OcrResult:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            return OcrResult(
                text="PACKING LIST",
                source="synthetic",
                provider="synthetic",
                success=True,
                page_texts=["PACKING LIST"],
            )

    async def no_triage(*_args: object, **_kwargs: object) -> None:
        return None

    async def no_bundle(*_args: object, **_kwargs: object) -> DocumentBundle:
        return DocumentBundle()

    monkeypatch.setattr(app_main, "DocumentExtractor", SlowExtractor)
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", no_triage)
    monkeypatch.setattr(app_main, "_build_review_document_bundle", no_bundle)
    app_main._clear_session_ocr_cache("parallel-009")

    async def scenario() -> None:
        await asyncio.gather(
            app_main._ocr_and_triage_batch_file(
                _row(99111, primary=True, content=shared_content),
                "parallel-009",
            ),
            app_main._ocr_and_triage_batch_file(
                _row(99112, content=shared_content),
                "parallel-009",
            ),
        )

    asyncio.run(scenario())
    assert calls == 1
    app_main._clear_session_ocr_cache("parallel-009")


def test_queue_timeout_cancels_shared_provider_and_retry_starts_fresh_call(
    monkeypatch,
) -> None:
    """The last timed-out waiter releases the provider task before retrying."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    calls = 0
    cancellations = 0
    states: list[OcrFileExecutionState] = []
    file_id = 99121
    row = _row(file_id, primary=True, content=b"%PDF hung provider")

    class HungExtractor:
        async def extract_ocr_preview_result(
            self,
            content: bytes,
            file_type: str,
            mime_type: str | None = None,
        ) -> OcrResult:
            nonlocal calls, cancellations
            calls += 1
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellations += 1
                raise
            raise AssertionError("unreachable")

    monkeypatch.setattr(app_main, "DocumentExtractor", HungExtractor)
    app_main._clear_session_ocr_cache("timeout-009")

    async def scenario() -> None:
        queue = BoundedOcrQueue(
            max_concurrency=1,
            max_queue_depth=1,
            timeout_seconds=0.02,
            max_attempts=2,
            retry_backoff_seconds=0,
            state_callback=states.append,
        )
        future = queue.submit_many(
            [
                OcrQueueRequest(
                    file_id=file_id,
                    operation=lambda: app_main._ocr_and_triage_batch_file(
                        row,
                        "timeout-009",
                    ),
                )
            ]
        )[file_id]
        with pytest.raises(OcrTerminalFailureError) as timed_out:
            await future
        assert timed_out.value.timed_out is True
        await asyncio.sleep(0)
        assert not app_main._ocr_content_inflight
        await queue.shutdown()

    asyncio.run(scenario())
    assert calls == 2
    assert cancellations == 2
    assert states[-1].status == OcrExecutionStatus.TIMED_OUT


def test_ocr_terminal_failure_caches_review_text_not_empty_document() -> None:
    """Queue exceptions must populate the OCR failure cache, not empty OCR text."""

    import app.main as app_main

    file_id = 88051
    row = _row(file_id, primary=True)
    app_main._ocr_cache.pop(file_id, None)
    app_main._ocr_failure_text_cache.pop(file_id, None)

    async def scenario() -> None:
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        future.set_exception(OcrTerminalFailureError("timeout", timed_out=True))
        app_main._finalize_ocr_batch_file_task(file_id, row, "ticket-009", future)

    asyncio.run(scenario())
    assert file_id not in app_main._ocr_cache
    assert file_id in app_main._ocr_failure_text_cache
    assert app_main._ocr_failure_text_cache[file_id].strip()


def test_ocr_loader_uses_one_event_channel_without_periodic_polling() -> None:
    """OCR progress is streamed through one EventSource connection."""

    html = to_xml(OcrLoadingContainer(files=[_row(99201, primary=True)]))

    assert "new EventSource('/batch/ocr/events')" in html
    assert 'hx-trigger="every ' not in html
    assert 'data-ocr-progress-file-id="99201"' in html


def test_start_button_is_disabled_until_primary_selection() -> None:
    """The upload UI mirrors the server-side primary precondition."""

    blocked = to_xml(BatchSubmitButton([_row(99211)]))
    ready = to_xml(BatchSubmitButton([_row(99211, primary=True)]))

    assert "disabled" in blocked
    assert "disabled" not in ready


def test_verification_panel_does_not_start_background_verify_requests(monkeypatch) -> None:
    """Opening review must not create a second unbounded OCR execution path."""

    import app.pages.batch.fasthtml_routes as batch_routes

    files = [_row(99301, primary=True), _row(99302)]
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _sid: files)
    html = to_xml(
        OcrVerificationPanel(
            active_file_id=99301,
            extracted_text="COMMERCIAL INVOICE",
            session_id="ticket-009",
        )
    )

    assert "fetch('/batch/verify/'" not in html

    safe_batch_html = to_xml(
        OcrVerificationPanel(
            active_file_id=99301,
            extracted_text="COMMERCIAL INVOICE",
            session_id="ticket-009",
            batch_confirmable_file_ids={99302},
        )
    )
    assert 'hx-post="/batch/ocr/confirm-safe-supporting"' in safe_batch_html


def test_safe_supporting_batch_confirmation_requires_no_material_exception(monkeypatch) -> None:
    """Only server-recomputed high-confidence clean supporting documents qualify."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    row = _row(99401)
    triage = DocumentTriageResult(
        filename=str(row["filename"]),
        groups=[
            DocumentTriageGroup(
                filename=str(row["filename"]),
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                confidence=0.98,
                needs_human_review=False,
            )
        ],
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename=str(row["filename"]),
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                confidence=0.98,
                source_file_id=99401,
            )
        ],
        field_verifications=[
            FieldVerificationBatch(
                filename=str(row["filename"]),
                results=[
                    FieldVerificationResult(
                        field_key="shipment.gross_mass",
                        verdict=FieldVerificationVerdict.CONFIRMED,
                        confidence=0.98,
                    )
                ],
            )
        ],
    )
    app_main._triage_cache[99401] = triage
    app_main._document_bundle_cache[99401] = bundle
    app_main._document_enrichment_complete_ids.add(99401)
    app_main._ocr_page_result_cache[99401] = [
        OcrPageResult(
            page_number=1,
            text="PACKING LIST",
            quality_score=0.98,
        )
    ]

    assert app_main._safe_supporting_document_for_batch_confirmation(row)
    assert not app_main._safe_supporting_document_for_batch_confirmation(
        {**row, "is_primary": True}
    )
    app_main._triage_cache[99401] = triage.model_copy(
        update={"needs_human_review": True}
    )
    assert not app_main._safe_supporting_document_for_batch_confirmation(row)
    app_main._triage_cache[99401] = triage
    app_main._document_enrichment_complete_ids.discard(99401)
    assert not app_main._safe_supporting_document_for_batch_confirmation(row)
    app_main._document_enrichment_complete_ids.add(99401)
    app_main._document_bundle_cache[99401] = bundle.model_copy(
        update={"field_verifications": []}
    )
    assert not app_main._safe_supporting_document_for_batch_confirmation(row)
    app_main._document_bundle_cache[99401] = bundle.model_copy(
        update={
            "field_verifications": [
                FieldVerificationBatch(
                    filename=str(row["filename"]),
                    results=[FieldVerificationResult(field_key="shipment.gross_mass")],
                )
            ]
        }
    )
    assert not app_main._safe_supporting_document_for_batch_confirmation(row)
    app_main._document_bundle_cache[99401] = bundle.model_copy(
        update={"missing_information": ["Transport cost allocation is missing."]}
    )
    assert not app_main._safe_supporting_document_for_batch_confirmation(row)


def test_ambiguous_reviewed_goods_raise_review_required_error(monkeypatch) -> None:
    """Ambiguous reviewed goods fail visibly instead of disappearing silently."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    inputs = [
        DocumentInput(
            filename="segment-a.pdf",
            text="A",
            confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        DocumentInput(
            filename="segment-b.pdf",
            text="B",
            confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        ),
    ]
    fields = {
        "field_goods_candidates_reviewed": "true",
        "field_goods_candidate_1": "SYNTHETIC TEST GOODS",
    }

    with pytest.raises(
        ValueError,
        match="exactly one primary commercial invoice segment",
    ):
        app_main._inputs_with_reviewed_goods(inputs, fields)


def test_reviewed_goods_on_explicit_supporting_invoice_do_not_claim_primary_binding(
    monkeypatch,
) -> None:
    """Supporting invoice rows must not invalidate the packet's real primary."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    import app.main as app_main

    supporting = DocumentInput(
        filename="supporting-invoice.pdf",
        text="SUPPORTING INVOICE",
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        is_primary=False,
    )
    fields = {
        "field_goods_candidates_reviewed": "true",
        "field_goods_candidate_1": "SYNTHETIC SUPPORTING DETAIL",
        "field_segment_1_role": DocumentRole.SUPPORTING_GOODS_DETAIL.value,
    }

    assert app_main._inputs_with_reviewed_goods([supporting], fields) == [supporting]


def test_no_customer_documents_are_added_to_ticket_fixture() -> None:
    """Ticket coverage remains synthetic and never vendors protected packet files."""

    assert not list(Path("tests").rglob("*.rar"))
