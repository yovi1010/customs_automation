"""Regression tests for OCR review line-item state handoff."""

from __future__ import annotations

from tests.reproductions.repro_batch_ocr_line_item_review_state import (
    _assert_invoice_footer_rows_are_not_goods,
    _assert_reviewed_snapshot_drives_canonical_lines_without_mutating_ocr,
    _assert_reviewer_money_thousands_are_preserved,
)


def test_invoice_footer_rows_are_not_goods_candidates() -> None:
    """Invoice footer totals should not appear as editable goods lines."""

    _assert_invoice_footer_rows_are_not_goods()


def test_reviewer_money_thousands_are_preserved() -> None:
    """Reviewer-entered values with thousands separators should remain full values."""

    _assert_reviewer_money_thousands_are_preserved()


def test_reviewed_snapshot_drives_canonical_lines_without_mutating_ocr() -> None:
    """Typed review rows drive canonical lines without changing source OCR."""

    _assert_reviewed_snapshot_drives_canonical_lines_without_mutating_ocr()
