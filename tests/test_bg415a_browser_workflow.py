"""Browser-facing orchestration coverage for guarded BG415A draft export."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.core.config import get_config, set_config
from customs_assistant.misv.bg415a.snapshot_export import (
    Bg415ASnapshotExportStore,
    DeclarationSnapshotApproval,
)
from tests.batch_session_scope import bind_job_to_client


@pytest.fixture()
def bg415a_browser_client(tmp_path):
    """Provide an app client with a disposable enabled BG415A store."""

    previous_config = get_config()
    set_config(
        previous_config.model_copy(
            update={
                "feature_xml_export": True,
                "batch_job_repository_path": str(tmp_path / "browser-workflow.sqlite"),
            }
        )
    )
    import app.main as app_main

    app_main.batch_processor.clear_jobs()
    with TestClient(app_main.app) as client:
        yield client, app_main.batch_processor
    app_main.batch_processor.clear_jobs()
    set_config(previous_config)


def test_feature_flag_hides_setup_and_mutating_routes(tmp_path) -> None:
    """The draft-only feature flag guards the whole browser sequence."""

    previous_config = get_config()
    set_config(
        previous_config.model_copy(
            update={
                "feature_xml_export": False,
                "batch_job_repository_path": str(tmp_path / "disabled.sqlite"),
            }
        )
    )
    try:
        import app.main as app_main

        with TestClient(app_main.app) as client:
            assert client.get("/batch/export/unknown/xml/setup").status_code == 404
            assert client.post("/batch/export/unknown/xml/setup").status_code == 404
            assert client.post("/batch/export/unknown/xml/snapshots").status_code == 404
            assert client.post("/batch/export/unknown/xml/acknowledgements").status_code == 404
    finally:
        set_config(previous_config)


def test_blocked_readiness_explains_resolution_and_rejects_snapshot_creation(
    bg415a_browser_client: tuple[TestClient, object],
) -> None:
    """A browser cannot create a declaration snapshot while readiness is blocked."""

    client, processor = bg415a_browser_client
    job = bind_job_to_client(
        client,
        BatchJob(job_id="blocked-browser-export", status=JobStatus.COMPLETE),
    )
    processor.jobs[job.job_id] = job

    setup = client.get(f"/batch/export/{job.job_id}/xml/setup")
    created = client.post(f"/batch/export/{job.job_id}/xml/snapshots")

    assert setup.status_code == 200
    assert "Има нерешени проблеми в предходни стъпки." in setup.text
    assert "Върни се към Класификация и Стойност" in setup.text
    assert "Readiness JSON" not in setup.text
    assert created.status_code == 409
    assert "Declaration snapshot could not be created" in created.text


def test_setup_page_keeps_unsigned_not_submitted_warning_visible(
    bg415a_browser_client: tuple[TestClient, object],
) -> None:
    """The browser surface never presents a local draft as a customs submission."""

    client, processor = bg415a_browser_client
    job = bind_job_to_client(
        client,
        BatchJob(job_id="warning-browser-export", status=JobStatus.COMPLETE),
    )
    processor.jobs[job.job_id] = job

    response = client.get(f"/batch/export/{job.job_id}/xml/setup")

    assert response.status_code == 200
    assert "Има нерешени проблеми в предходни стъпки." in response.text
    assert 'data-bg415a-upstream-gate="true"' in response.text
    assert "Save BG415A setup" not in response.text


def test_browser_acknowledgement_requires_explicit_draft_confirmation(
    bg415a_browser_client: tuple[TestClient, object],
) -> None:
    """A form submission cannot silently record a draft acknowledgement."""

    client, processor = bg415a_browser_client
    job = bind_job_to_client(
        client,
        BatchJob(job_id="confirmation-browser-export", status=JobStatus.COMPLETE),
    )
    processor.jobs[job.job_id] = job

    response = client.post(
        f"/batch/export/{job.job_id}/xml/acknowledgements",
        data={"return_to_setup": "true"},
    )

    assert response.status_code == 422
    assert "confirmation is required" in response.text


def test_acknowledgement_before_approval_is_rejected(tmp_path) -> None:
    """Acknowledgements must attach to an active exact snapshot approval."""

    store = Bg415ASnapshotExportStore(tmp_path / "before-approval.sqlite")
    snapshot = SimpleNamespace(
        snapshot_id="draft-before-approval",
        content_sha256="a" * 64,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )

    with pytest.raises(ValueError, match="active declaration approval"):
        store.record_acknowledgement(
            snapshot=snapshot,
            actor_id="reviewer-1",
            acknowledgement_id="ack-before-approval",
        )


def test_acknowledgement_is_actor_and_active_approval_bound(tmp_path) -> None:
    """An acknowledgement cannot be reused by another actor or another approval."""

    store = Bg415ASnapshotExportStore(tmp_path / "acknowledgements.sqlite")
    snapshot = SimpleNamespace(
        snapshot_id="draft-ack-bound",
        content_sha256="b" * 64,
        owner_id="owner-1",
        tenant_id="tenant-1",
    )
    approval = DeclarationSnapshotApproval(
        approval_id="approval-1",
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        packet_snapshot_id="packet-1",
        packet_snapshot_sha256="c" * 64,
        owner_id=snapshot.owner_id,
        tenant_id=snapshot.tenant_id,
        actor_id="reviewer-1",
        approved_at=datetime(2026, 7, 26, tzinfo=UTC),
        reason="Reviewed exact synthetic draft",
    )
    with sqlite3.connect(store.path) as database:
        database.execute(
            "INSERT INTO declaration_approvals VALUES(?,?,?,?,?)",
            (
                approval.approval_id,
                approval.snapshot_id,
                approval.owner_id,
                approval.tenant_id,
                approval.model_dump_json(),
            ),
        )

    acknowledgement = store.record_acknowledgement(
        snapshot=snapshot,
        actor_id="reviewer-1",
        acknowledgement_id="ack-bound",
    )
    repeated = store.record_acknowledgement(
        snapshot=snapshot,
        actor_id="reviewer-1",
        acknowledgement_id="ack-bound",
    )

    assert acknowledgement.approval_id == approval.approval_id
    assert repeated == acknowledgement
    assert store.has_acknowledgement(
        snapshot=snapshot,
        actor_id="reviewer-1",
        acknowledgement_id="ack-bound",
    )
    assert not store.has_acknowledgement(
        snapshot=snapshot,
        actor_id="reviewer-2",
        acknowledgement_id="ack-bound",
    )
