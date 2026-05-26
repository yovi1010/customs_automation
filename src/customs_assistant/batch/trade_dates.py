"""Trade document date parsing helpers for batch ingestion."""

from __future__ import annotations

import re
from datetime import date
from enum import StrEnum

from pydantic import BaseModel, Field


class TradeDocumentDateStatus(StrEnum):
    """Outcome status for trade document date parsing."""

    PARSED = "parsed"
    AMBIGUOUS = "ambiguous"
    MISSING = "missing"
    INVALID = "invalid"


class TradeDocumentDateParseResult(BaseModel):
    """Structured result for invoice or shipment date extraction.

    Args:
        raw_text: Original date token extracted from the document.
        parsed_date: Parsed date when a syntactically valid candidate exists.
        status: Parse outcome status.
        requires_confirmation: Whether a reviewer must confirm before use.
        missing_information: Reviewer-facing missing or ambiguity messages.
        confidence: Parser confidence from 0.0 to 1.0.
        ambiguity_reason: Explanation for ambiguous formats.
    """

    raw_text: str | None = None
    parsed_date: date | None = None
    status: TradeDocumentDateStatus = TradeDocumentDateStatus.MISSING
    requires_confirmation: bool = False
    missing_information: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    ambiguity_reason: str | None = None

    @property
    def is_reliable(self) -> bool:
        """Return whether the date can be used without human confirmation.

        Returns:
            True when a date parsed cleanly and is not ambiguous.
        """

        return (
            self.status == TradeDocumentDateStatus.PARSED
            and self.parsed_date is not None
            and not self.requires_confirmation
        )


_MONTH_NAMES = {
    "jan": 1,
    "january": 1,
    "ян": 1,
    "яну": 1,
    "януари": 1,
    "feb": 2,
    "february": 2,
    "фев": 2,
    "февруари": 2,
    "mar": 3,
    "march": 3,
    "март": 3,
    "apr": 4,
    "april": 4,
    "апр": 4,
    "април": 4,
    "may": 5,
    "май": 5,
    "jun": 6,
    "june": 6,
    "юни": 6,
    "jul": 7,
    "july": 7,
    "юли": 7,
    "aug": 8,
    "august": 8,
    "авг": 8,
    "август": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "сеп": 9,
    "септ": 9,
    "септември": 9,
    "oct": 10,
    "october": 10,
    "окт": 10,
    "октомври": 10,
    "nov": 11,
    "november": 11,
    "ное": 11,
    "ноември": 11,
    "dec": 12,
    "december": 12,
    "дек": 12,
    "декември": 12,
}
_MONTH_PATTERN = "|".join(
    re.escape(month) for month in sorted(_MONTH_NAMES, key=len, reverse=True)
)
_ISO_RE = re.compile(r"(?<!\d)(?P<date>\d{4}-\d{1,2}-\d{1,2})(?!\d)")
_NUMERIC_RE = re.compile(
    r"(?<!\d)(?P<date>\d{1,2}(?P<sep>[./-])\d{1,2}(?P=sep)\d{2,4})(?!\d)"
)
_DAY_MONTH_NAME_RE = re.compile(
    rf"(?<!\w)(?P<day>\d{{1,2}})\s+(?P<month>{_MONTH_PATTERN})\.?,?\s+(?P<year>\d{{4}})(?!\w)",
    re.IGNORECASE,
)
_MONTH_NAME_DAY_RE = re.compile(
    rf"(?<!\w)(?P<month>{_MONTH_PATTERN})\.?\s+(?P<day>\d{{1,2}}),?\s+(?P<year>\d{{4}})(?!\w)",
    re.IGNORECASE,
)
_INVOICE_DATE_MARKERS = (
    "invoice date",
    "date of invoice",
    "rechnung datum",
    "rechnungsdatum",
    "дата на фактура",
    "фактура дата",
)


def parse_trade_document_date(
    text: str,
    locale_hint: str | None = None,
) -> TradeDocumentDateParseResult:
    """Parse a date found in trade document text.

    Args:
        text: Raw date string or OCR text containing a date.
        locale_hint: Optional locale hint. European day-first parsing is used by
            default and currently for all locale hints.

    Returns:
        Structured parse result containing raw and parsed values separately.

    Raises:
        TypeError: If text is not a string.
    """

    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if not text.strip():
        return _missing_result()

    candidates = _date_candidates(text)
    if not candidates:
        return _missing_result()

    _ = locale_hint
    invalid_raw: str | None = None
    for candidate in sorted(candidates, key=lambda item: (-item.score, item.index)):
        result = _parse_candidate(candidate)
        if result.status != TradeDocumentDateStatus.INVALID:
            return result
        invalid_raw = result.raw_text

    return TradeDocumentDateParseResult(
        raw_text=invalid_raw,
        status=TradeDocumentDateStatus.INVALID,
        requires_confirmation=True,
        missing_information=[
            f"Invoice date '{invalid_raw}' could not be parsed reliably."
            if invalid_raw
            else "Invoice date could not be parsed reliably."
        ],
        confidence=0.0,
    )


class _DateCandidate(BaseModel):
    """Internal scored date candidate."""

    raw_text: str
    kind: str
    index: int
    score: int
    separator: str | None = None
    day: int | None = None
    month: int | None = None
    year: int | None = None


def _date_candidates(text: str) -> list[_DateCandidate]:
    """Return scored date candidates found in OCR text."""

    candidates: list[_DateCandidate] = []
    patterns = (
        ("iso", _ISO_RE),
        ("numeric", _NUMERIC_RE),
        ("day_month_name", _DAY_MONTH_NAME_RE),
        ("month_name_day", _MONTH_NAME_DAY_RE),
    )
    for kind, pattern in patterns:
        for match in pattern.finditer(text):
            candidates.append(
                _DateCandidate(
                    raw_text=match.group(0),
                    kind=kind,
                    index=match.start(),
                    score=_candidate_score(text, match.start(), match.end()),
                    separator=match.groupdict().get("sep"),
                    day=_safe_int(match.groupdict().get("day")),
                    month=_month_number(match.groupdict().get("month")),
                    year=_safe_int(match.groupdict().get("year")),
                )
            )
    return candidates


def _candidate_score(text: str, start: int, end: int) -> int:
    """Score a candidate by nearby invoice-date labels."""

    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end].casefold()
    if any(marker in line for marker in _INVOICE_DATE_MARKERS):
        return 3
    if "invoice" in line or "фактура" in line:
        return 2
    if "date" in line or "дата" in line:
        return 1
    return 0


def _parse_candidate(candidate: _DateCandidate) -> TradeDocumentDateParseResult:
    """Parse one scored date candidate."""

    if candidate.kind == "iso":
        year_text, month_text, day_text = candidate.raw_text.split("-")
        return _build_result(
            raw_text=candidate.raw_text,
            year=int(year_text),
            month=int(month_text),
            day=int(day_text),
            ambiguous=False,
        )
    if candidate.kind == "numeric":
        day_text, month_text, year_text = re.split(r"[./-]", candidate.raw_text)
        year = _expand_year(int(year_text))
        day = int(day_text)
        month = int(month_text)
        ambiguous = (
            candidate.separator == "/"
            and 1 <= day <= 12
            and 1 <= month <= 12
            and day != month
        )
        return _build_result(
            raw_text=candidate.raw_text,
            year=year,
            month=month,
            day=day,
            ambiguous=ambiguous,
        )
    if candidate.kind in {"day_month_name", "month_name_day"}:
        if candidate.day is None or candidate.month is None or candidate.year is None:
            return _invalid_result(candidate.raw_text)
        return _build_result(
            raw_text=candidate.raw_text,
            year=candidate.year,
            month=candidate.month,
            day=candidate.day,
            ambiguous=False,
        )
    return _invalid_result(candidate.raw_text)


def _build_result(
    *,
    raw_text: str,
    year: int,
    month: int,
    day: int,
    ambiguous: bool,
) -> TradeDocumentDateParseResult:
    """Build a structured result from numeric date parts."""

    try:
        parsed = date(year, month, day)
    except ValueError:
        return _invalid_result(raw_text)
    if ambiguous:
        alternate = date(year, day, month)
        reason = (
            f"Slash date '{raw_text}' can mean {parsed.isoformat()} with EU "
            f"day/month order or {alternate.isoformat()} with month/day order."
        )
        return TradeDocumentDateParseResult(
            raw_text=raw_text,
            parsed_date=parsed,
            status=TradeDocumentDateStatus.AMBIGUOUS,
            requires_confirmation=True,
            missing_information=[f"Confirm invoice date: {reason}"],
            confidence=0.55,
            ambiguity_reason=reason,
        )
    return TradeDocumentDateParseResult(
        raw_text=raw_text,
        parsed_date=parsed,
        status=TradeDocumentDateStatus.PARSED,
        confidence=0.95,
    )


def _invalid_result(raw_text: str) -> TradeDocumentDateParseResult:
    """Return an invalid-date parse result."""

    return TradeDocumentDateParseResult(
        raw_text=raw_text,
        status=TradeDocumentDateStatus.INVALID,
        requires_confirmation=True,
        missing_information=[f"Invoice date '{raw_text}' could not be parsed reliably."],
        confidence=0.0,
    )


def _missing_result() -> TradeDocumentDateParseResult:
    """Return a missing-date parse result."""

    return TradeDocumentDateParseResult(
        status=TradeDocumentDateStatus.MISSING,
        requires_confirmation=True,
        missing_information=["Invoice date is missing and must be supplied before valuation."],
        confidence=0.0,
    )


def _safe_int(value: str | None) -> int | None:
    """Convert a regex value to int when present."""

    return int(value) if value is not None else None


def _month_number(value: str | None) -> int | None:
    """Return a month number for English or Bulgarian month names."""

    if value is None:
        return None
    cleaned = value.strip(" .").casefold()
    return _MONTH_NAMES.get(cleaned)


def _expand_year(value: int) -> int:
    """Expand a two-digit year into a trade-document year."""

    if value < 100:
        return 2000 + value
    return value
