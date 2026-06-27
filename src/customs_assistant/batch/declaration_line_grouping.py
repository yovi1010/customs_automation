"""Deterministic declaration line grouping for reviewer workflows."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence  # noqa: TC003
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple

from pydantic import BaseModel, Field

from customs_assistant.batch.declaration_classification import DeclarationClassificationWorkbench  # noqa: TC001
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine  # noqa: TC001
from customs_assistant.core.money import normalize_monetary_currency, parse_money_amount


class DeclarationLineGroupingCodeSource(StrEnum):
    """Source of the tariff code used to group declaration lines."""

    SELECTED_TARIC = "selected_taric"
    PRINTED_DOCUMENT_CODE = "printed_document_code"
    NO_CODE = "no_code"


class DeclarationLineReviewGroup(BaseModel):
    """Reviewable deterministic group of normalized declaration lines.

    Args:
        group_id: Stable identifier derived from the deterministic grouping key.
        grouping_code_source: Source of the code used for grouping.
        grouping_code: Selected TARIC or printed document code used for grouping.
        normalized_description_family: Deterministic normalized description key.
        line_ids: Stable sorted normalized line IDs in the group.
        lines: Normalized declaration lines retained as separate review rows.
        line_count: Number of normalized lines in the group.
        total_value: Sum of parseable line values when safe and single-currency.
        currency: Single currency for ``total_value`` when available.
        review_required: Whether a reviewer must inspect the group before relying on it.
        review_reasons: Reviewer-facing reasons for uncertainty or missing data.
    """

    group_id: str
    grouping_code_source: DeclarationLineGroupingCodeSource
    grouping_code: str | None = None
    normalized_description_family: str
    line_ids: list[str]
    lines: list[NormalizedDeclarationLine]
    line_count: int = Field(ge=1)
    total_value: Decimal | None = None
    currency: str | None = None
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class _GroupingKey(NamedTuple):
    code_source: DeclarationLineGroupingCodeSource
    code: str | None
    description_family: str


class _ParsedLineValue(NamedTuple):
    line_id: str
    amount: Decimal | None
    currency: str | None
    missing: bool
    unparseable: bool
    invalid_currency_text: str | None


_DESCRIPTION_STOPWORDS = {
    "a",
    "an",
    "and",
    "article",
    "batch",
    "code",
    "colour",
    "color",
    "for",
    "grade",
    "item",
    "lot",
    "model",
    "new",
    "no",
    "of",
    "or",
    "product",
    "sku",
    "size",
    "the",
    "type",
    "uncoded",
    "with",
    "without",
}
_DESCRIPTION_UNIT_TOKENS = {
    "bag",
    "bags",
    "box",
    "boxes",
    "carton",
    "cartons",
    "cm",
    "ctn",
    "ctns",
    "g",
    "kg",
    "kgs",
    "kgm",
    "m",
    "mt",
    "pack",
    "package",
    "packages",
    "pallet",
    "pallets",
    "pc",
    "pcs",
    "piece",
    "pieces",
    "roll",
    "rolls",
    "set",
    "sets",
    "t",
    "ton",
    "tons",
    "unit",
    "units",
}
_CODE_SOURCE_ORDER = {
    DeclarationLineGroupingCodeSource.SELECTED_TARIC: 0,
    DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE: 1,
    DeclarationLineGroupingCodeSource.NO_CODE: 2,
}


def group_declaration_lines_for_review(
    lines: Sequence[NormalizedDeclarationLine],
    classification_workbenches: Sequence[DeclarationClassificationWorkbench] | None = None,
) -> list[DeclarationLineReviewGroup]:
    """Return deterministic tariff-review groups for declaration lines.

    Args:
        lines: Normalized declaration lines to group without mutation.
        classification_workbenches: Optional per-line classification workbenches.
            A selected 10-digit TARIC from these workbenches takes precedence
            over document-printed codes on the normalized line.

    Returns:
        Stable, deterministically ordered review groups. Lines remain present as
        individual rows; no invoice line is merged or discarded.
    """

    workbench_by_line = _workbench_by_line_id(classification_workbenches or [])
    grouped_lines: dict[_GroupingKey, list[NormalizedDeclarationLine]] = {}
    for line in lines:
        key = _grouping_key_for_line(line, workbench_by_line.get(line.line_id))
        grouped_lines.setdefault(key, []).append(line)

    groups = [
        _review_group_from_lines(key, grouped)
        for key, grouped in grouped_lines.items()
    ]
    return sorted(groups, key=_group_sort_key)


def _workbench_by_line_id(
    workbenches: Sequence[DeclarationClassificationWorkbench],
) -> dict[str, DeclarationClassificationWorkbench]:
    by_line: dict[str, DeclarationClassificationWorkbench] = {}
    for workbench in workbenches:
        by_line.setdefault(workbench.line_id, workbench)
    return by_line


def _grouping_key_for_line(
    line: NormalizedDeclarationLine,
    workbench: DeclarationClassificationWorkbench | None,
) -> _GroupingKey:
    selected_taric = _selected_taric_code(workbench)
    if selected_taric is not None:
        return _GroupingKey(
            DeclarationLineGroupingCodeSource.SELECTED_TARIC,
            selected_taric,
            _normalized_description_family(line.description),
        )

    printed_code = _printed_document_code(line)
    if printed_code is not None:
        return _GroupingKey(
            DeclarationLineGroupingCodeSource.PRINTED_DOCUMENT_CODE,
            printed_code,
            _normalized_description_family(line.description),
        )

    return _GroupingKey(
        DeclarationLineGroupingCodeSource.NO_CODE,
        None,
        _normalized_description_family(line.description),
    )


def _selected_taric_code(workbench: DeclarationClassificationWorkbench | None) -> str | None:
    if workbench is None:
        return None

    decision_code = _digits(workbench.decision.selected_taric_code or "")
    if len(decision_code) == 10:
        return decision_code

    for candidate in workbench.candidates:
        candidate_code = _digits(candidate.taric_code)
        if candidate.selected and len(candidate_code) == 10:
            return candidate_code
    return None


def _printed_document_code(line: NormalizedDeclarationLine) -> str | None:
    code = _digits(line.hs_code or "")
    return code or None


def _review_group_from_lines(
    key: _GroupingKey,
    lines: list[NormalizedDeclarationLine],
) -> DeclarationLineReviewGroup:
    sorted_lines = sorted(lines, key=_line_sort_key)
    line_ids = [line.line_id for line in sorted_lines]
    currency, total_value, value_reasons = _value_summary(sorted_lines)
    review_reasons = _review_reasons_for_key(key)
    review_reasons.extend(value_reasons)
    review_reasons = _dedupe_strings(review_reasons)
    return DeclarationLineReviewGroup(
        group_id=_stable_group_id(key),
        grouping_code_source=key.code_source,
        grouping_code=key.code,
        normalized_description_family=key.description_family,
        line_ids=line_ids,
        lines=sorted_lines,
        line_count=len(sorted_lines),
        total_value=total_value,
        currency=currency,
        review_required=bool(review_reasons),
        review_reasons=review_reasons,
    )


def _review_reasons_for_key(key: _GroupingKey) -> list[str]:
    if key.code_source is not DeclarationLineGroupingCodeSource.NO_CODE:
        return []
    return [
        "No selected TARIC or printed document code is available; reviewer must assign or confirm a code.",
    ]


def _value_summary(
    lines: list[NormalizedDeclarationLine],
) -> tuple[str | None, Decimal | None, list[str]]:
    parsed_values = [_parse_line_value(line) for line in lines]
    reasons: list[str] = []
    missing_line_ids = [value.line_id for value in parsed_values if value.missing]
    unparseable_line_ids = [value.line_id for value in parsed_values if value.unparseable]
    invalid_currency_details = [
        f"{value.line_id} ({value.invalid_currency_text})"
        for value in parsed_values
        if value.invalid_currency_text
    ]
    parsed_amounts = [value for value in parsed_values if value.amount is not None]
    missing_currency_line_ids = [
        value.line_id
        for value in parsed_amounts
        if value.currency is None and value.invalid_currency_text is None
    ]

    if missing_line_ids:
        reasons.append(
            "Line values are missing for "
            f"{', '.join(missing_line_ids)}; group total is not calculated."
        )
    if unparseable_line_ids:
        reasons.append(
            "Line values could not be parsed for "
            f"{', '.join(unparseable_line_ids)}; group total is not calculated."
        )
    if invalid_currency_details:
        reasons.append(
            "Line currencies are invalid or ambiguous for "
            f"{', '.join(invalid_currency_details)}; group total is not calculated."
        )
    if missing_currency_line_ids:
        reasons.append(
            "Line currencies are missing or ambiguous for "
            f"{', '.join(missing_currency_line_ids)}; group total is not calculated."
        )
    if reasons or not parsed_amounts:
        return None, None, reasons

    currencies = sorted({value.currency for value in parsed_amounts if value.currency is not None})
    if len(currencies) != 1:
        if currencies:
            reason = f"Mixed line currencies ({', '.join(currencies)}); group total is not calculated."
        else:
            reason = "Line currencies are missing or ambiguous; group total is not calculated."
        return None, None, [*reasons, reason]

    total = sum((value.amount for value in parsed_amounts if value.amount is not None), Decimal("0"))
    return currencies[0], total, reasons


def _parse_line_value(line: NormalizedDeclarationLine) -> _ParsedLineValue:
    raw_value = (line.value or "").strip()
    raw_currency_text = (line.currency or "").strip().upper()
    line_currency = _line_currency(line)
    if not raw_value:
        return _ParsedLineValue(
            line_id=line.line_id,
            amount=None,
            currency=line_currency,
            missing=True,
            unparseable=False,
            invalid_currency_text=_invalid_currency_text(raw_currency_text, line_currency),
        )

    parsed = parse_money_amount(raw_value, default_currency=line_currency)
    if parsed is None:
        return _ParsedLineValue(
            line_id=line.line_id,
            amount=None,
            currency=line_currency,
            missing=False,
            unparseable=True,
            invalid_currency_text=_invalid_currency_text(raw_currency_text, line_currency),
        )

    parsed_currency = parsed.currency or line_currency
    return _ParsedLineValue(
        line_id=line.line_id,
        amount=parsed.amount,
        currency=parsed_currency,
        missing=False,
        unparseable=False,
        invalid_currency_text=_invalid_currency_text(raw_currency_text, parsed_currency),
    )


def _line_currency(line: NormalizedDeclarationLine) -> str | None:
    return normalize_monetary_currency(line.currency)


def _invalid_currency_text(raw_currency_text: str, resolved_currency: str | None) -> str | None:
    if raw_currency_text and resolved_currency is None:
        return raw_currency_text
    return None


def _normalized_description_family(description: str) -> str:
    folded = (
        unicodedata.normalize("NFKD", description)
        .encode("ascii", "ignore")
        .decode("ascii")
        .casefold()
    )
    tokens: list[str] = []
    for token in re.findall(r"[a-z0-9]+", folded):
        if len(token) < 2:
            continue
        if any(character.isdigit() for character in token):
            continue
        if token in _DESCRIPTION_STOPWORDS or token in _DESCRIPTION_UNIT_TOKENS:
            continue
        if token not in tokens:
            tokens.append(token)
    return " ".join(tokens) or "unknown-description"


def _stable_group_id(key: _GroupingKey) -> str:
    seed = f"v1|{key.code_source.value}|{key.code or ''}|{key.description_family}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"dlrg-{digest}"


def _group_sort_key(group: DeclarationLineReviewGroup) -> tuple[int, str, str, str]:
    return (
        _CODE_SOURCE_ORDER[group.grouping_code_source],
        group.grouping_code or "",
        group.normalized_description_family,
        group.group_id,
    )


def _line_sort_key(line: NormalizedDeclarationLine) -> tuple[str, str]:
    return (line.line_id, line.source_line_id)


def _dedupe_strings(values: list[str]) -> list[str]:
    deduped: list[str] = []
    for value in values:
        if value and value not in deduped:
            deduped.append(value)
    return deduped


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
