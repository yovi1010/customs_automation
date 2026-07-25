"""Reproduce batch OCR review status navigation UX before the fix."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import OcrVerificationPanel


def _fake_files() -> list[dict[str, object]]:
    return [
        {"id": 1, "filename": "A_TR.pdf", "is_primary": False},
        {"id": 2, "filename": "commercial_invoice.pdf", "is_primary": True},
        {"id": 3, "filename": "packing_list.pdf", "is_primary": False},
    ]


def _assert_custom_status_picker() -> None:
    batch_routes.get_session_batch_files = lambda _session_id: _fake_files()
    html = to_xml(
        OcrVerificationPanel(
            active_file_id=2,
            extracted_text="COMMERCIAL INVOICE\nSeller: Example",
            session_id="ocr-status-nav",
        )
    )

    assert 'id="vibe-verify-document-select"' not in html
    assert "vibe-verify-document-menu" in html
    assert 'data-review-status="pending"' in html
    assert "commercial_invoice.pdf" in html
    assert html.count('data-batch-ocr-doc-option="true"') == 3
    assert "Document 2 of 3" in html
    assert "Confirm &amp; Next" in html
    assert "Confirm Document 2" not in html


def _assert_confirm_script_uses_next_unreviewed() -> None:
    source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")

    assert "markBatchOcrDocumentConfirmed" in source
    assert "findNextUnreviewedBatchOcrDocument" in source
    assert "batch-ocr-confirmed-count" in source
    assert "finish-confirmed" in source
    assert "currentIndex < total - 1" not in source


if __name__ == "__main__":
    set_lang("en")
    _assert_custom_status_picker()
    _assert_confirm_script_uses_next_unreviewed()
    print("Batch OCR review status navigation reproduction passed.")
