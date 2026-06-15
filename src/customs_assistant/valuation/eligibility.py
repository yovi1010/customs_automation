"""Method A Article 70 eligibility evaluation."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from customs_assistant.valuation.models import ValuationInput

MethodAEligibilityStatus = Literal["eligible", "not_applicable", "requires_more_info"]


class MethodAEligibilityDecision(BaseModel):
    """Typed decision for transaction-value eligibility.

    Args:
        status: Eligibility outcome for Method A.
        reason: Reviewer-facing explanation of the decision.
        missing_information: Stable missing fact keys.
        warnings: Advisory warnings that do not stop chat calculation.
        review_required: Whether reviewer action is required before filing.
        calculation_blockers: Structured blockers for filing-ready output.
        resale_proceeds_value: Quantified resale proceeds to add under Article 71.

    Returns:
        A validated Method A eligibility decision.

    Raises:
        pydantic.ValidationError: If field values are invalid.
    """

    status: MethodAEligibilityStatus
    reason: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    review_required: bool = False
    calculation_blockers: list[str] = Field(default_factory=list)
    resale_proceeds_value: Decimal | None = Field(default=None, ge=0)


def evaluate_method_a_eligibility(
    val_input: ValuationInput,
    *,
    strict: bool,
) -> MethodAEligibilityDecision:
    """Evaluate UCC Article 70 Method A eligibility.

    Args:
        val_input: Canonical valuation input.
        strict: Whether to enforce batch/declaration filing semantics.

    Returns:
        Typed Method A eligibility decision.

    Raises:
        None.
    """

    sale_for_export = _sale_for_export(val_input)
    if sale_for_export is False:
        return _not_applicable(
            "Method A is not applicable because sale_for_export is not confirmed for EU import.",
            ["sale_for_export"],
        )
    if sale_for_export is None:
        return _missing(
            "sale_for_export",
            "Confirm that the transaction is a sale for export to the EU before filing Method A.",
            strict=strict,
        )

    decisions = [
        _relationship_decision(val_input, strict=strict),
        _restriction_decision(val_input, strict=strict),
        _conditions_decision(val_input, strict=strict),
        _resale_proceeds_decision(val_input, strict=strict),
    ]
    for decision in decisions:
        if decision.status == "not_applicable":
            return decision
    missing = [decision for decision in decisions if decision.status == "requires_more_info"]
    if missing:
        return _combine_missing(missing, strict=strict)

    resale_value = next(
        (decision.resale_proceeds_value for decision in decisions if decision.resale_proceeds_value is not None),
        None,
    )
    return MethodAEligibilityDecision(status="eligible", resale_proceeds_value=resale_value)


def _relationship_decision(val_input: ValuationInput, *, strict: bool) -> MethodAEligibilityDecision:
    relationship_influenced = _fact(
        val_input,
        "relationship_influenced_price",
        legacy_names=(),
    )
    if relationship_influenced is True:
        return _not_applicable(
            "Method A is not applicable because the buyer/seller relationship influenced the price.",
            ["relationship_influenced_price"],
        )
    if val_input.buyer_seller_related and not (
        val_input.relationship_justified or relationship_influenced is False
    ):
        return _missing(
            "related_party_justification",
            (
                "Related-party transaction detected. Provide transfer-pricing "
                "documentation or other evidence that the relationship did not influence the price."
            ),
            strict=strict,
        )
    return MethodAEligibilityDecision(status="eligible")


def _restriction_decision(val_input: ValuationInput, *, strict: bool) -> MethodAEligibilityDecision:
    legacy_present_names = ("restrictions_present",)
    present = _fact(val_input, "buyer_restrictions_present", legacy_names=legacy_present_names)
    permissible = _fact(
        val_input,
        "restrictions_permissible_or_non_influencing",
        legacy_names=("restrictions_permissible",),
    )
    if present is None and _requires_optional_article70_fact(
        val_input,
        ("buyer_restrictions_present", "restrictions_permissible_or_non_influencing"),
        legacy_present_names,
    ):
        return _missing(
            "buyer_restrictions_present",
            "Confirm whether buyer disposition/use restrictions exist before filing Method A.",
            strict=strict,
        )
    if present is True and permissible is not True:
        return _missing(
            "restrictions_permissible",
            (
                "Confirm that buyer restrictions are legally permissible or do not "
                "substantially influence the customs value before filing Method A."
            ),
            strict=strict,
        )
    return MethodAEligibilityDecision(status="eligible")


def _conditions_decision(val_input: ValuationInput, *, strict: bool) -> MethodAEligibilityDecision:
    legacy_present_names = ("indeterminable_conditions_present",)
    present = _fact(
        val_input,
        "indeterminable_conditions_present",
        legacy_names=legacy_present_names,
    )
    quantified = _fact(
        val_input,
        "conditions_value_quantified",
        legacy_names=("indeterminable_conditions_quantified",),
    )
    if present is None and _requires_optional_article70_fact(
        val_input,
        ("indeterminable_conditions_present", "conditions_value_quantified"),
        legacy_present_names,
    ):
        return _missing(
            "indeterminable_conditions_present",
            "Confirm whether sale conditions with indeterminable value are present before filing Method A.",
            strict=strict,
        )
    if present is True and quantified is not True:
        return _missing(
            "indeterminable_conditions",
            "Quantify sale-condition value or confirm it is not present before filing Method A.",
            strict=strict,
        )
    return MethodAEligibilityDecision(status="eligible")


def _resale_proceeds_decision(val_input: ValuationInput, *, strict: bool) -> MethodAEligibilityDecision:
    legacy_present_names = ("resale_proceeds_to_seller",)
    present = _fact(
        val_input,
        "resale_proceeds_to_seller_present",
        legacy_names=legacy_present_names,
    )
    value = _decimal_fact(
        val_input,
        "resale_proceeds_value",
        legacy_names=("resale_proceeds_amount",),
    )
    if present is None and value is not None:
        present = True
    if present is None and _requires_optional_article70_fact(
        val_input,
        ("resale_proceeds_to_seller_present", "resale_proceeds_value"),
        legacy_present_names,
    ):
        return _missing(
            "resale_proceeds",
            "Confirm whether resale proceeds accrue to the seller before filing Method A.",
            strict=strict,
        )
    if present is True and value is None:
        return _missing(
            "resale_proceeds",
            "Quantify resale proceeds accruing to the seller before filing Method A.",
            strict=strict,
        )
    return MethodAEligibilityDecision(status="eligible", resale_proceeds_value=value if present else None)


def _missing(field_key: str, message: str, *, strict: bool) -> MethodAEligibilityDecision:
    if strict:
        return MethodAEligibilityDecision(
            status="requires_more_info",
            reason=f"REQUIRES_MORE_INFO: {message}",
            missing_information=[field_key],
            review_required=True,
            calculation_blockers=[field_key],
        )
    return MethodAEligibilityDecision(
        status="requires_more_info",
        reason=message,
        warnings=[f"Advisory Method A warning: {message}"],
        review_required=True,
    )


def _combine_missing(
    decisions: list[MethodAEligibilityDecision],
    *,
    strict: bool,
) -> MethodAEligibilityDecision:
    missing: list[str] = []
    warnings: list[str] = []
    blockers: list[str] = []
    reasons: list[str] = []
    for decision in decisions:
        missing.extend(decision.missing_information)
        warnings.extend(decision.warnings)
        blockers.extend(decision.calculation_blockers)
        if decision.reason:
            reasons.append(decision.reason)
    if strict:
        reason = "REQUIRES_MORE_INFO: " + " ".join(
            reason.removeprefix("REQUIRES_MORE_INFO: ").strip() for reason in reasons
        )
        return MethodAEligibilityDecision(
            status="requires_more_info",
            reason=reason,
            missing_information=list(dict.fromkeys(missing)),
            review_required=True,
            calculation_blockers=list(dict.fromkeys([*blockers, *missing])),
        )
    return MethodAEligibilityDecision(
        status="requires_more_info",
        reason=" ".join(reasons) if reasons else None,
        warnings=list(dict.fromkeys(warnings)),
        missing_information=list(dict.fromkeys(missing)),
        review_required=True,
    )


def _not_applicable(reason: str, blockers: list[str]) -> MethodAEligibilityDecision:
    return MethodAEligibilityDecision(
        status="not_applicable",
        reason=reason,
        missing_information=blockers,
        review_required=True,
        calculation_blockers=[reason, *blockers],
    )


def _sale_for_export(val_input: ValuationInput) -> bool | None:
    return _fact(
        val_input,
        "sale_for_export_to_eu_confirmed",
        legacy_names=("sale_for_export",),
    )


def _requires_optional_article70_fact(
    val_input: ValuationInput,
    structured_names: tuple[str, ...],
    legacy_names: tuple[str, ...],
) -> bool:
    """Return whether an optional Article 70 fact is expected on this input.

    Args:
        val_input: Canonical valuation input.
        structured_names: Explicit Method A fields that imply the fact is modeled.
        legacy_names: Dynamic compatibility field names that imply the fact is modeled.

    Returns:
        ``True`` when structured facts or legacy fact attributes are present.

    Raises:
        None.
    """

    facts = val_input.method_a_eligibility
    if facts is not None and any(name in facts.model_fields_set for name in structured_names):
        return True
    return any(hasattr(val_input, legacy_name) for legacy_name in legacy_names)


def _fact(
    val_input: ValuationInput,
    field_name: str,
    *,
    legacy_names: tuple[str, ...],
) -> bool | None:
    facts = val_input.method_a_eligibility
    if facts is not None:
        value = getattr(facts, field_name)
        if value is not None:
            return bool(value)
    for legacy_name in legacy_names:
        if hasattr(val_input, legacy_name):
            value = getattr(val_input, legacy_name)
            if value is not None:
                return bool(value)
    return None


def _decimal_fact(
    val_input: ValuationInput,
    field_name: str,
    *,
    legacy_names: tuple[str, ...],
) -> Decimal | None:
    facts = val_input.method_a_eligibility
    if facts is not None:
        value = getattr(facts, field_name)
        if value is not None:
            return Decimal(str(value))
    for legacy_name in legacy_names:
        if hasattr(val_input, legacy_name):
            value = getattr(val_input, legacy_name)
            if value is not None:
                return Decimal(str(value))
    return None
