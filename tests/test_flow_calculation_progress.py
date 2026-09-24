"""Draft progress remains visible while approved background calculations run."""

import re

from fasthtml.core import to_xml
from starlette.testclient import TestClient

from app.i18n import set_lang
from app.pages.batch_flow import routes
from app.pages.batch_flow.draft import render_flow_draft_body
from app.routes.batch_flow_resolution import comparison_matrix_for_job
from customs_assistant.batch.models import ProcessedLineItem
from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state


def _pending():
    job = _completed_draft_with_review_state()
    job.items = []
    job.decision_outputs_stale = True
    job.decision_output_snapshot_id = None
    job.decision_output_snapshot_sha256 = None
    return job


def _render(job, state):
    return to_xml(
        render_flow_draft_body(
            job.job_id,
            items=job.provisional_draft_items() or [ProcessedLineItem(line_number=1, description="Synthetic")],
            matrix=comparison_matrix_for_job(job),
            worksheet=None,
            flagged=False,
            lodging_office="",
            job=job,
            refresh_state=state,
            auto_quote=False,
        )
    )


def test_provisional_rows_show_processing_and_hide_calculate():
    set_lang("bg")
    job = _pending()
    assert routes._draft_refresh_state(job) == "refreshing"
    html = _render(job, "refreshing")
    assert "flow-processing-banner" in html
    assert html.count('class="flow-skeleton-cell"') >= 3
    assert "/draft/calculate" not in html
    assert 'aria-busy="true"' in html
    assert "disabled" in re.search(r'<button[^>]*id="flow-export-xml"[^>]*>', html).group()


def test_uncalculated_page_does_not_poll_without_a_running_calculation():
    job = _pending()
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.model_copy(update={"approvals": ()})
    html = _render(job, "unavailable")
    assert 'hx-trigger="every 1.5s"' not in html
    assert "flow-processing-banner" not in html
    assert "/draft/preview" in html


def test_completed_partial_results_stop_spinner():
    job = _completed_draft_with_review_state()
    approval = job.packet_snapshot_ledger.active_approval
    job.decision_output_snapshot_id = approval.snapshot_id
    job.decision_output_snapshot_sha256 = approval.snapshot_sha256
    job.error = "Some customs decision checks require review. Completed results are preserved."
    assert routes._draft_refresh_state(job) == "fresh"
    html = _render(job, "fresh")
    assert "flow-processing-banner" not in html
    assert 'hx-trigger="every 1.5s"' not in html


def test_direct_xml_download_and_modal_block_while_processing(monkeypatch):
    import app.main as main

    job = _pending()
    monkeypatch.setattr(main, "_authorized_batch_job", lambda *_: job)
    with TestClient(main.app) as client:
        for suffix in ["xml", "modal"]:
            result = client.get(f"/batch/flow/{job.job_id}/export/{suffix}")
            assert result.status_code == 409
            assert "Content-Disposition" not in result.headers


def test_poll_observes_approval_and_completion_without_restarting(monkeypatch):
    import app.main as main

    pending = _pending()
    provisional = pending.model_copy(deep=True)
    provisional.packet_snapshot_ledger = provisional.packet_snapshot_ledger.model_copy(update={"approvals": ()})
    current = [provisional]
    monkeypatch.setattr(main, "_authorized_batch_job", lambda *_: current[0])
    with TestClient(main.app) as client:
        url = f"/batch/flow/{pending.job_id}/draft/body?known_state=unavailable"
        assert client.get(url).status_code == 204
        current[0] = pending
        active = client.get(url)
        assert active.status_code == 200
        assert "flow-processing-banner" in active.text
        finished = _completed_draft_with_review_state()
        approval = finished.packet_snapshot_ledger.active_approval
        finished.decision_output_snapshot_id = approval.snapshot_id
        finished.decision_output_snapshot_sha256 = approval.snapshot_sha256
        finished.items[0].taric_code = "3401190000"
        current[0] = finished
        complete = client.get(f"/batch/flow/{pending.job_id}/draft/body")
        assert complete.status_code == 200
        assert "flow-processing-banner" not in complete.text
        assert "3401" in complete.text
        assert 'hx-trigger="every 1.5s"' not in complete.text


def test_completed_draft_has_no_success_or_review_summary_banners():
    from app.i18n import t
    job = _completed_draft_with_review_state()
    job.error = "Some customs decision checks require review. Completed results are preserved."
    html = to_xml(render_flow_draft_body(job.job_id, items=job.items,
        matrix=comparison_matrix_for_job(job), worksheet=None, flagged=False,
        lodging_office="", job=job, refresh_state="fresh", diffs_seen=True, auto_quote=False))
    assert t("flow.draft_banner_resolved") not in html
    assert t("flow.draft_checks_pending") not in html


def test_unapproved_draft_does_not_flash_obsolete_yellow_banner():
    from app.i18n import t
    html = _render(_pending(), "unavailable")
    assert t("flow.draft_provisional") not in html


def test_busy_container_suppresses_pico_generated_spinner():
    from pathlib import Path
    css = Path("app/pages/batch_flow/ui.py").read_text(encoding="utf-8")
    assert '#flow-draft-body[aria-busy=true]::before' in css


def test_calculation_approval_response_is_processing_before_worker_claims_job():
    from types import SimpleNamespace
    from unittest.mock import Mock
    job = _pending()
    processor = Mock()
    approved = routes._approve_flow_calculation(SimpleNamespace(batch_processor=processor), job,
        expected_revision=routes._log_revision(job), actor_id="owner")
    html = to_xml(routes._draft_body({}, approved, auto_quote=False))
    assert "flow-processing-banner" in html
    assert 'class="flow-skeleton-cell"' in html
    assert 'aria-busy="true"' in html
    assert "flow-banner-warn" not in html
    processor.schedule_approved_job_resume.assert_called_once()
