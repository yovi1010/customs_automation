"""Regression coverage for Batch OCR document state transitions."""

from __future__ import annotations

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
    assert "#document-file-id" in html
    assert "[name='ocr_text_raw']" in html


def test_ocr_loading_replaces_stable_batch_view() -> None:
    """The OCR loader should not create a nested batch view before verification renders."""

    html = to_xml(OcrLoadingContainer())

    assert 'hx-target="#batch-view"' in html
    assert 'hx-swap="innerHTML"' in html
    assert 'id="workflow-header"' in html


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
    assert "init:     function() {{ initViewer(); }}," in route_source
    assert "requestAnimationFrame(function() {{ initViewer(); }});" in route_source
