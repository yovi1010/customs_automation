import pytest

from customs_assistant.batch.approved_snapshot_handoff import ApprovedExtractionSnapshotHandoff
from customs_assistant.batch.decision_pipeline import _upsert_snapshot_artifacts
from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.orchestration import BatchJobRepository, DurableStageOrchestrator, LeaseLostError


def test_duplicate_delivery_and_provider_response_create_one_effect(tmp_path):
    repo = BatchJobRepository(tmp_path / "db")
    repo.save(BatchJob(job_id="j"))
    o = DurableStageOrchestrator(repo)
    a = o.enqueue("j", "provider", {"request": "same"})
    assert o.enqueue("j", "provider", {"request": "same"}).input_key == a.input_key
    lease = o.claim("j", "provider", a.input_key, "w")
    assert lease
    done = o.commit(lease, {"answer": 42})
    assert o.artifact(
        done.artifact_digest,
        job_id="j",
        owner_id="legacy",
        tenant_id="default",
    ) == b'{"answer":42}'
    with pytest.raises(LeaseLostError):
        o.commit(lease, {"answer": 42})
    with repo._connect() as c:
        assert c.execute("SELECT count(*) FROM artifacts WHERE digest=?", (done.artifact_digest,)).fetchone()[0] == 1


def test_stage_version_changes_identity_but_same_version_deduplicates(tmp_path):
    repo = BatchJobRepository(tmp_path / "db")
    repo.save(BatchJob(job_id="j"))
    orchestrator = DurableStageOrchestrator(repo)
    first = orchestrator.enqueue("j", "classify", {"line": 1}, stage_version="rules-v1")
    duplicate = orchestrator.enqueue("j", "classify", {"line": 1}, stage_version="rules-v1")
    changed = orchestrator.enqueue("j", "classify", {"line": 1}, stage_version="rules-v2")
    assert duplicate.input_key == first.input_key
    assert changed.input_key != first.input_key
    assert changed.input_digest == first.input_digest
    assert orchestrator.input_payload(changed) == b'{"line":1}'


def test_approved_handoff_retry_does_not_duplicate_snapshot_artifacts() -> None:
    job = BatchJob(job_id="packet-1")
    handoff = ApprovedExtractionSnapshotHandoff(
        status="ready",
        snapshot_id="snapshot-1",
        snapshot_sha256="a" * 64,
        approval_id="approval-1",
        line_set_sha256="b" * 64,
    )

    for _ in range(2):
        _upsert_snapshot_artifacts(
            job,
            handoff=handoff,
            workbenches=[],
            origin_preferences=[],
            valuation_worksheet=None,
            taric_enrichments=[],
            processed_items=[],
        )

    assert len(job.derived_snapshot_artifacts) == 2
    assert {item.kind.value for item in job.derived_snapshot_artifacts} == {
        "declaration_lines",
        "readiness",
    }
    assert all(item.dependency_sha256 == handoff.line_set_sha256 for item in job.derived_snapshot_artifacts)
