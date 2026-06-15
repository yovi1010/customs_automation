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
from customs_assistant.origin.rules_data import CumulationType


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


def test_parse_psr_rule_keeps_heading_list_or_inside_single_condition() -> None:
    """Bare ``or`` inside heading lists is not an alternative separator."""

    parsed = parse_psr_rule(
        "Manufacture from materials of heading 5208 or 5209.",
        hs_code="620342",
    )

    assert len(parsed) == 1
    assert parsed[0].raw_text == "Manufacture from materials of heading 5208 or 5209"
    assert parsed[0].conditions[0].criterion_type == PsrCriterionType.TEXTILE_PROCESS


def test_parse_psr_rule_except_heading_requires_manual_review() -> None:
    """Exclusion-bearing tariff-shift rules must not be relaxed to plain CTH."""

    parsed = parse_psr_rule(
        "Manufacture from materials of any heading except that of the product.",
        hs_code="850110",
    )

    assert len(parsed) == 1
    condition = parsed[0].conditions[0]
    assert condition.criterion_type == PsrCriterionType.UNSUPPORTED
    assert condition.excluded_headings == ["product_heading"]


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


@pytest.mark.parametrize("material_value", ["39.9", "40", "40.1"])
def test_max_nom_boundary_values_require_manual_review(material_value: str) -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            materials=[_material("850120", value=material_value)],
            manufacturing_operations=["substantial production"],
        )
    )

    max_nom_check = next(
        check
        for check in result.criterion_results
        if check.criterion_type == PsrCriterionType.MAX_NOM
    )
    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert max_nom_check.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert max_nom_check.reason_code == "threshold_boundary_manual_review"
    assert max_nom_check.rule_text == "MaxNOM 40 % (EXW)"
    assert "threshold_boundary_manual_review" in result.warnings


@pytest.mark.parametrize("value_basis", ["fob", "unknown"])
def test_max_nom_requires_exw_value_basis(value_basis: str) -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            value_basis=value_basis,
            materials=[_material("850120", value="35")],
            manufacturing_operations=["substantial production"],
        )
    )

    max_nom_check = next(
        check
        for check in result.criterion_results
        if check.criterion_type == PsrCriterionType.MAX_NOM
    )
    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert max_nom_check.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert max_nom_check.reason_code == "exw_value_basis_required"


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


@pytest.mark.parametrize("value_basis", ["fob", "unknown"])
def test_value_tolerance_requires_exw_value_basis(value_basis: str) -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            value_basis=value_basis,
            materials=[_material("850120", value="8")],
            manufacturing_operations=["substantial production"],
        )
    )

    tolerance_check = next(
        check for check in result.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert tolerance_check.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert tolerance_check.reason_code == "exw_value_basis_required"


@pytest.mark.parametrize(
    "materials",
    [
        [],
        [_material("540761", value="0", origin_status=MaterialOriginStatus.ORIGINATING)],
    ],
)
def test_tolerance_does_not_rescue_process_rule_without_non_conforming_materials(
    materials: list[OriginMaterial],
) -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="Manufacture from yarn.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            materials=materials,
            manufacturing_operations=["substantial production"],
        )
    )

    tolerance_check = next(
        check for check in result.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert result.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY
    assert tolerance_check.status == CriterionEvaluationStatus.FAILED
    assert tolerance_check.reason_code == "tolerance_requires_non_conforming_materials"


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


def test_textile_chapter_61_blocks_value_based_tolerance() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="610910",
            rule_text="CTH.",
            tolerance_percent=Decimal("10"),
            tolerance_basis="value_exw",
            product_value=Decimal("100"),
            materials=[_material("610990", value="5", description="non-originating shirt panel")],
            manufacturing_operations=["substantial sewing"],
        )
    )

    tolerance_check = next(
        check for check in result.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert tolerance_check.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert tolerance_check.reason_code == "textile_chapter_requires_weight_tolerance"


def test_textile_chapter_61_requires_weight_evidence_for_weight_tolerance() -> None:
    missing = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="610910",
            rule_text="Manufacture from yarn.",
            agreement_slug="uk_eu",
            materials=[_material("540761", description="non-originating fabric")],
            manufacturing_operations=["cut and sewn from fabric"],
        )
    )
    supplied = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="610910",
            rule_text="Manufacture from yarn.",
            agreement_slug="uk_eu",
            total_weight_kg=Decimal("10"),
            materials=[_material("540761", weight_kg="0.6", description="non-originating fabric")],
            manufacturing_operations=["cut and sewn from fabric"],
        )
    )

    missing_tolerance = next(
        check for check in missing.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    supplied_tolerance = next(
        check for check in supplied.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert missing.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert missing_tolerance.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert supplied.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert supplied_tolerance.status == CriterionEvaluationStatus.PASSED


def test_agricultural_chapter_20_follows_configured_same_heading_rule() -> None:
    same_heading = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            materials=[_material("200110", value="5", description="non-originating prepared vegetables")],
            manufacturing_operations=["substantial processing"],
        )
    )
    different_heading = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables.",
            agreement_slug="uk_eu",
            product_value=Decimal("100"),
            materials=[_material("080810", value="5", description="non-originating apples")],
            manufacturing_operations=["substantial processing"],
        )
    )

    failed_tolerance = next(
        check
        for check in different_heading.criterion_results
        if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert same_heading.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert same_heading.tolerance_applied is True
    assert failed_tolerance.reason_code == "agricultural_tolerance_same_heading_only"
    assert different_heading.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY


def test_explicit_agricultural_tolerance_obeys_agreement_restriction() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables. Tolerance 10%.",
            agreement_slug="uk_eu",
            tolerance_percent=Decimal("10"),
            product_value=Decimal("100"),
            materials=[_material("080810", value="5", description="non-originating apples")],
            manufacturing_operations=["substantial processing"],
        )
    )

    tolerance_check = next(
        check for check in result.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert result.status == DeterministicOriginStatus.LIKELY_DOES_NOT_QUALIFY
    assert tolerance_check.reason_code == "agricultural_tolerance_same_heading_only"


def test_explicit_agricultural_tolerance_without_agreement_requires_review() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="200190",
            rule_text="Manufacture from fresh vegetables. Tolerance 10%.",
            product_value=Decimal("100"),
            materials=[_material("200110", value="5", description="non-originating prepared vegetables")],
            manufacturing_operations=["substantial processing"],
        )
    )

    tolerance_check = next(
        check for check in result.criterion_results if check.criterion_type == PsrCriterionType.TOLERANCE
    )
    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert tolerance_check.status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert tolerance_check.reason_code == "agricultural_tolerance_requires_agreement_rule"


def test_origin_result_includes_raw_rule_text_and_boundary_warning() -> None:
    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH; or MaxNOM 40 % (EXW).",
            product_value=Decimal("100"),
            materials=[_material("850120", value="40")],
            manufacturing_operations=["substantial production"],
        )
    )

    max_nom_check = next(
        check
        for check in result.criterion_results
        if check.criterion_type == PsrCriterionType.MAX_NOM
    )
    assert result.rule_text == "CTH; or MaxNOM 40 % (EXW)."
    assert max_nom_check.rule_text == "MaxNOM 40 % (EXW)"
    assert max_nom_check.reason_code == "threshold_boundary_manual_review"
    assert "threshold_boundary_manual_review" in result.warnings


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


def test_pem_diagonal_cumulation_requires_partner_proof_before_claim() -> None:
    """PEM diagonal cumulation cannot confidently pass without partner proof."""

    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="pem_2023",
            materials=[
                _material(
                    "850120",
                    origin_status=MaterialOriginStatus.CUMULATED,
                    origin_country="Switzerland",
                    description="Swiss motor component",
                )
            ],
            manufacturing_operations=["substantial production"],
            cumulation=CumulationClaim(
                applied=True,
                cumulation_type=CumulationType.DIAGONAL,
                supplier_declarations_available=True,
                partner_origin_proof_available=False,
                pem_rule_compatibility_confirmed=True,
            ),
        )
    )

    assert result.status == DeterministicOriginStatus.REQUIRES_MORE_INFO
    assert "proof of origin from cumulating partner" in result.missing_information
    assert result.cumulation_applied is False


@pytest.mark.integration
def test_pem_diagonal_cumulation_with_proof_and_compatibility_can_pass() -> None:
    """PEM diagonal cumulation passes when partner proof and compatibility are present."""

    result = evaluate_origin_deterministically(
        DeterministicOriginEvaluationRequest(
            hs_code="850110",
            rule_text="CTH.",
            agreement_slug="pem_2023",
            materials=[
                _material(
                    "850120",
                    origin_status=MaterialOriginStatus.CUMULATED,
                    origin_country="Switzerland",
                    description="Swiss motor component",
                )
            ],
            manufacturing_operations=["substantial production"],
            cumulation=CumulationClaim(
                applied=True,
                cumulation_type=CumulationType.DIAGONAL,
                supplier_declarations_available=True,
                partner_origin_proof_available=True,
                pem_rule_compatibility_confirmed=True,
            ),
        )
    )

    assert result.status == DeterministicOriginStatus.LIKELY_QUALIFIES
    assert result.cumulation_applied is True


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
    assert "manual legal review of unsupported PSR text" in result.missing_information
    unsupported_checks = [
        check
        for check in result.criterion_results
        if check.criterion_type == PsrCriterionType.UNSUPPORTED
    ]
    assert unsupported_checks
    assert unsupported_checks[0].status == CriterionEvaluationStatus.REQUIRES_MORE_INFO
    assert unsupported_checks[0].missing_information == [
        "manual legal review of unsupported PSR text"
    ]
