"""Offline Incoterm scope and manual-cost safeguards."""
from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.batch.declaration_valuation import _incoterm_price_includes_border_freight
from customs_assistant.batch.draft_valuation import draft_valuation_basis
from tests.test_draft_valuation_routes import draft_client


@pytest.mark.parametrize("term", ["CFR", "CPT"])
@pytest.mark.parametrize("place", [None, "Singapore", "Dublin, Ohio"])
def test_carriage_destination_does_not_prove_eu_border_coverage(term, place):
    assert not _incoterm_price_includes_border_freight(term, place)
    value = ValuationInput(base_price=1000, currency="EUR", invoice_date=date(2026, 9, 11), incoterm=term,
                           incoterm_named_place=place, allow_insurance_estimate=False)
    result = IncotermPreprocessor().enrich(value)
    assert "incoterm_named_place" in result.calculation_blockers or "freight_to_eu_border" in result.calculation_blockers
    assert result.additions.transport_to_border == 0


def test_positive_manual_cost_requires_scope_confirmation(draft_client):
    client, load, _ = draft_client
    client.post("/batch/flow/estimate/draft/exchange-rates")
    job = load()
    response = client.post("/batch/flow/estimate/line/1/override", data={
        "kind":"value_components", "transport_eur":"70", "insurance_eur":"0",
        "valuation_basis":draft_valuation_basis(job.items[0], job.regulatory_context.effective_date),
    })
    assert response.headers.get("HX-Retarget") == "#flow-value-error"
    assert load().items[0].draft_valuation_state.transport_eur is None


@pytest.mark.parametrize("term", ["CFR", "CPT", "CIF", "CIP"])
def test_known_eu_destination_retains_included_freight(term):
    assert _incoterm_price_includes_border_freight(term, "Port of Rotterdam")


@pytest.mark.parametrize("term", ["CFR", "CPT"])
def test_remaining_route_freight_is_added_once(term):
    value = ValuationInput(base_price=1000, currency="EUR", invoice_date=date(2026, 9, 11), incoterm=term,
                           incoterm_named_place="Singapore", freight_to_eu_border=70, insurance_cost=5)
    result = IncotermPreprocessor().enrich(value)
    assert result.additions.transport_to_border == 70
    assert result.additions.insurance == 5
    assert "freight_to_eu_border" not in result.calculation_blockers


def save_cost(client, job, amount="70", **fields):
    return client.post("/batch/flow/estimate/line/1/override", data={
        "kind":"value_components", "transport_eur":amount, "insurance_eur":"0",
        "valuation_basis":draft_valuation_basis(job.items[0], job.regulatory_context.effective_date), **fields,
    })


@pytest.mark.parametrize("confirmation,reason", [("on", ""), ("on", "  "), ("", "source doc"), ("on", "x" * 501)])
def test_cost_confirmation_cannot_bypass_reason(draft_client, confirmation, reason):
    client, load, _ = draft_client
    client.post("/batch/flow/estimate/draft/exchange-rates")
    response = save_cost(client, load(), confirm_transport=confirmation, transport_reason=reason)
    assert response.headers.get("HX-Retarget") == "#flow-value-error"
    assert not load().items[0].draft_valuation_override_records


def test_cost_confirmation_persists_and_does_not_repeat_for_unchanged_input(draft_client):
    from customs_assistant.batch.draft_valuation import build_draft_valuation
    client, load, _ = draft_client
    client.post("/batch/flow/estimate/draft/exchange-rates")
    response = save_cost(client, load(), confirm_transport="on", transport_reason="Freight invoice, pre-entry line share")
    assert response.headers.get("HX-Retarget") is None
    item = load().items[0]
    assert item.draft_valuation_state.confirmations["transport"].amount_eur == 70
    assert "Freight invoice" in item.draft_valuation_override_records[-1].reason
    assert not build_draft_valuation(item, load().regulatory_context.effective_date).cost_review_required
    response = save_cost(client, load())
    assert response.headers.get("HX-Retarget") is None
    assert len(load().items[0].draft_valuation_override_records) == 1
    assert load().items[0].customs_value is None


def test_changed_basis_requires_cost_reconfirmation(draft_client):
    from customs_assistant.batch.draft_valuation import build_draft_valuation
    client, load, processor = draft_client
    client.post("/batch/flow/estimate/draft/exchange-rates")
    save_cost(client, load(), confirm_transport="on", transport_reason="Synthetic source freight")
    job = load()
    job.items[0].invoice_value = 20000
    processor.save_authorized_item(job, item_index=0)
    view = build_draft_valuation(load().items[0], job.regulatory_context.effective_date)
    assert view.cost_review_required == ("transport",)
    assert save_cost(client, load()).headers.get("HX-Retarget") == "#flow-value-error"
    response = save_cost(client, load(), confirm_transport="on", transport_reason="Rechecked new invoice basis")
    assert response.headers.get("HX-Retarget") is None
    assert len(load().items[0].draft_valuation_override_records) == 2


def test_zeroing_saved_charge_requires_confirmation(draft_client):
    client, load, _ = draft_client
    client.post("/batch/flow/estimate/draft/exchange-rates")
    save_cost(client, load(), confirm_transport="on", transport_reason="Synthetic source freight")
    assert save_cost(client, load(), amount="0").headers.get("HX-Retarget") == "#flow-value-error"
    response = save_cost(client, load(), amount="0", confirm_transport="on", transport_reason="Already included in corrected invoice")
    assert response.headers.get("HX-Retarget") is None
    assert load().items[0].draft_valuation_state.transport_eur == 0


def test_other_expenses_are_itemized_and_sum_to_total():
    from types import SimpleNamespace
    from customs_assistant.batch.draft_valuation import build_draft_valuation
    from tests.test_draft_valuation_estimate import item
    value = ValuationInput(base_price=1000, currency="EUR", invoice_date=date(2026, 9, 11),
        additions={"transport_to_border":70, "insurance":5, "packaging":20, "royalties":10},
        deductions={"transport_internal_eu":15})
    view = build_draft_valuation(item(currency="EUR", declaration_valuation_worksheet=SimpleNamespace(valuation_input=value)))
    assert [(a.key, a.amount_eur) for a in view.adjustments] == [("packaging",Decimal(20)),("royalties",Decimal(10)),("transport_internal_eu",Decimal(-15))]
    assert view.base_eur + view.transport_eur + view.insurance_eur + sum(a.amount_eur for a in view.adjustments) == view.total_eur == 1090


@pytest.mark.parametrize("term,place,cost,expected", [
    ("CIF","Varna","transport","included"), ("CIP","Rotterdam","insurance","included"),
    ("CPT","Rotterdam","insurance","additional"), ("FOB","Shanghai","transport","additional"),
    ("EXW","Shanghai","insurance","additional"), ("FCA",None,"transport","additional"),
    ("CIF",None,"transport","review_required"), ("DDP","Varna","insurance","review_required"),
    (None,None,"transport","review_required"), ("ZZZ","Varna","transport","review_required"),
])
def test_cost_coverage_is_explicit(term,place,cost,expected):
    from customs_assistant.valuation.incoterm_preprocessor import incoterm_cost_treatment
    assert incoterm_cost_treatment(term,place,cost) == expected


def test_incoterm_change_invalidates_confirmation_but_origin_and_quote_do_not():
    from customs_assistant.batch.draft_valuation import DraftCostConfirmation, DraftValuationState, build_draft_valuation, draft_cost_context
    from types import SimpleNamespace
    from tests.test_draft_valuation_estimate import item as make_item
    item = make_item(currency="EUR",invoice_value=1000)
    item.declaration_valuation_worksheet = SimpleNamespace(
        valuation_input=ValuationInput(base_price=1000,currency="EUR",invoice_date=date(2026,9,11),incoterm="FOB",incoterm_named_place="Shanghai"))
    item.draft_valuation_state = DraftValuationState(transport_eur=70,confirmations={"transport":DraftCostConfirmation(
        amount_eur=70,context_sha256=draft_cost_context(item),reason="Synthetic freight invoice")})
    item.origin_country = "DE"
    assert not build_draft_valuation(item).cost_review_required
    item.declaration_valuation_worksheet.valuation_input.incoterm="CIF"
    item.declaration_valuation_worksheet.valuation_input.incoterm_named_place="Varna"
    assert build_draft_valuation(item).cost_review_required == ("transport",)


def test_rounding_row_reconciles_displayed_breakdown():
    from decimal import ROUND_HALF_UP
    from types import SimpleNamespace
    from customs_assistant.batch.draft_valuation import DraftValuationState, build_draft_valuation
    from tests.test_draft_valuation_estimate import item, quote
    row = item(invoice_value=1,draft_valuation_state=DraftValuationState(quote=quote(rate="0.33333")),
        declaration_valuation_worksheet=SimpleNamespace(valuation_input=ValuationInput(
            base_price=1,currency="USD",invoice_date=date(2026,9,11),additions={"packaging":1,"royalties":1})))
    view = build_draft_valuation(row,date(2026,9,11))
    parts = [view.base_eur,view.transport_eur,view.insurance_eur,*(a.amount_eur for a in view.adjustments)]
    assert sum(x.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP) for x in parts)+view.rounding_eur == view.total_eur == Decimal("1.00")
    assert view.rounding_eur == Decimal("0.01")
