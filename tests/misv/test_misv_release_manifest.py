import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from customs_assistant.misv.bg415a.business_rules import REQUIRED_BG415A_RULE_FAMILIES
from customs_assistant.misv.bg415a.workbook_catalog import (
    bundled_bg415a_workbook_catalog_path,
    load_bg415a_workbook_catalog,
    workbook_coverage_sha256,
)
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
        "workbook_coverage_sha256": None,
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


def _synthetic_promotable_release(
    artifact_root: Path,
    *,
    release_id: str,
    supersedes_release_id: str | None = None,
) -> MisvReleaseManifest:
    artifact_root.mkdir(parents=True, exist_ok=True)
    schema_path = artifact_root / "BG415A.xsd"
    schema_path.write_bytes(b"schema")
    catalog = load_bg415a_workbook_catalog(
        bundled_bg415a_workbook_catalog_path()
    ).model_copy(
        update={
            "misv_release_id": release_id,
            "workbook_sha256": "c" * 64,
        }
    )
    catalog_path = artifact_root / "workbook_catalog.json"
    catalog_path.write_text(catalog.model_dump_json(indent=2), encoding="utf-8")
    payload = _promotable_manifest(hashlib.sha256(schema_path.read_bytes()).hexdigest())
    payload.update(
        {
            "release_id": release_id,
            "authority_status": "authoritative_verified",
            "specialist_approval_status": "approved",
            "workbook_coverage_sha256": workbook_coverage_sha256(catalog),
            "supersedes_release_id": supersedes_release_id,
            "artifacts": [
                *payload["artifacts"],  # type: ignore[misc]
                {
                    "artifact_id": "workbook-coverage-catalog",
                    "relative_path": "workbook_catalog.json",
                    "availability": "available",
                    "sha256": hashlib.sha256(catalog_path.read_bytes()).hexdigest(),
                    "source_status": "inspected",
                },
            ],
        }
    )
    return MisvReleaseManifest.model_validate(payload)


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
    assert manifest.authority_status == "owner_attested_official"
    assert manifest.release_date == date(2026, 5, 29)
    assert manifest.specialist_approval_status == "not_checked"
    assert any(
        item.artifact_id == "business-rules-workbook"
        and item.availability == "fingerprinted_unretained"
        for item in manifest.artifacts
    )

    decision = evaluate_release_promotion(
        manifest, _promotion_evidence(manifest, corpus_passed=False, specialist_id="")
    )
    assert decision.can_activate is False
    assert {"corpus", "specialist", "effective_date", "authority", "retention"} <= set(
        decision.failed_gates
    )


def test_bundled_manifest_accepts_checkout_only_json_line_endings(tmp_path: Path) -> None:
    release_root = Path(__file__).resolve().parents[2] / "src" / "customs_assistant" / "misv" / "schemas" / "misv_5_07"
    checkout_root = tmp_path / "misv_5_07"
    shutil.copytree(release_root, checkout_root)
    for filename in ("source_inventory.json", "workbook_catalog.json"):
        artifact_path = checkout_root / filename
        normalized = artifact_path.read_bytes().replace(b"\r\n", b"\n")
        artifact_path.write_bytes(normalized.replace(b"\n", b"\r\n"))

    manifest = load_misv_release_manifest(checkout_root / "release_manifest.json")

    assert verify_misv_release_manifest(manifest, artifact_root=checkout_root).valid


def test_promotion_and_verification_require_local_release_bound_coverage_catalog(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "misv-release"
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-synthetic-coverage",
    )
    without_catalog = manifest.model_copy(
        update={
            "artifacts": tuple(
                artifact
                for artifact in manifest.artifacts
                if artifact.artifact_id != "workbook-coverage-catalog"
            )
        }
    )

    verification = verify_misv_release_manifest(
        without_catalog,
        artifact_root=release_root,
    )
    decision = evaluate_release_promotion(
        without_catalog,
        _promotion_evidence(without_catalog),
    )

    assert verification.valid is False
    assert "workbook_coverage_mismatch" in {issue.code for issue in verification.issues}
    assert decision.can_activate is False
    assert "retention" in decision.failed_gates


def test_verification_detects_canonical_catalog_tamper_even_with_updated_file_sha(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "misv-release"
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-synthetic-coverage",
    )
    catalog_path = release_root / "workbook_catalog.json"
    catalog_payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog_payload["catalog_id"] = "tampered-catalog"
    catalog_path.write_text(json.dumps(catalog_payload), encoding="utf-8")
    changed_file_sha = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    changed_artifacts = tuple(
        artifact.model_copy(update={"sha256": changed_file_sha})
        if artifact.artifact_id == "workbook-coverage-catalog"
        else artifact
        for artifact in manifest.artifacts
    )
    manifest = manifest.model_copy(update={"artifacts": changed_artifacts})

    result = verify_misv_release_manifest(manifest, artifact_root=release_root)

    assert result.valid is False
    assert "workbook_coverage_mismatch" in {issue.code for issue in result.issues}
    assert "checksum_mismatch" not in {
        issue.code
        for issue in result.issues
        if issue.artifact_id == "workbook-coverage-catalog"
    }


def test_verification_rejects_catalog_for_a_different_release(tmp_path: Path) -> None:
    release_root = tmp_path / "misv-release"
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-selected-release",
    )
    catalog_path = release_root / "workbook_catalog.json"
    catalog = load_bg415a_workbook_catalog(catalog_path).model_copy(
        update={"misv_release_id": "misv-different-release"}
    )
    catalog_path.write_text(catalog.model_dump_json(indent=2), encoding="utf-8")
    file_sha = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    artifacts = tuple(
        artifact.model_copy(update={"sha256": file_sha})
        if artifact.artifact_id == "workbook-coverage-catalog"
        else artifact
        for artifact in manifest.artifacts
    )
    manifest = manifest.model_copy(
        update={
            "artifacts": artifacts,
            "workbook_coverage_sha256": workbook_coverage_sha256(catalog),
        }
    )

    result = verify_misv_release_manifest(manifest, artifact_root=release_root)

    assert result.valid is False
    assert "workbook_coverage_mismatch" in {issue.code for issue in result.issues}


def test_verification_binds_release_archive_artifact_to_manifest_digest(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "misv-release"
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-synthetic-archive",
    )
    artifacts = tuple(
        artifact.model_copy(update={"sha256": "f" * 64})
        if artifact.artifact_id == "release-archive"
        else artifact
        for artifact in manifest.artifacts
    )

    result = verify_misv_release_manifest(
        manifest.model_copy(update={"artifacts": artifacts}),
        artifact_root=release_root,
    )

    assert result.valid is False
    assert "archive_digest_mismatch" in {issue.code for issue in result.issues}


def test_durable_activation_blocks_failed_corpus_and_records_rollback(tmp_path):
    store = MisvReleaseActivationStore(tmp_path / "releases.sqlite")
    prior_root = tmp_path / "misv-5.06"
    release_root = tmp_path / "misv-5.07"
    prior_manifest = _synthetic_promotable_release(
        prior_root,
        release_id="misv-5.06",
    )
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-5.07",
        supersedes_release_id="misv-5.06",
    )
    blocked = _promotion_evidence(manifest, corpus_passed=False)
    with pytest.raises(ValueError, match="corpus"):
        store.activate(
            manifest=manifest,
            evidence=blocked,
            artifact_root=release_root,
            actor_id="specialist",
            occurred_at=datetime.now(UTC),
        )
    assert store.active_event() is None

    store.activate(
        manifest=prior_manifest,
        evidence=_promotion_evidence(prior_manifest),
        artifact_root=prior_root,
        actor_id="specialist",
        occurred_at=datetime.now(UTC),
    )
    activated = store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=release_root,
        actor_id="specialist",
        occurred_at=datetime.now(UTC),
    )
    rollback = store.activate(
        manifest=prior_manifest,
        evidence=_promotion_evidence(prior_manifest, rollback_release_id="misv-5.06"),
        artifact_root=prior_root,
        actor_id="specialist",
        occurred_at=datetime.now(UTC),
        action="rollback",
    )
    assert rollback.prior_release_id == activated.release_id
    assert store.active_event() == rollback
    assert [event.action for event in store.events()] == ["activate", "activate", "rollback"]


def test_repeated_activation_appends_unique_events(tmp_path) -> None:
    store = MisvReleaseActivationStore(tmp_path / "releases.sqlite")
    release_root = tmp_path / "misv-5.07"
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-5.07-local-2026-07-12",
    )
    occurred_at = datetime(2026, 7, 12, tzinfo=UTC)

    first = store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=release_root,
        actor_id="specialist",
        occurred_at=occurred_at,
    )
    second = store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=release_root,
        actor_id="specialist",
        occurred_at=occurred_at,
    )

    assert first.event_id != second.event_id
    assert store.events() == (first, second)
    assert store.active_event() == second


def test_activate_rollback_reactivate_cycle_preserves_every_occurrence(tmp_path) -> None:
    store = MisvReleaseActivationStore(tmp_path / "releases.sqlite")
    release_a_root = tmp_path / "misv-a"
    release_b_root = tmp_path / "misv-b"
    release_a = _synthetic_promotable_release(
        release_a_root,
        release_id="misv-a",
    )
    release_b = _synthetic_promotable_release(
        release_b_root,
        release_id="misv-b",
        supersedes_release_id="misv-a",
    )

    event_a = store.activate(
        manifest=release_a,
        evidence=_promotion_evidence(release_a),
        artifact_root=release_a_root,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 10, tzinfo=UTC),
    )
    event_b = store.activate(
        manifest=release_b,
        evidence=_promotion_evidence(release_b),
        artifact_root=release_b_root,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 11, tzinfo=UTC),
    )
    rollback_a = store.activate(
        manifest=release_a,
        evidence=_promotion_evidence(release_a, rollback_release_id="misv-a"),
        artifact_root=release_a_root,
        actor_id="specialist",
        occurred_at=datetime(2026, 7, 12, 12, tzinfo=UTC),
        action="rollback",
    )
    reactivate_b = store.activate(
        manifest=release_b,
        evidence=_promotion_evidence(release_b),
        artifact_root=release_b_root,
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
    release_root = tmp_path / "misv-5.07"
    manifest = _synthetic_promotable_release(
        release_root,
        release_id="misv-5.07-local-2026-07-12",
    )

    def activate(index: int):
        return MisvReleaseActivationStore(path).activate(
            manifest=manifest,
            evidence=_promotion_evidence(manifest),
            artifact_root=release_root,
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
    coverage_digest = manifest.workbook_coverage_sha256 or "9" * 64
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
                    rule_coverage_sha256=(coverage_digest if gate_id == "conformance" else None),
                    passed=corpus_passed if gate_id == "corpus" else True,
                )
            )
            for gate_id in ("schema", "fixtures", "corpus", "conformance")
        ),
        specialist_approval_id=specialist_id,
        specialist_jurisdiction="BG",
        specialist_rule_coverage_status="approved",
        approved_manifest_sha256=digest if specialist_id else None,
        approved_rule_coverage_sha256=coverage_digest if specialist_id else None,
        rollback_release_id=rollback_release_id,
    )
