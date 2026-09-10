"""Deterministic, reviewable estimates from a dated TARIC measure snapshot.

Estimates never change filing duty fields. Treatment rates replace the base;
trade remedies are separate additions. Unsupported or ambiguous components
prevent a complete total instead of silently disappearing from it.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from customs_assistant.core.duty_service import TaricDutyMeasure, TaricDutyMeasureKind

if TYPE_CHECKING:
    from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment


class DutyEstimateComponent(BaseModel):
    """One source measure and its standalone financial effect."""

    kind: Literal["standard", "treatment", "addition", "other"]
    status: Literal["included", "conditional", "excluded", "unsupported", "reference"]
    expression: str
    amount: Decimal | None = None
    adjustment: Decimal | None = None
    conditions: list[str] = Field(default_factory=list)
    regulation: str | None = None
    measure_type: int | None = None
    additional_code: str | None = None


class DutyEstimate(BaseModel):
    """Display contract; all amounts remain estimates, never filing approval."""

    currency: str
    quantity: Decimal | None = None
    quantity_unit: str = ""
    net_mass: Decimal | None = None
    standard_rate: Decimal | None = None
    standard_amount: Decimal | None = None
    estimated_amount: Decimal | None = None
    components: list[DutyEstimateComponent] = Field(default_factory=list)
    notices: list[str] = Field(default_factory=list)


def _number(value: object) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except ArithmeticError:
        return None
    return result if result.is_finite() and result >= 0 else None


def _money(value: Decimal | None) -> Decimal | None:
    try:
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if value is not None else None
    except ArithmeticError:
        return None


def _expression(measure: TaricDutyMeasure) -> str:
    return measure.duty_expression or (f"{measure.duty_rate:g}%" if measure.duty_rate is not None else "—")


def _conditions(measure: TaricDutyMeasure) -> list[str]:
    """Preserve both explicit source conditions and unverified eligibility keys."""
    values = list(measure.conditions)
    if not values:
        implicit = {
            TaricDutyMeasureKind.PREFERENCE: "preference_proof",
            TaricDutyMeasureKind.QUOTA: "quota_eligibility",
            TaricDutyMeasureKind.SUSPENSION: "suspension_eligibility",
        }
        if measure.kind in implicit:
            values.append(implicit[measure.kind])
    if measure.additional_code:
        values.append("additional_code:" + measure.additional_code)
    if measure.quota_order_number:
        values.append("quota:" + measure.quota_order_number)
    if measure.kind == TaricDutyMeasureKind.CUSTOMS_UNION:
        values.append("customs_union_proof")
    values.extend("footnote:" + footnote for footnote in measure.footnotes)
    return list(dict.fromkeys(values))


def _amount(
    measure: TaricDutyMeasure,
    value: Decimal | None,
    currency: str,
    quantity: Decimal | None,
    quantity_unit: str,
    net_mass: Decimal | None = None,
) -> Decimal | None:
    # Full-match the expression: MIN/MAX, agricultural components, and unknown
    # currencies/units must never be reduced to their first percentage.
    expression = _expression(measure).strip()
    percent = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", expression)
    if percent:
        return value * Decimal(percent[1]) / 100 if value is not None else None
    specific = re.fullmatch(
        r"(?:(\d+(?:\.\d+)?)\s*%\s*\+\s*)?(\d+(?:\.\d+)?)\s+([A-Z]{3})\s*/\s*(?:(100|1000)\s+)?(kg|tonne|l|piece)",
        expression,
    )
    if specific and specific[5] in {"kg", "tonne"} and net_mass is not None:
        quantity, quantity_unit = net_mass, "kg"
    if not specific or quantity is None or specific[3] != currency:
        return None
    if specific[1] and value is None:
        return None
    units = {
        "kg": ("mass", Decimal(1)),
        "tonne": ("mass", Decimal(1000)),
        "t": ("mass", Decimal(1000)),
        "l": ("volume", Decimal(1)),
        "piece": ("count", Decimal(1)),
        "pce": ("count", Decimal(1)),
    }
    supplied = units.get(quantity_unit.lower().strip())
    required = units[specific[5]]
    if supplied is None or supplied[0] != required[0]:
        return None
    amount = quantity * supplied[1] / required[1] / Decimal(specific[4] or "1") * Decimal(specific[2])
    return amount + (value * Decimal(specific[1]) / 100 if specific[1] else Decimal(0))


def build_duty_estimate(
    enrichment: DeclarationTaricEnrichment,
    *,
    customs_value: Decimal | None,
    currency: str,
    quantity: Decimal | None = None,
    quantity_unit: str = "",
    net_mass: Decimal | None = None,
) -> DutyEstimate:
    """Calculate supported components without assuming missing legal evidence.

    Args:
        enrichment: Dated, country-bound official discovery snapshot.
        customs_value: Current customs value, not an invoice-value fallback.
        currency: Currency of that customs value.
        quantity: Explicit quantity matching the duty unit, when available.
        quantity_unit: Unit attached to the supplied quantity.
        net_mass: Explicit net mass in kg, independently of supplementary units.

    Returns:
        Rounded component amounts, conditional alternatives, and completeness notes.
    """
    result = DutyEstimate(currency=currency)
    result.notices = ["estimate_only", "free_circulation_assumption"]
    if enrichment.discovery_status != "checked" or not enrichment.regulatory_context.discovery_is_complete:
        result.notices.append("lookup_required")
        return result
    value = _number(customs_value)
    quantity = _number(quantity)
    net_mass = _number(net_mass)
    result.quantity, result.quantity_unit, result.net_mass = quantity, quantity_unit, net_mass
    if value is None:
        result.notices.append("customs_value_required")
    if not currency:
        value = None
        result.notices.append("currency_required")
    evaluation = enrichment.duty_measure_evaluation
    if evaluation is None:
        # Legacy records do not preserve enough evidence to infer additions or
        # distinguish a conditional candidate from the standard tariff.
        result.standard_rate = _number(enrichment.base_duty_rate)
        if result.standard_rate is not None and value is not None:
            result.standard_amount = _money(value * result.standard_rate / 100)
        result.notices.append("refresh_breakdown")
        return result
    base = evaluation.base_measure
    if base is not None and base.kind != TaricDutyMeasureKind.BASE_DUTY:
        base = None
    standard = _amount(base, value, currency, quantity, quantity_unit, net_mass) if base else None
    result.standard_rate = (
        _number(base.duty_rate) if base and re.fullmatch(r"\d+(?:\.\d+)?\s*%", _expression(base).strip()) else None
    )
    result.standard_amount = _money(standard)
    evidence = {e.condition_key: e.status for e in evaluation.condition_evidence}
    selected = evaluation.candidate_measure
    chosen = selected if selected in evaluation.applicable_treatments else base
    total = _amount(chosen, value, currency, quantity, quantity_unit, net_mass) if chosen else None
    additions: list[TaricDutyMeasure] = []
    blocked = False
    # Stable evaluation order, with exact duplicate source measures removed.
    for measure in dict.fromkeys(evaluation.measures):
        kind = (
            "standard"
            if measure == base
            else "addition"
            if measure.kind == TaricDutyMeasureKind.TRADE_REMEDY
            else "treatment"
            if measure.kind
            in {
                TaricDutyMeasureKind.PREFERENCE,
                TaricDutyMeasureKind.QUOTA,
                TaricDutyMeasureKind.SUSPENSION,
                TaricDutyMeasureKind.CUSTOMS_UNION,
            }
            else "other"
        )
        conditions = _conditions(measure)
        excluded = measure in evaluation.excluded_measures or any(
            evidence.get(key) == "not_satisfied" for key in conditions
        )
        conditional = measure in evaluation.conditional_measures or any(
            evidence.get(key) != "satisfied" for key in conditions
        )
        amount = _amount(measure, value, currency, quantity, quantity_unit, net_mass)
        status = "excluded" if excluded else "conditional" if conditional else "included"
        if kind == "other" and not excluded:
            status = "unsupported"
            blocked = True
        if kind == "addition" and not excluded:
            if conditional or amount is None:
                blocked = True
            else:
                additions.append(measure)
        if measure == chosen and conditional:
            total = standard if chosen != base else None
        if measure == chosen and excluded:
            total = standard if chosen != base else None
        if kind == "treatment" and measure != chosen and not conditional and not excluded:
            status = "excluded"  # Alternative rate; never stack reductions.
        if (
            measure == base
            and chosen != base
            and not any(evidence.get(key) != "satisfied" for key in _conditions(chosen))
            and chosen not in evaluation.excluded_measures
        ):
            status = "reference"
        result.components.append(
            DutyEstimateComponent(
                kind=kind,
                status=status,
                expression=_expression(measure),
                amount=_money(amount),
                adjustment=_money(amount) - _money(standard)
                if kind == "treatment" and _money(amount) is not None and _money(standard) is not None
                else None,
                conditions=list(dict.fromkeys(conditions)),
                regulation=measure.regulation_id,
                measure_type=measure.measure_type_id,
                additional_code=measure.additional_code,
            )
        )

    # Multiple remedies of one type can be exporter alternatives, not cumulative.
    # Provisional and definitive remedies in the same family are alternatives.
    def family(measure: TaricDutyMeasure) -> str:
        if measure.measure_type_id in {551, 552}:
            return "anti_dumping"
        if measure.measure_type_id in {553, 554}:
            return "countervailing"
        return str(measure.measure_type_id)

    if len({family(m) for m in additions}) != len(additions):
        blocked = True
    if any(
        risk.risk_category == "add_cvd"
        and not any(
            m.measure_type_id == risk.measure_type_id and m.regulation_id == risk.regulation_id
            for m in evaluation.measures
        )
        for risk in enrichment.measure_risks
    ):
        blocked = True
    procedure = (enrichment.regulatory_context.customs_procedure or "").replace(" ", "")
    if procedure and procedure not in {"4000", "4200"}:
        total = None
        result.notices.append("procedure_review")
    if enrichment.duty_treatment_country and enrichment.duty_treatment_country != enrichment.origin_country:
        total = None
        result.notices.append("geography_review")
    if blocked:
        result.notices.append("additions_unresolved")
    elif total is not None:
        # Round each separately declared component before summing.
        amounts = [
            _money(total),
            *[_money(_amount(m, value, currency, quantity, quantity_unit, net_mass)) for m in additions],
        ]
        if all(amount is not None for amount in amounts):
            result.estimated_amount = sum((amount for amount in amounts if amount is not None), Decimal(0))
    if result.estimated_amount is None and not blocked:
        result.notices.append("calculation_incomplete")
    return result
