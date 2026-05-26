"""Shared OCR and document text normalization helpers."""

from __future__ import annotations

import html
import re

from pydantic import BaseModel, Field


class NormalizedText(BaseModel):
    """Normalized OCR text with cleanup metadata.

    Args:
        normalized_text: Plain text suitable for line-oriented extraction.
        removed_html: Whether HTML tags were removed.
        tables_detected: Number of HTML tables detected, or None when absent.
        unicode_cleanup_applied: Names of Unicode cleanup operations applied.
    """

    normalized_text: str
    removed_html: bool = False
    tables_detected: int | None = None
    unicode_cleanup_applied: list[str] = Field(default_factory=list)


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_TABLE_RE = re.compile(r"(?i)<table\b")
_BR_RE = re.compile(r"(?i)<br\s*/?>")
_ROW_END_RE = re.compile(r"(?i)</tr\s*>")
_CELL_END_RE = re.compile(r"(?i)</(?:td|th)\s*>")
_BLOCK_END_RE = re.compile(r"(?i)</(?:p|div|li|section|article|header|footer)\s*>")
_HORIZONTAL_WS_RE = re.compile(r"[ \t\f\v]+")
_LINE_LEFT_WS_RE = re.compile(r"\n[ \t\f\v]+")
_UNICODE_REPLACEMENTS: tuple[tuple[str, str, str], ...] = (
    ("\u00a0", " ", "nbsp"),
    ("\u202f", " ", "narrow_nbsp"),
    ("\u2007", " ", "figure_space"),
    ("\u2060", "", "word_joiner"),
    ("\ufeff", "", "byte_order_mark"),
    ("\u200b", "", "zero_width_space"),
    ("\u200c", "", "zero_width_non_joiner"),
    ("\u200d", "", "zero_width_joiner"),
    ("\u00ad", "", "soft_hyphen"),
)


def normalize_ocr_text(text: str) -> NormalizedText:
    """Normalize OCR text from PDF, image, HTML, or markdown sources.

    Args:
        text: Raw OCR or user-verified document text.

    Returns:
        Normalized text and metadata describing cleanup operations.

    Raises:
        TypeError: If text is not a string.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")

    removed_html = bool(_HTML_TAG_RE.search(text))
    tables_detected = len(_HTML_TABLE_RE.findall(text)) if removed_html else None
    stripped = strip_html_preserve_tables(text) if removed_html else text
    normalized_unicode, cleanup = _normalize_unicode_whitespace_with_metadata(stripped)
    normalized_lines = _collapse_horizontal_whitespace(normalized_unicode)
    return NormalizedText(
        normalized_text=normalized_lines.strip(),
        removed_html=removed_html,
        tables_detected=tables_detected,
        unicode_cleanup_applied=cleanup,
    )


def strip_html_preserve_tables(text: str) -> str:
    """Remove HTML tags while preserving row and line boundaries.

    Args:
        text: OCR text that may contain HTML fragments.

    Returns:
        Text with table rows and block boundaries represented as newlines.

    Raises:
        TypeError: If text is not a string.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")

    result = _BR_RE.sub("\n", text)
    result = _ROW_END_RE.sub("\n", result)
    result = _CELL_END_RE.sub(" ", result)
    result = _BLOCK_END_RE.sub("\n", result)
    result = _HTML_TAG_RE.sub(" ", result)
    return _collapse_horizontal_whitespace(html.unescape(result)).strip()


def normalize_unicode_whitespace(text: str) -> str:
    """Normalize invisible Unicode whitespace without removing line breaks.

    Args:
        text: Text containing OCR whitespace artifacts.

    Returns:
        Text with known invisible or non-breaking characters normalized.

    Raises:
        TypeError: If text is not a string.
    """

    normalized, _cleanup = _normalize_unicode_whitespace_with_metadata(text)
    return normalized


def _normalize_unicode_whitespace_with_metadata(text: str) -> tuple[str, list[str]]:
    """Normalize Unicode whitespace and return applied cleanup labels."""

    if not isinstance(text, str):
        raise TypeError("text must be a string")

    cleanup: list[str] = []
    normalized = text
    for needle, replacement, label in _UNICODE_REPLACEMENTS:
        if needle in normalized:
            normalized = normalized.replace(needle, replacement)
            cleanup.append(label)
    return normalized, cleanup


def _collapse_horizontal_whitespace(text: str) -> str:
    """Collapse horizontal whitespace while preserving line numbers."""

    collapsed = _HORIZONTAL_WS_RE.sub(" ", text)
    return _LINE_LEFT_WS_RE.sub("\n", collapsed)
