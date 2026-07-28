"""Rendered Customs Decisions table contract tests."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from fasthtml.core import to_xml
from starlette.testclient import TestClient

import app.main as app_main
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    CustomsDecisionTable,
    ProgressiveReviewTable,
    review_grid_row_payload,
)
from customs_assistant.batch.customs_decision_table import build_customs_decision_table
from customs_assistant.batch.document_intelligence.review_summary import PacketReviewSummary
from customs_assistant.batch.document_intelligence.snapshots import DerivedArtifactKind
from customs_assistant.batch.domain_confirmation_models import (
    DomainConfirmationDomain,
    DomainConfirmationRequest,
)
from customs_assistant.batch.domain_confirmations import (
    build_domain_confirmation_panel_state,
    record_domain_confirmation,
)
from customs_assistant.batch.models import BatchJob, JobStatus

from .test_customs_decision_table_projection import _mark_current_artifacts, _resolved_job


def _confirm_domain(job: BatchJob, domain: DomainConfirmationDomain) -> None:
    """Record one explicit domain approval from its authoritative action."""

    line_id = job.items[0].line_id
    assert line_id is not None
    action = next(
        item
        for item in build_domain_confirmation_panel_state(job, line_id=line_id).actions
        if item.domain is domain
    )
    assert action.source_snapshot_id is not None
    assert action.source_snapshot_sha256 is not None
    assert action.decision_id is not None
    result = record_domain_confirmation(
        job,
        request=DomainConfirmationRequest(
            domain=domain,
            line_id=line_id,
            source_snapshot_id=action.source_snapshot_id,
            source_snapshot_sha256=action.source_snapshot_sha256,
            decision_id=action.decision_id,
        ),
        actor_id="browser-reviewer",
        occurred_at=datetime(2026, 7, 28, tzinfo=UTC),
    )
    assert result.accepted is True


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


def test_browser_workflow_renders_final_table_after_explicit_approvals(
    monkeypatch,
) -> None:
    """The browser route exposes the filing outputs after explicit approvals."""

    job = _resolved_job()
    _confirm_domain(job, DomainConfirmationDomain.CLASSIFICATION)
    _confirm_domain(job, DomainConfirmationDomain.VALUATION)
    job.items[0] = job.items[0].model_copy(update={"approved": True})
    monkeypatch.setattr(app_main, "_authorized_batch_job", lambda *_args, **_kwargs: job)

    response = TestClient(app_main.app).get(f"/batch/review/{job.job_id}")

    assert response.status_code == 200
    assert 'id="customs-decisions-table"' in response.text
    assert "3901209000" in response.text
    assert "DE — Germany" in response.text
    assert "125.50 EUR" in response.text
    assert "0%" in response.text
    assert {item.domain for item in job.domain_confirmations} >= {
        DomainConfirmationDomain.CLASSIFICATION,
        DomainConfirmationDomain.VALUATION,
    }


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


def test_working_row_uses_snapshot_decisions_for_provisional_value_and_duty() -> None:
    """The active table must not discard calculated snapshot-bound outputs."""

    job = _resolved_job()
    job.items[0] = job.items[0].model_copy(
        update={
            "customs_value": 0.0,
            "duty_rate": None,
            "duty_amount": None,
            "clarification_needed": "Confirm the valuation inputs.",
            "resolution_status": "pending",
        }
    )
    valuation = job.declaration_valuation_worksheet.lines[0].valuation_result
    valuation.transaction_value = Decimal("20250.00")
    valuation.customs_value = Decimal("0")
    valuation.finality = "requires_input"
    valuation.review_required = True
    valuation.missing_information = ("freight_to_eu_border",)
    treatment = job.declaration_origin_preferences[0].duty_treatment_result
    treatment.status = "requires_review"
    treatment.duty_rate = None
    treatment.duty_amount = None
    treatment.duty_due_final = None
    treatment.review_required = True
    treatment.required_actions = ["customs_procedure"]
    job.declaration_valuation_worksheet.lines[0].duty.duty_rate = None
    job.declaration_valuation_worksheet.lines[0].duty.duty_amount = None
    job.declaration_taric_enrichments = [
        SimpleNamespace(
            line_id=job.normalized_declaration_lines[0].line_id,
            status="provisional_not_approved",
            discovery_status="checked",
            applicability_status="resolved",
            effective_duty_rate=0.0,
            selected_measure_type_id=106,
            selected_measure_description="Customs Union Duty",
            selected_measure_regulation_id="D0142/96",
            measure_source="eu_taric_soap",
        )
    ]
    _mark_current_artifacts(
        job,
        DerivedArtifactKind.CLASSIFICATION,
        DerivedArtifactKind.ORIGIN,
        DerivedArtifactKind.TARIC_NTM,
        DerivedArtifactKind.VALUATION,
        DerivedArtifactKind.READINESS,
    )

    decision = build_customs_decision_table(job).rows[0]
    payload = review_grid_row_payload(0, job.items[0], customs_decision=decision)
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert payload["customs_value_display"] == "€ 20,250.00"
    assert payload["duty_rate_display"] == "0.00%"
    assert payload["duty_amount_display"] == "€ 0.00"
    assert payload["customs_value_provisional"] is True
    assert payload["duty_provisional"] is True
    assert 'id="customs-decisions-table"' not in html
    assert "20,250.00" in html
    assert "0.00%" in html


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
