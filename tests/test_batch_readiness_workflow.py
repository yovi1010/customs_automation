from datetime import UTC, datetime

from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot
from customs_assistant.batch.domain_readiness import (
    DomainReadinessState,
    ReadinessDimension,
    ReadinessStatus,
    build_batch_job_readiness,
    build_readiness_aggregate,
)
from customs_assistant.batch.models import BatchJob

HASH = "c" * 64


def test_batch_job_carries_one_snapshot_bound_response():
    states = [
        DomainReadinessState(
            dimension=dimension,
            status=ReadinessStatus.READY,
            check_version="v1",
            input_snapshot_id="s",
            input_snapshot_sha256=HASH,
        )
        for dimension in ReadinessDimension
    ]
    readiness = build_readiness_aggregate(packet_id="p", snapshot_id="s", snapshot_sha256=HASH, states=states)
    job = BatchJob(job_id="p", domain_readiness=readiness)
    assert job.domain_readiness == readiness
    assert readiness.status is ReadinessStatus.READY
    assert readiness.permits([ReadinessDimension.CLASSIFICATION, ReadinessDimension.VALUATION])


def test_no_live_enrichment_remains_visible_and_reopen_invalidates_old_result():
    taric = DomainReadinessState(
        dimension=ReadinessDimension.TARIC_NTM,
        status=ReadinessStatus.NOT_CHECKED,
        check_version="no-live",
        input_snapshot_id="old",
        input_snapshot_sha256=HASH,
    )
    readiness = build_readiness_aggregate(packet_id="p", snapshot_id="new", snapshot_sha256=HASH, states=[taric])
    assert readiness.state_for(ReadinessDimension.TARIC_NTM).status is ReadinessStatus.NOT_CHECKED
    assert readiness.state_for(ReadinessDimension.TARIC_NTM).issues[0].issue_id == "readiness.stale.taric_ntm"


def test_job_builder_binds_response_to_exact_reviewed_snapshot():
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-1",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="reviewer",
        created_at=datetime(2026, 7, 11, tzinfo=UTC),
    )
    readiness = build_batch_job_readiness(BatchJob(job_id="packet-1"), snapshot)
    assert readiness.input_snapshot_id == snapshot.snapshot_id
    assert readiness.input_snapshot_sha256 == snapshot.content_sha256
    assert readiness.state_for(ReadinessDimension.TARIC_NTM).status is ReadinessStatus.NOT_CHECKED
