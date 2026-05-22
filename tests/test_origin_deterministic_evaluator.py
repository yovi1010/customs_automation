"""Focused tests for the deterministic rules-of-origin evaluator."""

from decimal import Decimal

import pytest

from customs_assistant.origin.deterministic_evaluator import (
    CriterionEvaluationStatus,
    CumulationClaim,
    DeterministicOriginEvaluationRequest,
    DeterministicOriginStatus,
    MaterialOriginStatus,
    OriginMaterial,
    PsrCriterionType,
    evaluate_origin_deterministically,
    parse_psr_rule,
)


def _material(
    hs_code: str,
    *,
    value: str | None = None,
    weight_kg: str | None = None,
    origin_status: MaterialOriginStatus = MaterialOriginStatus.NON_ORIGINATING,
    origin_country: str | None = None,
    description: str = "component",
) -> OriginMaterial:
    return OriginMaterial(
        hs_code=hs_code,
        description=description,
        value=Decimal(value) if value is not None else None,
        weight_kg=Decimal(weight_kg) if weight_kg is not None else None,
        origin_status=origin_status,
        origin_country=origin_country,
    )


def test_parse_psr_rule_splits_cth_and_max_nom_alternatives() -> None:
    parsed = parse_psr_rule("CTH; or MaxNOM 45 % (EXW).", hs_code="850110")

    assert len(parsed) == 2
    assert parsed[0].conditions[0].criterion_type == PsrCriterionType.CTH
    assert parsed[1].conditions[0].criterion_type == PsrCriterionType.MAX_NOM
    assert parsed[1].conditions[0].threshold_percent == Decimal("45")


def test_wholly_obtained_short_circuits_to_qualifies() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="030214",
            rule_text="Wholly obtained.",
            is_wholly_obtained=True,
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.selected_criterion == PsrCriterionType.WHOLLY_OBTAINED


@pytest.mark.parametrize(
    ("criterion", "product_hs", "material_hs", "expected_status"),
    [
        ("CC", "850110", "731815", DeterministicOriginStatus.LIKELY_QUALIFIES),
        ("CC", "850110", "853400", DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY),
        ("CTH", "850110", "850120", DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY),
        ("CTSH", "850110", "850120", DeterministicOriginStatus.LIKELY_QUALIFIES),
    ],
)
def test_tariff_shift_rules_are_evaluated_by_required_hs_level(
    criterion: str,
    product_hs: str,
    material_hs: str,
    expected_status: DeterministicOriginStatus,
) -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code=product_hs,
            rule_text=criterion,
            materials=[_material(material_hs)],
            manufacturing_operations=["substantial machining and final assembly"],
        )
    )

    assert result.status == expected_status


def test_insufficient_operations_block_origin_even_when_tariff_shift_would_pass() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH",
            materials=[_material("731815")],
            manufacturing_operations=["simple assembly", "repackaging"],
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY
    assert result.selected_criterion == PsrCriterionType.INSUFFICIENT_OPERATIONS


@pytest.mark.parametrize(
    ("material_value", "expected_status"),
    [
        ("35", DeterministicOriginStatus.LIKELY_QUALIFIES),
        ("45", DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY),
    ],
)
def test_max_non_originating_material_threshold(
    material_value: str, expected_status: DeterministicOriginStatus
) -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            materials=[_material("850120", value=material_value)],
            manufacturing_operations=["substantial production"],
        )
    )

    assert result.status == expected_status
    assert result.non_originating_value_percent == Decimal(f"{material_value}.00")


def test_value_added_threshold_uses_originating_share() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="870321",
            rule_text="RVC 55 % (FOB).",
            product_value=Decimal("100"),
            materials=[_material("870899", value="40")],
            manufacturing_operations=["vehicle manufacturing"],
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.selected_criterion == PsrCriterionType.VALUE_ADDED


def test_value_tolerance_can_rescue_failed_cth_rule() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            materials=[_material("850120", value="8")],
            manufacturing_operations=["substantial production"],
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.tolerance_applied is True
    assert result.selected_criterion == PsrCriterionType.TOLERANCE


def test_textile_weight_tolerance_can_rescue_specific_process_failure() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="620130",
            rule_text="Manufacture from yarn.",
            agreement_slug="uk_eu",
            total_weight_kg=Decimal("10"),
            materials=[_material("540761", weight_kg="0.6", description="non-originating fabric")],
            manufacturing_operations=["cut and sewn from fabric"],
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.tolerance_applied is True
    tolerance_checks = [
        check for check in result.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    ]
    assert tolerance_checks[0].status == CriterionEvaluationStatus.PASSED


def test_valid_cumulation_treats_material_as_originating() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="uk_eu",
            materials=[
                _material(
                    "850120",
                    origin_status=MaterialOriginStatus.CUMULATED,
                    origin_country="United Kingdom",
                    description="UK motor component",
                )
            ],
            manufacturing_operations=["substantial production"],
            cumulation=CumulationClaim(
                applied=True,
                supplier_declarations_available=True,
            ),
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.cumulation_applied is True
    assert result.non_originating_value == Decimal("0")


def test_missing_cumulation_proof_requires_more_information_when_needed() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="uk_eu",
            materials=[
                _material(
                    "850120",
                    origin_status=MaterialOriginStatus.CUMULATED,
                    origin_country="United Kingdom",
                    description="UK motor component",
                )
            ],
            manufacturing_operations=["substantial production"],
            cumulation=CumulationClaim(
                applied=True,
                supplier_declarations_available=False,
            ),
        )
    )

    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert "supplier declarations for cumulated materials" in result.missing_information


def test_unsupported_rule_returns_unsupported_contract_status() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="Compliance with appendix condition 7.",
            materials=[_material("731815")],
            manufacturing_operations=["substantial production"],
        )
    )

    assert result.status == DeterministicOriginStatus.UNSUPPORTED_RULE
    assert result.selected_criterion == PsrCriterionType.UNSUPPORTED
