"""Draft-first routing never fabricates a human approval."""

from types import SimpleNamespace
from unittest.mock import Mock

from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch_flow import routes
from app.routes.batch_flow_resolution import flow_visible_diffs_resolved
from customs_assistant.batch.models import BatchJob
from tests.test_meaningful_packet_review import _packet

import pytest


@pytest.fixture(autouse=True)
def _offline_preview_worker(monkeypatch):
    """Navigation tests inspect scheduling without running external domains."""
    monkeypatch.setattr(routes, "start_provisional_decision", Mock())


def test_prepare_draft_does_not_approve_or_start_providers() -> None:
    job = BatchJob(job_id="draft-test", owner_id="owner", document_bundle=_packet("Example Ltd"))
    processor = Mock()
    routes._prepare_flow_draft(SimpleNamespace(batch_processor=processor), job)
    assert job.packet_snapshot_ledger.active_approval is None
    assert not job.packet_review_command_log.commands
    processor.schedule_approved_job_resume.assert_not_called()


def test_input_revision_marker_is_not_a_calculation_failure() -> None:
    from customs_assistant.batch.models import JobStatus, ProcessedLineItem

    job = BatchJob(
        job_id="draft-test", document_bundle=_packet("Example Ltd"),
        status=JobStatus.AWAITING_REVIEW,
        items=[ProcessedLineItem(line_number=1, description="Synthetic goods")],
        decision_outputs_stale=True,
        error="Packet inputs changed; refresh decisions for the current approved revision.",
    )
    assert routes._draft_refresh_state(job) == "unavailable"
    html = to_xml(routes._draft_body({}, job))
    assert "flow-banner-err" not in html


def test_ready_outputs_stop_polling() -> None:
    from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state

    job = _completed_draft_with_review_state()
    approval = job.packet_snapshot_ledger.active_approval
    job.decision_output_snapshot_id = approval.snapshot_id
    job.decision_output_snapshot_sha256 = approval.snapshot_sha256
    assert not routes._draft_pipeline_waiting(job)


def test_pending_approved_revision_polls_instead_of_showing_failure() -> None:
    from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state

    job = _completed_draft_with_review_state()
    job.decision_outputs_stale = True
    job.error = "Packet inputs changed; refresh decisions for the current approved revision."
    assert routes._draft_refresh_state(job) == "refreshing"


def test_stale_continue_cannot_approve_a_new_revision() -> None:
    import pytest

    job = BatchJob(job_id="draft-test", owner_id="owner", document_bundle=_packet("Example Ltd"))
    processor = Mock()
    with pytest.raises(ValueError, match="revision_changed"):
        routes._approve_flow_calculation(
            SimpleNamespace(batch_processor=processor), job, expected_revision=99, actor_id="owner",
        )
    assert job.packet_snapshot_ledger is None
    processor.save_reviewed_job.assert_not_called()
    processor.schedule_approved_job_resume.assert_not_called()


def test_missing_optional_and_unreadable_fields_do_not_force_diffs() -> None:
    job = BatchJob(job_id="draft-test", document_bundle=_packet("Kabul eder"))
    assert flow_visible_diffs_resolved(job)


def test_draft_with_no_decision_items_still_exposes_source_review() -> None:
    job = BatchJob(job_id="draft-test", document_bundle=_packet("Kabul eder"))
    html = to_xml(routes._draft_body({}, job))
    assert 'id="flow-source-review"' in html
    assert 'id="flow-draft-body"' in html
    assert "invoice.pdf" in html
    assert not job.items
    assert job.packet_snapshot_ledger is None


def test_draft_review_is_optional_and_does_not_emit_generic_issue_cards() -> None:
    from bs4 import BeautifulSoup
    job = BatchJob(job_id="draft-test", document_bundle=_packet("Kabul eder"))
    document = BeautifulSoup(to_xml(routes._draft_body({}, job)), "html.parser")
    review = document.select_one("#flow-source-review")
    assert review.name == "details"
    assert not review.has_attr("open")
    assert not review.select("details[open]")
    assert not review.select("[data-issue-id]")
    assert not document.select('a[href="/batch/packet-review/draft-test"]')


def test_direct_draft_navigation_returns_to_unresolved_review(monkeypatch) -> None:
    from starlette.testclient import TestClient

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = BatchJob(job_id="pending-review", document_bundle=_packet("Different Ltd"))
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.get(f"/batch/flow/{job.job_id}/draft", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["Location"] == f"/batch/flow/{job.job_id}/diffs"


def test_stale_draft_correction_cannot_change_cached_job(monkeypatch) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    job = BatchJob(job_id="draft-test", owner_id="owner", document_bundle=_packet("Example Ltd"))
    processor = Mock()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    monkeypatch.setattr(routes, "_appmain", lambda: SimpleNamespace(batch_processor=processor))
    request = SimpleNamespace(
        form=AsyncMock(return_value={"expected_revision": "99", "field_key": "party.seller", "value": "New Ltd"})
    )
    result = asyncio.run(routes._save_draft_review(request, job.job_id, {}, action="field"))
    assert 'role="alert"' in to_xml(result)
    assert job.packet_review_command_log is None
    processor.save_reviewed_job.assert_not_called()


def test_draft_calculate_cannot_bypass_material_approval_gate(monkeypatch) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    job = BatchJob(job_id="draft-test", owner_id="owner", document_bundle=_packet("Example Ltd"))
    processor = Mock()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    monkeypatch.setattr(routes, "_appmain", lambda: SimpleNamespace(batch_processor=processor))
    request = SimpleNamespace(form=AsyncMock(return_value={"expected_revision": "0"}))
    result = asyncio.run(routes._save_draft_review(request, job.job_id, {}, action="calculate"))
    assert 'role="alert"' in to_xml(result)
    assert job.packet_snapshot_ledger is None
    processor.save_reviewed_job.assert_not_called()
    processor.schedule_approved_job_resume.assert_not_called()


def test_provisional_draft_projects_goods_without_mutating_job() -> None:
    from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet

    fixture = build_happy_path_golden_packet()
    job = BatchJob(job_id="draft-test", owner_id="owner", document_bundle=fixture.document_bundle)
    html = to_xml(routes._draft_body({}, job))
    assert fixture.document_bundle.declaration_facts.goods.lines[0].description.value in html
    assert not job.items and job.packet_snapshot_ledger is None
    assert "/draft/calculate" in html and "expected_revision" in html


def test_scan_to_draft_keeps_packet_provisional_until_explicit_calculate(monkeypatch) -> None:
    from starlette.testclient import TestClient

    import app.main as app_main
    from app.pages.batch_flow.scan import ScanView, render_scan_list_panel
    from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
    from customs_assistant.batch.models import JobStatus
    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client
    from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet

    set_lang("en")
    processor = BatchProcessor()
    schedule = Mock()
    monkeypatch.setattr(processor, "schedule_approved_job_resume", schedule)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    fixture = build_happy_path_golden_packet()
    job = BatchJob(
        job_id="flow-provisional-scan-to-draft",
        owner_id="owner-1",
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
    )
    panel = to_xml(render_scan_list_panel(ScanView(
        phase="ready_draft", job_id=job.job_id, review_revision=0,
    )))
    continue_button = panel.split("hx-post=\"/batch/flow/" + job.job_id + "/scan/continue\"", 1)[1]
    assert "approve_calculation" not in continue_button

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/scan/continue",
            data={"next": "draft", "expected_revision": "0"},
        )

    assert response.status_code == 200
    assert 'id="flow-draft-body"' in response.text
    assert job.packet_snapshot_ledger is None or job.packet_snapshot_ledger.active_approval is None
    assert not any(
        command.command_type is ReviewCommandType.APPROVE_DOMAIN
        for command in (job.packet_review_command_log.commands if job.packet_review_command_log else ())
    )
    schedule.assert_not_called()


def test_saved_source_correction_is_audited_without_approval(monkeypatch) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    job = BatchJob(job_id="draft-test", owner_id="owner", document_bundle=_packet("Example Ltd"))
    processor = Mock()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    monkeypatch.setattr(routes, "_appmain", lambda: SimpleNamespace(batch_processor=processor))
    request = SimpleNamespace(
        form=AsyncMock(return_value={"expected_revision": "0", "field_key": "party.seller", "value": "Reviewed Ltd"})
    )
    result = asyncio.run(routes._save_draft_review(request, job.job_id, {}, action="field"))
    saved = processor.save_reviewed_job.call_args.args[0]
    assert saved.packet_review_command_log.revision == 1
    assert saved.packet_snapshot_ledger.active_approval is None
    assert "Reviewed Ltd" in to_xml(result)
    assert job.packet_review_command_log is None
    processor.schedule_approved_job_resume.assert_not_called()


def test_crop_requires_unique_exact_anchor_and_known_rotation() -> None:
    import fitz

    from app.pages.batch_flow.evidence_preview import render_evidence_crop
    from customs_assistant.batch.ocr_quality import OcrBoundingBox, OcrLayoutArtifact, OcrLayoutBlock, OcrPageLayout

    with fitz.open() as document:
        page = document.new_page(width=400, height=400)
        page.insert_text((40, 80), "Synthetic source evidence")
        content = document.tobytes()
    block = OcrLayoutBlock(
        block_id="b1", text="Synthetic source evidence", bbox=OcrBoundingBox(x0=30, y0=60, x1=250, y1=90)
    )
    page = OcrPageLayout(page_number=1, width=400, height=400, blocks=[block])
    artifact = OcrLayoutArtifact(artifact_id="synthetic", pages=[page])
    assert render_evidence_crop(content, artifact, 1, block.text).startswith(b"\x89PNG")
    assert render_evidence_crop(content, artifact, 1, "evidence") is None
    page.blocks.append(
        block.model_copy(update={"block_id": "b2", "bbox": OcrBoundingBox(x0=30, y0=160, x1=250, y1=190)})
    )
    assert render_evidence_crop(content, artifact, 1, block.text) is None
    page.blocks = [block]
    page.rotation_degrees = 90
    assert render_evidence_crop(content, artifact, 1, block.text) is None


def test_explicit_calculation_after_manual_recovery_approves_exact_revision(monkeypatch) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from app.routes.batch_review_surface import append_packet_review_command
    from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
    from tests.test_set8_material_approval_gate import _zero_row_set8_job

    job = _zero_row_set8_job()
    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="manual-row-1",
        reason="Transcribed from source",
        description="Synthetic granules",
        quantity="10",
        line_value="20.00",
        currency="EUR",
        manual_entry=True,
    )
    revision = job.packet_review_command_log.revision
    processor = Mock()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    monkeypatch.setattr(routes, "_appmain", lambda: SimpleNamespace(batch_processor=processor))
    request = SimpleNamespace(form=AsyncMock(return_value={"expected_revision": str(revision)}))
    asyncio.run(routes._save_draft_review(request, job.job_id, {}, action="calculate"))
    saved = processor.save_reviewed_job.call_args.args[0]
    assert saved.packet_review_command_log.revision == revision + 1
    assert saved.packet_review_command_log.commands[-1].command_type == ReviewCommandType.APPROVE_DOMAIN
    assert saved.packet_snapshot_ledger.active_approval is not None
    processor.schedule_approved_job_resume.assert_called_once()
