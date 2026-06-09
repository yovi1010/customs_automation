"""Reproduce batch OCR review editor UX regressions before fixing them."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

import app.pages.batch.fasthtml_routes as batch_routes
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    BatchOriginControls,
    DocumentEvidencePanel,
    OcrVerificationPanel,
)


INVOICE_TEXT = """
COMMERCIAL INVOICE
Invoice INV-2026-77
Item: Ford Fusion 2017 accidented vehicle VIN 1FA6P8TH5H5300001
Value: 2600.0 CAD
"""


def _files() -> list[dict[str, object]]:
    return [
        {"id": 501, "filename": "vehicle_invoice.pdf", "is_primary": True},
        {"id": 502, "filename": "vehicle_transport.pdf", "is_primary": False},
    ]


def _ocr_verify_html() -> str:
    original = batch_routes.get_session_batch_files
    batch_routes.get_session_batch_files = lambda _session_id: _files()
    try:
        return to_xml(
            OcrVerificationPanel(
                active_file_id=501,
                extracted_text=INVOICE_TEXT,
                session_id="review-editor-repro",
            )
        )
    finally:
        batch_routes.get_session_batch_files = original


def _assert_upload_toggle_is_standard_card() -> None:
    html = to_xml(BatchOriginControls())

    assert "#DCFCE7" not in html, "Upload origin configuration still uses success green."
    assert "bi-check-circle-fill" not in html, "Origin toggle still shows a redundant success icon."
    assert 'role="switch"' in html, "Origin configuration should use a standard switch control."


def _assert_verify_screen_has_no_global_origin_settings() -> None:
    html = _ocr_verify_html()

    assert "vibe-doc-evidence-origin-settings" not in html
    assert "batch-origin-controls" not in html
    assert "Preferential origin check enabled" not in html


def _assert_evidence_review_is_editable() -> None:
    html = to_xml(DocumentEvidencePanel(INVOICE_TEXT, filename="vehicle_invoice.pdf"))

    assert 'name="field_document_type"' in html and "<select" in html.lower()
    assert 'name="field_document_role"' in html
    assert 'name="field_goods_candidate_1"' in html
    assert 'name="field_goods_candidate_1_value"' in html
    assert 'type="text"' in html
    assert "data-remove-goods-candidate" in html
    assert "vibe-doc-remove-line-item" in html
    assert "field_goods_candidates_removed_all" in html
    assert "field_goods_candidates_reviewed" in html
    assert "+ Add Line Item" in html
    assert "vibe-doc-add-line-item" in html


def _assert_validation_panel_hides_source_drawer() -> None:
    html = _ocr_verify_html()

    assert 'id="verification-review-panels"' in html
    assert 'class="vibe-ocr-source-drawer"' not in html
    assert 'id="verification-text-only-panel"' not in html
    assert "extracted-text-header" not in html
    assert "View OCR Source" not in html
    assert 'name="ocr_text"' in html
    assert 'name="ocr_text_raw"' not in html
    assert "removeBatchOcrGoodsCandidate" in html
    assert "setBatchGoodsReviewed" in html
    assert "reviewedCandidates" in html


def main() -> int:
    print("=" * 72)
    print("Batch OCR Review Editor Reproduction")
    print("=" * 72)
    set_lang("en")

    checks = [
        ("Upload origin toggle standard card", _assert_upload_toggle_is_standard_card),
        ("Verify screen excludes origin settings", _assert_verify_screen_has_no_global_origin_settings),
        ("Evidence review editable fields", _assert_evidence_review_is_editable),
        ("Validation panel hides source drawer", _assert_validation_panel_hides_source_drawer),
    ]

    failures = 0
    for label, check in checks:
        try:
            check()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL: {label}: {exc}")
        else:
            print(f"PASS: {label}")

    print("=" * 72)
    if failures:
        print(f"FAILURE: {failures} reproduction check(s) are still present.")
        return 1
    print("SUCCESS: OCR review editor regressions no longer appear.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
