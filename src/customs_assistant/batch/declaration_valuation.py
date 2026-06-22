"""Batch adapters for declaration valuation worksheets."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine  # noqa: TC001
from customs_assistant.batch.document_intelligence.models import (  # noqa: TC001
    DeclarationFact,
    DeclarationGoodsLine,
    DocumentBundle,
)
from customs_assistant.batch.trade_dates import parse_trade_document_date
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineInput,
    DeclarationValuationProvider,
    DeclarationValuationReviewerOverride,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheet,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)


def declaration_valuation_shipment_input_from_bundle(
    bundle: DocumentBundle,
    *,
    fallback_shipment_id: str,
) -> DeclarationValuationShipmentInput:
    """Build shipment-level valuation input from declaration document facts.

    Args:
        bundle: Validated document bundle with declaration facts.
        fallback_shipment_id: Shipment identifier to use when the bundle has no ID.

    Returns:
        Shipment-level valuation input for declaration worksheet building.

    Raises:
        ValueError: If the bundle does not contain a parseable invoice date.
    """

    facts = bundle.declaration_facts
    invoice_date = _invoice_date_from_fact(facts.invoice.invoice_date)
    if invoice_date is None:
        raise ValueError("bundle declaration facts require a parseable invoice date")

    incoterm_text = _fact_text(facts.incoterms.incoterm)
    return DeclarationValuationShipmentInput(
        shipment_id=bundle.bundle_id or fallback_shipment_id,
        invoice_date=invoice_date,
        currency=(
            _fact_text(facts.currencies.transaction_currency)
            or _first_line_currency(facts.goods.lines)
            or ""
        ),
        incoterm=_incoterm_code(incoterm_text),
        incoterm_named_place=(
            _fact_text(facts.incoterms.named_place)
            or _incoterm_named_place_from_text(incoterm_text)
        ),
        notes=_valuation_notes_from_bundle(bundle),
    )


def declaration_valuation_input_from_lines(
    lines: list[NormalizedDeclarationLine],
    shipment: DeclarationValuationShipmentInput,
    *,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    duty_treatment_country: str | None = None,
) -> DeclarationValuationWorksheetInput:
    """Build a valuation worksheet input from normalized declaration lines.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        shipment: Shipment-level valuation facts.
        reviewer_overrides: Optional reviewer overrides to apply during valuation.
        duty_treatment_country: Optional duty treatment country/area applied
            to each line when supported by shipment-level evidence.

    Returns:
        Declaration valuation worksheet input.
    """

    return DeclarationValuationWorksheetInput(
        shipment=shipment,
        lines=[
            _line_input_from_normalized(
                line,
                duty_treatment_country=duty_treatment_country,
            )
            for line in lines
        ],
        reviewer_overrides=reviewer_overrides or [],
    )


async def value_declaration_lines(
    lines: list[NormalizedDeclarationLine],
    shipment: DeclarationValuationShipmentInput,
    *,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    orchestrator: DeclarationValuationProvider | None = None,
    duty_treatment_country: str | None = None,
) -> DeclarationValuationWorksheet:
    """Value normalized declaration lines and return a shipment worksheet.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        shipment: Shipment-level valuation facts.
        reviewer_overrides: Optional reviewer overrides.
        orchestrator: Optional valuation provider for tests or custom wiring.
        duty_treatment_country: Optional duty treatment country/area applied
            to each line when supported by shipment-level evidence.

    Returns:
        Shipment valuation worksheet with line-level cascade and duty details.
    """

    worksheet_input = declaration_valuation_input_from_lines(
        lines,
        shipment,
        reviewer_overrides=reviewer_overrides,
        duty_treatment_country=duty_treatment_country,
    )
    return await build_declaration_valuation_worksheet(
        worksheet_input,
        orchestrator=orchestrator,
    )


def _invoice_date_from_fact(fact: DeclarationFact | None) -> date | None:
    value = getattr(fact, "value", None)
    if isinstance(value, date):
        return value
    if isinstance(value, dict):
        parsed = value.get("parsed_date")
        if parsed:
            try:
                return date.fromisoformat(str(parsed))
            except ValueError:
                return None
        value = value.get("raw_date") or value.get("raw_value")
    if value is None:
        return None
    parsed_date = parse_trade_document_date(str(value))
    return parsed_date.parsed_date if parsed_date.is_reliable else None


def _fact_text(fact: DeclarationFact | None) -> str | None:
    value = getattr(fact, "value", None)
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("raw_value") or value.get("raw_date") or value.get("parsed_date") or value
    text = str(value).strip()
    return text or None


def _first_line_currency(lines: list[DeclarationGoodsLine]) -> str | None:
    for line in lines:
        currency = _fact_text(line.currency)
        if currency:
            return currency
    return None


def _incoterm_code(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().split()[0].upper()
    return token[:3] if len(token) >= 3 else token


def _incoterm_named_place_from_text(value: str | None) -> str | None:
    if not value:
        return None
    parts = value.strip().split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else None


def _valuation_notes_from_bundle(bundle: DocumentBundle) -> list[str]:
    facts = bundle.declaration_facts
    notes: list[str] = []
    for conflict in [*bundle.conflicts, *facts.conflicts]:
        note = conflict.explanation.strip() if conflict.explanation else ""
        if not note:
            values = ", ".join(value for value in conflict.values if value)
            note = f"Conflict for {conflict.field_key}" + (f": {values}" if values else ".")
        if note:
            notes.append(note)
    for warning in facts.missing_source_warnings:
        note = warning.message.strip() or f"Missing source evidence for {warning.field_key}."
        if note:
            notes.append(note)
    for missing in bundle.missing_information:
        note = str(missing).strip()
        if note:
            notes.append(f"Missing document information: {note}.")
    return list(dict.fromkeys(notes))


def _line_input_from_normalized(
    line: NormalizedDeclarationLine,
    *,
    duty_treatment_country: str | None = None,
) -> DeclarationValuationLineInput:
    references = [
        f"{reference.source_document}:{reference.field_path}"
        for reference in line.document_references
        if reference.source_document or reference.field_path
    ]
    return DeclarationValuationLineInput(
        line_id=line.line_id,
        description=line.description,
        invoice_value=_decimal_from_text(line.value),
        currency=line.currency,
        quantity=Decimal(str(line.quantity)) if line.quantity is not None else None,
        unit=line.unit,
        taric_code=line.hs_code,
        origin_country=line.origin_country,
        duty_treatment_country=duty_treatment_country,
        source_references=references,
    )


def _decimal_from_text(value: str | None) -> Decimal:
    if not value:
        return Decimal("0")
    match = re.search(r"\d[\d\s.,]*", value)
    if match is None:
        return Decimal("0")
    raw = match.group(0).replace(" ", "")
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return Decimal("0")
