"""Reproduce SPR-070 explicit duty-treatment resolution for A.TR evidence."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"

for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path in sys.path:
        sys.path.remove(path)

sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))


def main() -> None:
    """Run the SPR-070 duty-treatment reproduction."""

    from customs_assistant.batch.duty_treatment import (
        DUTY_TREATMENT_REVIEW,
        EU_TR_CUSTOMS_UNION_ATR,
        PREFERENTIAL_AGREEMENT,
        DutyTreatmentResolverInput,
        resolve_duty_treatment,
    )

    atr_result = resolve_duty_treatment(
        DutyTreatmentResolverInput(
            line_id="spr-070-repro",
            taric_code="3901209000",
            declaration_date=date(2026, 6, 20),
            import_member_state="EU",
            dispatch_country="Turkiye",
            non_preferential_origin="DE",
            proof_types=["A.TR"],
            customs_value=Decimal("1000"),
            default_duty_rate=Decimal("0"),
            taric_measure_type_id=106,
            taric_measure_description="Customs Union Duty",
            taric_measure_regulation_id="D0142/96",
            measure_source="fixture-2026-06-20",
        )
    )
    assert atr_result.treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert atr_result.duty_rate == Decimal("0")
    assert atr_result.duty_amount == Decimal("0.00")
    assert atr_result.review_required is False

    unsupported_atr_code = resolve_duty_treatment(
        DutyTreatmentResolverInput(
            line_id="spr-070-repro-unsupported-atr",
            taric_code="0101210000",
            declaration_date=date(2026, 6, 20),
            import_member_state="EU",
            dispatch_country="Turkiye",
            non_preferential_origin="DE",
            proof_types=["A.TR"],
            customs_value=Decimal("1000"),
            default_duty_rate=Decimal("6.5"),
            measure_source="fixture-2026-06-20",
        )
    )
    assert unsupported_atr_code.treatment_basis == DUTY_TREATMENT_REVIEW
    assert unsupported_atr_code.duty_rate == Decimal("6.5")
    assert unsupported_atr_code.duty_amount == Decimal("65.00")
    assert unsupported_atr_code.review_required is True

    missing_atr = resolve_duty_treatment(
        DutyTreatmentResolverInput(
            line_id="spr-070-repro",
            taric_code="3901209000",
            declaration_date=date(2026, 6, 20),
            import_member_state="EU",
            dispatch_country="Turkiye",
            non_preferential_origin="DE",
            proof_types=[],
            customs_value=Decimal("1000"),
            default_duty_rate=None,
            measure_source="fixture-2026-06-20",
        )
    )
    assert missing_atr.duty_rate is None
    assert missing_atr.duty_amount is None
    assert missing_atr.review_required is True

    preferential = resolve_duty_treatment(
        DutyTreatmentResolverInput(
            line_id="spr-070-repro-preference",
            taric_code="3901209000",
            declaration_date=date(2026, 6, 20),
            import_member_state="EU",
            dispatch_country="United Kingdom",
            non_preferential_origin="GB",
            proof_types=["statement_on_origin"],
            selected_agreement="EU-UK Trade and Cooperation Agreement",
            preference_eligible=True,
            customs_value=Decimal("1000"),
            default_duty_rate=None,
            measure_source="fixture-2026-06-20",
        )
    )
    assert preferential.treatment_basis == PREFERENTIAL_AGREEMENT
    assert preferential.duty_rate == Decimal("0")
    assert preferential.duty_amount == Decimal("0.00")
    assert preferential.review_required is False
    assert (
        "selected_agreement=EU-UK Trade and Cooperation Agreement"
        in preferential.evidence_used
    )

    unresolved_preference = resolve_duty_treatment(
        DutyTreatmentResolverInput(
            line_id="spr-070-repro-unresolved-preference",
            taric_code="3901209000",
            declaration_date=date(2026, 6, 20),
            import_member_state="EU",
            dispatch_country="United Kingdom",
            non_preferential_origin="GB",
            proof_types=["statement_on_origin"],
            selected_agreement="EU-UK Trade and Cooperation Agreement",
            preference_eligible=False,
            customs_value=Decimal("1000"),
            default_duty_rate=Decimal("6.5"),
            measure_source="fixture-2026-06-20",
        )
    )
    assert unresolved_preference.treatment_basis != PREFERENTIAL_AGREEMENT
    assert unresolved_preference.duty_rate == Decimal("6.5")
    assert unresolved_preference.duty_amount == Decimal("65.00")
    assert unresolved_preference.review_required is False

    print("SPR-070 reproduction passed")


if __name__ == "__main__":
    main()
