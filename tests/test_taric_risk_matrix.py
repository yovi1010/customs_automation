"""Tests for the shared TARIC declaration risk matrix."""

from customs_assistant.core.taric_risk_matrix import (
    TaricMeasureRiskMatrixInput,
    evaluate_taric_measure_risk,
)


def test_risk_matrix_maps_add_cvd_to_manufacturer_controls() -> None:
    """ADD/CVD measures require manufacturer, additional-code, and signoff controls."""

    decision = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=551,
            label="Provisional anti-dumping duty",
            additional_code="A777",
            manufacturer_name="Example Fasteners Ltd",
        )
    )

    assert decision.risk_category == "add_cvd"
    assert decision.severity == "review_required"
    assert decision.add_cvd_exposure is True
    assert decision.review_fields == [
        "manufacturer",
        "additional_taric_code",
        "manual_signoff",
    ]
    assert decision.controls == [
        "manufacturer",
        "additional_taric_code",
        "manual_signoff",
    ]


def test_risk_matrix_maps_quota_licence_controls() -> None:
    """Quota measures require claim confirmation plus licence/proof evidence."""

    decision = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=122,
            label="Tariff-rate quota",
            quota_order_number="09.1234",
            document_type_code="L",
            document_code="L001",
            document_description="Import licence AGRIM",
        )
    )

    assert decision.risk_category == "quota"
    assert decision.quota_exposure is True
    assert decision.licence_required is True
    assert decision.review_fields == [
        "quota_claimed",
        "proof_or_licence_present",
        "manual_signoff",
    ]


def test_risk_matrix_blocks_prohibitions_and_keeps_surveillance_review() -> None:
    """Blocking and non-blocking review controls stay distinct."""

    generic_restriction = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=277,
            label="Prohibition/restriction",
        )
    )
    blocked = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=277,
            label="Prohibition/restriction",
            description="Import prohibition for this origin.",
        )
    )
    surveillance = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=999,
            label="Surveillance measure",
            description="Prior surveillance document must be reviewed.",
            document_code="Y900",
        )
    )

    assert generic_restriction.risk_category == "restriction"
    assert generic_restriction.severity == "review_required"
    assert generic_restriction.blocked is False
    assert blocked.risk_category == "prohibition"
    assert blocked.severity == "blocked"
    assert blocked.blocked is True
    assert "blocked_measure" in blocked.controls
    assert surveillance.risk_category == "surveillance"
    assert surveillance.blocked is False
    assert "surveillance_review" in surveillance.controls


def test_risk_matrix_marks_suspension_for_manual_review() -> None:
    """Tariff suspension measures remain non-blocking but require signoff."""

    decision = evaluate_taric_measure_risk(
        TaricMeasureRiskMatrixInput(
            measure_type_id=999,
            label="Autonomous tariff suspension",
            description="Suspension applies subject to end-use review.",
        )
    )

    assert decision.risk_category == "suspension"
    assert decision.severity == "review_required"
    assert decision.blocked is False
    assert decision.review_fields == ["manual_signoff"]
    assert "suspension_review" in decision.controls
