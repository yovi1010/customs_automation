"""Build reviewer-facing UCC Article 70-74 valuation cascade contracts."""

import re
from datetime import date
from decimal import Decimal

from customs_assistant.core.models import (
    CustomsMetadataValue,
    ValuationAdjustmentCategory,
    ValuationAdjustmentReview,
    ValuationCascadeMethodCode,
    ValuationCascadeMethodReview,
    ValuationCascadeReview,
    ValuationCondition,
    ValuationIncotermReview,
    ValuationManualMethodInputReview,
    ValuationRelatedPartyReview,
    ValuationResult,
    ValuationReviewRequirement,
    ValuationReviewStatus,
)
from customs_assistant.valuation.method_d import select_greatest_aggregate_quantity
from customs_assistant.valuation.models import (
    Additions,
    ComputedValueInput,
    Deductions,
    DeductiveValueInput,
    ValuationInput,
)

METHOD_AWAITING_D = "Awaiting Method D Data"
METHOD_AWAITING_E = "Awaiting Method E Data"


_METHODS: dict[ValuationCascadeMethodCode, tuple[str, str]] = {
    "A": ("Transaction Value", "UCC Article 70"),
    "B": ("Identical Goods", "UCC Article 74(2)(a)"),
    "C": ("Similar Goods", "UCC Article 74(2)(b)"),
    "D": ("Deductive Value", "UCC Article 74(2)(c)"),
    "E": ("Computed Value", "UCC Article 74(2)(d)"),
    "F": ("Fall-back / Reasonable Means", "UCC Article 74(3)"),
}

_ADDITION_META: dict[str, tuple[str, str]] = {
    "transport_to_border": ("Transport to EU border", "UCC Article 71(1)(e)"),
    "insurance": ("Insurance to EU border", "UCC Article 71(1)(e)"),
    "loading_charges": ("Loading and handling charges", "UCC Article 71(1)(e)"),
    "commissions": ("Commissions", "UCC Article 71(1)(a)"),
    "brokerage_fees": ("Brokerage fees", "UCC Article 71(1)(a)"),
    "selling_commissions": ("Selling commissions", "UCC Article 71(1)(a)"),
    "packaging": ("Packaging costs", "UCC Article 71(1)(b)"),
    "assists": ("Assists, tooling, materials, or design work", "UCC Article 71(1)(b)"),
    "royalties": ("Royalties and licence fees", "UCC Article 71(1)(c)"),
    "resale_proceeds": ("Resale proceeds accruing to seller", "UCC Article 71(1)(d)"),
}

_DEDUCTION_META: dict[str, tuple[str, str]] = {
    "transport_internal_eu": ("Intra-EU transport", "UCC Article 72(a)"),
    "installation_costs": ("Installation or assembly after import", "UCC Article 72(b)"),
    "interest_charges": ("Interest charges", "UCC Article 72(c)"),
    "buying_commissions": ("Buying commissions", "UCC Article 72(a)"),
    "eu_duties_taxes": ("EU duties and taxes", "UCC Article 72(e)"),
}


class CascadeReviewer:
    """Build and attach UCC Article 70-74 valuation cascade reviews."""

    def build(
        self,
        val_input: ValuationInput,
        result: ValuationResult,
        *,
        item_info: object | None = None,
        deductive_input: DeductiveValueInput | None = None,
        computed_input: ComputedValueInput | None = None,
    ) -> ValuationCascadeReview:
        """Build a transparent valuation-cascade review contract.

        Args:
            val_input: Valuation input used by the calculation or sentinel result.
            result: Valuation result produced by the orchestrator.
            item_info: Optional item facts used by historical matching and duty lookup.
            deductive_input: Optional Method D manual input when Method D applied.
            computed_input: Optional Method E manual input when Method E applied.

        Returns:
            A typed Article 70-74 cascade review contract.

        Raises:
            pydantic.ValidationError: If a nested review record is invalid.
        """

        return build_valuation_cascade_review(
            val_input,
            result,
            item_info=item_info,
            deductive_input=deductive_input,
            computed_input=computed_input,
        )

    def attach(
        self,
        result: ValuationResult,
        val_input: ValuationInput,
        *,
        item_info: object | None = None,
        deductive_input: DeductiveValueInput | None = None,
        computed_input: ComputedValueInput | None = None,
    ) -> ValuationResult:
        """Attach a cascade review contract to a valuation result.

        Args:
            result: Valuation result to mutate.
            val_input: Input used to calculate the valuation result.
            item_info: Optional item facts used by historical matching and duty lookup.
            deductive_input: Optional Method D manual input.
            computed_input: Optional Method E manual input.

        Returns:
            The same result with ``cascade_review`` populated.

        Raises:
            pydantic.ValidationError: If the review contract cannot be built.
        """

        return attach_valuation_cascade_review(
            result,
            val_input,
            item_info=item_info,
            deductive_input=deductive_input,
            computed_input=computed_input,
        )


def build_valuation_cascade_review(
    val_input: ValuationInput,
    result: ValuationResult,
    *,
    item_info: object | None = None,
    deductive_input: DeductiveValueInput | None = None,
    computed_input: ComputedValueInput | None = None,
) -> ValuationCascadeReview:
    """Build a transparent valuation-cascade review contract.

    Args:
        val_input: Valuation input used by the calculation or sentinel result.
        result: Valuation result produced by the orchestrator.
        item_info: Optional item facts used by Method B/C historical matching and duty lookup.
        deductive_input: Optional Method D manual input when Method D was applied.
        computed_input: Optional Method E manual input when Method E was applied.

    Returns:
        A typed Article 70-74 cascade review contract ready for UI rendering.

    Raises:
        pydantic.ValidationError: If a nested review record is invalid.
    """

    active_code = _active_method_code(result)
    if active_code is None and _article70_awaiting_data(val_input, result):
        active_code = "A"
    selected_code = (
        None
        if (
            result.next_required_method is not None
            or result.valuation_method in {METHOD_AWAITING_D, METHOD_AWAITING_E, "Failed"}
            or _article70_awaiting_data(val_input, result)
        )
        else active_code
    )
    methods = _method_reviews(
        active_code=active_code,
        selected_code=selected_code,
        result=result,
        val_input=val_input,
        item_info=item_info,
    )
    fallback_reasons = _fallback_reasons(result, active_code, item_info)
    additions = _adjustment_reviews(val_input, result, "addition")
    deductions = _adjustment_reviews(val_input, result, "deduction")
    currency_rate = _currency_rate_requirement(val_input, result)
    incoterm = _incoterm_review(val_input)
    related_party = _related_party_review(val_input)
    manual_inputs = _manual_input_reviews(
        active_code=active_code,
        val_input=val_input,
        deductive_input=deductive_input,
        computed_input=computed_input,
    )
    blocking_reasons = _blocking_reasons(
        result=result,
        val_input=val_input,
        active_code=active_code,
        currency_rate=currency_rate,
        related_party=related_party,
    )
    review_required = bool(
        blocking_reasons
        or fallback_reasons
        or incoterm.review_required
        or related_party.status in {"missing", "needs_review"}
        or currency_rate.status in {"missing", "needs_review"}
        or any(adjustment.status in {"missing", "needs_review"} for adjustment in additions + deductions)
        or any(
            requirement.status in {"missing", "needs_review"}
            for manual_input in manual_inputs
            for requirement in manual_input.required_fields
        )
        or result.next_required_method is not None
        or result.valuation_method in {METHOD_AWAITING_D, METHOD_AWAITING_E, "Failed"}
    )
    return ValuationCascadeReview(
        selected_method_code=selected_code,
        selected_method=result.valuation_method,
        methods=methods,
        fallback_reasons=fallback_reasons,
        blocking_reasons=blocking_reasons,
        additions=additions,
        deductions=deductions,
        currency_rate=currency_rate,
        incoterm=incoterm,
        related_party=related_party,
        manual_inputs=manual_inputs,
        review_required=review_required,
        notes=list(result.notes),
    )


def attach_valuation_cascade_review(
    result: ValuationResult,
    val_input: ValuationInput,
    *,
    item_info: object | None = None,
    deductive_input: DeductiveValueInput | None = None,
    computed_input: ComputedValueInput | None = None,
) -> ValuationResult:
    """Attach a cascade review contract to a valuation result.

    Args:
        result: Valuation result to mutate.
        val_input: Input used to calculate the valuation result.
        item_info: Optional item facts used by Method B/C historical matching and duty lookup.
        deductive_input: Optional Method D manual input.
        computed_input: Optional Method E manual input.

    Returns:
        The same result with ``cascade_review`` populated.

    Raises:
        pydantic.ValidationError: If the review contract cannot be built.
    """

    result.cascade_review = build_valuation_cascade_review(
        val_input,
        result,
        item_info=item_info,
        deductive_input=deductive_input,
        computed_input=computed_input,
    )
    return result


def _active_method_code(result_or_method: ValuationResult | str) -> ValuationCascadeMethodCode | None:
    if isinstance(result_or_method, ValuationResult) and result_or_method.next_required_method is not None:
        return result_or_method.next_required_method
    method = result_or_method.valuation_method if isinstance(result_or_method, ValuationResult) else result_or_method
    normalized = method.lower()
    if method == METHOD_AWAITING_D or "method d" in normalized or "deductive" in normalized:
        return "D"
    if method == METHOD_AWAITING_E or "method e" in normalized or "computed" in normalized:
        return "E"
    if "method f" in normalized or "fall-back" in normalized or "fallback" in normalized:
        return "F"
    if "method c" in normalized or "similar goods" in normalized:
        return "C"
    if "method b" in normalized or "identical goods" in normalized:
        return "B"
    if "method a" in normalized or "transaction value" in normalized or "article 70" in normalized:
        return "A"
    return None


def _method_reviews(
    *,
    active_code: ValuationCascadeMethodCode | None,
    selected_code: ValuationCascadeMethodCode | None,
    result: ValuationResult,
    val_input: ValuationInput,
    item_info: object | None,
) -> list[ValuationCascadeMethodReview]:
    order: list[ValuationCascadeMethodCode] = ["A", "B", "C", "D", "E", "F"]
    if val_input.reverse_d_e:
        order = ["A", "B", "C", "E", "D", "F"]

    active_position = order.index(active_code) if active_code in order else len(order) - 1
    reviews: list[ValuationCascadeMethodReview] = []
    for index, code in enumerate(order):
        name, article = _METHODS[code]
        if code == selected_code:
            status = "selected"
        elif code == active_code and (
            result.next_required_method is not None
            or result.valuation_method in {METHOD_AWAITING_D, METHOD_AWAITING_E}
            or _article70_awaiting_data(val_input, result)
        ):
            status = "awaiting_data"
        elif result.valuation_method == "Failed" and code == "F":
            status = "blocked"
        elif index < active_position or (result.valuation_method == "Failed" and code != "F"):
            status = "not_applicable"
        else:
            status = "skipped"

        reviews.append(
            ValuationCascadeMethodReview(
                method_code=code,
                method_name=name,
                article=article,
                status=status,
                required_data=_method_requirements(code, val_input, item_info),
                fallback_reason=_method_fallback_reason(code, status, result, val_input, item_info),
                notes=_method_notes(code, result, val_input),
            )
        )
    return reviews


def _method_requirements(
    code: ValuationCascadeMethodCode,
    val_input: ValuationInput,
    item_info: object | None,
) -> list[ValuationReviewRequirement]:
    if code == "A":
        return [
            _requirement(
                "invoice_value",
                "Price actually paid or payable",
                "present" if val_input.base_price > 0 else "missing",
                val_input.base_price,
                "UCC Article 70(1)",
            ),
            _requirement(
                "currency",
                "Invoice currency",
                "present" if val_input.currency else "missing",
                val_input.currency,
                "UCC Article 70",
            ),
            _requirement(
                "invoice_date",
                "Invoice date for exchange rate",
                "present",
                val_input.invoice_date,
                "UCC Article 70",
            ),
            _requirement(
                "related_party_check",
                "Related-party price influence check",
                _related_party_review(val_input).status,
                val_input.buyer_seller_related,
                "UCC Article 70(3)(d)",
            ),
        ]
    if code in {"B", "C"}:
        taric_code = _text_attr(item_info, "taric_code")
        origin_country = _text_attr(item_info, "country_of_origin")
        return [
            _requirement(
                "taric_code",
                "TARIC code",
                "present" if taric_code else "missing",
                taric_code,
                "UCC Article 74(2)",
            ),
            _requirement(
                "country_of_origin",
                "Country of origin",
                "present" if origin_country else "missing",
                origin_country,
                "UCC Article 74(2)",
                note=(
                    "Methods B/C require identical or similar goods from the same country of origin."
                    if not origin_country
                    else ""
                ),
            ),
            _requirement(
                "commercial_level",
                "Commercial level comparability",
                _status_for_optional(val_input.commercial_level),
                val_input.commercial_level,
                "UCC Article 74(2)",
            ),
            _requirement(
                "quantity",
                "Quantity and unit comparability",
                _status_for_optional(val_input.quantity),
                val_input.quantity,
                "UCC Article 74(2)",
            ),
        ]
    if code == "D":
        return _deductive_requirements()
    if code == "E":
        return _computed_requirements()
    return [
        _requirement(
            "manual_customs_value",
            "Manual customs value or flexible objective data",
            "present" if val_input.manual_customs_value is not None else "needs_review",
            val_input.manual_customs_value,
            "UCC Article 74(3)",
            manual_input=True,
        )
    ]


def _method_fallback_reason(
    code: ValuationCascadeMethodCode,
    status: str,
    result: ValuationResult,
    val_input: ValuationInput,
    item_info: object | None,
) -> str | None:
    if code == "A" and status == "awaiting_data":
        return result.fallback_reason
    if code == "A" and status == "not_applicable":
        if val_input.buyer_seller_related and not val_input.relationship_justified:
            return "Article 70 transaction value blocked because related-party pricing was not justified."
        return "Article 70 transaction value did not produce the selected result."
    if code == "B" and status == "not_applicable":
        if not _text_attr(item_info, "country_of_origin"):
            return (
                "REQUIRES_MORE_INFO: country_of_origin is required before Method B "
                "can search same-country identical goods under UCC Article 74(2)."
            )
        return "No suitable identical-goods value was selected for this line."
    if code == "C" and status == "not_applicable":
        if not _text_attr(item_info, "country_of_origin"):
            return (
                "REQUIRES_MORE_INFO: country_of_origin is required before Method C "
                "can search same-country similar goods under UCC Article 74(2)."
            )
        return "No suitable similar-goods value was selected for this line."
    if code in {"D", "E"} and status == "awaiting_data":
        return result.fallback_reason
    if code == "D" and val_input.reverse_d_e and status == "skipped":
        return "Method E is reviewed before Method D by declarant request under UCC Article 74(1)."
    if code == "F" and result.valuation_method == "Failed":
        return result.fallback_reason
    return None


def _method_notes(
    code: ValuationCascadeMethodCode,
    result: ValuationResult,
    val_input: ValuationInput,
) -> list[str]:
    notes: list[str] = []
    if code == "A" and val_input.incoterm:
        notes.append(f"Incoterm {val_input.incoterm} considered before applying Article 70.")
    if code == "D" and val_input.reverse_d_e:
        notes.append("D/E order reversed by reviewer request.")
    if code == _active_method_code(result):
        notes.extend(note for note in result.notes if note)
    return notes


def _fallback_reasons(
    result: ValuationResult,
    active_code: ValuationCascadeMethodCode | None,
    item_info: object | None,
) -> list[str]:
    reasons: list[str] = []
    if result.fallback_reason:
        reasons.append(result.fallback_reason)
    if active_code and active_code != "A":
        reasons.append("Cascade advanced beyond Article 70 transaction value.")
    if active_code in {"D", "E", "F"}:
        reasons.append("Methods B and C did not provide a suitable historical value.")
        if not _text_attr(item_info, "country_of_origin"):
            reasons.append(
                "REQUIRES_MORE_INFO: Methods B/C could not be applied because "
                "country_of_origin is missing; same-country comparators are legally required."
            )
    return _unique_texts(reasons)


def _article70_awaiting_data(
    val_input: ValuationInput,
    result: ValuationResult,
) -> bool:
    """Return whether a requires-input result is still an Article 70 review."""

    if result.next_required_method is not None:
        return False
    if result.valuation_method == "Failed":
        return False
    if _active_method_code(result) is not None:
        return False
    if result.valuation_method != "Requires More Information" and result.finality != "requires_input":
        return False
    if val_input.base_price <= 0:
        return False

    blockers = {
        _normalize_blocker_key(value)
        for value in [
            *result.calculation_blockers,
            *result.missing_information,
            result.fallback_reason or "",
        ]
        if value
    }
    article70_blockers = {
        "freight_to_eu_border",
        "insurance_cost",
        "incoterm",
        "incoterm_named_place",
        "sale_for_export",
        "related_party_justification",
        "buyer_restrictions_present",
        "indeterminable_conditions_present",
        "resale_proceeds",
    }
    return bool(blockers & article70_blockers)


def _normalize_blocker_key(value: object) -> str:
    """Normalize a valuation blocker to a stable lowercase key."""

    text = str(value or "").casefold()
    if "freight_to_eu_border" in text or "freight to the eu border" in text:
        return "freight_to_eu_border"
    if "insurance_cost" in text or "insurance cost" in text:
        return "insurance_cost"
    if "incoterm_named_place" in text or "incoterm named place" in text:
        return "incoterm_named_place"
    if "sale_for_export" in text or "sale for export" in text:
        return "sale_for_export"
    if "related_party_justification" in text or "related-party" in text:
        return "related_party_justification"
    if "buyer_restrictions_present" in text or "buyer restriction" in text:
        return "buyer_restrictions_present"
    if "indeterminable_conditions_present" in text or "indeterminable" in text:
        return "indeterminable_conditions_present"
    if "resale_proceeds" in text or "resale proceeds" in text:
        return "resale_proceeds"
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def _adjustment_reviews(
    val_input: ValuationInput,
    result: ValuationResult,
    category: ValuationAdjustmentCategory,
) -> list[ValuationAdjustmentReview]:
    source = val_input.additions if category == "addition" else val_input.deductions
    meta = _ADDITION_META if category == "addition" else _DEDUCTION_META
    steps = result.breakdown.steps if result.breakdown else []
    reviews: list[ValuationAdjustmentReview] = []
    for key, (label, article) in meta.items():
        amount = _adjustment_amount(key, category, source, val_input)
        status = _adjustment_status(key, amount, category, val_input, result)
        reviews.append(
            ValuationAdjustmentReview(
                key=key,
                label=label,
                category=category,
                article=article,
                amount=amount,
                currency=val_input.currency,
                eur_amount=_step_amount_for_label(steps, label),
                status=status,
                source=_adjustment_source(key, val_input, status),
                source_state=_adjustment_source_state(key, amount, val_input, status),
                note=_adjustment_note(key, status, val_input, result),
            )
        )
    return reviews


def _adjustment_amount(
    key: str,
    category: ValuationAdjustmentCategory,
    source: Additions | Deductions,
    val_input: ValuationInput,
) -> Decimal:
    """Return the visible amount, including explicit preprocessor inputs."""

    amount = Decimal(str(getattr(source, key)))
    if amount != 0:
        return amount
    if category == "addition" and key == "transport_to_border":
        return Decimal(str(val_input.freight_to_eu_border or 0))
    if category == "addition" and key == "insurance":
        return Decimal(str(val_input.insurance_cost or 0))
    if category == "deduction" and key == "transport_internal_eu":
        return Decimal(str(val_input.freight_internal_eu or 0))
    return amount


def _adjustment_status(
    key: str,
    amount: Decimal,
    category: ValuationAdjustmentCategory,
    val_input: ValuationInput,
    result: ValuationResult,
) -> ValuationReviewStatus:
    if amount > 0:
        if key == "insurance" and val_input.insurance_estimated:
            return "needs_review"
        return "present"
    if key in {"assists", "royalties"}:
        condition = _condition_for(result, key)
        if condition is not None:
            return "not_applicable" if not condition.applies else "missing"
        return "needs_review"
    if key == "transport_to_border" and _requires_border_freight(val_input):
        return "missing"
    if key == "eu_duties_taxes" and val_input.ddp_deduction_pending:
        return "missing"
    if category == "deduction" and key == "transport_internal_eu" and val_input.freight_split_detected:
        return "needs_review"
    return "not_applicable"


def _adjustment_source(
    key: str,
    val_input: ValuationInput,
    status: ValuationReviewStatus,
) -> str:
    if status == "not_applicable":
        return "not applicable"
    if key == "insurance" and val_input.insurance_estimated:
        return "estimated"
    if key in {"transport_to_border", "transport_internal_eu"} and val_input.freight_split_detected:
        return "transport document split"
    if key in {"assists", "royalties"}:
        return "manual condition check"
    if val_input.incoterm and key in {"transport_to_border", "insurance", "eu_duties_taxes"}:
        return "incoterm logic"
    return "invoice or reviewer input"


def _adjustment_source_state(
    key: str,
    amount: Decimal,
    val_input: ValuationInput,
    status: ValuationReviewStatus,
) -> str:
    """Return normalized source state for valuation adjustment review UI."""

    if status == "not_applicable":
        return "not_applicable"
    if status == "missing":
        return "missing"
    if key == "insurance" and val_input.insurance_estimated:
        return "fallback_estimate"
    reviewer_paths = {
        f"valuation.additions.{key}",
        f"valuation.deductions.{key}",
        f"additions.{key}",
        f"deductions.{key}",
    }
    if any(
        provenance.field_path in reviewer_paths
        and provenance.source_type in {"reviewer_override", "reviewer_input", "manual_override"}
        for provenance in val_input.source_provenance
    ):
        return "reviewer_override"
    if amount > 0:
        return "document_extracted"
    if status == "needs_review":
        return "missing"
    return "not_applicable"


def _adjustment_note(
    key: str,
    status: ValuationReviewStatus,
    val_input: ValuationInput,
    result: ValuationResult,
) -> str:
    if key == "insurance" and val_input.insurance_estimated:
        return "Insurance was estimated and should be replaced with the actual premium if available."
    if key in {"assists", "royalties"}:
        condition = _condition_for(result, key)
        if condition is not None and condition.note:
            return condition.note
        return f"Reviewer should confirm whether {key.replace('_', ' ')} apply."
    if key == "transport_to_border" and status == "missing":
        return "Border freight is required for the detected Incoterm but is not available."
    if key == "eu_duties_taxes" and status == "missing":
        return "DDP was detected; EU duties and taxes must be deducted when included in the price."
    return ""


def _currency_rate_requirement(
    val_input: ValuationInput,
    result: ValuationResult,
) -> ValuationReviewRequirement:
    if val_input.currency == "EUR":
        return _requirement(
            "exchange_rate",
            "Currency conversion rate",
            "not_applicable",
            "EUR base currency",
            "UCC Article 53",
            note="No currency conversion needed.",
        )
    status: ValuationReviewStatus = "present" if result.exchange_rate_used is not None else "missing"
    return _requirement(
        "exchange_rate",
        "Currency conversion rate",
        status,
        result.exchange_rate_used,
        "UCC Article 53",
        note="Exchange rate used for converting invoice amounts to EUR."
        if status == "present"
        else "Non-EUR invoice requires an exchange rate for valuation review.",
    )


def _incoterm_review(val_input: ValuationInput) -> ValuationIncotermReview:
    incoterm = val_input.incoterm.upper() if val_input.incoterm else None
    logic = "No Incoterm-specific adjustment was applied."
    if incoterm in {"EXW", "FOB", "FCA", "FAS"}:
        logic = "Freight to the EU border and insurance are includable additions."
    elif incoterm in {"CFR", "CPT"}:
        logic = "Freight is normally included; insurance to the EU border is reviewed as an addition."
    elif incoterm in {"CIF", "CIP"}:
        logic = "Named-place coverage is reviewed to confirm freight and insurance reach the EU border."
    elif incoterm == "DDP":
        logic = "DDP may include EU duties and taxes, which must be deducted when present."

    warnings = list(val_input.warnings)
    review_required = bool(
        val_input.ddp_deduction_pending
        or val_input.insurance_estimated
        or any("Freight cost required" in warning or "CIF/CIP" in warning for warning in warnings)
    )
    return ValuationIncotermReview(
        incoterm=incoterm,
        named_place=val_input.incoterm_named_place,
        logic=logic,
        freight_to_eu_border=val_input.freight_to_eu_border,
        freight_internal_eu=val_input.freight_internal_eu,
        insurance_cost=val_input.insurance_cost,
        insurance_estimated=val_input.insurance_estimated,
        ddp_deduction_pending=val_input.ddp_deduction_pending,
        review_required=review_required,
        warnings=warnings,
    )


def _related_party_review(val_input: ValuationInput) -> ValuationRelatedPartyReview:
    if not val_input.buyer_seller_related:
        return ValuationRelatedPartyReview()
    if val_input.relationship_justified:
        return ValuationRelatedPartyReview(
            buyer_seller_related=True,
            relationship_justified=True,
            status="present",
            note="Related parties identified and transfer-pricing/arm's-length support was confirmed.",
        )
    return ValuationRelatedPartyReview(
        buyer_seller_related=True,
        relationship_justified=False,
        status="missing",
        note="Related-party transaction needs transfer-pricing or arm's-length support before Article 70 can be accepted.",
    )


def _manual_input_reviews(
    *,
    active_code: ValuationCascadeMethodCode | None,
    val_input: ValuationInput,
    deductive_input: DeductiveValueInput | None,
    computed_input: ComputedValueInput | None,
) -> list[ValuationManualMethodInputReview]:
    d_required = _deductive_requirements(deductive_input)
    method_d_table = _method_d_calculation_table(deductive_input)
    e_required = _computed_requirements(computed_input)
    f_required = [
        _requirement(
            "manual_customs_value",
            "Manual customs value",
            "present" if val_input.manual_customs_value is not None else "needs_review",
            val_input.manual_customs_value,
            "UCC Article 74(3)",
            manual_input=True,
        ),
        _requirement(
            "manual_method_details",
            "Manual valuation rationale",
            "present" if val_input.manual_method_details else "needs_review",
            val_input.manual_method_details,
            "UCC Article 74(3)",
            manual_input=True,
        ),
    ]
    return [
        ValuationManualMethodInputReview(
            method_code="D",
            label="Method D - Deductive Value",
            provided=deductive_input is not None,
            required_fields=d_required,
            calculation_table=method_d_table,
            note="Active manual input step." if active_code == "D" else "",
        ),
        ValuationManualMethodInputReview(
            method_code="E",
            label="Method E - Computed Value",
            provided=computed_input is not None,
            required_fields=e_required,
            note="Active manual input step." if active_code == "E" else "",
        ),
        ValuationManualMethodInputReview(
            method_code="F",
            label="Method F - Fall-back",
            provided=val_input.manual_customs_value is not None,
            required_fields=f_required,
            note="Used when Methods A through E cannot determine a value.",
        ),
    ]


def _deductive_requirements(
    deductive_input: DeductiveValueInput | None = None,
) -> list[ValuationReviewRequirement]:
    resale_selection = select_greatest_aggregate_quantity(deductive_input) if deductive_input is not None else None
    resale_status: ValuationReviewStatus = (
        "present" if resale_selection is not None and not resale_selection.requires_more_info else "missing"
    )
    return [
        _requirement(
            "eu_resale_data",
            "EU resale table",
            resale_status,
            _method_d_selected_value(resale_selection),
            "UCC Article 74(2)(c)",
            note=(
                resale_selection.reason
                if resale_selection is not None
                else "Method D requires a resale table to identify greatest aggregate quantity."
            ),
            manual_input=True,
        ),
        _requirement(
            "commissions",
            "Commissions",
            _input_status(deductive_input, "commissions"),
            getattr(deductive_input, "commissions", None),
            "UCC Article 74(2)(c)",
            manual_input=True,
        ),
        _requirement(
            "transport_internal_eu",
            "Transport within the EU",
            _input_status(deductive_input, "transport_internal_eu"),
            getattr(deductive_input, "transport_internal_eu", None),
            "UCC Article 74(2)(c)",
            manual_input=True,
        ),
        _requirement(
            "insurance_internal_eu",
            "Insurance within the EU",
            _input_status(deductive_input, "insurance_internal_eu"),
            getattr(deductive_input, "insurance_internal_eu", None),
            "UCC Article 74(2)(c)",
            manual_input=True,
        ),
        _requirement(
            "import_duties_taxes",
            "Import duties and taxes",
            _input_status(deductive_input, "import_duties_taxes"),
            getattr(deductive_input, "import_duties_taxes", None),
            "UCC Article 74(2)(c)",
            manual_input=True,
        ),
    ]


def _method_d_selected_value(selection: object | None) -> CustomsMetadataValue:
    if selection is None:
        return None
    selected_unit_price = getattr(selection, "selected_unit_price", None)
    selected_quantity = getattr(selection, "selected_aggregate_quantity", None)
    if selected_unit_price is None:
        return None
    return {
        "selected_unit_price": str(selected_unit_price),
        "selected_aggregate_quantity": str(selected_quantity) if selected_quantity is not None else None,
    }


def _method_d_calculation_table(
    deductive_input: DeductiveValueInput | None,
) -> list[dict[str, CustomsMetadataValue]]:
    if deductive_input is None:
        return []
    selection = select_greatest_aggregate_quantity(deductive_input)
    return [
        {
            "unit_price": str(row.unit_price),
            "aggregate_quantity": str(row.aggregate_quantity),
            "commercial_levels": row.commercial_levels,
            "earliest_sale_date": row.earliest_sale_date.isoformat() if row.earliest_sale_date else None,
            "included_sale_count": row.included_sale_count,
            "excluded_related_sale_count": row.excluded_related_sale_count,
            "selected": row.selected,
            "note": row.note,
        }
        for row in selection.price_levels
    ]


def _computed_requirements(
    computed_input: ComputedValueInput | None = None,
) -> list[ValuationReviewRequirement]:
    return [
        _requirement(
            "cost_of_materials",
            "Cost of materials",
            _input_status(computed_input, "cost_of_materials"),
            getattr(computed_input, "cost_of_materials", None),
            "UCC Article 74(2)(d)",
            manual_input=True,
        ),
        _requirement(
            "cost_of_fabrication",
            "Fabrication or processing cost",
            _input_status(computed_input, "cost_of_fabrication"),
            getattr(computed_input, "cost_of_fabrication", None),
            "UCC Article 74(2)(d)",
            manual_input=True,
        ),
        _requirement(
            "profit_general_expenses",
            "Profit and general expenses",
            _input_status(computed_input, "profit_general_expenses"),
            getattr(computed_input, "profit_general_expenses", None),
            "UCC Article 74(2)(d)",
            manual_input=True,
        ),
        _requirement(
            "transport_to_eu_border",
            "Transport to EU border",
            _input_status(computed_input, "transport_to_eu_border"),
            getattr(computed_input, "transport_to_eu_border", None),
            "UCC Article 74(2)(d)",
            manual_input=True,
        ),
        _requirement(
            "insurance_to_eu_border",
            "Insurance to EU border",
            _input_status(computed_input, "insurance_to_eu_border"),
            getattr(computed_input, "insurance_to_eu_border", None),
            "UCC Article 74(2)(d)",
            manual_input=True,
        ),
    ]


def _blocking_reasons(
    *,
    result: ValuationResult,
    val_input: ValuationInput,
    active_code: ValuationCascadeMethodCode | None,
    currency_rate: ValuationReviewRequirement,
    related_party: ValuationRelatedPartyReview,
) -> list[str]:
    reasons: list[str] = []
    if result.valuation_method == "Failed" and result.fallback_reason:
        reasons.append(result.fallback_reason)
    if (result.next_required_method is not None or result.valuation_method in {METHOD_AWAITING_D, METHOD_AWAITING_E}) and result.fallback_reason:
        reasons.append(result.fallback_reason)
    if active_code == "A" and _article70_awaiting_data(val_input, result):
        if result.fallback_reason:
            reasons.append(result.fallback_reason)
        reasons.extend(result.calculation_blockers)
        reasons.extend(result.missing_information)
    if related_party.status == "missing":
        reasons.append(related_party.note)
    if currency_rate.status == "missing":
        reasons.append(currency_rate.note)
    if val_input.ddp_deduction_pending:
        reasons.append("DDP term requires EU duty/tax deduction review.")
    if active_code is None and result.valuation_method not in {"Failed"}:
        reasons.append("Valuation method could not be mapped to the Article 70-74 cascade.")
    reasons.extend(note for note in result.notes if note.startswith("BLOCKED:"))
    return _unique_texts(reasons)


def _condition_for(
    result: ValuationResult,
    condition_type: str,
) -> ValuationCondition | None:
    for condition in result.valuation_conditions:
        if condition.condition_type == condition_type:
            return condition
    return None


def _requires_border_freight(val_input: ValuationInput) -> bool:
    incoterm = val_input.incoterm.upper() if val_input.incoterm else ""
    return incoterm in {"EXW", "FOB", "FCA", "FAS"}


def _step_amount_for_label(steps: list[object], label: str) -> Decimal | None:
    normalized_label = label.lower()
    for step in steps:
        step_label = str(getattr(step, "label", "")).lower()
        if normalized_label.split(" (", 1)[0] in step_label:
            eur_amount = getattr(step, "eur_amount", None)
            if eur_amount is not None:
                return Decimal(str(eur_amount))
    return None


def _input_status(model: object | None, field_name: str) -> ValuationReviewStatus:
    if model is None:
        return "missing"
    value = getattr(model, field_name, None)
    if value is None:
        return "missing"
    return "present"


def _status_for_optional(value: object | None) -> ValuationReviewStatus:
    return "present" if value is not None else "needs_review"


def _requirement(
    key: str,
    label: str,
    status: ValuationReviewStatus,
    value: object | None,
    article: str | None,
    *,
    note: str = "",
    manual_input: bool = False,
) -> ValuationReviewRequirement:
    return ValuationReviewRequirement(
        key=key,
        label=label,
        status=status,
        value=_review_value(value),
        article=article,
        note=note,
        manual_input=manual_input,
    )


def _review_value(value: object | None) -> CustomsMetadataValue:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list | tuple | set):
        return [str(item) for item in value]
    return str(value)


def _text_attr(value: object | None, attr_name: str) -> str | None:
    if value is None:
        return None
    raw_value = getattr(value, attr_name, None)
    if isinstance(raw_value, str) and raw_value.strip():
        return raw_value.strip()
    return None


def _unique_texts(values: list[str]) -> list[str]:
    unique: list[str] = []
    for value in values:
        if value and value not in unique:
            unique.append(value)
    return unique
