"""Reproduce CA-P1-021/022 OCR and chunking robustness gaps."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.batch.chunker import DocumentChunker  # noqa: E402
from customs_assistant.batch.models import PageInfo  # noqa: E402
from customs_assistant.batch.ocr import DocumentExtractor  # noqa: E402


def _assert_ocr_result_model_exists() -> None:
    from customs_assistant.batch.models import OcrResult

    result = OcrResult(
        text="",
        source="empty",
        error=None,
        error_type=None,
        retries_attempted=0,
        page_confidences=[],
        warnings=[],
    )
    assert result.source == "empty"


def _assert_rejection_matching_is_not_substring_based() -> None:
    extractor = DocumentExtractor()
    items = [{"description": "Stainless steel bars"}]
    verified_text = """
    GOODS CANDIDATE 1: Steel bars
    GOODS CANDIDATE 1 DECISION: ignore
    """

    filtered = extractor._filter_rejected_goods_items(items, verified_text)
    assert filtered == items, "A rejected substring should not reject a distinct goods line."


def _assert_chunk_metadata_is_visible() -> None:
    chunker = DocumentChunker(max_chars_per_chunk=30, overlap_pages=1)
    pages = [
        PageInfo(page_num=1, text="A" * 40, char_count=40, source="pypdf"),
    ]

    chunks = chunker.create_chunks(pages)
    assert chunks[0].oversized_page is True
    assert chunks[0].chunk_warnings


def _assert_config_drives_paragraph_target() -> None:
    settings = MagicMock()
    settings.chunk_max_chars = 10_000
    settings.chunk_overlap_pages = 1
    settings.chunk_paragraph_target_chars = 20

    with patch("customs_assistant.batch.chunker.get_settings", return_value=settings):
        chunker = DocumentChunker()
        pages = chunker.split_pages("A" * 18 + "\n\n\n" + "B" * 18, source="pypdf")

    assert len(pages) == 2


def _assert_line_bins_mark_degraded_provenance() -> None:
    chunker = DocumentChunker(max_chars_per_chunk=10_000)
    pages = chunker.split_pages("\n".join(f"line {idx}" for idx in range(205)), source="ocr_verified")

    assert len(pages) == 2
    assert all(page.page_provenance_degraded for page in pages)


def main() -> int:
    checks = [
        ("OcrResult model", _assert_ocr_result_model_exists),
        ("rejection matching", _assert_rejection_matching_is_not_substring_based),
        ("chunk metadata", _assert_chunk_metadata_is_visible),
        ("paragraph target config", _assert_config_drives_paragraph_target),
        ("line provenance", _assert_line_bins_mark_degraded_provenance),
    ]

    failures = 0
    for label, check in checks:
        try:
            check()
        except Exception as exc:
            failures += 1
            print(f"FAIL: {label}: {exc}")
        else:
            print(f"PASS: {label}")

    if failures:
        print(f"FAILURE: {failures} CA-P1-021/022 reproduction check(s) still fail.")
        return 1
    print("SUCCESS: CA-P1-021/022 reproduction checks pass.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
