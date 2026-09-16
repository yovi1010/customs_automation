"""Invoice-based draft estimates retain uncertainty and exact currency arithmetic."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from customs_assistant.batch.draft_valuation import DraftValuationState, build_draft_valuation
from customs_assistant.valuation.currency_service import CustomsExchangeRateQuote


def quote(currency="USD", rate="0.9"):
    return CustomsExchangeRateQuote(
        transaction_currency=currency,
        declaration_currency="EUR",
        requested_customs_date=date(2026, 9, 11),
        customs_reference_date=date(2026, 8, 19),
        observed_source_date=date(2026, 8, 19),
        rate=Decimal(rate),
        source="synthetic",
        status="available",
    )


def item(currency="USD", **changes):
    fields = dict(
        invoice_value=19800,
        currency=currency,
        customs_value=None,
        declaration_valuation_worksheet=None,
        draft_valuation_state=None,
    )
    fields.update(changes)
    return SimpleNamespace(**fields)


def test_missing_costs_are_zero_draft_adjustments_with_review_flags():
    view = build_draft_valuation(item(draft_valuation_state=DraftValuationState(quote=quote())), date(2026, 9, 11))
    assert view.total_eur == Decimal("17820.00")
    assert view.transport_eur == 0
    assert view.insurance_eur == 0
    assert view.unconfirmed_costs == ("transport", "insurance")


def test_editing_transport_recalculates_without_approving_valuation():
    view = build_draft_valuation(
        item(draft_valuation_state=DraftValuationState(quote=quote(), transport_eur=100)), date(2026, 9, 11)
    )
    assert view.total_eur == Decimal("17920.00")
    assert "transport" not in view.unconfirmed_costs
    assert view.is_estimate


def test_missing_or_wrong_date_fx_never_becomes_zero_customs_value():
    for state in [None, DraftValuationState(quote=quote())]:
        view = build_draft_valuation(item(customs_value=0, draft_valuation_state=state), date(2026, 9, 12))
        assert view.total_eur is None
        assert view.needs_rate


def test_eur_invoice_requires_no_quote():
    assert build_draft_valuation(item(currency="EUR"), date(2026, 9, 11)).total_eur == Decimal("19800.00")


def test_draft_uses_credit_adjusted_worksheet_base_without_reducing_source_line():
    from customs_assistant.core.models import ValuationInput

    row = item(invoice_value=8500, draft_valuation_state=DraftValuationState(quote=quote()),
               declaration_valuation_worksheet=SimpleNamespace(
                   valuation_input=ValuationInput(base_price=8400, currency="USD", invoice_date=date(2026, 9, 11))))
    view = build_draft_valuation(row, date(2026, 9, 11))
    assert view.invoice_amount == Decimal("8400")
    assert view.total_eur == Decimal("7560.00")
    assert row.invoice_value == 8500


def test_invalid_adjustments_are_rejected():
    import pytest

    for amount in ["-1", "NaN", "Infinity"]:
        with pytest.raises(ValueError):
            DraftValuationState(transport_eur=amount)


def test_completed_valuation_preserves_other_adjustments_and_replaces_allocated_costs():
    from customs_assistant.core.models import ValuationInput

    inputs = ValuationInput(
        base_price=19800,
        currency="USD",
        invoice_date=date(2026, 9, 11),
        additions={"transport_to_border": 100, "insurance": 20},
    )
    line = SimpleNamespace(
        valuation_input=inputs,
        currency_conversion=SimpleNamespace(invoice_date=date(2026, 9, 11), exchange_rate=Decimal("0.9")),
        valuation_result=SimpleNamespace(
            currency="EUR", customs_value=Decimal("17960"), valuation_method="Article 70", finality="provisional"
        ),
    )
    row = item(declaration_valuation_worksheet=line, draft_valuation_state=DraftValuationState(quote=quote()))
    assert build_draft_valuation(row, date(2026, 9, 11)).total_eur == Decimal("17960")
    row.draft_valuation_state.transport_eur = Decimal("200")
    assert build_draft_valuation(row, date(2026, 9, 11)).total_eur == Decimal("18070")


def test_missing_fx_sheet_allows_manual_amounts_and_never_displays_zero():
    from bs4 import BeautifulSoup
    from fasthtml.core import to_xml

    from app.i18n import set_lang
    from app.pages.batch_flow.draft import render_value_sheet
    from customs_assistant.batch.models import ProcessedLineItem

    set_lang("en")
    row = ProcessedLineItem(
        line_number=1, description="Synthetic", invoice_value=19800, currency="USD", customs_value=0
    )
    doc = BeautifulSoup(to_xml(render_value_sheet("test", row)), "html.parser")
    assert not doc.select_one('button[type="submit"][disabled]')
    assert doc.select_one('input[name="invoice_amount"]')['value'] == "19800.00"
    assert doc.select_one('input[name="invoice_eur"]')['value'] == ""
    assert "EUR —" in doc.text and "USD 0.00" not in doc.text
    assert "Retry exchange rate" in doc.text


def test_requires_input_result_does_not_project_zero_as_a_customs_value():
    from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
    from customs_assistant.batch.document_intelligence import DocumentBundle
    from customs_assistant.batch.models import BatchJob, ProcessedLineItem
    from customs_assistant.core.models import ValuationCascadeReview, ValuationInput, ValuationResult
    from customs_assistant.valuation.declaration_worksheet import (
        DeclarationValuationCurrencyConversion,
        DeclarationValuationLineWorksheet,
    )

    row = ProcessedLineItem(line_number=1, description="Synthetic")
    worksheet = DeclarationValuationLineWorksheet(
        line_id="synthetic-1",
        description="Synthetic",
        valuation_input=ValuationInput(base_price=19800, currency="USD", invoice_date=date(2026, 9, 11)),
        valuation_result=ValuationResult(
            transaction_value=19800,
            currency="USD",
            customs_value=0,
            valuation_method="Requires More Information",
            finality="requires_input",
            missing_information=["freight_to_eu_border"],
        ),
        cascade_review=ValuationCascadeReview(),
        currency_conversion=DeclarationValuationCurrencyConversion(
            source_currency="USD", invoice_date=date(2026, 9, 11)
        ),
    )
    job = BatchJob(job_id="incomplete-estimate", items=[row])
    BatchDecisionPipeline()._apply_declaration_valuation_to_item(
        row, worksheet, job=job, bundle=DocumentBundle(), language="en"
    )
    assert row.customs_value is None
    assert "freight_to_eu_border" in row.missing_information


def test_valuation_preserves_goods_amount_separate_from_credit_adjusted_base():
    from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
    from customs_assistant.batch.document_intelligence import DocumentBundle
    from customs_assistant.batch.models import BatchJob, ProcessedLineItem
    from customs_assistant.core.models import ValuationCascadeReview, ValuationInput, ValuationResult
    from customs_assistant.valuation.declaration_worksheet import (
        DeclarationValuationCurrencyConversion,
        DeclarationValuationLineWorksheet,
    )

    row = ProcessedLineItem(line_number=1, description="Synthetic", invoice_value=20000, currency="USD")
    worksheet = DeclarationValuationLineWorksheet(
        line_id="synthetic-1",
        description="Synthetic",
        valuation_input=ValuationInput(base_price=19800, currency="USD", invoice_date=date(2026, 9, 11)),
        valuation_result=ValuationResult(
            transaction_value=19800,
            currency="USD",
            customs_value=0,
            valuation_method="Requires More Information",
            finality="requires_input",
            missing_information=["freight_to_eu_border"],
        ),
        cascade_review=ValuationCascadeReview(),
        currency_conversion=DeclarationValuationCurrencyConversion(
            source_currency="USD", invoice_date=date(2026, 9, 11)
        ),
    )
    job = BatchJob(job_id="incomplete-estimate", items=[row])
    BatchDecisionPipeline()._apply_declaration_valuation_to_item(
        row, worksheet, job=job, bundle=DocumentBundle(), language="en"
    )
    assert row.invoice_value == 20000
    assert row.currency == "USD"
    assert row.declaration_valuation_worksheet.valuation_input.base_price == 19800
    assert row.customs_value is None
    assert "freight_to_eu_border" in row.missing_information


def test_refresh_preserves_draft_cost_only_for_matching_source_identity():
    from customs_assistant.batch.models import BatchReviewerOverrideRecord, ProcessedLineItem
    from customs_assistant.batch.orchestration import _preserve_manual_draft_overrides

    prior = ProcessedLineItem(
        line_number=1,
        source_line_id="source-1",
        description="Synthetic",
        draft_valuation_state=DraftValuationState(quote=quote(), transport_eur=100),
        draft_valuation_override_records=[
            BatchReviewerOverrideRecord(
                override_id="cost-1",
                field_path="draft_valuation_state.transport_eur",
                new_value="100",
                reviewer_identity="reviewer",
                reason="flow_draft_estimate_adjustment",
            )
        ],
    )
    refreshed = ProcessedLineItem(line_number=1, source_line_id="source-1", description="Synthetic")
    result = _preserve_manual_draft_overrides([prior], [refreshed])[0]
    assert result.draft_valuation_state.transport_eur == 100
    assert not result.valuation_override_records
    other = refreshed.model_copy(update={"source_line_id": "source-2"})
    assert _preserve_manual_draft_overrides([prior], [other])[0].draft_valuation_state is None


def test_failed_taric_snapshot_uses_missing_box_and_manual_entry():
    from fasthtml.core import to_xml

    from app.i18n import set_lang
    from app.pages.batch_flow.draft import _duty_cell
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment

    set_lang("en")
    row = ProcessedLineItem(
        line_number=1,
        description="Synthetic",
        taric_code="3901209000",
        duty_taric_snapshot=DeclarationTaricEnrichment(
            line_id="synthetic-1", taric_code="3901209000", status="lookup_failed"
        ),
    )
    html = to_xml(_duty_cell("test", row))
    assert "flow-duty-unavailable" in html
    assert "Duty lookup failed" not in html
    assert 'hx-post="/batch/flow/test/line/1/override"' in html


def test_review_only_draft_uses_warning_but_actual_failure_stays_red():
    from bs4 import BeautifulSoup
    from fasthtml.core import to_xml

    from app.pages.batch_flow.draft import render_flow_draft_body
    from customs_assistant.batch.document_intelligence.packet_comparison import PacketComparisonMatrix
    from customs_assistant.batch.models import BatchJob

    job = BatchJob(
        job_id="review-banner", error="Some customs decision checks require review. Completed results are preserved."
    )

    def render():
        return BeautifulSoup(
            to_xml(
                render_flow_draft_body(
                    job.job_id,
                    items=[],
                    matrix=PacketComparisonMatrix(),
                    job=job,
                    refresh_state="failed",
                    worksheet=None,
                    flagged=False,
                    lodging_office="",
                )
            ),
            "html.parser",
        )

    assert not render().select(".flow-banner-err")
    assert render().select(".flow-banner-warn")
    job.error = "Calculation failed"
    assert render().select(".flow-banner-err")


def test_value_sheet_distinguishes_source_freight_from_additional_charge(monkeypatch):
    from fasthtml.core import to_xml
    from app.i18n import set_lang
    from app.pages.batch_flow.draft import render_value_sheet
    from app.routes import batch_flow_resolution
    from customs_assistant.core.models import ValuationInput

    set_lang("en")
    line = SimpleNamespace(
        valuation_input=ValuationInput(base_price=1000, currency="EUR", invoice_date=date(2026, 9, 11), incoterm="CIF", incoterm_named_place="Varna"),
        additions=[SimpleNamespace(key="transport_to_border", status="not_applicable")],
    )
    row = item(currency="EUR", invoice_value=1000, declaration_valuation_worksheet=line, line_number=1)
    matrix = SimpleNamespace(fields=[SimpleNamespace(field_key="valuation.freight_amount", selected_value="70")])
    monkeypatch.setattr(batch_flow_resolution, "comparison_matrix_for_job", lambda _: matrix)
    bundle = SimpleNamespace(declaration_facts=SimpleNamespace(currencies=SimpleNamespace(freight_currency=SimpleNamespace(value="EUR"))))
    html = to_xml(render_value_sheet("test", row, job=SimpleNamespace(document_bundle=bundle)))
    assert "EUR 70" in html
    assert "not automatically added again" in html
    assert "Expected to be included in the invoice price" in html
    assert "EUR 1 000.00" in html
    assert 'value="0.00"' in html
