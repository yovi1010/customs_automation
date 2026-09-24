"""Regressions for the VPS packet whose OCR failures appeared as completed triage."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.scan import build_scan_view, render_scan_list_panel
from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.ocr_queue import BoundedOcrQueue, OcrQueueRequest
from customs_assistant.batch.sse_events import OcrExecutionStatus


@pytest.mark.parametrize("partial_text", ["", "COMMERCIAL INVOICE\f"])
def test_failed_ocr_never_becomes_classified_cached_or_completed(monkeypatch, partial_text) -> None:
    """Provider failure stays retryable even when a placeholder or partial text exists."""
    import app.main as app_main

    row = {
        "id": 99871, "filename": "commercial_invoice.pdf", "content": b"synthetic PDF",
        "mime_type": "application/pdf", "session_id": "ocr-failure-regression",
        "is_primary": False, "ocr_artifact_ref_json": "", "review_state_json": "",
    }
    for name in (
        "_ocr_cache", "_ocr_content_cache", "_ocr_content_inflight", "_ocr_page_text_cache",
        "_ocr_page_result_cache", "_ocr_layout_artifact_cache", "_document_bundle_cache",
        "_session_file_map", "_ocr_execution_state",
    ):
        monkeypatch.setattr(app_main, name, {})
    monkeypatch.setattr(app_main, "_ocr_verified_file_ids", set())
    failed = OcrResult(
        text=partial_text + "[Page requires manual review: OCR unavailable.]",
        success=False, source="manual", error="mistral_unavailable_or_failed_for_scanned_page",
    )
    recovered = OcrResult(text="COMMERCIAL INVOICE", success=True, source="synthetic")
    extract = AsyncMock(side_effect=[failed, recovered])
    triage = AsyncMock()
    bundle = AsyncMock()
    monkeypatch.setattr(app_main, "DocumentExtractor", lambda: SimpleNamespace(extract_ocr_preview_result=extract))
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", triage)
    monkeypatch.setattr(app_main, "_build_review_document_bundle", bundle)
    states = {}

    async def scenario() -> None:
        queue = BoundedOcrQueue(
            max_concurrency=1, max_queue_depth=1, timeout_seconds=2,
            max_attempts=1, retry_backoff_seconds=0,
            state_callback=lambda state: states.__setitem__(state.file_id, state),
        )
        request = OcrQueueRequest(
            file_id=row["id"],
            operation=lambda: app_main._ocr_and_triage_batch_file(row, row["session_id"]),
        )
        outcome = await asyncio.gather(*queue.submit_many([request]).values(), return_exceptions=True)
        assert isinstance(outcome[0], Exception)
        assert states[row["id"]].status == OcrExecutionStatus.FAILED
        assert not app_main._ocr_cache
        assert not app_main._ocr_content_cache
        assert not app_main._ocr_verified_file_ids
        triage.assert_not_awaited()
        bundle.assert_not_awaited()
        # A later explicit retry must call OCR again and may complete normally.
        result = await app_main._ocr_and_triage_batch_file(row, row["session_id"])
        assert result == "COMMERCIAL INVOICE"
        assert extract.await_count == 2
        triage.assert_awaited_once()
        bundle.assert_awaited_once()
        assert row["id"] in app_main._ocr_verified_file_ids

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "bg"])
@pytest.mark.parametrize("has_primary", [False, True])
def test_failed_supporting_files_allow_partial_scan_and_offer_retry(language, has_primary) -> None:
    """Failed optional OCR stays failed while invoice review can continue."""
    set_lang(language)
    view = build_scan_view(
        ocr_files=(
            (1, "commercial_invoice.pdf", "completed", has_primary),
            (2, "certificate_origin.pdf", "failed", False),
            (3, "movement_certificate.pdf", "timed_out", False),
        ), job=None, matrix=None,
    )
    html = to_xml(render_scan_list_panel(view))
    assert view.phase == "ready_types"
    assert view.failed_files == ("certificate_origin.pdf", "movement_certificate.pdf")
    assert [row.status for row in view.documents] == ["done", "failed", "failed"]
    assert 'hx-post="/batch/flow/ocr/retry"' in html
    assert 'hx-post="/batch/flow/scan/confirm"' in html


def test_failed_supporting_file_remains_retryable_after_scan_continues() -> None:
    """Partial draft progression keeps an explicit recovery action available."""
    from app.pages.batch_flow.scan import ScanDocumentRow, ScanView

    view = ScanView(
        phase="ready_draft",
        job_id="partial-scan-job",
        documents=(
            ScanDocumentRow(filename="commercial_invoice.pdf", status="done", is_primary=True),
            ScanDocumentRow(filename="certificate_origin.pdf", status="failed"),
        ),
        failed_files=("certificate_origin.pdf",),
    )
    html = to_xml(render_scan_list_panel(view))

    assert view.phase == "ready_draft"
    assert view.failed_files == ("certificate_origin.pdf",)
    assert 'hx-post="/batch/flow/ocr/retry"' in html


def test_failed_primary_invoice_still_blocks_scan_and_offers_retry() -> None:
    """A failed required invoice cannot be treated as a usable partial packet."""
    view = build_scan_view(
        ocr_files=(
            (1, "commercial_invoice.pdf", "failed", True),
            (2, "certificate_origin.pdf", "completed", False),
        ), job=None, matrix=None,
    )
    html = to_xml(render_scan_list_panel(view))
    assert view.phase == "blocked_ocr"
    assert view.failed_files == ("commercial_invoice.pdf",)
    assert 'hx-post="/batch/flow/ocr/retry"' in html
    assert 'hx-post="/batch/flow/scan/confirm"' not in html


def test_readable_unknown_document_still_allows_type_review() -> None:
    """A successful read with uncertain type is distinct from provider failure."""
    view = build_scan_view(
        ocr_files=((1, "unfamiliar.pdf", "completed", False),), job=None, matrix=None,
    )
    assert view.phase == "ready_types"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 401, 503])
async def test_ocr_http_failure_logs_status_without_response_body(monkeypatch, caplog, status) -> None:
    """Structured status drives retries and safe diagnostics without payload leakage."""
    import httpx

    import customs_assistant.batch.ocr as ocr

    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json={"message": "SENSITIVE_PROVIDER_BODY"})

    original_init = ocr.MistralOcrClient.__init__

    def mocked_init(self, api_key, *, timeout_seconds=110.0, transport=None):
        return original_init(
            self,
            api_key,
            timeout_seconds=timeout_seconds,
            transport=httpx.MockTransport(respond),
        )

    monkeypatch.setattr(ocr, "get_settings", lambda: SimpleNamespace(mistral_api_key="synthetic-key"))
    monkeypatch.setattr(ocr.MistralOcrClient, "__init__", mocked_init)
    sleep = AsyncMock()
    monkeypatch.setattr(ocr.asyncio, "sleep", sleep)
    with caplog.at_level(logging.WARNING, logger=ocr.__name__):
        result = await DocumentExtractor()._extract_with_mistral_ocr_result(b"synthetic PDF")
    assert result.success is False
    assert result.retryable is (status in {408, 429, 500, 502, 503, 504})
    assert len(requests) == 1
    events = [json.loads(record.message) for record in caplog.records if record.name == ocr.__name__]
    assert events[-1]["http_status"] == status
    assert "SENSITIVE_PROVIDER_BODY" not in caplog.text
    assert "synthetic-key" not in caplog.text
    if status == 429:
        assert result.error == "mistral_rate_limited"
