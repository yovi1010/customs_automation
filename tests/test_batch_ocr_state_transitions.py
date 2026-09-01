"""Regression coverage for Batch OCR document state transitions."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from fasthtml.core import to_xml
from starlette.testclient import TestClient

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    DetectedDocumentsPanel,
    FileQueueItem,
    OcrLoadingContainer,
    OcrVerificationPanel,
    VerifyContextStrip,
)
from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentTriageGroup,
    DocumentTriageResult,
    DocumentType,
    FieldVerificationResult,
    FieldVerificationVerdict,
)
from customs_assistant.batch.document_intelligence.segments import (
    build_document_page_segments,
    document_inputs_from_page_segments,
)
from customs_assistant.batch.ocr import OcrResult

ROOT_DIR = Path(__file__).resolve().parents[1]


def _files() -> list[dict[str, object]]:
    """Return two representative uploaded documents."""

    return [
        {"id": 21, "filename": "invoice_warning.pdf", "is_primary": True},
        {"id": 22, "filename": "packing_clean.pdf", "is_primary": False},
    ]


def test_ocr_verification_does_not_nest_batch_view_and_submits_active_document(monkeypatch) -> None:
    """OCR verification should keep one stable HTMX target for confirm/progress swaps."""

    set_lang("en")
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: _files())

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=21,
            extracted_text="COMMERCIAL INVOICE\nSeller</b>: Example",
            session_id="ocr-state",
        )
    )

    assert 'id="batch-view"' not in html
    assert 'hx-target="#batch-view"' in html
    assert 'hx-swap="innerHTML"' in html
    assert 'id="batch-ocr-confirm-btn"' in html
    assert 'type="button"' in html
    assert "handleBatchOcrReviewSubmit(event)" in html
    assert 'id="batch-ocr-submit-error"' in html
    assert 'data-draft-conflict-message=' in html
    assert 'data-role-conflict-message=' in html
    assert 'id="document-file-id"' in html
    assert 'name="ocr_text"' in html
    assert 'name="ocr_text_raw"' not in html
    assert "vibe-ocr-source-drawer" not in html
    assert "vibe-doc-evidence-origin-settings" not in html
    assert "batch-origin-controls" not in html


def test_ocr_loading_replaces_stable_batch_view() -> None:
    """The OCR loader should not create a nested batch view before verification renders."""

    html = to_xml(OcrLoadingContainer())

    assert 'hx-target="#batch-view"' in html
    assert 'hx-swap="innerHTML"' in html
    assert 'hx-sync="this:drop"' in html
    assert 'id="workflow-header"' in html


def test_ocr_loading_uses_determinate_document_progress() -> None:
    """Multi-document OCR should show progress, counts, and file-level work."""

    set_lang("bg")
    html = to_xml(
        OcrLoadingContainer(
            files=[
                {"id": 21, "filename": "invoice_january.pdf", "is_primary": True},
                {"id": 22, "filename": "packing_list_02.pdf", "is_primary": False},
                {"id": 23, "filename": "CMR_transport.pdf", "is_primary": False},
                {"id": 24, "filename": "commercial_inv_4.pdf", "is_primary": False},
                {"id": 25, "filename": "customs_dec_5.pdf", "is_primary": False},
            ],
            completed_file_ids={21, 22},
            current_file_id=23,
        )
    )

    assert "Обработка на 5 документа" in html  # noqa: RUF001
    assert "2 от 5 завършени" in html  # noqa: RUF001
    assert "40%" in html
    assert 'role="progressbar"' in html
    assert "vibe-ocr-progress-fill" in html
    assert "invoice_january.pdf" in html
    assert "Извлечен" in html  # noqa: RUF001
    assert "CMR_transport.pdf" in html
    assert "Сканиране" in html  # noqa: RUF001
    assert 'data-ocr-progress-marker="true"' in html
    assert "syncFileMarker(row, fileState.status)" in html
    assert "vibe-ocr-progress-mini-spinner" in html
    assert "customs_dec_5.pdf" in html
    assert "В опашката" in html  # noqa: RUF001
    assert "vibe-batch-spinner" not in html
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    assert "@keyframes vibe-ocr-status-pulse" in css
    assert ".vibe-ocr-progress-file.is-processing .vibe-ocr-progress-file-status" in css
    assert "animation: vibe-ocr-status-pulse" in css
    assert "prefers-reduced-motion: reduce" in css
    set_lang("en")


def test_ocr_queue_progress_prioritizes_primary_and_cache_state(monkeypatch) -> None:
    """OCR polling should advance by file using primary-first cache state."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    import app.main as app_main

    files: list[dict[str, object]] = [
        {"id": 31, "filename": "packing_list.pdf", "is_primary": False},
        {"id": 32, "filename": "invoice.pdf", "is_primary": True},
        {"id": 33, "filename": "notes.txt", "is_primary": False},
        {"id": 34, "filename": "cmr.pdf", "is_primary": False},
    ]
    touched_ids = [31, 32, 34]
    previous_cache = {file_id: app_main._ocr_cache.get(file_id) for file_id in touched_ids}
    previous_verified = set(app_main._ocr_verified_file_ids)
    try:
        for file_id in touched_ids:
            app_main._ocr_cache.pop(file_id, None)
            app_main._ocr_verified_file_ids.discard(file_id)

        ordered = app_main._ordered_ocr_batch_files(files)
        assert [row["id"] for row in ordered] == [32, 31, 34]
        assert app_main._next_ocr_batch_file(ordered) == files[1]

        app_main._ocr_cache[32] = "COMMERCIAL INVOICE"
        app_main._ocr_verified_file_ids.add(32)
        assert app_main._ocr_completed_file_ids(ordered) == {32}
        assert app_main._next_ocr_batch_file(ordered) == files[0]
    finally:
        for file_id in touched_ids:
            app_main._ocr_cache.pop(file_id, None)
            if previous_cache[file_id] is not None:
                app_main._ocr_cache[file_id] = previous_cache[file_id] or ""
        app_main._ocr_verified_file_ids.clear()
        app_main._ocr_verified_file_ids.update(previous_verified)


def test_ocr_polling_returns_progress_without_waiting_for_ocr(monkeypatch) -> None:
    """OCR polling should start OCR in the background and return progress promptly."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    import app.main as app_main

    file_id = 93132
    files: list[dict[str, object]] = [
        {
            "id": file_id,
            "filename": "slow_invoice.pdf",
            "content": b"%PDF-1.4\nslow fixture",
            "is_primary": True,
            "mime_type": "application/pdf",
        }
    ]

    async def slow_ocr(_row: object, _session_id: str) -> str:
        await asyncio.sleep(0.5)
        app_main._ocr_cache[file_id] = "COMMERCIAL INVOICE"
        return "COMMERCIAL INVOICE"

    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_ocr_and_triage_batch_file", slow_ocr)
    app_main._ocr_cache.pop(file_id, None)
    app_main._ocr_task_cache.pop(file_id, None)
    app_main._session_file_map.pop(file_id, None)

    try:
        with TestClient(app_main.app) as client:
            start = time.perf_counter()
            response = client.get("/batch/ocr/run")
            elapsed = time.perf_counter() - start

            assert response.status_code < 400
            assert elapsed < 0.4
            assert 'id="upload-progress-container"' in response.text
            assert file_id in app_main._ocr_task_cache or file_id in app_main._ocr_cache
    finally:
        app_main._ocr_cache.pop(file_id, None)
        app_main._ocr_task_cache.pop(file_id, None)
        app_main._session_file_map.pop(file_id, None)


def test_ocr_polling_restarts_only_missing_files_after_partial_runtime_loss(monkeypatch) -> None:
    """A partial restart recovery must enqueue the packet files still missing state."""

    import app.main as app_main

    files = [
        {
            "id": 94101,
            "filename": "invoice.pdf",
            "content": b"%PDF-1.4\ninvoice",
            "is_primary": True,
            "mime_type": "application/pdf",
        },
        {
            "id": 94102,
            "filename": "packing.pdf",
            "content": b"%PDF-1.4\npacking",
            "is_primary": False,
            "mime_type": "application/pdf",
        },
    ]
    started: list[str] = []
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(
        app_main,
        "_start_ocr_batch_tasks",
        lambda _files, session_id: started.append(session_id) or {},
    )
    previous_states = {
        file_id: app_main._ocr_execution_state.pop(file_id, None)
        for file_id in (94101, 94102)
    }
    app_main._ocr_execution_state[94101] = app_main.OcrFileExecutionState(
        file_id=94101,
        status=app_main.OcrExecutionStatus.COMPLETED,
        cache_hit=True,
    )

    try:
        with TestClient(app_main.app) as client:
            response = client.get("/batch/ocr/run")

        assert response.status_code == 200
        assert len(started) == 1
        assert 'id="upload-progress-container"' in response.text
    finally:
        for file_id, previous_state in previous_states.items():
            app_main._ocr_execution_state.pop(file_id, None)
            if previous_state is not None:
                app_main._ocr_execution_state[file_id] = previous_state


def test_packet_triage_can_open_a_specific_ocr_document(monkeypatch) -> None:
    """Document-scoped packet actions should open the selected OCR review."""

    import app.main as app_main

    set_lang("en")
    files = _files()
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)
    previous_cache = {file_id: app_main._ocr_cache.get(file_id) for file_id in (21, 22)}
    previous_states = {
        file_id: app_main._ocr_execution_state.get(file_id) for file_id in (21, 22)
    }
    app_main._ocr_cache[21] = "COMMERCIAL INVOICE\nSeller: Example"
    app_main._ocr_cache[22] = "PACKING LIST\n18 packages"
    for file_id in (21, 22):
        app_main._ocr_execution_state[file_id] = app_main.OcrFileExecutionState(
            file_id=file_id,
            status=app_main.OcrExecutionStatus.COMPLETED,
        )

    try:
        with TestClient(app_main.app) as client:
            response = client.get("/batch/ocr/review/22")

        assert response.status_code == 200
        assert re.search(
            r'<input(?=[^>]*id="vibe-verify-document-input")(?=[^>]*value="22")',
            response.text,
        )
        assert "packing_clean.pdf" in response.text
        assert 'id="verification-container"' in response.text
        assert 'id="workflow-header"' in response.text
    finally:
        for file_id, previous in previous_cache.items():
            app_main._ocr_cache.pop(file_id, None)
            if previous is not None:
                app_main._ocr_cache[file_id] = previous
        for file_id, previous in previous_states.items():
            app_main._ocr_execution_state.pop(file_id, None)
            if previous is not None:
                app_main._ocr_execution_state[file_id] = previous


def test_packet_triage_opens_cached_review_after_autosave_clears_execution_state(
    monkeypatch,
) -> None:
    """A reviewed document must not fall back to a static OCR progress screen."""

    import app.main as app_main

    set_lang("en")
    files = _files()
    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)
    previous_cache = app_main._ocr_cache.get(22)
    previous_state = app_main._ocr_execution_state.pop(22, None)
    app_main._ocr_cache[22] = "PACKING LIST\n18 packages"

    try:
        with TestClient(app_main.app) as client:
            response = client.get("/batch/ocr/review/22")

        assert response.status_code == 200
        assert 'id="verification-container"' in response.text
        assert 'role="progressbar"' not in response.text
    finally:
        app_main._ocr_cache.pop(22, None)
        if previous_cache is not None:
            app_main._ocr_cache[22] = previous_cache
        if previous_state is not None:
            app_main._ocr_execution_state[22] = previous_state


def test_document_switch_recovers_durable_ocr_after_restart(monkeypatch) -> None:
    """A restarted process must serve the next reviewed document from durable OCR."""

    import app.main as app_main

    set_lang("en")
    files = _files()
    recovered: list[int] = []

    async def recover_runtime(row: object, _session_id: str) -> bool:
        file_id = int(row["id"])  # type: ignore[index]
        recovered.append(file_id)
        app_main._ocr_cache[file_id] = "PACKING LIST\n18 packages"
        app_main._ocr_execution_state[file_id] = app_main.OcrFileExecutionState(
            file_id=file_id,
            status=app_main.OcrExecutionStatus.COMPLETED,
            cache_hit=True,
        )
        return True

    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_recover_persisted_ocr_runtime", recover_runtime)
    previous_cache = app_main._ocr_cache.pop(22, None)
    previous_state = app_main._ocr_execution_state.pop(22, None)

    try:
        with TestClient(app_main.app) as client:
            response = client.get("/batch/verify/22")

        assert response.status_code == 200
        assert recovered == [22]
        assert "PACKING LIST" in response.text
    finally:
        app_main._ocr_cache.pop(22, None)
        app_main._ocr_execution_state.pop(22, None)
        if previous_cache is not None:
            app_main._ocr_cache[22] = previous_cache
        if previous_state is not None:
            app_main._ocr_execution_state[22] = previous_state


def test_verify_context_strip_supports_document_scoped_oob_updates() -> None:
    """Document warning context should be replaceable when the dropdown selection changes."""

    set_lang("en")
    html = to_xml(
        VerifyContextStrip(
            active_file=_files()[1],
            file_index=2,
            total_files=2,
            ocr_text="PACKING LIST\nClean text",
            oob=True,
        )
    )

    assert 'hx-swap-oob="outerHTML:#verify-context-strip"' in html
    assert "packing_clean.pdf" in html
    assert "invoice_warning.pdf" not in html


def test_primary_selection_swaps_only_uploaded_file_rows() -> None:
    """Changing the primary document should not refresh the full upload card."""

    html = to_xml(
        FileQueueItem(
            {"id": 22, "filename": "packing_clean.pdf", "is_primary": False}
        )
    )

    assert 'type="radio" name="primary_invoice_selection" value="22"' in html
    assert 'hx-post="/batch/file/22/primary"' in html
    assert 'hx-target="#file-queue-list"' in html
    assert 'hx-trigger="change"' in html


def test_pdf_viewer_can_retry_initialization_after_dropdown_switch() -> None:
    """The global document switcher should re-run PDF initialization when needed."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "new CustomEvent('batch:pdf-activate'" in main_source
    assert "pane.style.setProperty('display', 'flex', 'important');" in main_source
    assert "swap.then(function() {" in main_source
    assert "window.switchVerifyTab(fileId, idx, total);" in main_source
    assert "window.restoreBatchReviewFields" in main_source
    assert "window.applyBatchVerifyMode" in main_source
    assert "window.__pendingPdfActivations" in main_source
    assert "init:     function() {{ initViewer(); }}," in route_source
    assert "retry:    function() {{ return retryViewer(); }}," in route_source
    assert "document.addEventListener('batch:pdf-activate'" in route_source
    assert "requestAnimationFrame(function() {{ initViewer(); }});" in route_source


def test_pdf_activation_dispatches_after_the_visible_pane_has_been_measured() -> None:
    """Activation remains reliable when HTMX and inline scripts finish out of order."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "new CustomEvent('batch:pdf-activate'" in main_source
    assert "document.addEventListener('batch:pdf-activate'" in route_source
    assert "detail.fileId" in route_source
    assert "pane.getAttribute('data-pdf-file-id')" in route_source
    assert "pane.getAttribute('data-pdf-url')" in route_source


def test_verification_layout_keeps_document_panes_tall_and_page_scrollable() -> None:
    """The OCR verify screen should not trap scrolling in a tiny right pane."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".batch-container:has(.verification-container) #batch-view" in css
    assert "overflow: visible !important;" in css
    assert "min-height: clamp(420px, 58dvh, 640px) !important;" in css
    assert ".vibe-ocr-source-drawer" in css
    assert ".verification-origin-controls #batch-origin-auto-copy" not in css
    assert ".pdf-viewer-wrapper" in css and "width: 100% !important;" in css


def test_inactive_pdf_panes_are_hidden_even_with_viewer_display_override() -> None:
    """Inactive PDF panes should not render as a row of tiny document previews."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert '.verify-pdf-pane[aria-hidden="true"]' in css
    assert ".verify-pdf-pane[hidden]" in css
    assert "display: none !important;" in css
    assert "pane.setAttribute('aria-hidden', 'false')" in main_source
    assert "pane.hidden = false" in main_source
    assert "p.setAttribute('aria-hidden', 'true')" in main_source
    assert "p.hidden = true" in main_source
    assert 'data_pdf_pane="true"' in route_source
    assert 'hidden=None if is_active_pane else "hidden"' in route_source


def test_pdf_zoom_remeasures_visible_container_before_rendering() -> None:
    """Zooming should not keep a thumbnail-sized fit scale after pane activation."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "function viewerSize()" in route_source
    assert "function resizeToContainer(renderAfter)" in route_source
    assert "resizeToContainer(true)" in route_source
    assert "var nextFitScale = size.width / natural.width;" in route_source
    assert "updateZoomLabel(); resizeToContainer(true);" in route_source
    assert "ensurePdfLoaded().then(function()" in route_source
    assert "if (loadPromise) return loadPromise;" in route_source
    assert "function retryViewer()" in route_source
    assert "justify-content: flex-start !important;" in css
    assert "flex: 0 0 auto !important;" in css
    assert "max-width: none !important;" in css


def test_ocr_review_has_no_background_verify_request_path() -> None:
    """The bounded server queue is the only OCR preload execution path."""

    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "fetch('/batch/verify/'" not in route_source
    assert "new EventSource('/batch/ocr/events')" in route_source
    assert "fetch('/batch/file/'+id+'/stream'" not in route_source


def test_ocr_review_state_flush_preserves_confirmed_documents() -> None:
    """Caching edited fields must not erase previously confirmed document IDs."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "window.mergeBatchOcrConfirmedIntoReviewCache" in main_source
    assert "field_document_review_confirmed = 'true'" in main_source
    assert "existing.field_document_review_confirmed === 'true'" in route_source
    assert "window.mergeBatchOcrConfirmedIntoReviewCache();" in route_source


def test_ocr_review_totals_parser_handles_european_thousands_format() -> None:
    """The review totals UI should parse 25.712,50 EUR as 25712.50."""

    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "lastComma > lastDot" in route_source
    assert "raw.replace(/\\\\./g, '').replace(',', '.')" in route_source
    assert "commaFraction.length === 2" in route_source


def test_segment_eligibility_badges_have_spacing_styles() -> None:
    """Segment eligibility labels should not concatenate into one unreadable line."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".vibe-segment-eligibility" in css
    assert "gap: 4px !important;" in css
    assert ".vibe-segment-eligibility-badge" in css


def test_post_confirm_handoff_does_not_render_empty_trampoline() -> None:
    """After OCR confirm, status polling should render visible review content."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert 'Template(WorkflowHeader("review"))' in main_source
    assert main_source.count("return ProgressiveReviewTable(job_id, job)") >= 2
    assert 'hx_get=f"/batch/review/{job_id}"' not in main_source


def test_ocr_review_submit_gate_runs_after_current_document_confirmation() -> None:
    """OCR review should only continue after the active document is confirmed."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    match = re.search(
        r"window\.handleBatchOcrReviewSubmit = function\(event\) \{(?P<body>.*?)\n\};",
        main_source,
        flags=re.DOTALL,
    )
    assert match is not None
    body = match.group("body")

    assert body.index("window.setBatchGoodsReviewed(true)") < body.index(
        "window.cacheBatchReviewFields"
    )
    assert body.index("window.markBatchOcrDocumentConfirmed") < body.index(
        "visitedCount >= state.total"
    )
    assert "!nextOption" in body
    assert "__batchOcrAllowFinalSubmit" in body
    assert "__batchOcrFinalSubmitInFlight" in body
    assert body.index("__batchOcrFinalSubmitInFlight = true") < body.index(
        "__batchOcrAllowFinalSubmit = true"
    )
    assert body.index("window.setBatchOcrConfirmBusy(true)") < body.index(
        "form.requestSubmit(submitter)"
    )
    assert "flushBatchOcrDraftForFinalSubmit" not in body
    assert "document.createElement('button')" in body
    assert "form.requestSubmit(submitter)" in body
    assert "document.querySelector(form.getAttribute('hx-target')) || form" in body
    assert "window.htmx.ajax('POST', form.getAttribute('hx-post')" in body
    assert "target: htmxTarget" in body
    assert "swap: htmxTarget === form ? 'outerHTML' : 'innerHTML'" in body
    assert "form.requestSubmit()" not in body


def test_ocr_review_submit_has_global_dom_state_capture_fallback() -> None:
    """Confirmation must capture visible fields before panel-local JS is ready."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    match = re.search(
        r"window\.handleBatchOcrReviewSubmit = function\(event\) \{(?P<body>.*?)\n\};",
        main_source,
        flags=re.DOTALL,
    )
    assert match is not None
    body = match.group("body")

    assert "window.captureBatchOcrReviewFieldsFromDom" in main_source
    assert "[data-segment-detail-panel]" in main_source
    assert "segment_review::" in main_source
    assert "window.captureBatchOcrReviewFieldsFromDom(batchOcrActiveFileId())" in body
    assert body.index("window.captureBatchOcrReviewFieldsFromDom") < body.index(
        "window.markBatchOcrDocumentConfirmed"
    )


def test_partial_confirmation_payload_preserves_durable_primary_review_fields() -> None:
    """A confirmation-only payload must not erase the saved primary role and goods."""

    import app.main as app_main

    files = [
        {
            "id": 6,
            "filename": "commercial_invoice.pdf",
            "review_state_json": json.dumps(
                {
                    "field_segment_1_document_type": "commercial_invoice",
                    "field_segment_1_role": "primary_goods_invoice",
                    "field_segment_1_primary": "true",
                    "field_goods_candidate_1": "PVC INOVYN 267RC",
                }
            ),
        }
    ]
    form = {
        "field_review_state_json": json.dumps(
            {"6": {"field_document_review_confirmed": "true"}}
        )
    }

    review_state = app_main._review_state_from_form(form, files)

    assert review_state[6] == {
        "field_segment_1_document_type": "commercial_invoice",
        "field_segment_1_role": "primary_goods_invoice",
        "field_segment_1_primary": "true",
        "field_goods_candidate_1": "PVC INOVYN 267RC",
        "field_document_review_confirmed": "true",
    }


def test_ocr_review_blocker_guard_accepts_hidden_state_control_itself() -> None:
    """A hidden document-level verifier state must be resolvable on confirm."""

    control_html = to_xml(
        batch_routes._field_verification_state_control(
            FieldVerificationResult(
                field_key="document.material_field_verification",
                verdict=FieldVerificationVerdict.NOT_CHECKED,
                needs_human_review=True,
            )
        )
    )
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert 'data-verification-state-control="true"' in control_html
    assert 'data-verification-blocking="true"' in control_html
    assert (
        "row.matches && row.matches('[data-verification-state-control=\"true\"]')"
        in route_source
    )
    assert "? row" in route_source


def test_confirmed_document_review_also_confirms_its_visible_goods_rows() -> None:
    """The final handoff must preserve explicit review of extracted goods rows."""

    import app.main as app_main

    review_state = {
        41: {
            "field_document_review_confirmed": "true",
            "field_goods_candidate_1": "PVC INOVYN 267RC",
        },
        42: {"field_document_review_confirmed": "true"},
    }

    app_main._confirm_goods_for_confirmed_documents(review_state)

    assert review_state[41]["field_goods_candidates_reviewed"] == "true"
    assert "field_goods_candidates_reviewed" not in review_state[42]


def test_confirmed_document_review_marks_unchanged_segments_confirmed() -> None:
    """The final handoff must propagate document confirmation to its segments."""

    import app.main as app_main

    review_state = {
        41: {
            "field_document_review_confirmed": "true",
            "field_segment_1_document_type": "cmr",
            "field_segment_1_role": "supporting_transport",
        }
    }

    fields = app_main._segment_review_fields_for_file(41, {}, review_state)

    assert fields["field_segment_1_review_confirmed"] == "true"


def test_ocr_review_reloads_when_inline_runtime_is_stale(monkeypatch) -> None:
    """HTMX OCR markup must not run against handlers from an older app process."""

    set_lang("en")
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: _files())
    panel_html = to_xml(
        OcrVerificationPanel(
            active_file_id=21,
            extracted_text="COMMERCIAL INVOICE\nSeller: Example",
            session_id="stale-ocr-runtime",
        )
    )
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "BATCH_OCR_REVIEW_RUNTIME_VERSION" in main_source
    assert "batch-ocr-review-v6" in panel_html
    assert "window.__batchOcrReviewRuntimeVersion" in panel_html
    assert "/batch/ocr/review/" in panel_html
    assert "window.location.reload()" in panel_html
    assert "ocr_document_switch_failed" in main_source


def test_ocr_review_state_is_namespaced_to_the_uploaded_packet() -> None:
    """Reused SQLite file IDs must not inherit confirmations from an old packet."""

    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "window.__batchOcrReviewPacketKey" in route_source
    assert "window.__batchReviewFieldCache = incomingReviewState" in route_source
    assert "window.__batchOcrConfirmedDocumentIds = {{}}" in route_source
    assert "if (window.__batchOcrReviewPacketKey !== incomingPacketKey)" in route_source


def test_reopened_ocr_review_traverses_every_document_even_when_confirmed(
    monkeypatch,
) -> None:
    """Durable confirmations must not skip documents in a new visible review pass."""

    files = [
        {"id": idx, "filename": f"document_{idx}.pdf", "is_primary": idx == 5}
        for idx in range(1, 9)
    ]
    review_state = {
        idx: {"field_document_review_confirmed": "true"}
        for idx in range(1, 9)
    }
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _sid: files)

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=5,
            extracted_text="COMMERCIAL INVOICE",
            session_id="reopened-review",
            review_state=review_state,
        )
    )
    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert html.count('data-review-status="confirmed"') == 8
    assert "function batchOcrVisitedMap()" in main_source
    assert "window.__batchOcrVisitedReviewRoot !== reviewRoot" in main_source
    assert "window.__batchOcrVisitedDocumentIds = {};" in main_source
    assert "findNextUnreviewedBatchOcrDocument" in main_source
    assert "visitedCount >= state.total" in main_source
    assert "findNextUnconfirmedBatchOcrDocument" not in main_source


def test_scoped_ocr_review_renders_only_the_affected_document(monkeypatch) -> None:
    """Issue-driven document review must preserve all other packet approvals."""

    files = [
        {"id": idx, "filename": f"document_{idx}.pdf", "is_primary": idx == 2}
        for idx in range(1, 4)
    ]
    review_state = {
        idx: {"field_document_review_confirmed": "true"}
        for idx in range(1, 4)
    }
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _sid: files)

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=2,
            extracted_text="COMMERCIAL INVOICE",
            session_id="scoped-review",
            review_state=review_state,
            review_scope="document",
        )
    )

    assert html.count('data-batch-ocr-doc-option="true"') == 1
    assert 'data-file-id="2"' in html
    assert 'data-file-id="1"' not in html
    assert 'data-file-id="3"' not in html


def test_ocr_review_final_submit_gate_resets_after_htmx_failure() -> None:
    """A failed final HTMX submit should not leave the finish button inert."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "window.resetBatchOcrFinalSubmitGate" in main_source
    assert "__batchOcrFinalSubmitResetHandlersRegistered" in main_source
    assert "htmx:responseError" in main_source
    assert "htmx:sendError" in main_source
    assert "verification-container" in main_source
    assert "__batchOcrAllowFinalSubmit = false" in main_source
    assert "window.showBatchOcrFinalSubmitError" in main_source
    assert "batchOcrFinalSubmitPayload" in main_source
    assert "window.openBatchOcrRoleConflictDocument" in main_source
    assert "multiple_primary_segments" in main_source
    assert "primary_segment_missing" in main_source
    assert "ocr_review_draft_revision_conflict" in main_source
    assert "review_role_state_conflict" in main_source


def test_ocr_review_final_submit_uses_atomic_form_payload() -> None:
    """Final handoff must not queue a redundant autosave before confirmation."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "window.flushBatchOcrDraftForFinalSubmit" in route_source
    assert "clearTimeout(draftTimer)" in route_source
    assert "waitForDraftSaveIdle" in route_source
    assert "waitForAllBatchOcrDraftSaves" in route_source
    assert "__batchOcrDraftSavePromises" in route_source
    assert "delete registry[entry.fileId]" in route_source
    assert "sendDraft(latestText)" not in route_source
    assert "updateDraftRevisionSnapshot" in route_source
    submit_handler = re.search(
        r"window\.handleBatchOcrReviewSubmit = function\(event\) \{(?P<body>.*?)\n\};",
        main_source,
        flags=re.DOTALL,
    )
    assert submit_handler is not None
    assert "flushBatchOcrDraftForFinalSubmit" not in submit_handler.group("body")


def test_partial_ocr_document_confirmation_blocks_final_handoff() -> None:
    """A 12-document OCR review must not advance after only two confirmations."""

    import app.main as app_main

    files = [
        {"id": idx, "filename": f"document_{idx}.pdf", "is_primary": idx == 1}
        for idx in range(1, 13)
    ]
    files[1]["filename"] = "A_TR.pdf"
    form = {
        "document_file_id": "2",
        "field_review_state_json": json.dumps(
            {
                "1": {"field_document_review_confirmed": "true"},
                "2": {"field_document_review_confirmed": "true"},
            }
        ),
    }

    pending_ids = app_main._pending_ocr_review_file_ids(
        files,
        form,
        app_main._review_state_from_form(form),
    )

    assert pending_ids == list(range(3, 13))


def test_complete_ocr_document_confirmation_allows_final_handoff() -> None:
    """The OCR confirmation guard should clear only when every document is confirmed."""

    import app.main as app_main

    files = [
        {"id": idx, "filename": f"document_{idx}.pdf", "is_primary": idx == 1}
        for idx in range(1, 13)
    ]
    form = {
        "document_file_id": "12",
        "field_review_state_json": json.dumps(
            {
                str(idx): {"field_document_review_confirmed": "true"}
                for idx in range(1, 13)
            }
        ),
    }

    assert (
        app_main._pending_ocr_review_file_ids(
            files,
            form,
            app_main._review_state_from_form(form),
        )
        == []
    )


def test_segment_inputs_mark_file_level_primary_as_tentative() -> None:
    """Segmented OCR documents should keep upload primary as a hint only."""

    segments = build_document_page_segments(
        file_id=32,
        filename="commercial_invoice.pdf",
        full_text="COMMERCIAL INVOICE\nCI-TR-24-064-2\nEUR 20.700,00",
        page_texts=["COMMERCIAL INVOICE\nCI-TR-24-064-2\nEUR 20.700,00"],
        triage_result=DocumentTriageResult(
            filename="commercial_invoice.pdf",
            groups=[
                DocumentTriageGroup(
                    filename="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    confidence=0.92,
                    page_range=[1],
                    needs_human_review=True,
                )
            ],
        ),
        file_is_primary=True,
    )

    inputs = document_inputs_from_page_segments(segments)

    assert len(inputs) == 1
    assert inputs[0].filename == "commercial_invoice.pdf#pages=1"
    assert inputs[0].is_primary is False
    assert inputs[0].tentative_primary is True
    assert inputs[0].confirmed_role == DocumentRole.PRIMARY_GOODS_INVOICE


def test_primary_invoice_review_panel_initializes_matching_segment_primary_flag() -> None:
    """The explicitly selected invoice must not render a contradictory primary flag."""

    triage_result = DocumentTriageResult(
        filename="commercial_invoice.pdf",
        groups=[
            DocumentTriageGroup(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                needs_human_review=True,
            )
        ],
    )

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="COMMERCIAL INVOICE\nCI-TR-24-064-2\nEUR 20.700,00",
            filename="commercial_invoice.pdf",
            file_id=32,
            triage_result=triage_result,
            file_is_primary=True,
        )
    )

    assert 'value="primary_goods_invoice" selected' in html
    assert 'name="field_segment_1_primary" value="true"' in html


def test_non_primary_invoice_segment_stays_candidate_when_primary_file_selected_elsewhere() -> None:
    """Upload-order primary elsewhere must not erase invoice evidence."""

    triage_result = DocumentTriageResult(
        filename="e_faktura.pdf",
        groups=[
            DocumentTriageGroup(
                filename="e_faktura.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.92,
                page_range=[1],
                needs_human_review=True,
            )
        ],
    )
    segments = build_document_page_segments(
        file_id=33,
        filename="e_faktura.pdf",
        full_text="e-FATURA\nFatura No: MUH2024000000408\n20.700,00 EUR",
        page_texts=["e-FATURA\nFatura No: MUH2024000000408\n20.700,00 EUR"],
        triage_result=triage_result,
        file_is_primary=False,
        primary_file_selected_elsewhere=True,
    )

    inputs = document_inputs_from_page_segments(segments)

    assert len(segments) == 1
    assert segments[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert segments[0].role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert segments[0].is_primary is False
    assert segments[0].tentative_primary is False
    assert inputs[0].confirmed_role == DocumentRole.PRIMARY_GOODS_INVOICE
    assert inputs[0].is_primary is False

    html = to_xml(
        DetectedDocumentsPanel(
            ocr_text="e-FATURA\nFatura No: MUH2024000000408\n20.700,00 EUR",
            filename="e_faktura.pdf",
            file_id=33,
            triage_result=triage_result,
            file_is_primary=False,
            primary_file_selected_elsewhere=True,
        )
    )

    assert 'value="primary_goods_invoice" selected' in html
    assert 'name="field_segment_1_primary" value=""' in html


def test_process_confirmed_route_blocks_when_ocr_documents_remain_pending(monkeypatch) -> None:
    """A reviewed support document must not trigger a false primary-role conflict."""

    import app.main as app_main

    set_lang("en")
    files = [
        {
            "id": idx,
            "filename": f"document_{idx}.pdf",
            "is_primary": idx == 1,
            "content": b"%PDF-1.4\nfixture",
            "mime_type": "application/pdf",
        }
        for idx in range(1, 13)
    ]
    files[1]["filename"] = "A_TR.pdf"

    async def no_op_triage(*_args: object, **_kwargs: object) -> None:
        return None

    async def fake_ocr(row: object, _session_id: str) -> str:
        filename = str(row["filename"])
        return f"OCR TEXT FOR {filename}"

    def fail_submit(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("batch job submitted before all OCR docs were confirmed")

    persisted_review_state: dict[int, dict[str, object]] = {}

    def capture_review_state(
        _session_id: str,
        _files: list[object],
        review_state: dict[int, dict[str, object]],
        **_kwargs: object,
    ) -> set[int]:
        persisted_review_state.update(review_state)
        return set()

    monkeypatch.setattr(app_main, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", no_op_triage)
    monkeypatch.setattr(app_main, "_ocr_and_triage_batch_file", fake_ocr)
    monkeypatch.setattr(app_main.batch_processor, "submit_job", fail_submit)
    monkeypatch.setattr(app_main, "_persist_review_state", capture_review_state)

    touched_ids = [file["id"] for file in files]
    previous_cache = {file_id: app_main._ocr_cache.get(file_id) for file_id in touched_ids}
    try:
        for file_id in touched_ids:
            app_main._ocr_cache[file_id] = f"OCR TEXT FOR document_{file_id}.pdf"
        response = TestClient(app_main.app).post(
            "/batch/process/confirmed",
            data={
                "document_file_id": "2",
                "document_filename": "A_TR.pdf",
                "ocr_text": "A.TR MOVEMENT CERTIFICATE",
                "field_review_state_json": json.dumps(
                    {
                        "1": {
                            "field_document_review_confirmed": "true",
                            "field_goods_candidate_1": "Synthetic goods",
                        },
                        "2": {
                            "field_document_review_confirmed": "true",
                            "field_segment_1_segment_id": "supporting-origin",
                            "field_segment_1_document_type": "atr_movement_certificate",
                            "field_segment_1_role": "supporting_origin",
                            "field_segment_1_primary": "",
                            "field_segment_1_ignore": "",
                        },
                    }
                ),
            },
        )
    finally:
        for file_id in touched_ids:
            app_main._ocr_cache.pop(file_id, None)
            if previous_cache[file_id] is not None:
                app_main._ocr_cache[file_id] = previous_cache[file_id] or ""

    assert response.status_code == 200
    assert "10 document(s) still need OCR verification" not in response.text
    assert "остават 10 документа за OCR проверка" not in response.text
    assert "alert-warning" not in response.text
    assert "document_3.pdf" in response.text
    assert "upload-progress-container" not in response.text
    assert persisted_review_state[1]["field_goods_candidates_reviewed"] == "true"


def test_verify_ocr_populates_from_batch_extractor(monkeypatch) -> None:
    """OCR verify should use the batch extractor, not valuation ingestion."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    import app.main as app_main

    class ExplodingValuationIngestion:
        """Old valuation OCR path must not be reached."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("MISTRAL_API_KEY required")

    class PreviewExtractor:
        """Stable OCR preview extractor for route coverage."""

        async def extract_ocr_preview_result(
            self,
            content: bytes,
            file_type: str,
            mime_type: str | None = None,
        ) -> OcrResult:
            assert content == b"%PDF-1.4\nfixture"
            assert file_type == "pdf"
            assert mime_type == "application/pdf"
            return OcrResult(
                text="COMMERCIAL INVOICE\nInvoice Number: INV-42",
                source="mistral_ocr",
                provider="mistral",
                success=True,
                attempts=1,
                pages=1,
                page_texts=["COMMERCIAL INVOICE\nInvoice Number: INV-42"],
            )

    row = {
        "id": 4242,
        "filename": "invoice.pdf",
        "content": b"%PDF-1.4\nfixture",
        "mime_type": "application/pdf",
    }
    app_main._ocr_cache.pop(4242, None)
    app_main._triage_cache.pop(4242, None)
    app_main._session_file_map.pop(4242, None)
    triage_calls: list[list[str] | None] = []

    async def fake_triage(
        _row: object,
        _text_data: str,
        per_page_texts: list[str] | None,
        _session_id: str,
    ) -> None:
        triage_calls.append(per_page_texts)

    monkeypatch.setattr(app_main, "DocumentExtractor", PreviewExtractor)
    monkeypatch.setattr(app_main, "_triage_ocr_text_for_file", fake_triage)
    monkeypatch.setattr(
        "customs_assistant.valuation.ingestion.DocumentIngestion",
        ExplodingValuationIngestion,
    )

    text = asyncio.run(app_main._ocr_and_triage_batch_file(row, "ocr-state"))

    assert text == "COMMERCIAL INVOICE\nInvoice Number: INV-42"
    assert app_main._ocr_cache[4242] == text
    assert triage_calls == [["COMMERCIAL INVOICE\nInvoice Number: INV-42"]]


def test_triage_classifier_failure_caches_review_required_result(monkeypatch) -> None:
    """A triage crash must leave a reviewable cache entry, not a missing one."""

    import app.main as app_main

    class ExplodingClassifier:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        async def classify_pages(self, *_args: object, **_kwargs: object) -> object:
            raise RuntimeError("classifier exploded")

    row = {"id": 8801, "filename": "invoice.pdf"}
    app_main._triage_cache.pop(8801, None)
    app_main._ocr_verified_file_ids.discard(8801)
    monkeypatch.setattr(app_main, "DocumentTriageClassifier", ExplodingClassifier)

    asyncio.run(
        app_main._triage_ocr_text_for_file(
            row,
            "COMMERCIAL INVOICE\nSeller Synthetic Exporter",
            ["COMMERCIAL INVOICE\nSeller Synthetic Exporter"],
            "ocr-state",
        )
    )

    result = app_main._triage_cache[8801]
    assert result.needs_human_review is True
    assert "triage_failed" in result.warnings
    assert result.groups[0].missing_signals == ["triage_failed"]
    assert 8801 not in app_main._ocr_verified_file_ids
