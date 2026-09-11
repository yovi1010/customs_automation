"""Reviewable invoice-based estimates, separate from filing valuation results."""

from __future__ import annotations

import hashlib
import json
from datetime import date  # noqa: TC003 - Pydantic runtime schema
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.valuation.currency_service import (
    CustomsExchangeRateQuote,  # noqa: TC001 - Pydantic runtime schema
)

if TYPE_CHECKING:
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.valuation.declaration_worksheet import DeclarationValuationLineWorksheet


class DraftValuationState(BaseModel):
    """Auditable optional line adjustments in EUR and the dated conversion quote."""

    quote: CustomsExchangeRateQuote | None = None
    transport_eur: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)
    insurance_eur: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)


class DraftValuationView(BaseModel):
    """Deterministic breakdown; unavailable conversion never masquerades as zero."""

    invoice_amount: Decimal | None
    invoice_currency: str
    customs_date: date | None
    rate: Decimal | None = None
    rate_source: str = ""
    base_eur: Decimal | None = None
    transport_eur: Decimal = Decimal("0")
    insurance_eur: Decimal = Decimal("0")
    other_adjustments_eur: Decimal = Decimal("0")
    total_eur: Decimal | None = None
    unconfirmed_costs: tuple[str, ...] = ()
    is_estimate: bool = True
    needs_rate: bool = False
    rate_attempted: bool = False


def _decimal(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def draft_valuation_basis(item: ProcessedLineItem, customs_date: date | None) -> str:
    """Bind a submitted breakdown to the amounts and quote the reviewer saw."""
    payload = {
        name: getattr(item, name, None)
        for name in (
            "invoice_value",
            "currency",
            "declaration_valuation_worksheet",
            "draft_valuation_state",
        )
    }
    payload["customs_date"] = customs_date
    return hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, default=lambda v: v.model_dump(mode="json") if isinstance(v, BaseModel) else str(v)
        ).encode()
    ).hexdigest()


def build_draft_valuation(
    item: ProcessedLineItem,
    customs_date: date | None = None,
    *,
    line_worksheet: DeclarationValuationLineWorksheet | None = None,
) -> DraftValuationView:
    """Build a line estimate without changing evidence or approving filing.

    Known worksheet adjustments are line allocations, not shipment totals.
    Included charges are already excluded from those additional-cost amounts.
    A reviewer edit replaces the applicable line adjustment rather than adding
    it twice. Successful non-transaction methods retain their existing baseline.
    """
    state = getattr(item, "draft_valuation_state", None) or DraftValuationState()
    line = line_worksheet or getattr(item, "declaration_valuation_worksheet", None)
    inputs = getattr(line, "valuation_input", None)
    result = getattr(line, "valuation_result", None)
    currency = str(getattr(item, "currency", "") or "").upper()
    amount = _decimal(getattr(item, "invoice_value", None))
    effective_date = (
        customs_date
        or getattr(inputs, "invoice_date", None)
        or getattr(getattr(line, "currency_conversion", None), "invoice_date", None)
    )
    view = DraftValuationView(invoice_amount=amount, invoice_currency=currency, customs_date=effective_date)
    quote = state.quote
    if currency == "EUR":
        view.rate = Decimal("1")
    elif (
        quote
        and quote.transaction_currency == currency
        and quote.declaration_currency == "EUR"
        and quote.requested_customs_date == effective_date
    ):
        view.rate_attempted = True
        if quote.status == "available":
            view.rate = quote.rate
            view.rate_source = quote.source
    # Already-calculated worksheets carry the successful conversion and date.
    conversion = getattr(line, "currency_conversion", None)
    if (
        view.rate is None
        and conversion is not None
        and conversion.source_currency == currency
        and conversion.target_currency == "EUR"
        and conversion.invoice_date == effective_date
        and not getattr(conversion, "review_required", False)
    ):
        view.rate = conversion.exchange_rate
        view.rate_source = conversion.source if view.rate is not None else ""
    view.needs_rate = view.rate is None
    additions = getattr(inputs, "additions", None)
    deductions = getattr(inputs, "deductions", None)
    known_transport = _decimal(getattr(additions, "transport_to_border", 0)) or Decimal("0")
    known_insurance = _decimal(getattr(additions, "insurance", 0)) or Decimal("0")
    unconfirmed = []
    for name, known in (("transport", known_transport), ("insurance", known_insurance)):
        override = getattr(state, f"{name}_eur")
        explicit = getattr(inputs, "freight_to_eu_border" if name == "transport" else "insurance_cost", None)
        if override is None and explicit is None and not known:
            unconfirmed.append(name)
        setattr(
            view,
            f"{name}_eur",
            override if override is not None else known * view.rate if view.rate is not None else Decimal("0"),
        )
    view.unconfirmed_costs = tuple(unconfirmed)
    if amount is None or amount < 0 or view.rate is None:
        if amount is None and currency == "EUR" and getattr(item, "customs_value", None) is not None:
            view.total_eur = _decimal(item.customs_value)
            view.is_estimate = False
        return view
    view.base_eur = amount * view.rate
    other = (
        sum(
            (
                _decimal(v) or Decimal("0")
                for k, v in additions.model_dump().items()
                if k not in {"transport_to_border", "insurance"}
            ),
            Decimal("0"),
        )
        if additions
        else Decimal("0")
    )
    other -= (
        sum((_decimal(v) or Decimal("0") for v in deductions.model_dump().values()), Decimal("0"))
        if deductions
        else Decimal("0")
    )
    view.other_adjustments_eur = other * view.rate
    matching_conversion = currency == "EUR" or (
        conversion is not None and conversion.invoice_date == effective_date and conversion.exchange_rate == view.rate
    )
    successful = (
        matching_conversion
        and result is not None
        and getattr(result, "valuation_method", "") not in {"Requires More Information", "Failed"}
        and getattr(result, "finality", "") != "requires_input"
    )
    if successful and result.currency == "EUR":
        completed_amount = _decimal(getattr(result, "customs_value", getattr(item, "customs_value", None)))
        if completed_amount is not None:
            view.other_adjustments_eur = (
                completed_amount - view.base_eur - (known_transport + known_insurance) * view.rate
            )
    view.is_estimate = not successful or state.transport_eur is not None or state.insurance_eur is not None
    total = view.base_eur + view.transport_eur + view.insurance_eur + view.other_adjustments_eur
    if total >= 0:
        view.total_eur = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return view
