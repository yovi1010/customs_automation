"""Regression coverage for refreshed decision drafts after packet review edits."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from app.pages.batch_flow.routes import _maybe_schedule_flow_resume
from app.routes.batch_review_surface import (
    append_packet_review_command,
    approve_packet_after_flow_diffs,
)
from customs_assistant.batch.approved_snapshot_handoff import (
    ApprovedExtractionSnapshotHandoff,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _completed_draft_with_review_state() -> BatchJob:
    """Build a synthetic completed Draft with an exact current approval."""

    fixture = build_happy_path_golden_packet()
    bundle = fixture.document_bundle
    ledger, command_log = initialize_packet_review_state(
        packet_id="revised-draft-refresh",
        owner_id="owner-1",
        bundle=bundle,
        validation_report=fixture.validation_report,
    )
    snapshot = ledger.current_snapshot
    ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id="owner-1",
        reason="Initial reviewed packet approval.",
        approved_at=snapshot.created_at,
    )
    active = ledger.active_approval
    assert active is not None
    normalized = fixture.normalized_lines[0]
    return BatchJob(
        job_id="revised-draft-refresh",
        owner_id="owner-1",
        tenant_id="tenant-1",
        status=JobStatus.COMPLETE,
        document_bundle=bundle,
        document_validation_report=fixture.validation_report,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
        approved_extraction_handoff=ApprovedExtractionSnapshotHandoff(
            status="ready",
            snapshot_id=active.snapshot_id,
            snapshot_sha256=active.snapshot_sha256,
            approval_id=active.approval_id,
        ),
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id=normalized.line_id,
                source_line_id=normalized.source_line_id,
                description=normalized.description,
                status=ItemStatus.SUCCESS,
            )
        ],
    )


def test_description_edit_archives_and_invalidates_current_decisions() -> None:
    """An edited description must never share current outputs with its old tariff."""
    job = _completed_draft_with_review_state()
    job.items[0].taric_code = "3923900000"
    job.items[0].customs_value = 100.0
    job.items[0].duty_rate = 6.5
    job.items[0].duty_amount = 6.5
    assert append_packet_review_command(
        job, actor_id="reviewer-1", expected_revision=job.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=job.items[0].source_line_id, field_key="description",
        description="Corrected chemical product 85%", reason="Correct source identity",
        idempotency_key="identity-edit",
    )
    assert job.items[0].taric_code is None
    assert job.items[0].duty_rate is None and job.items[0].duty_amount is None
    assert job.items[0].customs_value is None
    assert job.decision_outputs_stale
    assert job.decision_output_history[-1].items[0].taric_code == "3923900000"
    assert job.status == JobStatus.AWAITING_REVIEW


@pytest.mark.parametrize("durable", [False, True])
def test_first_failed_refresh_keeps_reviewed_rows_visible_without_decisions(durable: bool) -> None:
    """A worker failure before first output must still expose the editable draft."""
    from app.pages.batch_flow.routes import _draft_body
    from customs_assistant.batch.processor import BatchProcessor
    from fasthtml.common import to_xml
    job = _completed_draft_with_review_state()
    job.items = []
    job.status = JobStatus.AWAITING_REVIEW
    job.error = "Line-set integrity requires review before decisions resume."
    processor = BatchProcessor()
    processor.job_repository = None
    processor.jobs[job.job_id] = job
    if durable:
        processor.job_repository = Mock()
        processor.retention_service = SimpleNamespace(touch_job=Mock(return_value=job))
    loaded = processor.get_job(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert loaded is not None and len(loaded.items) == len(job.packet_snapshot_ledger.current_snapshot.reviewed_rows)
    assert all(item.duty_rate is None and item.duty_amount is None for item in loaded.items)
    assert loaded.decision_outputs_stale
    html = to_xml(_draft_body({}, loaded))
    assert loaded.items[0].description in html
    assert 'flow-draft-body' in html and '/draft/refresh' in html
    assert "The draft could not be opened" not in html


def test_completed_draft_schedules_current_approved_revision_after_edit() -> None:
    """Old draft rows cannot suppress the current reviewed revision's worker."""

    job = _completed_draft_with_review_state()
    assert job.packet_review_command_log is not None
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=job.packet_review_command_log.revision,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=str(job.items[0].source_line_id),
        field_key="description",
        description="Revised synthetic polymer line",
        reason="flow_draft_goods_edit",
        idempotency_key="revised-draft-description",
    )
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.active_approval is None
    assert approve_packet_after_flow_diffs(
        job,
        actor_id="reviewer-1",
        reason="flow_draft_refresh",
    )

    schedule = Mock()
    appmain = SimpleNamespace(batch_processor=SimpleNamespace(schedule_approved_job_resume=schedule))

    _maybe_schedule_flow_resume(appmain, job)

    schedule.assert_called_once_with(
        job.job_id,
        owner_id=job.owner_id,
        tenant_id=job.tenant_id,
    )


def test_loading_failed_draft_preserves_failure_and_reviewed_inputs() -> None:
    """Repeated reads must not quarantine already-quarantined source inputs."""
    job = _completed_draft_with_review_state()
    job.invalidate_decision_outputs(reason="Synthetic input correction")
    job.error = "Line-set integrity requires review before decisions resume."
    job.restore_failed_draft_inputs(overlay_existing=True)
    before = job.model_copy(deep=True)

    for _ in range(2):
        job.ensure_decision_outputs_current()
        job.restore_failed_draft_inputs()

    assert job.error == before.error
    assert job.items == before.items
    assert job.decision_output_history == before.decision_output_history
    assert job.decision_outputs_stale


@pytest.mark.parametrize("source_available,repeated", [(True, False), (False, False), (True, True)])
def test_cached_parser_repair_preserves_approved_review(source_available: bool, repeated: bool) -> None:
    """Retry repairs proven parser aliases without changing approved choices."""
    from decimal import Decimal
    from app.pages.batch_flow.routes import _repair_cached_invoice_parser_views
    from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
        build_coverage_neutral_invoice_extraction, fuse_invoice_line_candidates,
    )
    from customs_assistant.batch.document_intelligence.models import DocumentRecord, DocumentRole, DocumentType
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
    from tests.test_extraction_candidate_fusion import _candidate, _batch
    from tests.test_invoice_coverage_replay_integration import _build
    from customs_assistant.batch.document_intelligence import DocumentReconciler

    job = _completed_draft_with_review_state()
    excerpt = "Synthetic polymer grade Z | 4 PCS | EUR 5.00 | EUR 20.00"
    candidates = [_candidate("Synthetic polymer grade Z", row_number=row, quantity=Decimal(4),
                             unit_price=Decimal(5), value=Decimal(20), table_id=table)
                  for row, table in [(1, "header-form"), (6, "header-form"), (47, "split-form")]]
    for candidate in candidates:
        candidate.provenance[0].excerpt = excerpt
    fusion = fuse_invoice_line_candidates(
        [_batch("schema_agent", "schema", candidates[:2]), _batch("deterministic", "split_form", candidates[2:])],
        document_id="doc-fusion-1", segment_id="segment-invoice-1")
    prior = _build(DocumentReconciler(), text=excerpt, include_unit_price=True)
    job.document_bundle.invoice_line_extraction = build_coverage_neutral_invoice_extraction(
        prior, fusion, document_id="doc-fusion-1", segment_id="segment-invoice-1")
    job.document_bundle.documents = [DocumentRecord(
        document_id="doc-fusion-1", segment_id="segment-invoice-1", filename="synthetic_invoice.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE, role=DocumentRole.PRIMARY_GOODS_INVOICE,
        page_range=[1], source_artifact_ids=["synthetic-artifact"])]
    artifact = OcrLayoutArtifact(artifact_id="synthetic-artifact", normalized_text=excerpt * (2 if repeated else 1))
    appmain = SimpleNamespace(_ocr_layout_artifact_store=SimpleNamespace(load=Mock(return_value=artifact if source_available else None)))
    approval_before = job.packet_snapshot_ledger.model_dump(mode="json")
    commands_before = job.packet_review_command_log.model_dump(mode="json")
    expected = source_available and not repeated
    assert _repair_cached_invoice_parser_views(appmain, job) is expected
    assert len(job.document_bundle.invoice_line_extraction.candidates) == (1 if expected else 3)
    assert job.packet_snapshot_ledger.model_dump(mode="json") == approval_before
    assert job.packet_review_command_log.model_dump(mode="json") == commands_before
    assert len(job.document_bundle.invoice_line_extraction.fusion_inputs) == 3
    assert not _repair_cached_invoice_parser_views(appmain, job)


def test_failed_draft_explains_line_review_without_internal_candidate_ids() -> None:
    """Integrity remains blocking but implementation identifiers stay in audit."""
    from app.pages.batch_flow.routes import _draft_body
    from fasthtml.common import to_xml
    from app.i18n import set_lang
    job = _completed_draft_with_review_state()
    job.error = "Line-set integrity requires review before decisions resume."
    job.status = JobStatus.AWAITING_REVIEW
    job.decision_outputs_stale = True
    # Render contract only: full integrity model validation is covered separately.
    job.__dict__["line_set_integrity"] = SimpleNamespace(issues=[SimpleNamespace(
        severity="blocking", affected_source_line_ids=["candidate-internal-id"],
        reason="Rows appeared between line-bearing stages without an event.", reviewer_action="Record a split.")])
    set_lang("en")
    html = to_xml(_draft_body({}, job))
    assert "candidate-internal-id" not in html
    assert "Review the goods rows" in html


@pytest.mark.asyncio
async def test_next_preserves_agreed_packet_origin_and_existing_duty(monkeypatch: pytest.MonkeyPatch) -> None:
    """An agreed origin needs no explicit pick and must survive Next twice."""
    import app.pages.batch_flow.routes as routes
    from unittest.mock import AsyncMock
    job = _completed_draft_with_review_state()
    item = job.items[0]
    item.origin_country = "DE"
    item.origin_country_source = "packet_default"
    item.taric_code = "3901209000"
    item.duty_rate = 6.5
    item.duty_amount = 6.5
    monkeypatch.setattr(routes, "matrix_selected_values", lambda _: {})
    monkeypatch.setattr(routes, "_reviewed_values_for_job", lambda _: {})
    monkeypatch.setattr(routes, "comparison_matrix_for_job", lambda _: SimpleNamespace(fields=[
        SimpleNamespace(field_key="country.origin_country", agreed_value="DE", status="match")]))
    refresh = AsyncMock()
    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", refresh)
    for _ in range(2):
        await routes._apply_diffs_origin_and_refresh_duty(job)
        assert item.origin_country == "DE"
        assert item.duty_rate == 6.5
        assert item.duty_amount == 6.5
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_next_normalizes_reviewed_country_name_without_clearing_duty(monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved Germany selection and a DE line represent the same origin."""
    import app.pages.batch_flow.routes as routes
    from unittest.mock import AsyncMock
    job = _completed_draft_with_review_state()
    item = job.items[0]
    item.origin_country = "DE"
    item.origin_country_source = "packet_default"
    item.taric_code = "3901209000"
    item.duty_rate = 6.5
    monkeypatch.setattr(routes, "matrix_selected_values", lambda _: {"country.origin_country": "Germany"})
    refresh = AsyncMock()
    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", refresh)
    await routes._apply_diffs_origin_and_refresh_duty(job)
    assert item.origin_country == "DE"
    assert item.duty_rate == 6.5
    refresh.assert_not_awaited()
