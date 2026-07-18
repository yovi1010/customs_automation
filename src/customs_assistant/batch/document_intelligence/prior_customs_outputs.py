"""Deterministic extraction and comparison of prepared customs outputs."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    CustomsOutputVariance,
    DocumentType,
    PriorCustomsOutputComparison,
    PriorCustomsOutputField,
    PriorCustomsOutputValue,
)
from customs_assistant.core.models import EvidenceProvenance

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_PRIOR_OUTPUT_TYPES = {
    DocumentType.CUSTOMS_DECLARATION,
    DocumentType.TEMPORARY_STORAGE_DECLARATION,
    DocumentType.TARIFF_NOTICE,
    DocumentType.PRIOR_CUSTOMS_CALCULATION,
}
_PRIOR_CLASSIFICATION_SOURCE_TYPES = _PRIOR_OUTPUT_TYPES | {
    DocumentType.TRANSIT_DECLARATION,
    DocumentType.TRANSIT_ITEM_LIST,
}
_AMOUNT = r"\d+(?:[\s,.]\d+)*"
_CURRENCY = r"[A-Z]{3}"
_FIELD_LABELS: dict[PriorCustomsOutputField, str] = {
    PriorCustomsOutputField.COMMODITY_CODE: "Commodity code",
    PriorCustomsOutputField.DECLARATION_DATE: "Declaration date",
    PriorCustomsOutputField.DUTY_RATE: "Duty rate",
    PriorCustomsOutputField.DUTY_AMOUNT: "Duty amount",
    PriorCustomsOutputField.TAX_RATE: "Tax rate",
    PriorCustomsOutputField.TAX_BASE: "Tax base",
    PriorCustomsOutputField.TAX_AMOUNT: "Tax amount",
}


def is_prior_customs_output_type(document_type: DocumentType) -> bool:
    """Return whether a document is a prepared customs-result source."""

    return document_type in _PRIOR_OUTPUT_TYPES


def is_prior_customs_classification_source_type(document_type: DocumentType) -> bool:
    """Return whether a document may supply review-only prior code evidence."""

    return document_type in _PRIOR_CLASSIFICATION_SOURCE_TYPES


def extract_prior_customs_output(
    text: str,
    *,
    filename: str,
    document_type: DocumentType,
    source_type: str = "ocr",
    page_numbers: Sequence[int] = (),
    segment_id: str = "",
) -> PriorCustomsOutputComparison | None:
    """Extract labeled prior-result values without promoting declaration facts.

    Args:
        text: OCR or reviewer-verified prepared-result text.
        filename: Source document shown in audit provenance.
        document_type: Confirmed or detected customs-output document type.
        source_type: OCR/source label used by provenance.
        page_numbers: Optional real page numbers corresponding to form-feed pages.
        segment_id: Optional stable page-segment identifier.

    Returns:
        Comparison-only object when a supported prior-result field is found.
    """

    if not is_prior_customs_classification_source_type(document_type):
        return None

    fields: list[PriorCustomsOutputValue] = []
    seen: set[PriorCustomsOutputField] = set()
    seen_codes: set[str] = set()
    pages = re.split(r"\f", text or "")
    for page_index, page_text in enumerate(pages):
        page_number = page_numbers[page_index] if page_index < len(page_numbers) else page_index + 1
        for line_number, raw_line in enumerate(page_text.splitlines(), start=1):
            line = " ".join(raw_line.split())
            if not line:
                continue
            for value in _values_from_line(
                line,
                filename=filename,
                document_type=document_type,
                source_type=source_type,
                page_number=page_number,
                line_number=line_number,
                segment_id=segment_id,
            ):
                if value.field_key is PriorCustomsOutputField.COMMODITY_CODE:
                    if value.normalized_value in seen_codes:
                        continue
                    seen_codes.add(value.normalized_value)
                elif value.field_key in seen:
                    continue
                fields.append(value)
                seen.add(value.field_key)

    if not seen_codes:
        fallback_code = re.search(
            r"\b(?:(?:commodity|taric|goods)\s*(?:code|number|no\.?|nr\.?)"
            r"|cn(?:\s*code)?|hs(?:\s*(?:code|no\.?|nr\.?))?)\b"
            r"[\s\S]{0,240}?\b(\d{6,12})\b",
            text,
            flags=re.IGNORECASE,
        )
        if fallback_code is not None and len(fallback_code.group(1)) in {6, 8, 9, 10, 12}:
            prefix = text[: fallback_code.start(1)]
            page_index = prefix.count("\f")
            page_number = page_numbers[page_index] if page_index < len(page_numbers) else page_index + 1
            page_prefix = prefix.rsplit("\f", maxsplit=1)[-1]
            line_number = page_prefix.count("\n") + 1
            line_start = max(
                text.rfind("\n", 0, fallback_code.start(1)),
                text.rfind("\f", 0, fallback_code.start(1)),
            ) + 1
            line_end_candidates = [
                index
                for index in (
                    text.find("\n", fallback_code.end(1)),
                    text.find("\f", fallback_code.end(1)),
                )
                if index >= 0
            ]
            line_end = min(line_end_candidates) if line_end_candidates else len(text)
            source_line = text[line_start:line_end]
            fields.insert(
                0,
                _value(
                    PriorCustomsOutputField.COMMODITY_CODE,
                    raw_value=fallback_code.group(1),
                    normalized_value=fallback_code.group(1),
                    line=" ".join(source_line.split()),
                    filename=filename,
                    source_type=source_type,
                    page_number=page_number,
                    line_number=line_number,
                    segment_id=segment_id,
                ),
            )

    if not fields:
        return None
    return PriorCustomsOutputComparison(
        source_document=filename,
        source_document_type=document_type,
        fields=fields,
    )


def build_customs_output_variances(
    comparisons: Sequence[PriorCustomsOutputComparison],
    *,
    source_values: Mapping[PriorCustomsOutputField | str, object] | None = None,
    system_values: Mapping[PriorCustomsOutputField | str, object] | None = None,
) -> list[CustomsOutputVariance]:
    """Build stable three-way variances without selecting a prior result.

    Args:
        comparisons: Comparison-only prepared customs outputs.
        source_values: Values supported by current primary documents.
        system_values: Values calculated or selected by the current workflow.

    Returns:
        One stable variance row per prior field present in the packet.
    """

    source = _normalize_mapping(source_values or {})
    system = _normalize_mapping(system_values or {})
    prior_by_field: dict[PriorCustomsOutputField, PriorCustomsOutputValue] = {}
    for comparison in comparisons:
        for field in comparison.fields:
            prior_by_field.setdefault(field.field_key, field)

    variances: list[CustomsOutputVariance] = []
    for field_key in PriorCustomsOutputField:
        prior = prior_by_field.get(field_key)
        if prior is None:
            continue
        source_value = _display_external_value(source.get(field_key), missing="not provided")
        system_value = _display_external_value(system.get(field_key), missing="not checked")
        prior_value = _display_prior_value(prior)
        values = [
            value
            for value in (source_value, prior_value, system_value)
            if value not in {"not provided", "not checked"}
        ]
        status: str
        if len(values) < 3:
            status = "incomplete"
        elif len({_comparison_token(value) for value in values}) == 1:
            status = "match"
        else:
            status = "different"
        variances.append(
            CustomsOutputVariance(
                field_key=field_key,
                label=_FIELD_LABELS[field_key],
                source_value=source_value,
                prior_value=prior_value,
                system_value=system_value,
                status=status,
                selected_value_source="none",
                prior_selectable=False,
                prior_provenance=list(prior.provenance),
            )
        )
    return variances


def _values_from_line(
    line: str,
    *,
    filename: str,
    document_type: DocumentType,
    source_type: str,
    page_number: int,
    line_number: int,
    segment_id: str,
) -> list[PriorCustomsOutputValue]:
    """Return supported labeled values found on one bounded source line."""

    del document_type  # The comparison object retains the source type.
    values: list[PriorCustomsOutputValue] = []

    code_matches = re.finditer(
        r"\b(?:(?:commodity|taric|goods)\s*(?:code|number|no\.?|nr\.?)"
        r"|cn(?:\s*code)?|hs(?:\s*(?:code|no\.?|nr\.?))?)"
        r"\s*[:#-]?\s*(\d(?:[\s.]?\d){5,11})\b",
        line,
        flags=re.IGNORECASE,
    )
    for code in code_matches:
        normalized = re.sub(r"\D", "", code.group(1))
        if len(normalized) in {6, 8, 9, 10, 12}:
            values.append(
                _value(
                    PriorCustomsOutputField.COMMODITY_CODE,
                    raw_value=code.group(1),
                    normalized_value=normalized,
                    line=line,
                    filename=filename,
                    source_type=source_type,
                    page_number=page_number,
                    line_number=line_number,
                    segment_id=segment_id,
                )
            )

    date_match = re.search(
        r"\b(?:declaration|customs)\s+date\s*[:#-]?\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}[./-]\d{1,2}[./-]\d{1,2})\b",
        line,
        flags=re.IGNORECASE,
    )
    if date_match is not None:
        normalized_date = _normalize_date(date_match.group(1))
        if normalized_date is not None:
            values.append(
                _value(
                    PriorCustomsOutputField.DECLARATION_DATE,
                    raw_value=date_match.group(1),
                    normalized_value=normalized_date,
                    line=line,
                    filename=filename,
                    source_type=source_type,
                    page_number=page_number,
                    line_number=line_number,
                    segment_id=segment_id,
                )
            )

    for field_key, pattern in (
        (
            PriorCustomsOutputField.DUTY_RATE,
            r"\b(?:customs\s+)?duty\s+rate\s*[:=-]?\s*(\d+(?:[.,]\d+)?)\s*%",
        ),
        (
            PriorCustomsOutputField.TAX_RATE,
            r"\b(?:vat|tax)\s+rate\s*[:=-]?\s*(\d+(?:[.,]\d+)?)\s*%",
        ),
    ):
        match = re.search(pattern, line, flags=re.IGNORECASE)
        if match is None:
            continue
        rate = _decimal_from_text(match.group(1))
        if rate is None:
            continue
        values.append(
            _value(
                field_key,
                raw_value=f"{match.group(1)}%",
                normalized_value=f"{rate}%",
                rate_percent=rate,
                line=line,
                filename=filename,
                source_type=source_type,
                page_number=page_number,
                line_number=line_number,
                segment_id=segment_id,
            )
        )

    for field_key, label_pattern in (
        (
            PriorCustomsOutputField.DUTY_AMOUNT,
            r"(?:customs\s+)?dut(?:y|ies)(?:\s+(?:amount|paid|due))?",
        ),
        (PriorCustomsOutputField.TAX_BASE, r"(?:tax|vat)\s+(?:base|basis|taxable\s+amount)"),
        (PriorCustomsOutputField.TAX_AMOUNT, r"(?:vat|tax)\s+amount"),
    ):
        match = re.search(
            rf"\b{label_pattern}\b\s*[:=-]?\s*(?:(?P<before>{_CURRENCY})\s*)?"
            rf"(?P<amount>{_AMOUNT})(?:\s*(?P<after>{_CURRENCY}))?\b",
            line,
            flags=re.IGNORECASE,
        )
        if match is None:
            continue
        amount = _decimal_from_text(match.group("amount"))
        if amount is None:
            continue
        currency = (match.group("before") or match.group("after") or "").upper() or None
        values.append(
            _value(
                field_key,
                raw_value=match.group(0).split(":", maxsplit=1)[-1].strip(),
                normalized_value=f"{amount} {currency}".strip(),
                numeric_value=amount,
                currency=currency,
                line=line,
                filename=filename,
                source_type=source_type,
                page_number=page_number,
                line_number=line_number,
                segment_id=segment_id,
            )
        )
    return values


def _value(
    field_key: PriorCustomsOutputField,
    *,
    raw_value: str,
    normalized_value: str,
    line: str,
    filename: str,
    source_type: str,
    page_number: int,
    line_number: int,
    segment_id: str,
    numeric_value: Decimal | None = None,
    currency: str | None = None,
    rate_percent: Decimal | None = None,
) -> PriorCustomsOutputValue:
    """Build one prior value with a bounded deterministic source anchor."""

    return PriorCustomsOutputValue(
        field_key=field_key,
        raw_value=raw_value,
        normalized_value=normalized_value,
        numeric_value=numeric_value,
        currency=currency,
        rate_percent=rate_percent,
        provenance=[
            EvidenceProvenance(
                source_document=filename,
                source_type=source_type,
                field_path=f"prior_customs_output.{field_key.value}",
                excerpt=line[:240],
                page_number=page_number,
                line_number=line_number,
                source_segment_id=segment_id,
                source_region=f"line:{line_number}",
                confidence=0.95,
            )
        ],
    )


def _normalize_date(value: str) -> str | None:
    """Return an ISO date for supported unambiguous declaration-date shapes."""

    for pattern in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y.%m.%d", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _decimal_from_text(value: str) -> Decimal | None:
    """Parse a locale-shaped decimal without interpreting identifiers or rates."""

    token = re.sub(r"\s+", "", value.strip())
    if not token or not re.fullmatch(r"\d[\d,.]*", token):
        return None
    if "," in token and "." in token:
        decimal_separator = "," if token.rfind(",") > token.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        token = token.replace(thousands_separator, "").replace(decimal_separator, ".")
    elif "," in token or "." in token:
        separator = "," if "," in token else "."
        parts = token.split(separator)
        if len(parts) == 2 and len(parts[1]) in {1, 2}:
            token = f"{parts[0]}.{parts[1]}"
        else:
            token = "".join(parts)
    try:
        return Decimal(token)
    except InvalidOperation:
        return None


def _normalize_mapping(
    values: Mapping[PriorCustomsOutputField | str, object],
) -> dict[PriorCustomsOutputField, object]:
    """Normalize string/enum mapping keys and ignore unsupported fields."""

    normalized: dict[PriorCustomsOutputField, object] = {}
    for key, value in values.items():
        try:
            field_key = key if isinstance(key, PriorCustomsOutputField) else PriorCustomsOutputField(str(key))
        except ValueError:
            continue
        normalized[field_key] = value
    return normalized


def _display_prior_value(value: PriorCustomsOutputValue) -> str:
    """Return an unambiguous reviewer display for one prior value."""

    if value.rate_percent is not None:
        return f"{value.rate_percent}%"
    if value.numeric_value is not None:
        return f"{value.numeric_value} {value.currency or ''}".strip()
    return value.normalized_value


def _display_external_value(value: object | None, *, missing: str) -> str:
    """Return a stable scalar display without guessing semantic units."""

    if value is None or str(value).strip() == "":
        return missing
    return str(value).strip()


def _comparison_token(value: str) -> str:
    """Normalize whitespace/case only; never coerce one semantic type into another."""

    return " ".join(value.casefold().split())


__all__ = [
    "build_customs_output_variances",
    "extract_prior_customs_output",
    "is_prior_customs_classification_source_type",
    "is_prior_customs_output_type",
]
