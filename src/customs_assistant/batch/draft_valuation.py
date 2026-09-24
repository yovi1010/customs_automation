"""Reviewable invoice-based estimates, separate from filing valuation results."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date  # noqa: TC003 - Pydantic runtime schema
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from customs_assistant.valuation.currency_service import (
    CustomsExchangeRateQuote,  # noqa: TC001 - Pydantic runtime schema
)
from customs_assistant.valuation.incoterm_preprocessor import incoterm_cost_treatment

if TYPE_CHECKING:
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.valuation.declaration_worksheet import DeclarationValuationLineWorksheet


class DraftCostConfirmation(BaseModel):
    """Bind a manual line-cost decision to its amount and valuation inputs."""

    amount_eur: Decimal = Field(ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)
    context_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(min_length=3, max_length=500)


class DraftValuationAdjustment(BaseModel):
    """One signed EUR addition or deduction in the displayed calculation."""

    key: str
    amount_eur: Decimal


class DraftValuationState(BaseModel):
    """Auditable optional line adjustments in EUR and the dated conversion quote."""

    quote: CustomsExchangeRateQuote | None = None
    invoice_amount: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)
    invoice_eur: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)
    invoice_currency: str | None = None
    transport_eur: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)
    insurance_eur: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False, max_digits=18, decimal_places=2)
    confirmations: dict[Literal["transport", "insurance"], DraftCostConfirmation] = Field(default_factory=dict)


class DraftValuationView(BaseModel):
    """Deterministic breakdown; unavailable conversion never masquerades as zero.

    ``missing_inputs`` contains stable input keys needed to interpret or finish
    the estimate, such as currency, customs date, quantity unit, or FX rate.
    """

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
    incoterm: str = ""
    named_place: str = ""
    cost_treatments: dict[Literal["transport", "insurance"], Literal["included", "additional", "review_required"]] = Field(default_factory=dict)
    cost_review_required: tuple[str, ...] = ()
    adjustments: list[DraftValuationAdjustment] = Field(default_factory=list)
    rounding_eur: Decimal = Decimal("0")
    missing_inputs: tuple[str, ...] = ()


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


def draft_cost_context(item: ProcessedLineItem) -> str:
    """Fingerprint cost scope, excluding FX and origin-only duty refreshes."""
    inputs = getattr(getattr(item, "declaration_valuation_worksheet", None), "valuation_input", None)
    payload = {key: getattr(item, key, None) for key in (
        "source_line_id", "line_id", "invoice_value", "currency", "quantity", "unit",
    )}
    payload["inputs"] = {key: getattr(inputs, key, None) for key in (
        "base_price", "currency", "invoice_date", "incoterm", "incoterm_named_place",
        "quantity", "unit", "additions", "deductions",
    )}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def draft_cost_confirmation_required(
    item: ProcessedLineItem, view: DraftValuationView,
    cost: Literal["transport", "insurance"], amount: Decimal,
) -> bool:
    """Require review of changed costs, including zeroing a known charge."""
    displayed = getattr(view, f"{cost}_eur").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount != displayed:
        return True
    state = getattr(item, "draft_valuation_state", None)
    if state is None or getattr(state, f"{cost}_eur") is None:
        return False
    confirmation = state.confirmations.get(cost)
    return not (confirmation and confirmation.amount_eur == amount
                and confirmation.context_sha256 == draft_cost_context(item))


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
    manual_invoice = state.invoice_currency == currency and (state.invoice_amount is not None or state.invoice_eur is not None)
    amount = _decimal(getattr(item, "invoice_value", None))
    # The worksheet allocates invoice credits before currency conversion.
    # Keep the printed goods-row amount intact, but estimate from that adjusted
    # transaction basis so a credit is neither dropped nor applied twice.
    if inputs is not None and getattr(inputs, "currency", "").upper() == currency:
        worksheet_amount = _decimal(getattr(inputs, "base_price", None))
        if worksheet_amount is not None:
            amount = worksheet_amount
    if manual_invoice and state.invoice_amount is not None:
        amount = state.invoice_amount
    effective_date = (
        customs_date
        or getattr(inputs, "invoice_date", None)
        or getattr(getattr(line, "currency_conversion", None), "invoice_date", None)
    )
    view = DraftValuationView(invoice_amount=amount, invoice_currency=currency, customs_date=effective_date)
    view.incoterm = str(getattr(inputs, "incoterm", "") or "").strip().upper()
    view.named_place = str(getattr(inputs, "incoterm_named_place", "") or "")
    view.cost_treatments = {
        name: incoterm_cost_treatment(view.incoterm, view.named_place, name)
        for name in ("transport", "insurance")
    }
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
    missing_inputs: list[str] = []
    if amount is None:
        missing_inputs.append("invoice_amount")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        missing_inputs.append("currency")
    if effective_date is None:
        missing_inputs.append("customs_date")
    if getattr(item, "quantity", None) is not None and not str(getattr(item, "unit", "") or "").strip():
        missing_inputs.append("quantity_unit")
    if view.needs_rate and currency and currency != "EUR":
        missing_inputs.append("exchange_rate")
    view.missing_inputs = tuple(missing_inputs)
    manual_eur = state.invoice_eur if manual_invoice else None
    if manual_eur is not None and view.rate is not None:
        amount = manual_eur / view.rate
        view.invoice_amount = amount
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
    view.cost_review_required = tuple(
        name for name in ("transport", "insurance")
        if getattr(state, f"{name}_eur") is not None
        and draft_cost_confirmation_required(item, view, name, getattr(state, f"{name}_eur"))
    )
    if manual_eur is not None and view.rate is None:
        view.base_eur = manual_eur
        # Foreign-currency adjustments cannot be converted without a quote.
        # Keep this explicitly an estimate and preserve their source evidence.
        view.total_eur = (manual_eur + view.transport_eur + view.insurance_eur).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return view
    if amount is None or amount < 0 or view.rate is None:
        if amount is None and currency == "EUR" and getattr(item, "customs_value", None) is not None:
            view.total_eur = _decimal(item.customs_value)
            view.is_estimate = False
        return view
    view.base_eur = manual_eur if manual_eur is not None else amount * view.rate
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
    for direction, entries in ((1, additions), (-1, deductions)):
        if entries is not None:
            for key, raw in entries.model_dump().items():
                if direction == 1 and key in {"transport_to_border", "insurance"}:
                    continue
                value = (_decimal(raw) or Decimal("0")) * view.rate * direction
                if value:
                    view.adjustments.append(DraftValuationAdjustment(key=key, amount_eur=value))
    matching_conversion = currency == "EUR" or (
        conversion is not None and conversion.invoice_date == effective_date and conversion.exchange_rate == view.rate
    )
    successful = (
        not manual_invoice
        and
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
            residual = view.other_adjustments_eur - sum((entry.amount_eur for entry in view.adjustments), Decimal("0"))
            if residual:
                view.adjustments.append(DraftValuationAdjustment(key="valuation_method_adjustment", amount_eur=residual))
    view.is_estimate = not successful or state.transport_eur is not None or state.insurance_eur is not None
    total = view.base_eur + view.transport_eur + view.insurance_eur + view.other_adjustments_eur
    if total >= 0:
        view.total_eur = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        displayed_parts = [view.base_eur, view.transport_eur, view.insurance_eur,
                           *(entry.amount_eur for entry in view.adjustments)]
        view.rounding_eur = view.total_eur - sum(
            (part.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) for part in displayed_parts), Decimal("0"),
        )
    return view


def apply_draft_invoice_amount(
    item: ProcessedLineItem, amount: Decimal, basis: Literal["invoice", "eur"],
    customs_date: date | None, *, reviewer: str,
) -> None:
    """Save a manual amount over OCR, retaining unrelated decisions and evidence."""
    from customs_assistant.batch.models import BatchReviewerOverrideRecord

    if basis not in {"invoice", "eur"}:
        raise ValueError("Unknown invoice amount basis")
    view = build_draft_valuation(item, customs_date)
    previous = item.draft_valuation_state or DraftValuationState()
    field = "invoice_eur" if basis == "eur" else "invoice_amount"
    payload = previous.model_dump()
    payload.update(invoice_amount=None, invoice_eur=None, invoice_currency=view.invoice_currency)
    payload[field] = amount
    state = DraftValuationState.model_validate(payload)
    old = view.base_eur if basis == "eur" else view.invoice_amount
    record = BatchReviewerOverrideRecord(
        override_id=f"flow-invoice:{uuid.uuid4().hex}", field_path=f"draft_valuation_state.{field}",
        old_value=str(old) if old is not None else None, new_value=str(amount), scope="item",
        reviewer_identity=reviewer, reason="flow_draft_manual_invoice_correction",
    )
    item.draft_valuation_state = state
    item.draft_valuation_override_records.append(record)
    item.user_edited = True
    # The existing filing valuation is no longer current. Tariff/origin and
    # their evidence remain intact; the separate draft estimate is recalculated.
    item.customs_value = None
    item.duty_amount = item.duty_amount_override


def draft_invoice_total(items: list[ProcessedLineItem], customs_date: date | None) -> Decimal | None:
    """Sum effective invoice amounts only when all lines share one currency."""
    views = [build_draft_valuation(item, customs_date) for item in items]
    if not views or len({view.invoice_currency for view in views}) != 1 or any(view.invoice_amount is None for view in views):
        return None
    return sum((view.invoice_amount for view in views), Decimal("0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def draft_invoice_header_total(
    items: list[ProcessedLineItem], customs_date: date | None, source_total: Decimal | None,
) -> Decimal | None:
    """Update the invoice header by line deltas, retaining charges and credits."""
    total = draft_invoice_total(items, customs_date)
    if total is None or source_total is None:
        return total
    originals = []
    for item in items:
        original = item.model_copy(deep=True)
        if original.draft_valuation_state is not None:
            original.draft_valuation_state.invoice_amount = None
            original.draft_valuation_state.invoice_eur = None
        originals.append(original)
    baseline = draft_invoice_total(originals, customs_date)
    return source_total + total - baseline if baseline is not None else total


def draft_invoice_basis(items: list[ProcessedLineItem], customs_date: date | None) -> str:
    """Bind a header edit to all displayed line values and conversions."""
    return hashlib.sha256(json.dumps([draft_valuation_basis(item, customs_date) for item in items]).encode()).hexdigest()


def allocate_draft_invoice_total(
    items: list[ProcessedLineItem], total: Decimal, customs_date: date | None,
) -> list[Decimal]:
    """Allocate a reviewed total proportionally, assigning residual cents stably."""
    DraftValuationState(invoice_amount=total)
    current = draft_invoice_total(items, customs_date)
    if current is None or (not current and len(items) != 1):
        raise ValueError("Edit the individual line amounts first")
    if len(items) == 1:
        return [total]
    from customs_assistant.valuation.apportionment import allocate_largest_remainder

    weights = [build_draft_valuation(item, customs_date).invoice_amount for item in items]
    return allocate_largest_remainder(weights, total)
