"""Reproduce Batch OCR state-transition regressions before fixing them."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    FileQueueItem,
    OcrLoadingContainer,
    OcrVerificationPanel,
    VerifyContextStrip,
)


def _files() -> list[dict[str, object]]:
    return [
        {"id": 11, "filename": "invoice_warning.pdf", "is_primary": True},
        {"id": 12, "filename": "packing_clean.pdf", "is_primary": False},
    ]


def _assert_verification_fragment_has_single_stable_target() -> None:
    import app.pages.batch.fasthtml_routes as batch_routes

    original = batch_routes.get_session_batch_files
    batch_routes.get_session_batch_files = lambda _session_id: _files()
    try:
        html = to_xml(
            OcrVerificationPanel(
                active_file_id=11,
                extracted_text="COMMERCIAL INVOICE\nSeller</b>: Example",
                session_id="ocr-state",
            )
        )
    finally:
        batch_routes.get_session_batch_files = original

    assert 'id="batch-view"' not in html, "OCR verify content must not nest another #batch-view target."
    assert 'hx-swap="innerHTML"' in html, "Confirm action should replace the stable batch view contents."
    assert "#document-file-id" in html, "Confirm action should include the active document id."


def _assert_loading_swaps_into_stable_batch_view() -> None:
    html = to_xml(OcrLoadingContainer())
    assert 'hx-target="#batch-view"' in html, "OCR completion should replace the stable batch view."
    assert 'id="workflow-header"' in html, "OCR loading should still update the stepper header out of band."


def _assert_warning_context_can_update_oob() -> None:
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


def _assert_primary_selection_targets_rows_only() -> None:
    html = to_xml(FileQueueItem({"id": 12, "filename": "packing_clean.pdf", "is_primary": False}))
    assert 'hx-post="/batch/file/12/primary" hx-swap="outerHTML" hx-target="#file-queue-list"' in html


def _assert_verification_layout_is_scrollable() -> None:
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    assert "overflow: visible !important;" in css
    assert "min-height: clamp(420px, 58dvh, 640px) !important;" in css
    assert ".verification-origin-controls #batch-origin-auto-copy" in css


def _assert_confirm_handoff_is_visible() -> None:
    source = (ROOT_DIR / "app" / "main.py").read_text(encoding="utf-8")
    assert 'Template(WorkflowHeader("review"))' in source
    assert source.count("return ProgressiveReviewTable(job_id, job)") >= 2
    assert 'hx_get=f"/batch/review/{job_id}"' not in source


def main() -> int:
    set_lang("en")
    checks = [
        ("verification fragment target", _assert_verification_fragment_has_single_stable_target),
        ("OCR loading target", _assert_loading_swaps_into_stable_batch_view),
        ("document warning context", _assert_warning_context_can_update_oob),
        ("primary row-only swap", _assert_primary_selection_targets_rows_only),
        ("verification layout scroll", _assert_verification_layout_is_scrollable),
        ("visible confirm handoff", _assert_confirm_handoff_is_visible),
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
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
