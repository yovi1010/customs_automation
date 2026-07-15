import hashlib
import json
import shutil
import sqlite3

import pytest

from customs_assistant.misv.bg415a.business_rules import Bg415AConformanceReport
from customs_assistant.misv.bg415a.snapshot_export import (
    Bg415ASnapshotExportStore,
    SnapshotExportStatus,
    export_approved_bg415a_snapshot,
)
from customs_assistant.misv.bg415a.workbook_catalog import (
    load_bg415a_workbook_catalog,
    workbook_coverage_sha256,
)
from customs_assistant.misv.bg415a.xsd_validator import bundled_bg415a_xsd_dir
from customs_assistant.misv.release_manifest import (
    ArtifactAvailability,
    MisvArtifactRecord,
    MisvReleaseActivationStore,
    load_misv_release_manifest,
)
from tests.misv.test_bg415a_snapshot_gate import NOW, _approval_inputs, _current_ledger, _draft
from tests.misv.test_misv_release_manifest import _promotion_evidence


def test_restart_retains_exact_approval_acknowledgement_and_attempt(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = Bg415ASnapshotExportStore(path)
    draft = _draft()
    store.save_snapshot(draft)
    ledger = _current_ledger(draft)
    approval = store.approve(
        draft,
        **_approval_inputs(draft),
        actor_id="reviewer",
        reason="declaration checked",
        approved_at=NOW,
    )
    assert approval.snapshot_sha256 == draft.content_sha256
    store.record_acknowledgement(snapshot=draft, actor_id="reviewer", acknowledgement_id="ack-1")
    first = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack-1",
        current_ledger=ledger,
    )
    restarted = Bg415ASnapshotExportStore(path)
    second = export_approved_bg415a_snapshot(
        store=restarted,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack-1",
        current_ledger=ledger,
    )
    assert first.xml_sha256 == second.xml_sha256
    assert second.status is SnapshotExportStatus.NEEDS_REVIEW
    assert second.xml_bytes is not None
    assert second.conformance_report is not None
    assert second.conformance_report.approval_blocked is True
    assert second.conformance_report.not_checked_count >= 1
    assert second.attempt.conformance_report_sha256 != "0" * 64
    assert second.attempt.release_manifest_sha256 == second.conformance_report.release_manifest_sha256
    assert second.attempt.release_mode == "owner_attested_official_draft"
    with pytest.raises(ValueError, match="conformance report"):
        second.attempt.__class__.model_validate({**second.attempt.model_dump(), "conformance_report_sha256": "f" * 64})
    assert (
        restarted.export_attempts(draft.snapshot_id, owner_id=draft.owner_id, tenant_id=draft.tenant_id)[-1].can_submit
        is False
    )


def test_restart_reads_legacy_v1_attempt_without_inventing_coverage(tmp_path):
    path = tmp_path / "legacy-audit.sqlite"
    store = Bg415ASnapshotExportStore(path)
    draft = _draft()
    store.save_snapshot(draft)
    ledger = _current_ledger(draft)
    store.approve(
        draft,
        **_approval_inputs(draft),
        actor_id="reviewer",
        reason="checked",
        approved_at=NOW,
    )
    store.record_acknowledgement(
        snapshot=draft,
        actor_id="reviewer",
        acknowledgement_id="ack-legacy",
    )
    current = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack-legacy",
        current_ledger=ledger,
    )
    legacy = current.attempt.model_dump(mode="json")
    legacy.pop("schema_version")
    legacy["audit_id"] = "legacy-attempt-v1"
    legacy["release_mode"] = "local_unverified_fallback"
    report = json.loads(str(legacy["conformance_report_json"]))
    report["schema_version"] = "BG415A.conformance_report.v1"
    report.pop("rule_coverage_sha256")
    report_json = json.dumps(report, separators=(",", ":"))
    legacy["conformance_report_json"] = report_json
    legacy["conformance_report_sha256"] = hashlib.sha256(report_json.encode()).hexdigest()
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO bg415a_export_attempts VALUES(?,?,?)",
            (legacy["audit_id"], draft.snapshot_id, json.dumps(legacy)),
        )

    loaded = Bg415ASnapshotExportStore(path).export_attempts(
        draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
    )[-1]
    loaded_report = Bg415AConformanceReport.model_validate_json(
        loaded.conformance_report_json
    )

    assert loaded.schema_version == "BG415A.export_attempt.v1"
    assert loaded.release_mode == "local_unverified_fallback"
    assert loaded_report.schema_version == "BG415A.conformance_report.v1"
    assert loaded_report.rule_coverage_sha256 is None


def test_active_release_pointer_changes_export_lineage(tmp_path):
    path = tmp_path / "audit.sqlite"
    store = Bg415ASnapshotExportStore(path)
    draft = _draft()
    store.save_snapshot(draft)
    ledger = _current_ledger(draft)
    store.approve(
        draft,
        **_approval_inputs(draft),
        actor_id="reviewer",
        reason="checked",
        approved_at=NOW,
    )
    store.record_acknowledgement(snapshot=draft, actor_id="reviewer", acknowledgement_id="ack-active")
    release_root = bundled_bg415a_xsd_dir().parent
    active_root = tmp_path / "misv-5.08"
    shutil.copytree(release_root / "xsd", active_root / "xsd")
    shutil.copy2(release_root / "workbook_catalog.json", active_root / "workbook_catalog.json")
    base_manifest = load_misv_release_manifest(release_root / "release_manifest.json")
    catalog_path = active_root / "workbook_catalog.json"
    catalog = load_bg415a_workbook_catalog(catalog_path).model_copy(
        update={"misv_release_id": "misv-5.08-synthetic-rollout"}
    )
    catalog_path.write_text(catalog.model_dump_json(indent=2), encoding="utf-8")
    catalog_file_sha256 = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    manifest = base_manifest.model_copy(
        update={
            "release_id": "misv-5.08-synthetic-rollout",
            "misv_version": "5.08",
            "authority_status": "authoritative_verified",
            "effective_date": NOW.date(),
            "effective_date_status": "verified",
            "specialist_approval_status": "approved",
            "source_inventory_sha256": None,
            "workbook_coverage_sha256": workbook_coverage_sha256(catalog),
            "artifacts": tuple(
                artifact.model_copy(update={"sha256": catalog_file_sha256})
                if artifact.artifact_id == "workbook-coverage-catalog"
                else artifact
                if artifact.availability is ArtifactAvailability.AVAILABLE
                and artifact.artifact_id != "source-inventory"
                else MisvArtifactRecord(
                    artifact_id=artifact.artifact_id,
                    availability=ArtifactAvailability.REFERENCED,
                    sha256=artifact.sha256 or "a" * 64,
                    source_status="inspected",
                    external_reference=(f"retention://synthetic-misv-5.08/{artifact.artifact_id}"),
                    retention_policy_id="synthetic-release-evidence-v1",
                    retention_status="approved",
                )
                for artifact in base_manifest.artifacts
            ),
        }
    )
    release_store = MisvReleaseActivationStore(path)
    event = release_store.activate(
        manifest=manifest,
        evidence=_promotion_evidence(manifest),
        artifact_root=active_root,
        actor_id="specialist",
        occurred_at=NOW,
    )

    result = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id="ack-active",
        current_ledger=ledger,
        release_store=release_store,
        allow_owner_attested_official_draft=False,
    )

    assert result.attempt.release_mode == "active_verified"
    assert result.attempt.release_activation_event_id == event.event_id
    assert result.attempt.xsd_version == "5.08"
    assert result.attempt.release_manifest_sha256 == event.manifest_sha256
    assert result.conformance_report is not None
    assert result.conformance_report.rule_coverage_sha256 == manifest.workbook_coverage_sha256


def test_attempt_history_is_not_available_unscoped_or_cross_tenant(tmp_path):
    store = Bg415ASnapshotExportStore(tmp_path / "audit.sqlite")
    draft = _draft()
    store.save_snapshot(draft)
    assert store.export_attempts(draft.snapshot_id, owner_id="other", tenant_id=draft.tenant_id) == ()
