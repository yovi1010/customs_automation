"""Deterministic labeled HS/CN/TARIC code extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
)

_LABEL_PATTERN_TEXT = (
    r"H\.?\s*S\.?\s*(?:[-./]?\s*(?:no\.?|n[°ºo]?|number|code))?"
    r"|CN\s*(?:[-./]?\s*(?:no\.?|n[°ºo]?|number|code))?"
    r"|TARIC\s*(?:[-./]?\s*(?:no\.?|n[°ºo]?|number|code))?"
    r"|taric\s+code"
    r"|commodity\s+code"
    r"|customs\s+tariff\s+(?:no\.?|number|code)"
    r"|tariff\s+(?:no\.?|number|code)"
    r"|G\.?\s*T\.?\s*[Iİ]\.?\s*P\.?"
    r"|g[uü]mr[uü]k\s+tarife(?:\s+[iİ]statistik\s+pozisyonu)?"
)
_LABEL_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_LABEL_PATTERN_TEXT})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_INLINE_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<label>{_LABEL_PATTERN_TEXT})(?![A-Za-z0-9])\s*[:#\-]?\s*"
    r"(?P<code>\d{4}(?:[.\s/-]?\d{2}){1,3})\b",
    re.IGNORECASE,
)
_CODE_TOKEN_RE = re.compile(r"\b\d{4}(?:[.\s/-]?\d{2}){1,3}\b")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MARKDOWN_SEPARATOR_RE = re.compile(r"^\s*:?-{3,}:?\s*$")


@dataclass(frozen=True)
class LabeledTariffCodeMatch:
    """One deterministic labeled HS/CN/TARIC code match.

    Args:
        raw_code: Code text as visible in the source.
        normalized_code: Digits-only code.
        label: Label that made the code eligible.
        excerpt: Bounded source excerpt.
        line_number: One-based source line number.
        row_number: One-based table row number when applicable.
        field_path: Stable field path for provenance.
        confidence: Deterministic extraction confidence.
    """

    raw_code: str
    normalized_code: str
    label: str
    excerpt: str
    line_number: int | None = None
    row_number: int | None = None
    field_path: str = "goods.document_hs_code"
    confidence: float = 0.86


def extract_labeled_tariff_code_facts(
    text: str,
    *,
    filename: str,
    source_type: str,
    page_number: int | None = None,
) -> list[DeclarationFact]:
    """Extract labeled HS/CN/TARIC code facts from OCR or table text.

    Args:
        text: OCR, HTML-stripped, or markdown text.
        filename: Source document name for provenance.
        source_type: Source family for provenance.
        page_number: One-based source page number when the input is scoped to
            a single OCR page.

    Returns:
        Declaration facts for labeled tariff codes only.
    """

    facts: list[DeclarationFact] = []
    seen: set[tuple[str, str, int | None, int | None]] = set()
    for match in extract_labeled_tariff_codes(text):
        key = (match.normalized_code, match.label.casefold(), match.line_number, match.row_number)
        if key in seen:
            continue
        seen.add(key)
        facts.append(
            DeclarationFact(
                key=match.field_path,
                category=DeclarationFactCategory.GOODS,
                value=match.normalized_code,
                label="Document HS/CN/TARIC code",
                confidence=match.confidence,
                anchors=[
                    DeclarationSourceAnchor(
                        source_document=filename,
                        source_type=source_type,
                        field_path=match.field_path,
                        excerpt=match.excerpt,
                        page_number=page_number,
                        line_number=match.line_number,
                        row_number=match.row_number,
                        confidence=match.confidence,
                    )
                ],
                material=True,
                requires_confirmation=True,
                notes=f"Deterministically extracted from labeled tariff-code context ({match.label}).",
            )
        )
    return facts


def extract_labeled_tariff_codes(text: str) -> list[LabeledTariffCodeMatch]:
    """Return deterministic labeled tariff-code matches from text.

    Args:
        text: OCR, markdown, or HTML-stripped text.

    Returns:
        Labeled code matches with line/table provenance.
    """

    normalized_text = _strip_html_boundaries(text)
    matches: list[LabeledTariffCodeMatch] = []
    matches.extend(_inline_matches(normalized_text))
    matches.extend(_markdown_table_matches(normalized_text))
    return _dedupe_matches(matches)


def _inline_matches(text: str) -> list[LabeledTariffCodeMatch]:
    matches: list[LabeledTariffCodeMatch] = []
    lines = text.splitlines()
    for line_index, line in enumerate(lines):
        line_number = line_index + 1
        for match in _INLINE_RE.finditer(line):
            code = _normalized_code(match.group("code"))
            if code is None:
                continue
            excerpt = " ".join(
                candidate.strip()
                for candidate in lines[max(0, line_index - 1) : line_index + 2]
                if candidate.strip()
            )
            matches.append(
                LabeledTariffCodeMatch(
                    raw_code=match.group("code"),
                    normalized_code=code,
                    label=_clean_label(match.group("label")),
                    excerpt=_short_excerpt(excerpt or line),
                    line_number=line_number,
                    confidence=0.88,
                )
            )
    return matches


def _markdown_table_matches(text: str) -> list[LabeledTariffCodeMatch]:
    matches: list[LabeledTariffCodeMatch] = []
    header_cells: list[str] | None = None
    header_line_number: int | None = None
    table_row_number = 0
    lines = text.splitlines()
    for line_index, line in enumerate(lines):
        line_number = line_index + 1
        cells = _markdown_cells(line)
        if cells is None:
            header_cells = None
            header_line_number = None
            table_row_number = 0
            continue
        if all(_MARKDOWN_SEPARATOR_RE.match(cell) for cell in cells):
            continue
        table_row_number += 1
        row_excerpt = " ".join(
            candidate.strip()
            for candidate in lines[max(0, line_index - 1) : line_index + 2]
            if candidate.strip()
        )
        matches.extend(_same_row_table_matches(cells, row_excerpt or line, line_number, table_row_number))
        if any(_LABEL_RE.search(cell) for cell in cells):
            header_cells = cells
            header_line_number = line_number
            continue
        if header_cells is None:
            continue
        for index, header in enumerate(header_cells):
            label_match = _LABEL_RE.search(header)
            if label_match is None or index >= len(cells):
                continue
            code = _code_from_text(cells[index])
            if code is None:
                continue
            matches.append(
                LabeledTariffCodeMatch(
                    raw_code=cells[index],
                    normalized_code=code,
                    label=_clean_label(label_match.group(0)),
                    excerpt=_short_excerpt(f"{' | '.join(header_cells)} / {' | '.join(cells)}"),
                    line_number=header_line_number or line_number,
                    row_number=table_row_number,
                    confidence=0.9,
                )
            )
    return matches


def _same_row_table_matches(
    cells: list[str],
    line: str,
    line_number: int,
    row_number: int,
) -> list[LabeledTariffCodeMatch]:
    matches: list[LabeledTariffCodeMatch] = []
    for index, cell in enumerate(cells):
        label_match = _LABEL_RE.search(cell)
        if label_match is None:
            continue
        for neighbor_index in (index, index + 1):
            if neighbor_index >= len(cells):
                continue
            code = _code_from_text(cells[neighbor_index])
            if code is None:
                continue
            matches.append(
                LabeledTariffCodeMatch(
                    raw_code=cells[neighbor_index],
                    normalized_code=code,
                    label=_clean_label(label_match.group(0)),
                    excerpt=_short_excerpt(line),
                    line_number=line_number,
                    row_number=row_number,
                    confidence=0.9,
                )
            )
    return matches


def _markdown_cells(line: str) -> list[str] | None:
    if "|" not in line:
        return None
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    cells = [" ".join(cell.split()).strip() for cell in stripped.split("|")]
    cells = [cell for cell in cells if cell]
    return cells if len(cells) >= 2 else None


def _code_from_text(text: str) -> str | None:
    match = _CODE_TOKEN_RE.search(text)
    if match is None:
        return None
    return _normalized_code(match.group(0))


def _normalized_code(value: str) -> str | None:
    digits = re.sub(r"\D", "", value)
    if len(digits) not in {6, 8, 10}:
        return None
    return digits


def _clean_label(value: str) -> str:
    return " ".join(value.replace("\u00a0", " ").split()).strip(" :#-")


def _short_excerpt(value: str, *, max_length: int = 240) -> str:
    text = " ".join(value.split())
    return text if len(text) <= max_length else f"{text[: max_length - 1]}..."


def _strip_html_boundaries(text: str) -> str:
    value = re.sub(r"(?i)</tr\s*>", "\n", text)
    value = re.sub(r"(?i)</(?:td|th)\s*>", " | ", value)
    value = re.sub(r"(?i)<br\s*/?>", "\n", value)
    value = _HTML_TAG_RE.sub(" ", value)
    return value


def _dedupe_matches(matches: list[LabeledTariffCodeMatch]) -> list[LabeledTariffCodeMatch]:
    deduped: list[LabeledTariffCodeMatch] = []
    seen: set[tuple[str, int | None, int | None, str]] = set()
    for match in matches:
        key = (
            match.normalized_code,
            match.line_number,
            match.row_number,
            match.label.casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(match)
    return deduped
