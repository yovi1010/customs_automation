"""Offline draft estimate persistence, concurrency and quote recovery checks."""

from datetime import date
from decimal import Decimal

import pytest
from starlette.testclient import TestClient

from app.pages.batch_flow import routes
from customs_assistant.batch.draft_valuation import build_draft_valuation, draft_valuation_basis
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from tests.test_draft_valuation_estimate import quote


@pytest.fixture
def draft_client(tmp_path, monkeypatch):
    import app.main as main

    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    job = BatchJob(
        job_id="estimate",
        owner_id="reviewer",
        items=[ProcessedLineItem(line_number=1, description="Synthetic granules", invoice_value=19800, currency="USD")],
    )
    job.regulatory_context = job.regulatory_context.model_copy(update={"effective_date": date(2026, 9, 11)})
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    monkeypatch.setattr(main, "batch_processor", processor)

    def load():
        return repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)

    monkeypatch.setattr(routes, "_flow_job", lambda *_: load())

    async def get_quote(*_):
        return quote()

    monkeypatch.setattr(routes, "_get_draft_exchange_quote", get_quote)
    with TestClient(main.app) as client:
        yield client, load, processor


def test_quote_and_cost_edit_persist_without_filing_approval(draft_client):
    client, load, _ = draft_client
    response = client.post("/batch/flow/estimate/draft/exchange-rates")
    assert response.status_code == 200
    job = load()
    assert build_draft_valuation(job.items[0], job.regulatory_context.effective_date).total_eur == Decimal("17820")
    response = client.post(
        "/batch/flow/estimate/line/1/override",
        data={
            "kind": "value_components",
            "transport_eur": "100.25",
            "insurance_eur": "0",
            "confirm_transport": "on",
            "transport_reason": "Synthetic freight invoice: additional pre-entry charge for this line",
            "valuation_basis": draft_valuation_basis(job.items[0], job.regulatory_context.effective_date),
        },
    )
    assert response.status_code == 200
    saved = load()
    view = build_draft_valuation(saved.items[0], saved.regulatory_context.effective_date)
    assert view.total_eur == Decimal("17920.25")
    assert saved.items[0].customs_value is None
    assert saved.packet_snapshot_ledger is None or saved.packet_snapshot_ledger.active_approval is None
    assert len(saved.items[0].draft_valuation_override_records) == 1
    assert not saved.items[0].valuation_override_records
    assert 'value="100.25"' in client.get("/batch/flow/estimate/sheet/value/1").text


def test_rejected_quote_save_does_not_lock_page_in_auto_request_loop(draft_client, monkeypatch):
    client, load, processor = draft_client
    monkeypatch.setattr(processor, "save_authorized_item", lambda *a, **kw: False)
    response = client.post("/batch/flow/estimate/draft/exchange-rates")
    assert response.status_code == 200
    assert load().items[0].draft_valuation_state is None
    assert 'hx-trigger="load"' not in response.text


@pytest.mark.parametrize("amount", ["-1", "NaN", "Infinity", "not money"])
def test_invalid_cost_preserves_input_form_and_saved_state(draft_client, amount):
    client, load, _ = draft_client
    client.post("/batch/flow/estimate/draft/exchange-rates")
    job = load()
    response = client.post(
        "/batch/flow/estimate/line/1/override",
        data={
            "kind": "value_components",
            "transport_eur": amount,
            "insurance_eur": "0",
            "valuation_basis": draft_valuation_basis(job.items[0], job.regulatory_context.effective_date),
        },
    )
    assert response.headers.get("HX-Retarget") == "#flow-value-error"
    assert load().items[0].draft_valuation_state.transport_eur is None


def test_stale_breakdown_is_rejected(draft_client):
    client, load, _ = draft_client
    response = client.post(
        "/batch/flow/estimate/line/1/override",
        data={"kind": "value_components", "transport_eur": "100", "valuation_basis": "old"},
    )
    assert response.headers.get("HX-Retarget") == "#flow-value-error"
    assert not load().items[0].draft_valuation_override_records


def test_failed_quote_can_be_retried_without_auto_loop(draft_client, monkeypatch):
    client, load, _ = draft_client

    async def unavailable(*_):
        return quote().model_copy(update={"status": "not_available", "rate": None, "reason": "upstream_failure"})

    monkeypatch.setattr(routes, "_get_draft_exchange_quote", unavailable)
    response = client.post("/batch/flow/estimate/draft/exchange-rates")
    job = load()
    view = build_draft_valuation(job.items[0], job.regulatory_context.effective_date)
    assert view.total_eur is None and view.rate_attempted
    assert 'hx-trigger="load"' not in response.text

    async def available(*_):
        return quote()

    monkeypatch.setattr(routes, "_get_draft_exchange_quote", available)
    client.post("/batch/flow/estimate/draft/exchange-rates")
    job = load()
    assert build_draft_valuation(job.items[0], job.regulatory_context.effective_date).total_eur == Decimal("17820")


def test_duty_retry_does_not_confirm_tariff_or_create_reviewer_override(draft_client, monkeypatch):
    client, load, processor = draft_client
    job = load()
    job.items[0].taric_code = "3901209000"
    processor.save_authorized_item(job, item_index=0)
    calls = []

    async def refresh(_job, item, **_):
        calls.append(item.taric_code)
        item.duty_lookup_failed = True

    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", refresh)
    response = client.post("/batch/flow/estimate/line/1/override", data={"kind": "duty_retry", "value": "3901209000"})
    assert response.status_code == 200 and calls == ["3901209000"]
    assert not load().items[0].classification_candidate_confirmed
    assert not load().items[0].valuation_override_records


def test_origin_only_save_keeps_taric_value_and_refreshes_duty(draft_client, monkeypatch):
    from unittest.mock import Mock
    from customs_assistant.batch.draft_valuation import DraftValuationState

    client, load, processor = draft_client
    job = load()
    item = job.items[0]
    item.taric_code = "3901209000"
    item.origin_country = "DE"
    item.draft_valuation_state = DraftValuationState(quote=quote(), transport_eur=70)
    processor.save_authorized_item(job, item_index=0)
    launch = Mock(side_effect=AssertionError("Origin must not launch classification"))
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    calls = []

    async def refresh(job, item, **kwargs):
        calls.append((item.taric_code, item.origin_country))
        item.duty_lookup_failed = False
        item.duty_rate = 6.5

    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", refresh)
    response = client.post("/batch/flow/estimate/line/1/override", data={"kind": "origin", "value": "BE"})
    assert calls == [("3901209000", "BE")]
    saved = load().items[0]
    assert saved.taric_code == "3901209000" and saved.origin_country == "BE"
    assert saved.duty_rate == 6.5
    assert saved.draft_valuation_state.transport_eur == 70
    assert build_draft_valuation(saved, load().regulatory_context.effective_date).total_eur == Decimal("17890")
    launch.assert_not_called()
    from bs4 import BeautifulSoup
    doc = BeautifulSoup(response.text, "html.parser")
    assert doc.select_one('#flow-sheet[hx-swap-oob="outerHTML"]')
    assert 'is-open' not in doc.select_one('#flow-sheet')['class']


def test_fx_retry_updates_open_value_sheet(draft_client):
    from bs4 import BeautifulSoup
    client, load, _ = draft_client
    response = client.post("/batch/flow/estimate/draft/exchange-rates", data={"line_number": "1"})
    doc = BeautifulSoup(response.text, "html.parser")
    sheet = doc.select_one('#flow-sheet[hx-swap-oob="outerHTML"]')
    assert sheet is not None
    assert sheet.select_one('input[name="invoice_eur"]')['value'] == "17820.00"
    assert not sheet.select_one('button[type="submit"][disabled]')


def test_concurrent_origin_edit_rejects_before_external_lookup(draft_client, monkeypatch):
    from unittest.mock import AsyncMock
    client, load, processor = draft_client
    refresh = AsyncMock()
    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", refresh)
    monkeypatch.setattr(processor, "save_authorized_item", lambda *args, **kwargs: False)
    response = client.post("/batch/flow/estimate/line/1/override", data={"kind": "origin", "value": "BE"})
    assert response.headers["HX-Retarget"] == "#flow-origin-error"
    assert load().items[0].origin_country is None
    refresh.assert_not_called()
