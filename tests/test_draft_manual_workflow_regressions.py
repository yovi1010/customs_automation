"""Manual draft workflow regressions, with no external provider calls."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from app.pages.batch_flow import routes
from app.pages.batch_flow.draft import render_taric_sheet
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from tests.test_packet_comparison_matrix import _happy_bundle


@pytest.mark.asyncio
async def test_draft_entry_after_source_correction_starts_preview(monkeypatch):
    start = Mock()
    monkeypatch.setattr(routes, "start_provisional_decision", start)
    job = BatchJob(job_id="edited-draft", document_bundle=_happy_bundle(), error=routes._INPUTS_CHANGED_ERROR)
    routes._prepare_flow_draft(SimpleNamespace(batch_processor=Mock()), job)
    start.assert_called_once()


def test_manual_taric_has_its_own_submit_and_validation_target():
    sheet = BeautifulSoup(to_xml(render_taric_sheet("job", ProcessedLineItem(line_number=1, description="Goods", taric_code="390410"))), "html.parser")
    form = sheet.select_one("#flow-sheet-form-taric-1")
    assert form.select_one('button[type="submit"]') is not None
    assert form.select_one('input[name="value"]')["pattern"] == "[0-9]{10}"
    assert sheet.select_one("#flow-taric-error") is not None


@pytest.mark.asyncio
async def test_verified_model_proposal_survives_unresolved_comparison():
    from customs_assistant.classification.evidence_comparison import compare_candidates
    from customs_assistant.core.models import ClassificationResult, Item
    codes = ["3904100080", "3904100085"]
    result = ClassificationResult(taric_code=codes[0], taric_code_formatted=codes[0], description="PVC", confidence="medium", reasoning="Provisional")
    response = {"selected_code": "", "questions": ["Confirm physical form"], "candidates": [
        {"code": code, "decisive_requirement": "Physical form", "status": "unresolved", "missing_information": ["Confirm physical form"], "explanation": "Evidence needs review"} for code in codes]}
    result = await compare_candidates(Item(description="PVC"), result,
        retrieve=AsyncMock(return_value=[(c, "PVC: Other") for c in codes]),
        generate=AsyncMock(return_value=json.dumps(response)))
    assert result.taric_code == codes[0]
    assert result.evidence_comparison.selected_code == codes[0]
    assert result.evidence_comparison.status == "needs_review"
    assert result.requires_final_confirmation


def test_sheet_retains_typed_comparison_without_reviving_source_hs():
    from customs_assistant.batch.declaration_classification import DeclarationClassificationWorkbench
    job = BatchJob(job_id="no-hs-fallback", document_bundle=_happy_bundle())
    item = ProcessedLineItem(line_number=1, line_id="line", description="Goods", taric_code=None)
    workbench = DeclarationClassificationWorkbench(line_id="line", source_line_id="source", description="Goods")
    job.items = [item]
    job.declaration_classification_workbenches = [workbench]
    shown, data, _ = routes._taric_review_data(job, item)
    assert shown is item
    assert data is workbench


def _completed_preview_job():
    from customs_assistant.core.money import parse_money_amount
    from customs_assistant.batch.models import ProvisionalDecisionPreview
    from customs_assistant.batch.provisional_decision import preview_input_hash
    from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
    from tests.test_batch_approved_stage_resume import _approved_job
    job, calculation = _approved_job("confirm-preview")
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=job.document_bundle,
        validation_report=job.document_validation_report)
    from app.routes.batch_review_surface import append_packet_review_command
    from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
    for row in job.packet_snapshot_ledger.current_snapshot.reviewed_rows:
        append_packet_review_command(job, actor_id="reviewer", expected_revision=routes._log_revision(job),
            command_type=ReviewCommandType.EDIT_GOODS_ROW, target_id=row.line_id,
            description=row.description, manual_entry=True, reason="Synthetic reviewer transcription")
    for item, line in zip(calculation.processed_items, calculation.normalized_lines):
        item.quantity = float(line.quantity) if line.quantity else None
        item.unit = line.unit
        item.invoice_value = float(parse_money_amount(line.value).amount) if line.value else None
        item.currency = line.currency
        item.taric_code = "3904100080"
    calculation.approved_snapshot_handoff = None
    job.provisional_decision_preview = ProvisionalDecisionPreview(
        snapshot_sha256=job.packet_snapshot_ledger.current_snapshot.content_sha256,
        input_sha256=preview_input_hash(job), status="completed", items=calculation.processed_items,
        calculation=calculation)
    return job


def test_confirm_commits_approval_and_same_calculations_without_provider_run(tmp_path):
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    job = _completed_preview_job()
    repository = BatchJobRepository(tmp_path / "confirm.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    processor.schedule_approved_job_resume = Mock(side_effect=AssertionError("Must not restart models"))
    before = job.provisional_decision_preview.items[0].model_dump()
    reviewed = routes._approve_flow_calculation(SimpleNamespace(batch_processor=processor), job, expected_revision=routes._log_revision(job), actor_id="reviewer")
    stored = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert reviewed.packet_snapshot_ledger.active_approval is not None
    assert stored.items[0].model_dump() == before
    assert stored.approved_extraction_handoff.status == "ready"
    assert routes._draft_refresh_state(stored) == "fresh"
    assert not stored.decision_outputs_stale
    processor.schedule_approved_job_resume.assert_not_called()


def test_confirmation_rejects_changed_line_set_without_saving_approval(tmp_path):
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    job = _completed_preview_job()
    job.provisional_decision_preview.calculation.normalized_lines = []
    repository = BatchJobRepository(tmp_path / "invalid-confirm.sqlite")
    repository[job.job_id] = job
    with pytest.raises(ValueError, match="preview_line_set_changed"):
        routes._approve_flow_calculation(SimpleNamespace(batch_processor=BatchProcessor(job_repository=repository)), job, expected_revision=routes._log_revision(job), actor_id="reviewer")
    stored = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert stored.packet_snapshot_ledger.active_approval is None
    assert stored.provisional_decision_preview.status == "completed"


def test_browser_routes_auto_start_edit_and_confirm_without_repeating_pipeline(tmp_path, monkeypatch):
    """Exercise the route lifecycle instead of only rendering isolated helpers."""
    import time
    import app.main as app_main
    from starlette.testclient import TestClient
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.duty_service import TaricDutyService, DeclarabilityCheckResult, DeclarabilityStatus
    job = _completed_preview_job()
    calculation = job.provisional_decision_preview.calculation.model_copy(deep=True)
    job.provisional_decision_preview = None
    job.error = routes._INPUTS_CHANGED_ERROR
    repository = BatchJobRepository(tmp_path / "browser-routes.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    processor.decision_pipeline.run = AsyncMock(return_value=calculation)
    processor.schedule_approved_job_resume = Mock(side_effect=AssertionError("No repeated calculation"))
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", AsyncMock())
    verification = AsyncMock(return_value=DeclarabilityCheckResult("3904100085", True, DeclarabilityStatus.AVAILABLE))
    monkeypatch.setattr(TaricDutyService, "check_declarable_status", verification)
    with TestClient(app_main.app) as client:
        entry = client.get(f"/batch/flow/{job.job_id}/draft")
        assert 'hx-get="/batch/flow/confirm-preview/draft/body' in entry.text
        for _ in range(100):
            saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
            if saved.provisional_decision_preview.status == "completed":
                break
            time.sleep(0.01)
        assert saved.provisional_decision_preview.status == "completed"
        invalid = client.post(f"/batch/flow/{job.job_id}/line/1/override", data={"kind": "taric", "value": "39041099"})
        assert invalid.headers["HX-Retarget"] == "#flow-taric-error"
        verification.assert_not_awaited()
        edited = client.post(f"/batch/flow/{job.job_id}/line/1/override", data={"kind": "taric", "value": "3904100085"})
        assert edited.status_code == 200
        saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        assert saved.provisional_decision_preview.items[0].taric_code == "3904100085"
        assert saved.provisional_decision_preview.calculation.processed_items[0].taric_code == "3904100085"
        stale = client.post(f"/batch/flow/{job.job_id}/draft/calculate", data={"expected_revision": str(routes._log_revision(saved)), "preview_digest": "stale-tab"})
        assert stale.status_code == 200
        assert repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id).packet_snapshot_ledger.active_approval is None
        confirmation = BeautifulSoup(edited.text, "html.parser").select_one('button[hx-post$="/draft/calculate"]')
        confirmed = client.post(f"/batch/flow/{job.job_id}/draft/calculate", data=json.loads(confirmation["hx-vals"]))
        assert confirmed.status_code == 200
        saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        assert saved.items[0].taric_code == "3904100085"
        assert routes._draft_refresh_state(saved) == "fresh"
        processor.decision_pipeline.run.assert_awaited_once()
        processor.schedule_approved_job_resume.assert_not_called()


@pytest.mark.parametrize("available", [True, False])
def test_unverified_manual_code_does_not_replace_current_value(tmp_path, monkeypatch, available):
    import app.main as app_main
    from starlette.testclient import TestClient
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.duty_service import TaricDutyService, DeclarabilityCheckResult, DeclarabilityStatus
    job = _completed_preview_job()
    repository = BatchJobRepository(tmp_path / "verification.sqlite")
    repository[job.job_id] = job
    monkeypatch.setattr(app_main, "batch_processor", BatchProcessor(job_repository=repository))
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    monkeypatch.setattr(TaricDutyService, "check_declarable_status", AsyncMock(return_value=DeclarabilityCheckResult(
        "3904100000", False if available else None, DeclarabilityStatus.AVAILABLE if available else DeclarabilityStatus.DEGRADED)))
    with TestClient(app_main.app) as client:
        response = client.post(f"/batch/flow/{job.job_id}/line/1/override", data={"kind": "taric", "value": "3904100000"})
    assert response.headers["HX-Retarget"] == "#flow-taric-error"
    saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert saved.provisional_decision_preview.items[0].taric_code == "3904100080"
    assert not saved.provisional_decision_preview.items[0].valuation_override_records


def test_concurrent_preview_edit_wins_over_confirmation(tmp_path):
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.batch.document_intelligence.review_commands import ReviewRevisionConflict
    job = _completed_preview_job()
    repository = BatchJobRepository(tmp_path / "concurrent.sqlite")
    repository[job.job_id] = job
    newer = job.model_copy(deep=True)
    newer.provisional_decision_preview.items[0].taric_code = "3904100085"
    repository[newer.job_id] = newer
    with pytest.raises(ReviewRevisionConflict):
        routes._approve_flow_calculation(SimpleNamespace(batch_processor=BatchProcessor(job_repository=repository)), job,
            expected_revision=routes._log_revision(job), actor_id="reviewer")
    saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert saved.packet_snapshot_ledger.active_approval is None
    assert saved.provisional_decision_preview.items[0].taric_code == "3904100085"
