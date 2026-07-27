"""Rendered Customs Decisions table contract tests."""

from __future__ import annotations

from fasthtml.core import to_xml
from starlette.testclient import TestClient

import app.main as app_main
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


def test_final_customs_decision_table_requires_all_working_rows_to_be_approved() -> None:
    """A ready projection is still hidden while its working row awaits approval."""

    job = _resolved_job()

    assert CustomsDecisionTable(job.job_id, job) is None

    job.items[0] = job.items[0].model_copy(update={"approved": True})
    html = to_xml(CustomsDecisionTable(job.job_id, job))

    assert 'id="customs-decisions-table"' in html
    assert "Open goods review" not in html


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
