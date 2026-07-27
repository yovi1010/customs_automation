"""Rendered Customs Decisions table contract tests."""

from __future__ import annotations

from decimal import Decimal

from fasthtml.core import to_xml
from starlette.testclient import TestClient

import app.main as app_main
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import CustomsDecisionTable, ProgressiveReviewTable
from customs_assistant.batch.document_intelligence.review_summary import PacketReviewSummary
from customs_assistant.batch.models import BatchJob, JobStatus

from .test_customs_decision_table_projection import _resolved_job


def test_rendered_table_keeps_all_four_decision_columns_visible() -> None:
    job = _resolved_job()
    job.items[0] = job.items[0].model_copy(update={"approved": True})

    html = to_xml(CustomsDecisionTable(job.job_id, job))

    for heading in (
        "Goods",
        "TARIC code",
        "Origin",
        "Customs duty",
        "Customs value",
        "Declaration status",
    ):
        assert heading in html
    assert "3901209000" in html
    assert "DE — Germany" in html
    assert "0%" in html
    assert "125.50 EUR" in html


def test_rendered_cells_expose_text_status_reason_domain_links_and_source_view() -> None:
    job = _resolved_job()
    job.declaration_origin_preferences = []
    job.items[0] = job.items[0].model_copy(
        update={"approved": True, "origin_country": None}
    )

    html = to_xml(CustomsDecisionTable(job.job_id, job))

    assert "not checked" in html
    assert "origin.product_origin_missing" in html
    assert "Status: not checked" in html
    assert f"/batch/item/{job.job_id}/0/detail?active_tab=classification" in html
    assert f"/batch/item/{job.job_id}/0/detail?active_tab=origin" in html
    assert f"/batch/item/{job.job_id}/0/detail?active_tab=valuation" in html
    assert f"/batch/packet-review/{job.job_id}/surface" in html
    assert "View source" in html
    assert "raw OCR" not in html.casefold()


def test_missing_freight_renders_provisional_base_and_direct_input_action() -> None:
    """The result table must never present a blocked valuation as EUR 0.00."""

    set_lang("en")
    job = _resolved_job()
    job.items[0] = job.items[0].model_copy(update={"approved": True})
    result = job.declaration_valuation_worksheet.lines[0].valuation_result
    result.transaction_value = Decimal("20250.00")
    result.customs_value = Decimal("0")
    result.finality = "requires_input"
    result.review_required = True
    result.missing_information = ("freight_to_eu_border",)

    html = to_xml(CustomsDecisionTable(job.job_id, job))

    assert "20,250.00 EUR" in html
    assert "Provisional transaction-value base" in html
    assert "Enter required data" in html
    assert "Shipment customs value: 0.00" not in html


def test_unavailable_or_unapproved_rows_do_not_render_customs_decision_table() -> None:
    """The downstream table stays hidden until the active goods work is approved."""

    job = BatchJob(
        job_id="zero-row-customs-decisions",
        status=JobStatus.COMPLETE,
        packet_review_summary=PacketReviewSummary(),
    )

    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert 'id="customs-decisions-table"' not in html
    assert "Classification rows will appear after approved declaration lines are available." not in html
    assert "customs_decisions.snapshot_not_checked" not in html
    assert "Open goods review" not in html


def test_final_customs_decision_table_stays_hidden_while_working_row_needs_review() -> None:
    """Future-state decisions stay hidden while the reviewer finishes the row."""

    job = _resolved_job()
    job.items[0] = job.items[0].model_copy(
        update={
            "clarification_needed": "Confirm the product description.",
            "resolution_status": "pending",
        }
    )

    component = CustomsDecisionTable(job.job_id, job)
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert component is None
    assert 'id="customs-decisions-table"' not in html
    assert 'id="review-ag-grid"' in html


def test_customs_decision_projection_route_rejects_cross_owner_access(
    monkeypatch,
) -> None:
    """The JSON projection remains behind the existing owner-scoped job lookup."""

    monkeypatch.setattr(app_main, "_authorized_batch_job", lambda *_args, **_kwargs: None)

    response = TestClient(app_main.app).get("/batch/customs-decisions/other-owner-job")

    assert response.status_code == 404


def test_customs_decision_projection_route_returns_only_projection_contract(
    monkeypatch,
) -> None:
    job = _resolved_job()
    monkeypatch.setattr(app_main, "_authorized_batch_job", lambda *_args, **_kwargs: job)

    response = TestClient(app_main.app).get(f"/batch/customs-decisions/{job.job_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "customs_decision_table.v1"
    assert body["rows"][0]["taric"]["code"] == "3901209000"
    assert "raw_content" not in response.text
