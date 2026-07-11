from datetime import UTC, datetime

import pytest

from customs_assistant.batch.document_intelligence.snapshots import PacketSnapshotLedger, ReviewedPacketSnapshot

NOW = datetime(2026, 7, 11, tzinfo=UTC)


def _ledger() -> tuple[PacketSnapshotLedger, ReviewedPacketSnapshot]:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-1",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={"invoice.total": "100.00"},
        actor_id="reviewer-1",
        created_at=NOW,
    )
    return PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="tenant-1").add_snapshot(snapshot), snapshot


def test_changed_revision_and_wrong_owner_fail_closed() -> None:
    ledger, snapshot = _ledger()
    with pytest.raises(ValueError, match="hash"):
        ledger.approve(
            snapshot_id=snapshot.snapshot_id,
            expected_sha256="b" * 64,
            actor_id="r",
            owner_id="tenant-1",
            reason="checked",
            approved_at=NOW,
        )
    with pytest.raises(PermissionError):
        ledger.approve(
            snapshot_id=snapshot.snapshot_id,
            expected_sha256=snapshot.content_sha256,
            actor_id="r",
            owner_id="tenant-2",
            reason="checked",
            approved_at=NOW,
        )


def test_replayed_approval_fails_safely_and_reopen_is_audited() -> None:
    ledger, snapshot = _ledger()
    approved = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id="tenant-1",
        reason="checked",
        approved_at=NOW,
    )
    with pytest.raises(ValueError, match="already approved"):
        approved.approve(
            snapshot_id=snapshot.snapshot_id,
            expected_sha256=snapshot.content_sha256,
            actor_id="reviewer-1",
            owner_id="tenant-1",
            reason="replay",
            approved_at=NOW,
        )
    reopened = approved.reopen(
        snapshot_id=snapshot.snapshot_id,
        actor_id="reviewer-2",
        owner_id="tenant-1",
        reason="new evidence",
        reopened_at=NOW,
    )
    assert reopened.approvals[0].superseded is True
    assert reopened.audit_events[-1].action == "reopen"
