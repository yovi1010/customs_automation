"""Reproduce OCR verification UX feedback before applying the fix."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import DocumentEvidencePanel, OcrVerificationPanel


def _fake_files() -> list[dict[str, object]]:
    return [
        {"id": 1, "filename": "inv_0.pdf", "is_primary": True},
        {"id": 2, "filename": "inv_1.pdf", "is_primary": False},
        {"id": 3, "filename": "packing_list.pdf", "is_primary": False},
    ]


def _assert_verify_toolbar_is_task_focused() -> None:
    batch_routes.get_session_batch_files = lambda _session_id: _fake_files()
    html = to_xml(
        OcrVerificationPanel(
            active_file_id=2,
            extracted_text="COMMERCIAL INVOICE\nItem: Ford Fusion 2017\nValue: 2100.0 CAD",
            session_id="ocr-ux-feedback",
        )
    )

    assert "vibe-verify-prev-next" not in html
    assert "Text Only" not in html
    assert "Confirm &amp; Next" in html
    assert "Confirm OCR for 3 documents" not in html
    assert all(
        'type="button"' in button
        for button in re.findall(r'<button[^>]*class="seg-btn[^"]*"[^>]*>', html)
    )


def _assert_warning_copy_is_operator_facing() -> None:
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Seller</b>: Example Foods Ltd.\n"
            "| # | Description | HS Code | Qty | Unit | Unit Price | Total |\n"
            "| 1 | Wine | 13294ABV, | 2023 | btl | 4.5 | 10800.0 |",
            filename="invoice.pdf",
        )
    )

    assert "Verify Data" in html
    assert "OCR Warnings" not in html
    assert "View OCR Warnings" not in html
    assert "Compare the structured fields" not in html
    assert "HTML or markup artifacts" not in html
    assert "Broken closing tags" not in html
    assert "Formatting altered during extraction. Please double-check table values." not in html
    assert "Column alignment may be shifted. Verify that amounts match their descriptions." not in html


def _assert_candidate_layout_has_source_and_stable_labels() -> None:
    html = to_xml(
        DocumentEvidencePanel(
            "COMMERCIAL INVOICE\n"
            "Item: Ford Fusion 2017 accidented vehicle VIN 1FA6P0LU4HR371331 for export\n"
            "Value: 2100.0 CAD\n",
            filename="inv_1.pdf",
        )
    )
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-doc-line-source-detail" in html
    assert ".vibe-doc-line-grid" in css
    assert "flex-shrink: 0 !important;" in css
    assert "border-left: 3px solid #FACC15" not in css


if __name__ == "__main__":
    set_lang("en")
    _assert_verify_toolbar_is_task_focused()
    _assert_warning_copy_is_operator_facing()
    _assert_candidate_layout_has_source_and_stable_labels()
    print("OCR verify UX feedback reproduction passed.")
