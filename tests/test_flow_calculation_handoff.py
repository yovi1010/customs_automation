"""Entering Draft stays provisional until its explicit approval action."""

from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from app.pages.batch_flow import routes
from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
from customs_assistant.batch.orchestration import BatchJobRepository
from customs_assistant.batch.processor import BatchProcessor
from tests.test_batch_approved_stage_resume import _approved_job


@pytest.fixture(autouse=True)
def _offline_preview_worker(monkeypatch):
    """Keep auto-preview navigation tests offline."""
    monkeypatch.setattr(routes, "start_provisional_decision", Mock())


@pytest.mark.parametrize("endpoint", ["proceed", "scan/continue"])
def test_navigation_to_draft_never_approves_or_starts_domains(tmp_path, monkeypatch, endpoint) -> None:
    import app.main as app_main

    job, _ = _approved_job("continue-calculation")
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=job.document_bundle,
        validation_report=job.document_validation_report,
    )
    repository = BatchJobRepository(tmp_path / "jobs.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    launch = Mock()
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(
        job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id,
    ))
    with TestClient(app_main.app) as client:
        response = client.post(
            f"/batch/flow/{job.job_id}/{endpoint}",
            data={"mode": "resolve", "next": "draft", "approve_calculation": "yes", "expected_revision": "0"},
            headers={"HX-Current-URL": "http://testserver/batch/flow/scan"},
        )
    assert response.status_code == 200
    assert 'id="flow-draft-body"' in response.text
    launch.assert_not_called()
    stored = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert stored.packet_snapshot_ledger.active_approval is None
    assert stored.packet_review_command_log.revision == 0


@pytest.mark.parametrize("endpoint", ["proceed", "scan/continue"])
def test_material_blocker_opens_editable_draft_without_approval(tmp_path, monkeypatch, endpoint) -> None:
    """A hidden material blocker must leave source correction controls reachable."""
    import app.main as app_main
    from customs_assistant.batch.document_intelligence.approval_gate import build_material_approval_gate

    job, _ = _approved_job("blocked-continue")
    job.document_bundle.declaration_facts.goods.lines.clear()
    job.document_bundle.goods_candidates.clear()
    job.document_bundle.schema_extraction_results.clear()
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=job.document_bundle,
        validation_report=job.document_validation_report,
    )
    assert not build_material_approval_gate(job).can_approve
    repository = BatchJobRepository(tmp_path / "blocked.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository, requests_per_minute=999)
    launch = Mock()
    monkeypatch.setattr(processor, "_launch_approved_job_resume", launch)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(
        job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id,
    ))
    # Reproduce the mismatch: visible comparison choices are resolved, but
    # the real material gate rejects the packet's missing invoice goods.
    monkeypatch.setattr(routes, "_flow_ready_for_draft", lambda _: True)
    with TestClient(app_main.app) as client:
        response = client.post(
            f"/batch/flow/{job.job_id}/{endpoint}",
            data={"mode": "resolve", "next": "draft", "expected_revision": "0"},
            headers={"HX-Current-URL": "http://testserver/batch/flow/scan"},
        )
    assert response.status_code == 200
    assert 'id="flow-draft-body"' in response.text
    assert 'id="flow-source-review"' in response.text
    assert 'href="#flow-source-review"' in response.text
    assert 'class="flow-banner flow-banner-warn"' in response.text
    assert response.headers["HX-Push-Url"] == f"/batch/flow/{job.job_id}/draft"
    launch.assert_not_called()
    stored = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert stored.packet_snapshot_ledger.active_approval is None
    assert stored.packet_review_command_log.revision == 0
