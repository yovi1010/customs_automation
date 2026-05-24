"""Reproduce the UX issues from the batch OCR/review packet before fixing them."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
import app.pages.batch.fasthtml_routes as batch_routes
from app.pages.batch.fasthtml_routes import (
    DocumentEvidencePanel,
    FileQueueItem,
    ItemDetailPanel,
    OcrVerificationPanel,
    ProgressiveReviewTable,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem


SUSPICIOUS_OCR = """
COMMERCIAL INVOICE
Invoice No: INV-CL-2026-0077 Date: 10-02-2026
Seller (Exporter)</b>
Viña del Pacifico S.A.
BABuyita (Comisario) >Vitacurba, S.A.R.C. >14 Rue

| # | Description | HS Code | Qty | Unit | Unit Price | Total |
| 1 | Red wine, Cabernet Sauvignon, bottled 750ml, 13% S.A.B.V., vintage 2023 | 13294ABV, | 2023 | btl | 4.5 | 10800.0 |
| 2 | White wine, Chardonnay, bottled 750ml, 12.5% ABV, vintage 2024 | ABV, | 2024600 | btl | 3.8 | 6080.0 |
"""


def _fake_files() -> list[dict[str, object]]:
    return [
        {
            "id": 101,
            "filename": "wine_chile_red.pdf",
            "is_primary": True,
            "size_bytes": 3379,
        },
        {
            "id": 102,
            "filename": "beef_brazil_frozen.pdf",
            "is_primary": False,
            "size_bytes": 2912,
        },
    ]


def _job() -> BatchJob:
    return BatchJob(
        job_id="ux-review-repro",
        status=JobStatus.COMPLETE,
        total_items=4,
        processed_items=4,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Laptop Computer 15.6 inch Intel Core i5 with extended enterprise warranty wording",
                taric_code="8471300000",
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
                approved=False,
            ),
            ProcessedLineItem(
                line_number=2,
                description="Frozen boneless beef cuts vacuum-packed",
                taric_code="0202301900",
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
                requires_proof_review=True,
                required_documents=["Statement on origin"],
            ),
            ProcessedLineItem(
                line_number=3,
                description="AC Power Adapter 65 W laptop accessory",
                taric_code="8504408290",
                status=ItemStatus.REQUIRES_INPUT,
                classification_confidence="high",
                valuation_method_used="Awaiting Method D Data",
            ),
            ProcessedLineItem(
                line_number=4,
                description="Men's plain-woven cotton T-shirts assorted sizes",
                taric_code="6109100000",
                status=ItemStatus.SUCCESS,
                classification_confidence="high",
            ),
        ],
    )


def _assert_ocr_trust_contract() -> None:
    html = to_xml(DocumentEvidencePanel(SUSPICIOUS_OCR, filename="wine_chile_red.pdf"))
    assert "Извличането изисква преглед" in html, (
        "Structured OCR should visibly warn when markup artifacts or broken table alignment are detected."
    )
    assert "Виж OCR предупреждения" in html, (
        "The evidence review card should keep OCR warning details available without a large banner."
    )


def _assert_verification_scope_and_context() -> None:
    original = batch_routes.get_session_batch_files
    batch_routes.get_session_batch_files = lambda _session_id: _fake_files()
    try:
        html = to_xml(
            OcrVerificationPanel(
                active_file_id=101,
                extracted_text=SUSPICIOUS_OCR,
                session_id="ux-review-repro",
            )
        )
    finally:
        batch_routes.get_session_batch_files = original

    assert "Потвърди OCR за 2 документа" in html, (
        "The verification CTA should make the scope explicit before moving into batch review."
    )
    assert "vibe-verify-sticky-header" in html and "verify-context-strip" not in html, (
        "The verify screen should use a single compressed sticky header without a separate context strip."
    )
    assert "Evidence review" not in html and "Preferential origin check enabled" not in html, (
        "The Bulgarian batch flow should not leak core English UI copy."
    )


def _assert_upload_queue_is_task_focused() -> None:
    html = to_xml(
        FileQueueItem(
            {
                "id": 101,
                "filename": "wine_chile_red.pdf",
                "is_primary": True,
                "size_bytes": 3379,
                "checksum_sha256": "c84ab434991100112233",
                "evidence_id": "ev-fe90d51311451395",
                "intake_job_id": "decl-57aa3921baf5",
                "upload_actor": "session_actor:d587f8de24",
                "immutable_lineage_json": '{"captured_at":"2026-05-22T15:39:44"}',
                "source_type": "invoice",
            }
        )
    )
    assert "Технически детайли" not in html and "c84ab4349911" not in html, (
        "Upload rows should hide SHA/evidence metadata until later verification surfaces."
    )


def _assert_review_table_semantics() -> None:
    html = to_xml(ProgressiveReviewTable("ux-review-repro", _job()))
    assert "ПРИЧИНА ЗА ПРЕГЛЕД" in html, "The grid should expose a dedicated review-reason column."
    assert "РАБОТЕН ПОТОК" in html, "The grid should separate workflow state from confidence."
    assert "APPROVAL" not in html, "Approval should not be a primary default grid column."


def _assert_detail_panel_summary() -> None:
    html = to_xml(
        ItemDetailPanel(
            "ux-review-repro",
            0,
            _job().items[0],
        )
    )
    assert "review-decision-summary" in html, (
        "The detail panel should open with a concise summary block before deep accordions."
    )


def main() -> int:
    print("=" * 72)
    print("Batch OCR / Review UX Packet Reproduction")
    print("=" * 72)
    set_lang("bg")

    checks = [
        ("OCR trust contract", _assert_ocr_trust_contract),
        ("Verification scope and context", _assert_verification_scope_and_context),
        ("Upload queue focus", _assert_upload_queue_is_task_focused),
        ("Review table semantics", _assert_review_table_semantics),
        ("Detail panel summary", _assert_detail_panel_summary),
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
    print("SUCCESS: UX regressions reproduced no longer appear.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
