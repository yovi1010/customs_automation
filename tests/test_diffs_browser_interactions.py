"""Offline real-HTMX browser acceptance against the full application shell.

Set CUSTOMS_TEST_HTMX_PATH to a local copy of the app's pinned HTMX 2.0.7
asset, CUSTOMS_TEST_BOOTSTRAP_PATH to Bootstrap 5.3.2 CSS, and install Playwright with Edge to run. All requests are fulfilled by
TestClient or the local asset; no external services are contacted.
"""

import asyncio
import os
import re
import sys
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient

from app.pages.batch_flow import routes
from app.routes.batch_flow_resolution import comparison_matrix_for_job
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from tests.test_diffs_interactions import arithmetic_job


@pytest.mark.skipif(not (os.environ.get("CUSTOMS_TEST_HTMX_PATH") and os.environ.get("CUSTOMS_TEST_BOOTSTRAP_PATH")), reason="Requires the local pinned HTMX asset and Edge")
def test_browser_save_cancel_reconcile_and_continue(tmp_path, monkeypatch) -> None:
    """Exercise real forms/OOB swaps, persistence, page scrolling and approval."""
    from playwright.sync_api import expect, sync_playwright

    import app.main as app_main

    if sys.platform == "win32":
        monkeypatch.setattr(asyncio, "new_event_loop", asyncio.ProactorEventLoop)
    job = arithmetic_job()
    from tests.test_meaningful_packet_review import _fact
    invoice = job.document_bundle.declaration_facts.invoice
    invoice.invoice_number = _fact("invoice.invoice_number", "INV-001", "synthetic.pdf", "Commercial invoice no: INV-001")
    job.document_bundle.declaration_facts.alternatives.append(
        _fact("invoice.invoice_number", "REF-002", "synthetic.pdf", "Invoice No REF-002")
    )
    row = job.document_bundle.declaration_facts.goods.lines[0]
    row.observation_ids = ["synthetic-row-observation"]
    key = f"goods-line:{row.line_id}:line_value"
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    launch = Mock()
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    htmx = Path(os.environ["CUSTOMS_TEST_HTMX_PATH"]).read_bytes()
    bootstrap = Path(os.environ["CUSTOMS_TEST_BOOTSTRAP_PATH"]).read_bytes()
    with TestClient(app_main.app) as client, sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if "htmx.org@2.0.7" in request.url:
                route.fulfill(body=htmx, content_type="application/javascript")
            elif "bootstrap@5.3.2/dist/css/bootstrap.min.css" in request.url:
                route.fulfill(body=bootstrap, content_type="text/css")
            elif url.hostname == "testserver":
                response = client.request(request.method, url.path + ("?" + url.query if url.query else ""),
                                          content=request.post_data_buffer, headers=request.headers,
                                          follow_redirects=False)
                headers = {k: v for k, v in response.headers.items() if k.lower() not in {"content-length", "content-encoding"}}
                route.fulfill(status=response.status_code, headers=headers, body=response.content)
            else:
                route.fulfill(status=204, body="")

        page.route("**/*", serve)
        page.add_init_script("window.swapErrors=[];document.addEventListener('htmx:oobErrorNoTarget', e=>window.swapErrors.push(e.detail.content.outerHTML))")
        page.goto(f"http://testserver/batch/flow/{job.job_id}/diffs", wait_until="domcontentloaded")
        page.wait_for_function("window.htmx && document.querySelector('#flow-diffs-body')")
        table = page.locator(".flow-single-source-table")
        table.locator("xpath=ancestor::details").evaluate("e=>e.open=true")
        value_row = table.locator(f'tr[data-field-key="{key}"]')
        width = table.bounding_box()["width"]
        value_row.locator("button.flow-inline-read").click()
        editor = value_row.locator('input[name="value"]')
        editor.fill("123")
        value_row.locator('button[type="button"]').last.click()
        expect(editor).to_have_value("19600.0")
        value_row.locator("button.flow-inline-read").click()
        editor.fill("not-an-amount")
        value_row.locator('button[type="submit"]').click()
        expect(page.locator("#flow-diffs-error .flow-banner-err")).to_be_visible()
        expect(editor).to_have_value("not-an-amount")
        editor.fill("19800")
        value_row.locator('button[type="submit"]').click()
        expect(value_row.locator(".flow-inline-saved")).to_be_visible()
        expect(value_row.locator(".flow-inline-read").first).to_contain_text("19800")
        expect(page.locator('#flow-diffs-questions [data-field-key="invoice.total_amount"]')).to_be_visible()
        expect(page.locator('#flow-diffs-footer button').last).to_be_disabled()
        expect(page.locator('#flow-diffs-footer')).to_contain_text("19,800.00")
        expect(value_row.locator('.flow-amount-warning')).to_be_visible()
        expect(table.locator('tr[data-field-key="invoice.total_amount"] .flow-amount-warning')).to_be_visible()
        assert abs(table.bounding_box()["width"] - width) < 2
        assert table.evaluate("e=>e.scrollWidth <= e.clientWidth + 1")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#flow-diffs-body").evaluate("e=>getComputedStyle(e).overflowY") == "visible"
        assert abs(page.locator("#flow-diffs-footer").bounding_box()["y"] + page.locator("#flow-diffs-footer").bounding_box()["height"] - 900) < 2

        # The next question is a real mismatch with the unchanged printed total.
        total_row = table.locator('tr[data-field-key="invoice.total_amount"]')
        total_row.locator("button.flow-inline-read").click()
        total_row.locator('input[name="value"]').fill("19800 USD")
        total_row.locator('button[type="submit"]').click()
        expect(total_row.locator(".flow-inline-saved")).to_be_visible()
        proceed = page.locator('#flow-diffs-footer button').last
        expect(proceed).to_be_disabled()
        question = page.locator('#flow-diffs-questions [data-field-key="invoice.invoice_number"]')
        manual = question.locator("details.flow-manual-value")
        manual.locator("summary").click()
        manual_input = manual.locator('input[name="value"]')
        save = manual.locator('button[type="submit"]')
        assert abs(manual_input.bounding_box()["y"] - save.bounding_box()["y"]) < 8
        assert save.bounding_box()["x"] > manual_input.bounding_box()["x"]
        assert manual_input.bounding_box()["width"] >= 200
        assert save.bounding_box()["width"] < 150
        question.locator('input[type="radio"]').first.check()
        expect(proceed).to_be_enabled()
        expect(page.locator("#flow-diffs-footer")).to_contain_text("1 от 1 разрешени")
        expect(question.locator('input[type="radio"]').first).to_be_checked()
        assert not comparison_matrix_for_job(repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)).question_fields
        assert page.evaluate("window.swapErrors") == []
        page.screenshot(path=str(tmp_path / "review-corrections.png"), full_page=True)
        from customs_assistant.batch.document_intelligence.approval_gate import build_material_approval_gate
        gate = build_material_approval_gate(repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
        assert gate.can_approve, [(b.issue_id, b.blocks_stage) for b in gate.blockers]
        table.locator("xpath=ancestor::details").evaluate("e=>e.open=false")
        page.evaluate("scrollTo(0,0)")
        assert abs(page.locator("#flow-diffs-footer").bounding_box()["y"] + page.locator("#flow-diffs-footer").bounding_box()["height"] - 900) < 2
        assert page.evaluate("document.documentElement.scrollHeight <= innerHeight + 2")
        proceed.click()
        expect(page.locator("#flow-draft-body")).to_be_visible()
        launch.assert_called_once()
        assert repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id).packet_snapshot_ledger.active_approval is not None
        browser.close()


from tests.test_draft_valuation_routes import draft_client as draft_client


@pytest.mark.skipif(not (os.environ.get("CUSTOMS_TEST_HTMX_PATH") and os.environ.get("CUSTOMS_TEST_BOOTSTRAP_PATH")), reason="Requires local browser assets")
def test_browser_draft_cost_preview_save_and_reload(draft_client, monkeypatch, tmp_path):
    """Exercise the real HTMX modal with a fake dated currency quote."""
    from playwright.sync_api import expect, sync_playwright
    client, load, processor = draft_client
    job = load()
    job.items[0].taric_code = "3901209000"
    job.items[0].origin_country = "DE"
    processor.save_authorized_item(job, item_index=0)
    launch = Mock(side_effect=AssertionError("Origin must not launch classification"))
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    duty_calls = []

    async def refresh(_job, item, **kwargs):
        duty_calls.append((item.taric_code, item.origin_country))
        item.duty_lookup_failed = True

    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", refresh)
    from tests.test_draft_valuation_estimate import quote
    quote_calls = []

    async def get_quote(*args):
        quote_calls.append(args)
        if len(quote_calls) == 1:
            return quote().model_copy(update={"status": "not_available", "rate": None, "reason": "upstream_failure"})
        return quote()

    monkeypatch.setattr(routes, "_get_draft_exchange_quote", get_quote)
    monkeypatch.setattr(routes, "_flow_ready_for_draft", lambda _: True)
    if sys.platform == "win32":
        monkeypatch.setattr(asyncio, "new_event_loop", asyncio.ProactorEventLoop)
    htmx = Path(os.environ["CUSTOMS_TEST_HTMX_PATH"]).read_bytes()
    bootstrap = Path(os.environ["CUSTOMS_TEST_BOOTSTRAP_PATH"]).read_bytes()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width":1440,"height":900})
        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if "htmx.org@2.0.7" in request.url:
                route.fulfill(body=htmx, content_type="application/javascript")
            elif "bootstrap@5.3.2/dist/css/bootstrap.min.css" in request.url:
                route.fulfill(body=bootstrap, content_type="text/css")
            elif url.hostname == "testserver":
                response = client.request(request.method, url.path, content=request.post_data_buffer, headers=request.headers, follow_redirects=False)
                route.fulfill(status=response.status_code, headers={k:v for k,v in response.headers.items() if k.lower() not in {"content-length","content-encoding"}}, body=response.content)
            else:
                route.fulfill(status=204, body="")
        page.route("**/*", serve)
        page.goto("http://testserver/batch/flow/estimate/draft", wait_until="domcontentloaded")
        chip = page.locator('[hx-get="/batch/flow/estimate/sheet/value/1"]')
        expect(chip).to_contain_text("EUR —")
        chip.click()
        form = page.locator("#flow-sheet-form-value-1")
        expect(page.locator('button[form="flow-sheet-form-value-1"]')).to_be_disabled()
        form.locator('button[hx-post$="/draft/exchange-rates"]').click()
        expect(chip).to_contain_text("EUR 17 820.00")
        expect(page.locator('button[form="flow-sheet-form-value-1"]')).to_be_enabled()
        expect(form).to_contain_text("EUR 17 820.00")
        assert float(form.locator('[name="transport_eur"]').input_value()) == 0
        form.locator('[name="transport_eur"]').fill("100.25")
        expect(page.locator('#flow-sheet [data-draft-total]')).to_have_count(2)
        expect(page.locator('#flow-sheet [data-draft-total]')).to_have_text(["EUR 17 920.25", "EUR 17 920.25"])
        review = form.locator('[data-cost-confirmation="transport"]')
        expect(review).to_be_visible()
        page.locator('button[form="flow-sheet-form-value-1"]').click()
        expect(chip).to_contain_text("EUR 17 820.00")
        assert load().items[0].draft_valuation_state.transport_eur is None
        form.locator('[name="confirm_transport"]').check()
        form.locator('[name="transport_reason"]').fill("Synthetic freight document, only additional pre-entry cost")
        page.locator('button[form="flow-sheet-form-value-1"]').click()
        expect(chip).to_contain_text("EUR 17 920.25")
        expect(page.locator("#flow-sheet")).not_to_have_class(re.compile("is-open"))
        assert load().items[0].customs_value is None
        page.reload(wait_until="domcontentloaded")
        expect(chip).to_contain_text("EUR 17 920.25")
        chip.click()
        expect(form.locator('[name="transport_eur"]')).to_have_value("100.25")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(tmp_path / "draft-cost-breakdown.png"))
        page.locator('#flow-sheet .flow-sheet-f button[type="button"]').click()
        origin = page.locator('[hx-get="/batch/flow/estimate/sheet/origin/1"]')
        origin.click()
        page.locator('#flow-sheet-form-origin-1 input[name="value"]').fill("BE")
        page.locator('button[form="flow-sheet-form-origin-1"]').click()
        expect(origin).to_contain_text("BE")
        expect(page.locator("#flow-sheet")).not_to_have_class(re.compile("is-open"))
        expect(chip).to_contain_text("EUR 17 920.25")
        assert load().items[0].taric_code == "3901209000"
        assert duty_calls == [("3901209000", "BE")]
        launch.assert_not_called()
        browser.close()
