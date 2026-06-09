"""Regression tests for the June 2026 batch-flow feedback pass."""

from __future__ import annotations

from tests.reproductions.repro_batch_feedback_20260609 import (
    _classification_prompt_is_domain_scoped,
    _legal_context_is_readable,
    _ocr_review_affordances_are_stable,
    _processing_progress_is_macroscopic,
)
from tests.reproductions.repro_batch_classification_detail_feedback_20260609 import (
    _classification_panel_is_not_duplicated,
    _classification_prompt_blocks_domain_leakage,
)


def test_batch_detail_legal_context_is_localized_and_readable() -> None:
    """Side-panel legal context should be localized, split, and scanable."""

    _legal_context_is_readable()


def test_batch_processing_progress_is_macroscopic() -> None:
    """Batch processing should use a global progress bar with clear copy."""

    _processing_progress_is_macroscopic()


def test_batch_ocr_review_affordances_are_stable() -> None:
    """OCR warnings and optional fields should remain visually stable."""

    _ocr_review_affordances_are_stable()


def test_classification_prompt_confidence_is_domain_scoped() -> None:
    """Classification confidence must not reason from origin or valuation gaps."""

    _classification_prompt_is_domain_scoped()


def test_classification_detail_panel_removes_duplicate_bottom_sections() -> None:
    """Classification side-panel details should keep rationale and evidence singular."""

    _classification_panel_is_not_duplicated()


def test_classification_prompt_blocks_all_rationale_domain_leakage() -> None:
    """Classification rationale must not mention origin, valuation, incoterms, or duty rates."""

    _classification_prompt_blocks_domain_leakage()
