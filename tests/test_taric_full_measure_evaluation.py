"""Order-independent evaluation of the full applicable TARIC measure set."""

from __future__ import annotations

from datetime import date
from itertools import permutations
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from customs_assistant.core.duty_service import TaricDutyMeasure, TaricDutyService
from customs_assistant.core.models import TaricConditionEvidence

BASE_DUTY = TaricDutyMeasure(
    measure_type_id=103,
    description="Third country duty",
    duty_expression="5.500 %",
    duty_rate=5.5,
    regulation_id="R0001/20",
    valid_from="2020-01-01",
    valid_to="2030-12-31",
    footnotes=("Base-duty footnote",),
)
SUSPENSION = TaricDutyMeasure(
    measure_type_id=112,
    description="Autonomous tariff suspension",
    duty_expression="0.000 %",
    duty_rate=0.0,
    regulation_id="R0002/20",
    valid_from="2020-01-01",
    valid_to="2025-12-31",
    footnotes=("Only for qualifying phosphoric acid",),
    conditions=("product_scope_confirmed",),
)


def test_satisfied_autonomous_suspension_sets_effective_rate_and_preserves_base() -> None:
    """A satisfied 0% suspension supersedes but does not erase the 5.5% base duty."""

    evaluation = TaricDutyService().evaluate_duty_measures(
        [BASE_DUTY, SUSPENSION],
        origin_country="CN",
        reference_date=date(2020, 10, 2),
        condition_evidence={"product_scope_confirmed": True},
    )

    assert evaluation.is_final is True
    assert evaluation.base_measure == BASE_DUTY
    assert evaluation.base_rate == 5.5
    assert evaluation.effective_measure == SUSPENSION
    assert evaluation.effective_rate == 0.0
    assert evaluation.effective_measure.measure_type_id == 112
    assert evaluation.effective_measure.regulation_id == "R0002/20"
    assert evaluation.effective_measure.valid_from == "2020-01-01"
    assert evaluation.effective_measure.valid_to == "2025-12-31"
    assert evaluation.effective_measure.footnotes == ("Only for qualifying phosphoric acid",)
    assert evaluation.effective_measure.conditions == ("product_scope_confirmed",)


def test_measure_order_cannot_change_effective_selection() -> None:
    """Provider response ordering must not affect the legal result."""

    service = TaricDutyService()
    selections: set[tuple[int | None, int | None, float | None]] = set()
    for ordered_measures in permutations([BASE_DUTY, SUSPENSION]):
        evaluation = service.evaluate_duty_measures(
            list(ordered_measures),
            origin_country="CN",
            reference_date=date(2020, 10, 2),
            condition_evidence={"product_scope_confirmed": True},
        )
        selections.add(
            (
                evaluation.base_measure.measure_type_id if evaluation.base_measure else None,
                (evaluation.effective_measure.measure_type_id if evaluation.effective_measure else None),
                evaluation.effective_rate,
            )
        )

    assert selections == {(103, 112, 0.0)}


def test_higher_preference_cannot_displace_lower_base_rate() -> None:
    """Applicable treatments compete with, rather than automatically replace, base duty."""

    preference = TaricDutyMeasure(
        measure_type_id=104,
        description="Tariff preference",
        duty_rate=8.0,
        conditions=("preference_proof",),
    )

    evaluation = TaricDutyService().evaluate_duty_measures(
        [preference, BASE_DUTY],
        origin_country="CN",
        reference_date=date(2020, 10, 2),
        condition_evidence={"preference_proof": True},
    )

    assert evaluation.effective_measure == BASE_DUTY
    assert evaluation.effective_rate == 5.5


def test_unresolved_conditional_measure_has_questions_and_no_final_rate() -> None:
    """Missing condition evidence prevents a conditional lower rate from becoming final."""

    evaluation = TaricDutyService().evaluate_duty_measures(
        [SUSPENSION, BASE_DUTY],
        origin_country="CN",
        reference_date=date(2020, 10, 2),
    )

    assert evaluation.is_final is False
    assert evaluation.base_rate == 5.5
    assert evaluation.effective_measure is None
    assert evaluation.effective_rate is None
    assert evaluation.conditional_measures == (SUSPENSION,)
    assert evaluation.reviewer_questions == (
        "Confirm TARIC condition 'product_scope_confirmed' for autonomous tariff suspension.",
    )


def test_deterministic_document_support_cannot_finalize_conditional_measure() -> None:
    """COA matching remains review evidence until a reviewer confirms applicability."""

    evidence = TaricConditionEvidence(
        condition_key="product_scope_confirmed",
        status="needs_review",
        reason="COA assay supports the threshold; reviewer confirmation required.",
        matched_attributes=["product_identity", "concentration"],
    )

    evaluation = TaricDutyService().evaluate_duty_measures(
        [BASE_DUTY, SUSPENSION],
        origin_country="CN",
        reference_date=date(2020, 10, 2),
        condition_evidence=[evidence],
    )

    assert evaluation.base_rate == 5.5
    assert evaluation.candidate_measure == BASE_DUTY
    assert evaluation.effective_rate is None
    assert evaluation.is_final is False
    assert evaluation.condition_evidence == (evidence,)


def test_llm_suggestion_cannot_be_marked_as_satisfied_condition() -> None:
    """An LLM suggestion cannot independently satisfy a legal TARIC condition."""

    with pytest.raises(ValidationError):
        TaricConditionEvidence(
            condition_key="product_scope_confirmed",
            status="satisfied",
            determination_source="llm_suggestion",
            reviewer_confirmed=False,
        )


def test_treatments_quotas_and_trade_remedies_are_preserved_not_overwritten() -> None:
    """Every applicable treatment family remains visible in the audit evaluation."""

    measures = [
        BASE_DUTY,
        TaricDutyMeasure(
            measure_type_id=104,
            description="Tariff preference",
            duty_rate=1.5,
            conditions=("preference_proof",),
        ),
        TaricDutyMeasure(
            measure_type_id=106,
            description="Customs Union Duty",
            duty_rate=0.0,
        ),
        TaricDutyMeasure(
            measure_type_id=122,
            description="Tariff quota",
            duty_rate=0.0,
            quota_order_number="09.1234",
            conditions=("quota_available",),
        ),
        TaricDutyMeasure(
            measure_type_id=552,
            description="Anti-dumping duty",
            duty_rate=12.3,
            additional_code="A999",
        ),
    ]

    evaluation = TaricDutyService().evaluate_duty_measures(
        measures,
        origin_country="TR",
        reference_date=date(2020, 10, 2),
        condition_evidence={"preference_proof": True, "quota_available": True},
    )

    assert evaluation.is_final is True
    assert evaluation.effective_measure is not None
    assert evaluation.effective_measure.measure_type_id == 106
    assert {measure.measure_type_id for measure in evaluation.applicable_treatments} == {
        104,
        106,
        122,
    }
    assert [measure.measure_type_id for measure in evaluation.trade_remedy_measures] == [552]
    assert evaluation.trade_remedy_measures[0].additional_code == "A999"


def test_parser_preserves_footnotes_conditions_and_quota_metadata() -> None:
    """Measure parsing keeps legal metadata needed for reviewer audit."""

    xml = """\
    <root>
      <measure>
        <measureTypeId>122</measureTypeId>
        <description>Tariff quota</description>
        <dutyRate>0.000 %</dutyRate>
        <regulationId>R0003/20</regulationId>
        <validityStartDate>2020-01-01</validityStartDate>
        <validityEndDate>2020-12-31</validityEndDate>
        <quotaOrderNumber>09.1234</quotaOrderNumber>
        <footnoteDescription>Subject to quota balance</footnoteDescription>
        <conditionDescription>Quota allocation confirmed</conditionDescription>
      </measure>
    </root>
    """

    measures = TaricDutyService()._parse_duty_measures(xml)

    assert len(measures) == 1
    assert measures[0].quota_order_number == "09.1234"
    assert measures[0].footnotes == ("Subject to quota balance",)
    assert measures[0].conditions == ("Quota allocation confirmed",)


@pytest.mark.asyncio
async def test_duty_result_exposes_full_measure_evaluation_audit() -> None:
    """The normal duty-result DTO retains base/effective rates and questions."""

    service = TaricDutyService()
    evaluation = service.evaluate_duty_measures(
        [BASE_DUTY, SUSPENSION],
        origin_country="CN",
        reference_date=date(2020, 10, 2),
        condition_evidence={"product_scope_confirmed": True},
    )
    service.get_duty_measure_evaluation = AsyncMock(return_value=evaluation)  # type: ignore[method-assign]
    service._fetch_regulatory_warnings = AsyncMock(return_value=[])  # type: ignore[method-assign]
    service._fetch_duty_expression = AsyncMock(return_value=None)  # type: ignore[method-assign]

    result = await service.get_duty_rate_with_warnings(
        "2809200010",
        "CN",
        reference_date=date(2020, 10, 2),
        condition_evidence={"product_scope_confirmed": True},
    )

    assert result.rate == 0.0
    assert result.base_rate == 5.5
    assert result.effective_rate == 0.0
    assert result.rate_is_final is True
    assert result.selected_measure == SUSPENSION
    assert result.measure_evaluation == evaluation


@pytest.mark.asyncio
async def test_specific_duty_remains_manual_without_becoming_a_final_rate() -> None:
    """Legacy manual-duty signaling survives while effective rate stays unresolved."""

    service = TaricDutyService()
    specific_duty = TaricDutyMeasure(
        measure_type_id=103,
        description="Third country specific duty",
        duty_expression="203.3 EUR/100 kg",
        requires_manual_calculation=True,
    )
    evaluation = service.evaluate_duty_measures(
        [specific_duty],
        origin_country="CN",
        reference_date=date(2020, 10, 2),
    )
    service.get_duty_measure_evaluation = AsyncMock(return_value=evaluation)  # type: ignore[method-assign]
    service._fetch_regulatory_warnings = AsyncMock(return_value=[])  # type: ignore[method-assign]
    service._fetch_duty_expression = AsyncMock(return_value=None)  # type: ignore[method-assign]

    result = await service.get_duty_rate_with_warnings(
        "1701991000",
        "CN",
        reference_date=date(2020, 10, 2),
    )

    assert result.rate == -1.0
    assert result.effective_rate is None
    assert result.rate_is_final is False
    assert result.selected_measure == specific_duty
    assert evaluation.candidate_measure == specific_duty
    assert evaluation.effective_measure is None
