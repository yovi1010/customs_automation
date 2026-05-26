"""Tests for shared OCR text normalization."""

from __future__ import annotations

from customs_assistant.batch.text_normalization import (
    normalize_ocr_text,
    normalize_unicode_whitespace,
    strip_html_preserve_tables,
)


def test_strip_html_preserves_table_rows_as_lines() -> None:
    """HTML table cells become plain text while row boundaries remain."""

    raw = (
        "<table><tr><td>Product</td><td>Fresh oranges</td></tr>"
        "<tr><td>Value</td><td>1.200,00 EUR</td></tr></table>"
    )

    stripped = strip_html_preserve_tables(raw)

    assert "<table>" not in stripped
    assert "Product Fresh oranges" in stripped
    assert "Value 1.200,00 EUR" in stripped
    assert len([line for line in stripped.splitlines() if line.strip()]) == 2


def test_normalize_ocr_text_reports_html_table_metadata() -> None:
    """Normalization reports HTML removal and table count."""

    result = normalize_ocr_text("<table><tr><td>A&nbsp;B</td></tr></table>")

    assert result.normalized_text == "A B"
    assert result.removed_html is True
    assert result.tables_detected == 1
    assert "nbsp" in result.unicode_cleanup_applied


def test_markdown_tables_are_left_parseable() -> None:
    """Markdown table pipes are not stripped as HTML."""

    raw = "| Product | Value |\n| Widgets | 100 EUR |"
    result = normalize_ocr_text(raw)

    assert result.removed_html is False
    assert result.tables_detected is None
    assert result.normalized_text == raw


def test_unicode_whitespace_and_invisible_characters_are_normalized() -> None:
    """NBSP, narrow NBSP, zero-width spaces, and soft hyphen are cleaned."""

    raw = "A\u00a0B\u202fC\u200bD soft\u00adhyphen"

    normalized = normalize_unicode_whitespace(raw)
    result = normalize_ocr_text(raw)

    assert normalized == "A B CD softhyphen"
    assert result.normalized_text == "A B CD softhyphen"
    assert result.unicode_cleanup_applied == [
        "nbsp",
        "narrow_nbsp",
        "zero_width_space",
        "soft_hyphen",
    ]


def test_line_count_is_preserved_for_line_oriented_ocr() -> None:
    """Horizontal whitespace cleanup does not merge OCR lines."""

    raw = "Line 1\u00a0value\n\tLine 2\u202fvalue\nLine 3"
    result = normalize_ocr_text(raw)

    assert result.normalized_text.splitlines() == [
        "Line 1 value",
        "Line 2 value",
        "Line 3",
    ]
