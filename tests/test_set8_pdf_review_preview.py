"""SET8-007 regression coverage for source PDF review previews."""

from __future__ import annotations

import re
from pathlib import Path

from fasthtml.core import to_xml

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import OcrVerificationPanel


def _pdf_files(count: int = 17) -> list[dict[str, object]]:
    """Return a synthetic multi-document packet with immutable file IDs."""

    return [
        {
            "id": 700 + index,
            "filename": f"synthetic_{index:02d}.pdf",
            "is_primary": index == 0,
        }
        for index in range(count)
    ]


def test_pdf_panes_bind_authorized_url_to_immutable_active_identity(monkeypatch) -> None:
    """Each document gets one lazy URL and the selected identity stays explicit."""

    set_lang("en")
    files = _pdf_files()
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)

    html = to_xml(
        OcrVerificationPanel(
            active_file_id=708,
            extracted_text="Synthetic review text",
            session_id="set8-pdf-preview",
        )
    )

    assert html.count('data-pdf-pane="true"') == 17
    assert html.count('data-pdf-url="/batch/file/') == 17
    assert html.count('data-pdf-file-id="') == 17
    assert html.count("pdfjsLib.getDocument") == 17
    assert 'data-pdf-file-id="708"' in html
    active_pane = re.search(r'<div[^>]+id="verify-pdf-pane-708"[^>]*>', html)
    assert active_pane is not None
    assert 'aria-hidden="false"' in active_pane.group(0)
    assert 'data-pdf-file-id="708"' in active_pane.group(0)
    assert 'data-pdf-url="/batch/file/708/stream"' in active_pane.group(0)
    assert html.count('id="pdf-preview-status-') == 17
    assert html.count('class="btn btn-sm btn-outline-primary pdf-preview-retry"') == 17


def test_pdf_preview_errors_and_loading_state_are_localized(monkeypatch) -> None:
    """The viewer never treats a blank canvas as a successful load."""

    files = _pdf_files(1)
    monkeypatch.setattr(batch_routes, "get_session_batch_files", lambda _session_id: files)

    set_lang("en")
    english = to_xml(OcrVerificationPanel(active_file_id=700, session_id="set8-en"))
    set_lang("bg")
    bulgarian = to_xml(OcrVerificationPanel(active_file_id=700, session_id="set8-bg"))

    assert "Loading source PDF" in english
    assert "Source PDF was not found" in english
    assert "Retry PDF preview" in english
    assert "Зареждане на изходния PDF" in bulgarian
    assert "Изходният PDF не е намерен" in bulgarian  # noqa: RUF001
    assert "Опитай PDF прегледа отново" in bulgarian


def test_pdf_request_lifecycle_is_idempotent_and_retryable() -> None:
    """Activation reuses one load promise; only an explicit retry resets it."""

    source = Path(batch_routes.__file__)
    route_source = source.read_text(encoding="utf-8")
    asset_source = (Path(__file__).resolve().parents[1] / "app" / "assets" / "pdf-review.js").read_text(
        encoding="utf-8"
    )

    assert "if (loadPromise) return loadPromise;" in route_source
    assert "function retryViewer()" in route_source
    assert "loadPromise = null;" in route_source
    assert "setPreviewState('loading', previewMessages.loading)" in route_source
    assert "setPreviewState('ready')" in route_source
    assert "setPreviewState('error'" in route_source
    assert "pane.classList.contains('is-active')" in route_source
    assert "window.ensureBatchPdfViewer" in asset_source
    assert 'document.addEventListener("batch:pdf-activate"' in asset_source
    assert 'document.addEventListener("htmx:afterSettle"' in asset_source
    assert "new MutationObserver" in asset_source
    assert "if (loadPromise) return loadPromise;" in asset_source
    assert "status === 404" in asset_source
    assert "status === 401 || status === 403" in asset_source
    assert 'name === "InvalidPDFException"' in asset_source
    assert 'name === "PdfJsRuntimeError"' in asset_source
    assert (
        "catch(function() {{}})"
        not in route_source.split("def OcrVerificationPanel(", 1)[1].split("def _file_record_value", 1)[0]
    )
