"""Batch adapters for declaration valuation worksheets."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine  # noqa: TC001
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineInput,
    DeclarationValuationProvider,
    DeclarationValuationReviewerOverride,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheet,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)


def declaration_valuation_input_from_lines(
    lines: list[NormalizedDeclarationLine],
    shipment: DeclarationValuationShipmentInput,
    *,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
) -> DeclarationValuationWorksheetInput:
    """Build a valuation worksheet input from normalized declaration lines.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        shipment: Shipment-level valuation facts.
        reviewer_overrides: Optional reviewer overrides to apply during valuation.

    Returns:
        Declaration valuation worksheet input.
    """

    return DeclarationValuationWorksheetInput(
        shipment=shipment,
        lines=[_line_input_from_normalized(line) for line in lines],
        reviewer_overrides=reviewer_overrides or [],
    )


async def value_declaration_lines(
    lines: list[NormalizedDeclarationLine],
    shipment: DeclarationValuationShipmentInput,
    *,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    orchestrator: DeclarationValuationProvider | None = None,
) -> DeclarationValuationWorksheet:
    """Value normalized declaration lines and return a shipment worksheet.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        shipment: Shipment-level valuation facts.
        reviewer_overrides: Optional reviewer overrides.
        orchestrator: Optional valuation provider for tests or custom wiring.

    Returns:
        Shipment valuation worksheet with line-level cascade and duty details.
    """

    worksheet_input = declaration_valuation_input_from_lines(
        lines,
        shipment,
        reviewer_overrides=reviewer_overrides,
    )
    return await build_declaration_valuation_worksheet(
        worksheet_input,
        orchestrator=orchestrator,
    )


def _line_input_from_normalized(line: NormalizedDeclarationLine) -> DeclarationValuationLineInput:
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
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return Decimal("0")
