from datetime import UTC, datetime

import pytest

from customs_assistant.batch.document_intelligence.snapshots import (
    DerivedArtifact,
    DerivedArtifactKind,
    PacketSnapshotLedger,
    ReviewedDocumentInclusionDecision,
    ReviewedPacketSnapshot,
    SnapshotIssue,
    invalidate_for_snapshot_change,
)

NOW = datetime(2026, 7, 11, tzinfo=UTC)


def _snapshot(*, revision: int = 0, values: dict[str, str] | None = None) -> ReviewedPacketSnapshot:
    return ReviewedPacketSnapshot.build(
        snapshot_id=f"snapshot-{revision}",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=revision,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=revision,
        reviewed_values=values if values is not None else {"invoice.currency": "EUR"},
        actor_id="reviewer-1",
        created_at=NOW,
    )


def test_snapshot_hash_is_deterministic_and_ignores_mapping_order() -> None:
    first = _snapshot(values={"invoice.currency": "EUR", "invoice.number": "INV-1"})
    second = ReviewedPacketSnapshot.build(
        snapshot_id="another-id",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={"invoice.number": "INV-1", "invoice.currency": "EUR"},
        actor_id="another-reviewer",
        created_at=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert first.content_sha256 == second.content_sha256


@pytest.mark.parametrize("field_name", ["base_artifact_hashes", "reviewed_values", "schema_versions"])
def test_snapshot_content_mappings_cannot_be_mutated_in_place(field_name: str) -> None:
    snapshot = _snapshot(values={"invoice.total_amount": "100 EUR"})
    original_hash = snapshot.content_sha256

    with pytest.raises(TypeError, match="immutable"):
        getattr(snapshot, field_name)["changed"] = "value"

    assert snapshot.content_sha256 == original_hash
    assert ReviewedPacketSnapshot.model_validate_json(snapshot.model_dump_json()) == snapshot


def test_approved_revision_is_immutable_and_new_revision_supersedes_it() -> None:
    ledger = PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="tenant-1")
    ledger = ledger.add_snapshot(_snapshot())
    ledger = ledger.approve(
        snapshot_id="snapshot-0",
        expected_sha256=ledger.current_snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id="tenant-1",
        reason="packet checked",
        approved_at=NOW,
    )
    updated = ledger.add_snapshot(_snapshot(revision=1, values={"invoice.currency": "BGN"}))
    assert ledger.approvals[0].superseded is False
    assert updated.approvals[0].superseded is True
    assert ledger.current_snapshot.reviewed_values["invoice.currency"] == "EUR"
    assert updated.current_snapshot.reviewed_values["invoice.currency"] == "BGN"


def test_empty_optional_sections_are_stable() -> None:
    snapshot = _snapshot(values={})
    restored = ReviewedPacketSnapshot.model_validate_json(snapshot.model_dump_json())
    assert restored.content_sha256 == snapshot.content_sha256
    assert restored.reviewed_rows == ()
    assert restored.reviewed_links == ()


def test_legacy_snapshot_payload_without_document_inclusions_round_trips() -> None:
    """The append-only inclusion field preserves hashes for older snapshots."""

    snapshot = _snapshot(values={})
    payload = snapshot.model_dump(mode="json")
    restored = ReviewedPacketSnapshot.model_validate(payload)

    assert restored.reviewed_document_inclusions == ()
    assert restored.content_sha256 == snapshot.content_sha256


def test_document_inclusion_changes_snapshot_hash_and_stales_all_outputs() -> None:
    """Excluding evidence is a new effective input for every derived domain."""

    before = _snapshot(values={})
    after = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-1",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=1,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=1,
        reviewed_values={},
        reviewed_document_inclusions=(
            ReviewedDocumentInclusionDecision(
                document_id="segment-1",
                included=False,
                actor_id="reviewer-1",
                reason="Synthetic source is unrelated.",
                command_id="review:segment-1",
            ),
        ),
        actor_id="reviewer-1",
        created_at=NOW,
    )
    artifacts = tuple(
        DerivedArtifact(
            artifact_id=f"artifact-{kind.value}",
            kind=kind,
            input_snapshot_id=before.snapshot_id,
            input_snapshot_sha256=before.content_sha256,
            dependency_sha256="b" * 64,
            algorithm_version="test",
        )
        for kind in DerivedArtifactKind
    )

    invalidation = invalidate_for_snapshot_change(before, after, artifacts)

    assert before.content_sha256 != after.content_sha256
    assert invalidation.changed_field_keys == ("document.inclusion",)
    assert {artifact.kind for artifact in invalidation.stale_artifacts} == set(DerivedArtifactKind)


def test_unresolved_blocker_cannot_be_approved() -> None:
    blocked = ReviewedPacketSnapshot.build(
        snapshot_id="blocked",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        issues=(SnapshotIssue(issue_id="missing-total", severity="blocking", resolved=False),),
        actor_id="reviewer-1",
        created_at=NOW,
    )
    ledger = PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="tenant-1").add_snapshot(blocked)
    with pytest.raises(ValueError, match="blocking issues"):
        ledger.approve(
            snapshot_id="blocked",
            expected_sha256=blocked.content_sha256,
            actor_id="reviewer-1",
            owner_id="tenant-1",
            reason="approve anyway",
            approved_at=NOW,
        )
