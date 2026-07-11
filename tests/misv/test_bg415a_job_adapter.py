from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from starlette.testclient import TestClient

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.core.config import get_config, set_config
from customs_assistant.misv.bg415a.export_service import build_bg415a_draft_export
from customs_assistant.misv.bg415a.export_state import (
    Bg415AExportJobState,
    Bg415AProfileParty,
    Bg415AWorkspaceProfile,
)
from customs_assistant.misv.bg415a.job_adapter import (
    build_bg415a_field_source_records,
    build_bg415a_mapping_context_for_job,
    build_bg415a_metadata_profile_payload_for_job,
)
from customs_assistant.misv.bg415a.readiness_view import build_bg415a_readiness_view
from tests.batch_session_scope import bind_job_to_client

if TYPE_CHECKING:
    from collections.abc import Iterator


def test_bg415a_job_adapter_builds_export_inputs_from_batch_state() -> None:
    """A reviewed BATCH job should provide metadata and mapper context for XML."""

    job = _complete_job()

    metadata = build_bg415a_metadata_profile_payload_for_job(job)
    context = build_bg415a_mapping_context_for_job(job)

    assert metadata is not None
    assert metadata["declaration_metadata"]["invoice_currency"] == "EUR"
    assert metadata["party_metadata"]["declarant_tin"] == "BGDECLTIN001"
    assert context.default_procedure is not None
    assert context.default_procedure.requested_procedure == "40"
    assert context.parties is not None
    assert context.parties.importer.tin == "BGIMPTIN001"


def test_bg415a_job_adapter_enables_acknowledged_xml_export() -> None:
    """The production adapter should replace the previous test-only monkeypatch seam."""

    job = _complete_job()

    result = build_bg415a_draft_export(
        batch_id=job.job_id,
        lines=job.normalized_declaration_lines,
        metadata_profile_data=build_bg415a_metadata_profile_payload_for_job(job),
        mapping_context=build_bg415a_mapping_context_for_job(job),
        acknowledge_review=True,
    )

    assert result.status.value in {"ready", "needs_review"}
    assert result.xml_bytes is not None
    assert b"<BG415A>" in result.xml_bytes


def test_bg415a_readiness_view_groups_missing_fields_for_reviewers() -> None:
    """Technical readiness paths should become actionable UI sections."""

    job = BatchJob(job_id="missing-bg415a", status=JobStatus.COMPLETE)
    from customs_assistant.misv.bg415a.export_service import (
        check_bg415a_draft_export_readiness,
    )

    readiness_check = check_bg415a_draft_export_readiness(
        batch_id=job.job_id,
        lines=[],
        metadata_profile_data=build_bg415a_metadata_profile_payload_for_job(job),
        mapping_context=build_bg415a_mapping_context_for_job(job),
    )
    view = build_bg415a_readiness_view(
        readiness_check.readiness,
        field_sources=build_bg415a_field_source_records(job),
    )

    assert view.status.value == "blocked"
    assert view.blocking_count >= 1
    labels = [issue.label for section in view.sections for issue in section.issues]
    assert "Message sender" in labels
    assert "Declarant TIN/EORI" in labels
    assert any(section.title == "Profile and parties" for section in view.sections)


def test_bg415a_xml_setup_page_renders_human_readable_guidance(
    bg415a_app_client: tuple[TestClient, object],
) -> None:
    """The app should expose a setup page before raw XML download."""

    client, batch_processor = bg415a_app_client
    job = _complete_job()
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/export/{job.job_id}/xml/setup")

    assert response.status_code == 200
    assert "Profile and parties" in response.text
    assert "Declaration setup" in response.text
    assert "Download XML draft" in response.text


def test_bg415a_xml_route_uses_job_state_without_monkeypatch(
    bg415a_app_client: tuple[TestClient, object],
) -> None:
    """The app XML route should build BG415A metadata/context from job state."""

    client, batch_processor = bg415a_app_client
    job = _complete_job()
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/export/{job.job_id}/xml?acknowledge_review=true")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml"
    assert b"<BG415A>" in response.content


@pytest.fixture()
def bg415a_app_client() -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client with BG415A export enabled."""

    previous_config = get_config()
    set_config(previous_config.model_copy(update={"feature_xml_export": True}))

    import app.main as app_main

    app_main.batch_processor.clear_jobs()
    with TestClient(app_main.app) as client:
        yield client, app_main.batch_processor
    app_main.batch_processor.clear_jobs()
    set_config(previous_config)


def _complete_job() -> BatchJob:
    return BatchJob(
        job_id="bg415a-job-001",
        status=JobStatus.COMPLETE,
        normalized_declaration_lines=[
            NormalizedDeclarationLine(
                line_id="decl-line-001",
                source_line_id="invoice-line-001",
                description="Synthetic pump component",
                quantity=10,
                unit="PCE",
                net_mass="90.0",
                gross_mass="100.0",
                package_count="2",
                package_type="CT",
                value="1250.00",
                currency="EUR",
                origin_country="TR",
                hs_code="8413910090",
            )
        ],
        bg415a_export_state=Bg415AExportJobState(
            generated_lrn="BG260703-JOB001",
            reviewer_profile=Bg415AWorkspaceProfile(
                sender="SYN-BG415A-SENDER",
                sender_code="SYN",
                recipient="SYN-BG415A-RECIPIENT",
                recipient_code="SYN",
                lodging_office_code="BG005800",
                declarant=Bg415AProfileParty(tin="BGDECLTIN001"),
                importer=Bg415AProfileParty(tin="BGIMPTIN001"),
                exporter=Bg415AProfileParty(tin="TREXPTIN001"),
            ),
        ),
    )
