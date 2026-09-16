"""Offline save/reload coverage for both linked draft amount editors."""

from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from app.i18n import set_lang
from customs_assistant.batch.draft_valuation import build_draft_valuation, draft_invoice_basis, draft_valuation_basis
from tests.test_draft_valuation_routes import draft_client as shared_draft_client

draft_client = shared_draft_client


@pytest.mark.parametrize("basis,amount,expected_usd,expected_eur", [
    ("invoice", "20000", "20000", "18000"),
    ("eur", "18900", "21000", "18900"),
])
def test_line_amount_save_keeps_analysis_and_updates_header(draft_client, basis, amount, expected_usd, expected_eur):
    client, load, processor = draft_client
    client.post('/batch/flow/estimate/draft/exchange-rates')
    job = load()
    job.items[0].taric_code = "3401209000"
    job.items[0].origin_country = "TR"
    processor.save_authorized_item(job, item_index=0)
    before = load()
    response = client.post('/batch/flow/estimate/line/1/override', data={
        'kind': 'value_components', 'amount_basis': basis,
        'invoice_eur' if basis == 'eur' else 'invoice_amount': amount,
        'valuation_basis': draft_valuation_basis(before.items[0], before.regulatory_context.effective_date),
        'transport_eur': '0', 'insurance_eur': '0',
    })
    assert response.status_code == 200 and 'HX-Retarget' not in response.headers
    saved = load()
    view = build_draft_valuation(saved.items[0], saved.regulatory_context.effective_date)
    assert view.invoice_amount == Decimal(expected_usd)
    assert view.total_eur == Decimal(expected_eur)
    assert saved.items[0].taric_code == '3401209000' and saved.items[0].origin_country == 'TR'
    assert saved.packet_snapshot_ledger == before.packet_snapshot_ledger
    doc = BeautifulSoup(response.text, 'html.parser')
    assert doc.select_one('#flow-f-amount')['value'] == expected_usd + '.00'


@pytest.mark.parametrize('basis,amount', [('invoice', '20000'), ('eur', '18000')])
def test_manual_amount_without_quote_saves(draft_client, basis, amount):
    client, load, _ = draft_client
    job = load()
    response = client.post('/batch/flow/estimate/line/1/override', data={
        'kind': 'value_components', 'amount_basis': basis,
        'invoice_eur' if basis == 'eur' else 'invoice_amount': amount,
        'valuation_basis': draft_valuation_basis(job.items[0], job.regulatory_context.effective_date),
    })
    assert 'HX-Retarget' not in response.headers
    saved = load().items[0]
    assert getattr(saved.draft_valuation_state, 'invoice_eur' if basis == 'eur' else 'invoice_amount') == Decimal(amount)


def test_header_correction_preserves_quote_and_line_decisions(draft_client):
    client, load, processor = draft_client
    set_lang('en')
    client.post('/batch/flow/estimate/draft/exchange-rates')
    job = load()
    job.items[0].taric_code = '3401209000'
    job.items[0].origin_country = 'TR'
    processor.save_authorized_item(job, item_index=0)
    before = load()
    response = client.post('/batch/flow/estimate/draft/field', data={'field_key': 'invoice.total_amount', 'value': '20000.00',
        'valuation_basis': draft_invoice_basis(before.items, before.regulatory_context.effective_date)})
    assert response.headers.get('HX-Retarget') == '#flow-draft-body'
    saved = load()
    assert saved.packet_snapshot_ledger == before.packet_snapshot_ledger
    assert saved.packet_review_command_log == before.packet_review_command_log
    assert saved.items[0].taric_code == '3401209000' and saved.items[0].origin_country == 'TR'
    view = build_draft_valuation(saved.items[0], saved.regulatory_context.effective_date)
    assert view.invoice_amount == 20000 and view.total_eur == 18000
    sheet = BeautifulSoup(client.get('/batch/flow/estimate/sheet/value/1').text, 'html.parser')
    assert sheet.select_one('[name=invoice_amount]')['value'] == '20000.00'


def test_header_concurrent_save_rejects_without_partial_change(draft_client, monkeypatch):
    client, load, processor = draft_client
    before = load().model_dump()
    monkeypatch.setattr(processor, 'save_authorized_draft_values', lambda *a, **kw: False)
    job = load()
    client.post('/batch/flow/estimate/draft/field', data={'field_key': 'invoice.total_amount', 'value': '20000.00',
        'valuation_basis': draft_invoice_basis(job.items, job.regulatory_context.effective_date)})
    assert load().model_dump() == before
