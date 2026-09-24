"""Draft source corrections remain possible without any calculated items."""
import json
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
from fasthtml.core import to_xml

from app.pages.batch_flow import routes
from tests.test_draft_manual_workflow_regressions import _completed_preview_job


def test_failed_draft_source_edits_are_revision_bound_and_durable(tmp_path, monkeypatch):
    import app.main as app_main
    from starlette.testclient import TestClient
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    job = _completed_preview_job()
    job.items = []
    job.provisional_decision_preview = None
    job.error = "Synthetic calculation failure"
    repository = BatchJobRepository(tmp_path / "failed.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    processor.decision_pipeline.run = AsyncMock(side_effect=AssertionError("No provider calls on edit"))
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    soup = BeautifulSoup(to_xml(routes._draft_body({}, job, auto_quote=False)), "html.parser")
    control = soup.select_one('input[hx-post$="/goods"][name="value"]')
    assert control is not None
    payload = json.loads(control["hx-vals"])
    assert payload["source_row_id"] == job.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].line_id
    payload["value"] = "Corrected synthetic goods"
    with TestClient(app_main.app) as client:
        result = client.post(control["hx-post"], data=payload)
        assert result.status_code == 200
        saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        assert saved.packet_snapshot_ledger.current_snapshot.reviewed_rows[0].description == payload["value"]
        assert saved.items == []
        assert saved.packet_snapshot_ledger.active_approval is None
        result = client.post(control["hx-post"], data={**payload, "value": "Stale overwrite"})
        assert "Stale overwrite" not in result.text
        assert repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id).packet_snapshot_ledger.current_snapshot.reviewed_rows[0].description == payload["value"]
    processor.decision_pipeline.run.assert_not_called()


def test_two_reordered_rows_keep_corrections_after_repository_reload(tmp_path, monkeypatch):
    import app.main as app_main
    from starlette.testclient import TestClient
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.batch.document_intelligence.review_state import initialize_packet_review_state
    job = _completed_preview_job()
    job.items = []
    job.provisional_decision_preview = None
    job.error = "Synthetic failure"
    second = job.document_bundle.declaration_facts.goods.lines[0].model_copy(deep=True)
    second.line_id = "second-source-row"
    job.document_bundle.declaration_facts.goods.lines.insert(0, second)
    job.packet_snapshot_ledger, job.packet_review_command_log = initialize_packet_review_state(
        packet_id=job.job_id, owner_id=job.owner_id, bundle=job.document_bundle)
    repository = BatchJobRepository(tmp_path / "two-rows.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    processor.decision_pipeline.run = AsyncMock(side_effect=AssertionError("No provider calls"))
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    identities = [r.line_id for r in job.packet_snapshot_ledger.current_snapshot.reviewed_rows]
    with TestClient(app_main.app) as client:
        for identity, value in zip(reversed(identities), ("First correction", "Second correction")):
            saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
            response = client.post(f"/batch/flow/{job.job_id}/line/999/goods", data={
                "source_row_id": identity, "expected_revision": routes._log_revision(saved),
                "field": "description", "value": value})
            assert response.status_code == 200
    reloaded = BatchJobRepository(tmp_path / "two-rows.sqlite").get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    rows = {r.line_id: r.description for r in reloaded.packet_snapshot_ledger.current_snapshot.reviewed_rows}
    assert rows[identities[1]] == "First correction"
    assert rows[identities[0]] == "Second correction"
    assert reloaded.packet_snapshot_ledger.active_approval is None
    processor.decision_pipeline.run.assert_not_called()
