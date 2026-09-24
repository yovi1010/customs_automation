"""Synthetic duty estimates never call external providers."""

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.batch.duty_estimate import build_duty_estimate
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.core.duty_service import TaricDutyMeasure, TaricDutyService
from customs_assistant.core.regulatory_context import TaricRegulatoryContext


def enrichment(measures, evidence=None):
    evaluation = TaricDutyService().evaluate_duty_measures(
        measures,
        origin_country="CN",
        reference_date=date(2026, 7, 28),
        condition_evidence=evidence,
    )
    return DeclarationTaricEnrichment(
        line_id="line-1",
        taric_code="3901209000",
        origin_country="CN",
        regulatory_context=TaricRegulatoryContext(
            effective_date=date(2026, 7, 28),
            origin_country="CN",
            destination_country="BG",
        ),
        base_duty_rate=evaluation.base_rate,
        duty_measure_evaluation=evaluation,
        discovery_status="checked",
        applicability_status="needs_review",
        status="not_checked",
        measure_source="taric",
    )


def base(rate=6.5, **kwargs):
    return TaricDutyMeasure(measure_type_id=103, duty_rate=rate, **kwargs)


def estimate(data, value="25712.50", **kwargs):
    return build_duty_estimate(data, customs_value=Decimal(value) if value else None, currency="EUR", **kwargs)


def test_missing_procedure_does_not_hide_standard_rate_or_estimate():
    result = estimate(enrichment([base()]))
    assert result.standard_rate == Decimal("6.5")
    assert result.standard_amount == Decimal("1671.31")
    assert result.estimated_amount == Decimal("1671.31")
    assert "free_circulation_assumption" in result.notices


def test_conditional_preference_shows_saving_without_applying_it():
    pref = TaricDutyMeasure(measure_type_id=142, duty_rate=0, conditions=("proof",))
    result = estimate(enrichment([base(), pref]))
    assert result.estimated_amount == Decimal("1671.31")
    option = next(c for c in result.components if c.kind == "treatment")
    assert option.status == "conditional"
    assert option.amount == Decimal("0.00")
    assert option.adjustment == Decimal("-1671.31")
    assert option.conditions == ["proof"]


def test_verified_reduction_and_addition_are_calculated_separately():
    pref = TaricDutyMeasure(measure_type_id=142, duty_rate=2, conditions=("proof",))
    add = TaricDutyMeasure(measure_type_id=551, duty_rate=10, regulation_id="R1")
    result = estimate(enrichment([base(), pref, add], {"proof": True}), value="1000")
    assert result.estimated_amount == Decimal("120.00")
    assert [(c.kind, c.amount) for c in result.components if c.status == "included"] == [
        ("treatment", Decimal("20.00")),
        ("addition", Decimal("100.00")),
    ]


def test_unverified_additional_code_prevents_incomplete_total():
    add = TaricDutyMeasure(measure_type_id=551, duty_rate=10, additional_code="A123")
    result = estimate(enrichment([base(), add]))
    assert result.standard_amount is not None
    assert result.estimated_amount is None
    assert "additions_unresolved" in result.notices


def test_excluded_and_duplicate_measures_are_not_added():
    add = TaricDutyMeasure(measure_type_id=551, duty_rate=10, conditions=("manufacturer",))
    result = estimate(enrichment([base(), add, add], {"manufacturer": False}), value="1000")
    assert result.estimated_amount == Decimal("65.00")
    assert len([c for c in result.components if c.kind == "addition"]) == 1


@pytest.mark.parametrize("value", [None, "NaN", "Infinity", "-1"])
def test_missing_or_invalid_value_never_becomes_zero(value):
    result = estimate(enrichment([base()]), value=value)
    assert result.standard_rate == Decimal("6.5")
    assert result.estimated_amount is None


def test_round_half_up_and_zero_rate():
    assert estimate(enrichment([base(5)]), value="0.10").estimated_amount == Decimal("0.01")
    assert estimate(enrichment([base(0)]), value="100").estimated_amount == Decimal("0.00")


def test_displayed_saving_reconciles_with_rounded_component_amounts():
    pref = TaricDutyMeasure(measure_type_id=142, duty_rate=10.4, conditions=("proof",))
    result = estimate(enrichment([base(10.5), pref], {"proof": True}), value="1")
    treatment = next(component for component in result.components if component.kind == "treatment")
    assert result.standard_amount == Decimal("0.11")
    assert treatment.amount == Decimal("0.10")
    assert treatment.adjustment == Decimal("-0.01")


def test_manual_rate_uses_the_same_decimal_rounding():
    from customs_assistant.batch.draft_duty import recalculate_line_duty_amount
    from customs_assistant.batch.models import ProcessedLineItem

    item = ProcessedLineItem(line_number=1, description="Synthetic", customs_value=53.5, duty_rate=5)
    recalculate_line_duty_amount(item)
    assert item.duty_amount == 2.68


@pytest.mark.parametrize("text", ["NaN", "Infinity"])
def test_nonfinite_manual_rates_are_rejected(text):
    from customs_assistant.batch.draft_duty import parse_duty_percent

    with pytest.raises(ValueError):
        parse_duty_percent(text)


def test_compound_expression_uses_explicit_matching_quantity():
    measure = base(None, duty_expression="5 % + 20 EUR / 100 kg", requires_manual_calculation=True)
    result = estimate(enrichment([measure]), value="1000", quantity=Decimal("500"), quantity_unit="kg")
    assert result.standard_amount == Decimal("150.00")
    assert result.estimated_amount == Decimal("150.00")


def test_unsupported_formula_never_uses_only_percentage():
    measure = base(5, duty_expression="5 % MIN 20 EUR / 100 kg")
    assert estimate(enrichment([measure])).estimated_amount is None


def test_snapshot_round_trip_retains_conditions_and_regulation():
    data = enrichment([base(regulation_id="R1", conditions=("C1",))])
    restored = DeclarationTaricEnrichment.model_validate_json(data.model_dump_json())
    assert restored.duty_measure_evaluation == data.duty_measure_evaluation


def test_legacy_snapshot_can_show_base_but_does_not_claim_complete_total():
    data = enrichment([base()])
    data.duty_measure_evaluation = None
    result = estimate(data)
    assert result.standard_amount == Decimal("1671.31")
    assert result.estimated_amount is None
    assert "refresh_breakdown" in result.notices


@pytest.mark.parametrize("lang", ["en", "bg"])
def test_draft_renders_estimate_with_source_and_does_not_fill_manual_rate(lang):
    from types import SimpleNamespace

    from fasthtml.common import to_xml

    from app.i18n import set_lang
    from app.pages.batch_flow.draft import _duty_cell
    from customs_assistant.batch.models import ProcessedLineItem

    set_lang(lang)
    data = enrichment([base()])
    item = ProcessedLineItem(
        line_number=1,
        line_id="line-1",
        description="Synthetic resin",
        taric_code=data.taric_code,
        origin_country="CN",
        customs_value=25712.50,
        currency="EUR",
        duty_taric_snapshot=data,
    )
    job = SimpleNamespace(regulatory_context=data.regulatory_context)
    html = to_xml(_duty_cell("test", item, job=job))
    assert "6.5%" in html and "1,671.31 EUR" in html
    assert "2026-07-28" in html and "SimDate=20260728" in html
    assert 'value="6.5"' not in html
    assert "flow.duty_estimate_" not in html
    item.taric_code = "3917219000"
    assert "1,671.31" not in to_xml(_duty_cell("test", item, job=job))
    item.taric_code = data.taric_code
    job.decision_outputs_stale = True
    assert "1,671.31" not in to_xml(_duty_cell("test", item, job=job))
    set_lang("en")


@pytest.mark.asyncio
async def test_draft_lookup_persists_snapshot_without_approving_duty():
    from customs_assistant.batch.draft_duty import refresh_line_duty_from_taric
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.core.duty_service import DutyResult

    data = enrichment([base()])

    class Provider:
        async def get_duty_rate_with_warnings(self, *args, **kwargs):
            return DutyResult(rate=6.5, base_rate=6.5, source="taric", measure_evaluation=data.duty_measure_evaluation)

    item = ProcessedLineItem(
        line_number=1,
        line_id="line-1",
        description="Synthetic resin",
        taric_code=data.taric_code,
        origin_country="CN",
        customs_value=25712.50,
        currency="EUR",
    )
    await refresh_line_duty_from_taric(item, duty_service=Provider(), regulatory_context=data.regulatory_context)
    restored = ProcessedLineItem.model_validate_json(item.model_dump_json())
    assert restored.duty_taric_snapshot.duty_measure_evaluation.base_rate == 6.5
    assert restored.duty_amount is None
    assert estimate(restored.duty_taric_snapshot).estimated_amount == Decimal("1671.31")


def test_multiple_remedy_alternatives_do_not_produce_a_false_total():
    result = estimate(
        enrichment(
            [
                base(),
                TaricDutyMeasure(measure_type_id=551, duty_rate=10),
                TaricDutyMeasure(measure_type_id=552, duty_rate=15),
            ]
        )
    )
    assert result.estimated_amount is None


def test_unparsed_additional_risk_blocks_total():
    from customs_assistant.core.models import TaricMeasureRisk

    data = enrichment([base()])
    data.measure_risks = [TaricMeasureRisk(label="Synthetic remedy", risk_category="add_cvd", measure_type_id=552)]
    assert estimate(data).estimated_amount is None


def test_specific_currency_mismatch_and_missing_quantity_block_total():
    measure = base(None, duty_expression="20 USD / 100 kg", requires_manual_calculation=True)
    assert estimate(enrichment([measure]), quantity=Decimal(500), quantity_unit="kg").estimated_amount is None
    measure = base(None, duty_expression="20 EUR / 100 kg", requires_manual_calculation=True)
    assert estimate(enrichment([measure])).estimated_amount is None


def test_mass_and_supplementary_units_are_not_confused():
    measure = base(None, duty_expression="20 EUR / piece", requires_manual_calculation=True)
    result = estimate(enrichment([measure]), quantity=Decimal(10), quantity_unit="piece", net_mass=Decimal(500))
    assert result.estimated_amount == Decimal("200.00")


def test_special_procedure_and_different_lookup_geography_require_review():
    data = enrichment([base()])
    data.regulatory_context.customs_procedure = "5100"
    result = estimate(data)
    assert result.estimated_amount is None and "procedure_review" in result.notices
    data.regulatory_context.customs_procedure = None
    data.duty_treatment_country = "TR"
    result = estimate(data)
    assert result.estimated_amount is None and "geography_review" in result.notices


def test_unknown_measure_and_no_measure_never_imply_zero():
    assert estimate(enrichment([])).estimated_amount is None
    result = estimate(enrichment([TaricDutyMeasure(measure_type_id=999, duty_rate=0)]))
    assert result.standard_rate is None and result.estimated_amount is None


def test_footnotes_and_customs_union_proof_cannot_be_silently_satisfied():
    cu = TaricDutyMeasure(measure_type_id=106, duty_rate=0)
    result = estimate(enrichment([base(), cu]))
    assert result.estimated_amount == Decimal("1671.31")
    assert next(c for c in result.components if c.kind == "treatment").status == "conditional"
    assert estimate(enrichment([base(footnotes=("CD1",))])).estimated_amount is None


def test_draft_refresh_route_saves_and_renders_the_new_snapshot(monkeypatch):
    from unittest.mock import AsyncMock
    from customs_assistant.core.duty_service import TaricDutyService, DeclarabilityCheckResult, DeclarabilityStatus
    monkeypatch.setattr(TaricDutyService, "check_declarable_status", AsyncMock(
        return_value=DeclarabilityCheckResult("3901209000", True, DeclarabilityStatus.AVAILABLE)))
    from starlette.testclient import TestClient

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.duty_service import DutyResult
    from tests.batch_session_scope import bind_job_to_client
    from tests.test_flow_draft_duty_override import _complete_job

    data = enrichment([base()])

    class Provider:
        async def get_duty_rate_with_warnings(self, *args, **kwargs):
            return DutyResult(rate=6.5, base_rate=6.5, source="taric", measure_evaluation=data.duty_measure_evaluation)

    monkeypatch.setattr("customs_assistant.batch.draft_duty.TaricDutyService", Provider)
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _complete_job("synthetic-estimate-route")
    job.regulatory_context = data.regulatory_context
    job.items[0].origin_country = "CN"
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override", data={"kind": "taric", "value": "3901209000"}
        )
        stored = processor.get_job(job.job_id, owner_id=job.owner_id, tenant_id="default")
    assert response.status_code == 200
    assert "1,671.31 EUR" in response.text
    assert "SimDate=20260728" in response.text
    assert stored.items[0].duty_taric_snapshot.duty_measure_evaluation.base_rate == 6.5
    assert stored.items[0].duty_amount is None
