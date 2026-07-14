import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from customs_assistant.misv.bg415a.business_rules import REQUIRED_BG415A_RULE_FAMILIES
from customs_assistant.misv.release_manifest import (
    ArtifactAvailability,
    MisvArtifactRecord,
    MisvReleaseActivationStore,
    MisvReleaseManifest,
    PromotionGateRecord,
    PromotionGateReport,
    ReleasePromotionEvidence,
    evaluate_release_promotion,
    load_misv_release_manifest,
    misv_release_manifest_sha256,
    verify_misv_release_manifest,
)


def _manifest(checksum: str) -> dict[str, object]:
    return {
        "release_id": "misv-5.07-local-2026-07-12",
        "misv_version": "5.07",
        "effective_date": "2026-01-01",
        "inspected_at": "2026-07-12T08:00:00Z",
        "source_reference": "Locally retained MISV 5.07 schema package; authoritative URL not recorded.",
        "source_channel": "owner-supplied local archive; publisher channel not verified",
        "archive_filename": "synthetic-misv-5.07.7z",
        "archive_sha256": "b" * 64,
        "authority_status": "local_unverified",
        "effective_date_status": "verified",
        "storage_rights_status": "approved_subset",
        "specialist_approval_status": "not_checked",
        "artifacts": [
            {
                "artifact_id": "bg415a-xsd",
                "relative_path": "BG415A.xsd",
                "availability": "available",
                "sha256": checksum,
                "source_status": "inspected",
            },
            {
                "artifact_id": "business-rules-workbook",
                "availability": "unavailable",
                "source_status": "not_checked",
                "reason": "Artifact is not legally stored in this repository.",
            },
        ],
    }


def _promotable_manifest(checksum: str) -> dict[str, object]:
    """Return synthetic evidence-complete metadata for activation tests only."""

    payload = _manifest(checksum)
    payload["artifacts"] = [
        payload["artifacts"][0],  # type: ignore[index]
        *(
            {
                "artifact_id": artifact_id,
                "availability": "referenced",
                "sha256": digest * 64,
                "source_status": "inspected",
                "external_reference": f"retention://synthetic-misv-5.07/{artifact_id}",
                "retention_policy_id": "synthetic-release-evidence-v1",
                "retention_status": "approved",
            }
            for artifact_id, digest in (
                ("release-archive", "b"),
                ("business-rules-workbook", "c"),
                ("wsdl", "d"),
                ("release-notes", "e"),
            )
        ),
    ]
    return payload


def test_manifest_load_is_typed_and_deterministic(tmp_path):
    artifact = tmp_path / "BG415A.xsd"
    artifact.write_bytes(b"schema")
    payload = _manifest(hashlib.sha256(b"schema").hexdigest())
    path = tmp_path / "release.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    first = load_misv_release_manifest(path)
    second = load_misv_release_manifest(path)
    assert first == second
    assert misv_release_manifest_sha256(first) == misv_release_manifest_sha256(second)
    assert first.misv_version == "5.07"
    assert first.effective_date == date(2026, 1, 1)
    assert first.inspected_at == datetime(2026, 7, 12, 8, tzinfo=UTC)
    assert verify_misv_release_manifest(first, artifact_root=tmp_path).valid


def test_manifest_detects_tampering(tmp_path):
    artifact = tmp_path / "BG415A.xsd"
    artifact.write_bytes(b"schema")
    manifest = MisvReleaseManifest.model_validate(_manifest(hashlib.sha256(b"schema").hexdigest()))
    artifact.write_bytes(b"tampered")
    result = verify_misv_release_manifest(manifest, artifact_root=tmp_path)
    assert result.valid is False
    assert result.issues[0].code == "checksum_mismatch"


def test_unavailable_artifact_is_explicitly_not_checked():
    record = MisvArtifactRecord(
        artifact_id="workbook",
        availability=ArtifactAvailability.UNAVAILABLE,
        source_status="not_checked",
        reason="Not legally stored.",
    )
    assert record.sha256 is None
    assert record.relative_path is None


def test_available_artifact_requires_path_and_checksum():
    with pytest.raises(ValueError, match="available artifact"):
        MisvArtifactRecord(artifact_id="xsd", availability="available", source_status="inspected")


def test_supersession_is_explicit_and_cannot_self_reference():
    manifest = MisvReleaseManifest.model_validate({**_manifest("a" * 64), "supersedes_release_id": "misv-5.06"})
    assert manifest.supersedes_release_id == "misv-5.06"
    with pytest.raises(ValueError, match="supersede itself"):
        MisvReleaseManifest.model_validate(
            {**_manifest("a" * 64), "supersedes_release_id": "misv-5.07-local-2026-07-12"}
        )


def test_bundled_misv_507_manifest_verifies_and_is_not_business_ready():
    release_root = Path(__file__).resolve().parents[2] / "src" / "customs_assistant" / "misv" / "schemas" / "misv_5_07"
    manifest = load_misv_release_manifest(release_root / "release_manifest.json")

    assert verify_misv_release_manifest(manifest, artifact_root=release_root).valid
    assert manifest.effective_date is None
    assert manifest.authority_status == "local_unverified"
    assert manifest.specialist_approval_status == "not_checked"
    assert any(
        item.artifact_id == "business-rules-workbook" and item.availability == "unavailable"
        for item in manifest.artifacts
    )

    decision = evaluate_release_promotion(
        manifest, _promotion_evidence(manifest, corpus_passed=False, specialist_id="")
    )
    assert decision.can_activate is False
    assert {"corpus", "specialist", "effective_date", "authority"} <= set(decision.failed_gates)


def test_durable_activation_blocks_failed_corpus_and_records_rollback(tmp_path):
    store = MisvReleaseActivationStore(tmp_path / "releases.sqlite")
    artifact = tmp_path / "BG415A.xsd"
    artifact.write_bytes(b"schema")
    checksum = hashlib.sha256(b"schema").hexdigest()
    prior_manifest = MisvReleaseManifest.model_validate(
        {
            **_promotable_manifest(checksum),
            "release_id": "misv-5.06",
            "authority_status": "authoritative_verified",
            "specialist_approval_status": "approved",
        }
    )
    manifest = prior_manifest.model_copy(update={"release_id": "misv-5.07", "supersedes_release_id": "misv-5.06"})
    blocked = _promotion_evidence(manifest, corpus_passed=False)
    with pytest.raises(ValueError, match="corpus"):
        store.activate(
            manifest=manifest,
            evidence=blocked,
            artifact_root=tmp_path,
            actor_id="specialist",
            occurred_at=datetime.now(UTC),
        )
    assert store.active_event() is None

    store.activate(
        manifest=prior_manifest,
        evidence=_promotion_evidence(prior_manifest),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime.now(UTC),
    )
    activated = store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime.now(UTC),
    )
    rollback = store.activate(
        manifest=prior_manifest,
        evidence=_promotion_evidence(prior_manifest, rollback_release_id="misv-5.06"),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime.now(UTC),
        action="rollback",
    )
    assert rollback.prior_release_id == activated.release_id
    assert store.active_event() == rollback
    assert [event.action for event in store.events()] == ["activate", "activate", "rollback"]


def test_repeated_activation_appends_unique_events(tmp_path) -> None:
    store = MisvReleaseActivationStore(tmp_path / "releases.sqlite")
    artifact = tmp_path / "BG415A.xsd"
    artifact.write_bytes(b"schema")
    manifest = MisvReleaseManifest.model_validate(
        {
            **_promotable_manifest(hashlib.sha256(b"schema").hexdigest()),
            "authority_status": "authoritative_verified",
            "specialist_approval_status": "approved",
        }
    )
    occurred_at = datetime(2026, 7, 12, tzinfo=UTC)

    first = store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=occurred_at,
    )
    second = store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=occurred_at,
    )

    assert first.event_id != second.event_id
    assert store.events() == (first, second)
    assert store.active_event() == second


def test_activate_rollback_reactivate_cycle_preserves_every_occurrence(tmp_path) -> None:
    store = MisvReleaseActivationStore(tmp_path / "releases.sqlite")
    artifact = tmp_path / "BG415A.xsd"
    artifact.write_bytes(b"schema")
    checksum = hashlib.sha256(b"schema").hexdigest()
    release_a = MisvReleaseManifest.model_validate(
        {
            **_promotable_manifest(checksum),
            "release_id": "misv-a",
            "authority_status": "authoritative_verified",
            "specialist_approval_status": "approved",
        }
    )
    release_b = release_a.model_copy(update={"release_id": "misv-b", "supersedes_release_id": "misv-a"})

    event_a = store.activate(
        manifest=release_a,
        evidence=_promotion_evidence(release_a),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 10, tzinfo=UTC),
    )
    event_b = store.activate(
        manifest=release_b,
        evidence=_promotion_evidence(release_b),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 11, tzinfo=UTC),
    )
    rollback_a = store.activate(
        manifest=release_a,
        evidence=_promotion_evidence(release_a, rollback_release_id="misv-a"),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 12, tzinfo=UTC),
        action="rollback",
    )
    reactivate_b = store.activate(
        manifest=release_b,
        evidence=_promotion_evidence(release_b),
        artifact_root=tmp_path,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 13, tzinfo=UTC),
    )

    assert store.events() == (event_a, event_b, rollback_a, reactivate_b)
    assert len({event.event_id for event in store.events()}) == 4
    assert reactivate_b.prior_release_id == "misv-a"
    assert store.active_event() == reactivate_b


def test_concurrent_repeated_activation_keeps_all_events_and_valid_pointer(tmp_path) -> None:
    path = tmp_path / "releases.sqlite"
    store = MisvReleaseActivationStore(path)
    artifact = tmp_path / "BG415A.xsd"
    artifact.write_bytes(b"schema")
    manifest = MisvReleaseManifest.model_validate(
        {
            **_promotable_manifest(hashlib.sha256(b"schema").hexdigest()),
            "authority_status": "authoritative_verified",
            "specialist_approval_status": "approved",
        }
    )

    def activate(index: int):
        return MisvReleaseActivationStore(path).activate(
            manifest=manifest,
            evidence=_promotion_evidence(manifest),
            artifact_root=tmp_path,
            actor_id=f"specialist-{index}",
            occurred_at=datetime(2026, 7, 12, tzinfo=UTC),
        )

    with ThreadPoolExecutor(max_workers=4) as executor:
        created = tuple(executor.map(activate, range(4)))

    history = store.events()
    assert len(history) == 4
    assert {event.event_id for event in history} == {event.event_id for event in created}
    assert store.active_event() in history


def _promotion_evidence(
    manifest: MisvReleaseManifest,
    *,
    corpus_passed: bool = True,
    specialist_id: str = "specialist-approval-1",
    rollback_release_id: str | None = None,
) -> ReleasePromotionEvidence:
    digest = misv_release_manifest_sha256(manifest)
    return ReleasePromotionEvidence(
        gates=tuple(
            PromotionGateRecord.from_report(
                PromotionGateReport(
                    gate_id=gate_id,
                    manifest_sha256=digest,
                    runner_id=f"synthetic-{gate_id}-runner",
                    runner_version="v1",
                    checked_at=datetime(2026, 7, 12, tzinfo=UTC),
                    checked_count=(
                        2
                        if gate_id == "fixtures"
                        else len(REQUIRED_BG415A_RULE_FAMILIES)
                        if gate_id == "conformance"
                        else 1
                    ),
                    failed_count=1 if gate_id == "corpus" and not corpus_passed else 0,
                    blocking_not_checked_count=0,
                    accepted_fixture_count=1 if gate_id == "fixtures" else 0,
                    rejected_fixture_count=1 if gate_id == "fixtures" else 0,
                    fixture_corpus_id=(
                        "synthetic-anonymized-bg415a-accepted-rejected-v1" if gate_id == "fixtures" else None
                    ),
                    fixture_corpus_sha256="f" * 64 if gate_id == "fixtures" else None,
                    covered_rule_families=(REQUIRED_BG415A_RULE_FAMILIES if gate_id == "conformance" else ()),
                    passed=corpus_passed if gate_id == "corpus" else True,
                )
            )
            for gate_id in ("schema", "fixtures", "corpus", "conformance")
        ),
        specialist_approval_id=specialist_id,
        specialist_jurisdiction="BG",
        specialist_rule_coverage_status="approved",
        rollback_release_id=rollback_release_id,
    )
