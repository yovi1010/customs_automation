from __future__ import annotations

from datetime import UTC, datetime, timedelta

from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot
from customs_assistant.core.config import CustomsConfig
from customs_assistant.core.extraction_profiles import (
    CANDIDATE_R3_EXTRACTION_PROFILE,
    LEGACY_EXTRACTION_PROFILE,
    ExtractionProfileActivationStore,
    ExtractionPromotionEvidence,
)

NOW = datetime(2026, 7, 17, 12, tzinfo=UTC)


def _evidence(*, rollback_version: str, report: str) -> ExtractionPromotionEvidence:
    return ExtractionPromotionEvidence(
        evaluation_status="approved",
        evaluation_report_sha256=report * 64,
        sample_count=500,
        global_gates_passed=True,
        supported_family_gates_passed=True,
        new_failure_clusters_reviewed=True,
        unknown_critical_failure_count=0,
        rollback_profile_version=rollback_version,
        rollback_profile_readable_until=NOW + timedelta(days=91),
    )


def test_rollback_selects_prior_profile_without_rewriting_snapshot(tmp_path) -> None:
    store = ExtractionProfileActivationStore(tmp_path / "activation.sqlite")
    activated = store.activate(
        profile_name="candidate_r3",
        evidence=_evidence(rollback_version=LEGACY_EXTRACTION_PROFILE.version, report="a"),
        actor_id="engineering-owner",
        occurred_at=NOW,
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-1",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        actor_id="reviewer-1",
        created_at=NOW,
        schema_versions={"extraction_profile": activated.profile_version},
    )

    rolled_back = store.rollback(
        evidence=_evidence(rollback_version=CANDIDATE_R3_EXTRACTION_PROFILE.version, report="b"),
        actor_id="on-call-owner",
        occurred_at=NOW + timedelta(minutes=5),
    )
    runtime = CustomsConfig(extraction_profile=rolled_back.profile_name, extraction_shadow_enabled=False)

    assert runtime.active_extraction_profile == LEGACY_EXTRACTION_PROFILE
    assert runtime.extraction_shadow_enabled is False
    assert snapshot.schema_versions["extraction_profile"] == CANDIDATE_R3_EXTRACTION_PROFILE.version
    assert [event.action for event in store.events()] == ["activate", "rollback"]
    assert store.active_event() == rolled_back
