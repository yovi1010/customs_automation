"""Regression coverage for Batch OCR document state transitions."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fasthtml.core import to_xml

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    FileQueueItem,
    OcrLoadingContainer,
    OcrVerificationPanel,
    VerifyContextStrip,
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
    assert "customs_dec_5.pdf" in html
    assert "В опашката" in html  # noqa: RUF001
    assert "vibe-batch-spinner" not in html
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
    try:
        for file_id in touched_ids:
            app_main._ocr_cache.pop(file_id, None)

        ordered = app_main._ordered_ocr_batch_files(files)
        assert [row["id"] for row in ordered] == [32, 31, 34]
        assert app_main._next_ocr_batch_file(ordered) == files[1]

        app_main._ocr_cache[32] = "COMMERCIAL INVOICE"
        assert app_main._ocr_completed_file_ids(ordered) == {32}
        assert app_main._next_ocr_batch_file(ordered) == files[0]
    finally:
        for file_id in touched_ids:
            app_main._ocr_cache.pop(file_id, None)
            if previous_cache[file_id] is not None:
                app_main._ocr_cache[file_id] = previous_cache[file_id] or ""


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

    assert (
        'hx-post="/batch/file/22/primary" hx-swap="outerHTML" hx-target="#file-queue-list"'
        in html
    )


def test_pdf_viewer_can_retry_initialization_after_dropdown_switch() -> None:
    """The global document switcher should re-run PDF initialization when needed."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    route_source = (
        ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py"
    ).read_text(encoding="utf-8")

    assert "typeof window.__pdfViewers[fileId].init === 'function'" in main_source
    assert "pane.style.setProperty('display', 'flex', 'important');" in main_source
    assert "swap.then(function() {" in main_source
    assert "window.switchVerifyTab(fileId, idx, total);" in main_source
    assert "window.restoreBatchReviewFields" in main_source
    assert "window.applyBatchVerifyMode" in main_source
    assert "init:     function() {{ initViewer(); }}," in route_source
    assert "requestAnimationFrame(function() {{ initViewer(); }});" in route_source


def test_verification_layout_keeps_document_panes_tall_and_page_scrollable() -> None:
    """The OCR verify screen should not trap scrolling in a tiny right pane."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert ".batch-container:has(.verification-container) #batch-view" in css
    assert "overflow: visible !important;" in css
    assert "min-height: clamp(420px, 58dvh, 640px) !important;" in css
    assert ".vibe-ocr-source-drawer" in css
    assert ".verification-origin-controls #batch-origin-auto-copy" not in css
    assert ".pdf-viewer-wrapper" in css and "width: 100% !important;" in css


def test_post_confirm_handoff_does_not_render_empty_trampoline() -> None:
    """After OCR confirm, status polling should render visible review content."""

    main_source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert 'Template(WorkflowHeader("review"))' in main_source
    assert main_source.count("return ProgressiveReviewTable(job_id, job)") >= 2
    assert 'hx_get=f"/batch/review/{job_id}"' not in main_source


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
