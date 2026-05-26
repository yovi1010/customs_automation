"""Reproduce CA-P1-013 origin tolerance boundary and exception gaps."""

from decimal import Decimal

from customs_assistant.origin.deterministic_evaluator import (
    CriterionEvaluationStatus,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    PsrCriterionType,
    evaluate_origin_deterministically,
)


def _material(
    hs_code: str,
    *,
    value: str | None = None,
    weight_kg: str | None = None,
) -> OriginMaterial:
    """Build a non-originating material for reproduction assertions.

    Args:
        hs_code: Material HS code.
        value: Optional material value.
        weight_kg: Optional material weight.

    Returns:
        Origin material test fact.

    Raises:
        ValueError: If the model rejects the supplied values.
    """

    return OriginMaterial(
        hs_code=hs_code,
        description="component",
        value=Decimal(value) if value is not None else None,
        weight_kg=Decimal(weight_kg) if weight_kg is not None else None,
        origin_status=MaterialOriginStatus.NON_ORIGINATING,
    )


def main() -> None:
    """Fail until CA-P1-013 review gates are modeled."""

    non_exw_max_nom = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            value_basis="fob",
            materials=[_material("850120", value="35")],
            manufacturing_operations=["substantial production"],
        )
    )
    if non_exw_max_nom.status != DeterministicOriginStatus.REQUIRES_MORE_INFO:
        raise AssertionError("MaxNOM on an EXW basis should reject non-EXW product values")

    boundary = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            materials=[_material("850120", value="40")],
            manufacturing_operations=["substantial production"],
        )
    )
    if boundary.status != DeterministicOriginStatus.REQUIRES_MORE_INFO:
        raise AssertionError("Exact MaxNOM boundary should require manual review")
    if "threshold_boundary_manual_review" not in boundary.warnings:
        raise AssertionError("Boundary result should carry the boundary warning code")

    textile = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="610910",
            rule_text="CTH.",
            tolerance_percent=Decimal("10"),
            tolerance_basis="value_exw",
            product_value=Decimal("100"),
            materials=[_material("610990", value="5")],
            manufacturing_operations=["substantial sewing"],
        )
    )
    tolerance_check = next(
        result
        for result in textile.criterion_results
        if result.criterion_type == PsrCriterionType.TOLERANCE
    )
    if tolerance_check.status != CriterionEvaluationStatus.REQUIRES_MORE_INFO:
        raise AssertionError("Textile value tolerance should be blocked")
    if tolerance_check.reason_code != "textile_chapter_requires_weight_tolerance":
        raise AssertionError("Textile tolerance block should expose the reason code")

    no_materials = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="Manufacture from yarn.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            materials=[],
            manufacturing_operations=["substantial production"],
        )
    )
    if no_materials.status != DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY:
        raise AssertionError("Tolerance must not waive a process PSR with no non-conforming materials")

    agricultural = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            materials=[_material("080810", value="5")],
            manufacturing_operations=["substantial processing"],
        )
    )
    if agricultural.status == DeterministicOriginStatus.LIKELY_QUALIFIES:
        raise AssertionError("Chapter 20 tolerance should follow configured agri restrictions")

    explicit_agricultural = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables. Tolerance 10%.",
            product_value=Decimal("100"),
            materials=[_material("200110", value="5")],
            manufacturing_operations=["substantial processing"],
        )
    )
    if explicit_agricultural.status != DeterministicOriginStatus.REQUIRES_MORE_INFO:
        raise AssertionError("Explicit agricultural tolerance needs agreement-backed restrictions")


if __name__ == "__main__":
    main()
