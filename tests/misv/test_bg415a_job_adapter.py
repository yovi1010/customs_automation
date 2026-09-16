from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    IncotermDeclarationFacts,
    TransportDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.core.config import get_config, set_config
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.misv.bg415a.export_service import _build_bg415a_draft_export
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
    assert metadata["message_header"]["message_id"] == "26000000000002"
    assert metadata["message_header"]["interchange_control_reference"] == "26000000000002"
    assert metadata["declaration_metadata"]["invoice_currency"] == "EUR"
    assert metadata["party_metadata"]["declarant_tin"] == "BGDECLTIN001"
    assert context.default_procedure is not None
    assert context.default_procedure.requested_procedure == "40"
    assert context.parties is not None
    assert context.parties.importer.tin == "BGIMPTIN001"


def test_bg415a_job_adapter_uses_reviewed_header_facts_without_mutating_source() -> None:
    """Mapping context must read the current reviewed packet, not raw headers."""

    job = _complete_job()
    source_bundle = DocumentBundle(
        bundle_id=job.job_id,
        declaration_facts=DeclarationFactBundle(
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact("incoterm.code", DeclarationFactCategory.INCOTERM, "DAP"),
            ),
            transport=TransportDeclarationFacts(
                mode=_fact("transport.mode", DeclarationFactCategory.TRANSPORT, "1"),
            ),
        ),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="bg415a-reviewed-header",
        packet_id=job.job_id,
        owner_id=job.owner_id,
        revision=0,
        base_artifact_hashes={"synthetic": "a" * 64},
        command_log_position=0,
        reviewed_values={"incoterm.code": "FOB", "transport.mode": "3"},
        actor_id="reviewer",
        created_at=datetime(2026, 9, 9, tzinfo=UTC),
    )
    job.document_bundle = source_bundle
    job.packet_snapshot_ledger = PacketSnapshotLedger.empty(
        packet_id=job.job_id,
        owner_id=job.owner_id,
    ).add_snapshot(snapshot)

    context = build_bg415a_mapping_context_for_job(job)

    assert context.delivery_terms is not None
    assert context.delivery_terms.incoterm == "FOB"
    assert context.transport is not None
    assert context.transport.mode == "3"
    assert source_bundle.declaration_facts.incoterms.incoterm.value == "DAP"
    assert source_bundle.declaration_facts.transport.mode.value == "1"


def test_bg415a_job_adapter_requires_a_reviewed_unique_message_id() -> None:
    first = _complete_job()
    second = _complete_job()
    second.job_id = "bg415a-job-002"
    second.bg415a_export_state = second.bg415a_export_state.model_copy(
        update={
            "lrn": "260000000008312H900003",
            "message_id": "26000000000003",
        }
    )

    first_payload = build_bg415a_metadata_profile_payload_for_job(first)
    second_payload = build_bg415a_metadata_profile_payload_for_job(second)

    assert first_payload is not None and second_payload is not None
    assert first_payload["message_header"]["message_id"] != second_payload["message_header"]["message_id"]
    missing_message = first.bg415a_export_state.model_copy(update={"message_id": None})
    first.bg415a_export_state = missing_message
    assert build_bg415a_metadata_profile_payload_for_job(first) is None


def test_bg415a_job_adapter_enables_acknowledged_xml_export() -> None:
    """The production adapter should replace the previous test-only monkeypatch seam."""

    job = _complete_job()

    result = _build_bg415a_draft_export(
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
    assert "Има нерешени проблеми в предходни стъпки." in response.text
    assert "Върни се към Класификация и Стойност" in response.text
    assert f'href="/batch/review/{job.job_id}"' in response.text
    assert 'data-bg415a-upstream-gate="true"' in response.text
    assert "Profile and parties" not in response.text
    assert "Readiness JSON" not in response.text


def test_ready_bg415a_setup_localizes_sections_and_hides_diagnostics(
    bg415a_app_client: tuple[TestClient, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ready packet should render one localized declaration form."""

    import app.main as app_main
    from customs_assistant.batch.domain_readiness import (
        DomainReadinessState,
        ReadinessDimension,
        ReadinessStatus,
        build_readiness_aggregate,
    )

    client, batch_processor = bg415a_app_client
    job = _complete_job()
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)
    aggregate = build_readiness_aggregate(
        packet_id=job.job_id,
        snapshot_id="ready-step-four",
        snapshot_sha256="a" * 64,
        states=(
            DomainReadinessState(
                dimension=dimension,
                status=ReadinessStatus.READY,
                check_version="test.ready.v1",
                input_snapshot_id="ready-step-four",
                input_snapshot_sha256="a" * 64,
            )
            for dimension in ReadinessDimension
        ),
    )
    monkeypatch.setattr(
        app_main,
        "_canonical_bg415a_readiness_for_job",
        lambda *_args, **_kwargs: aggregate,
    )

    response = client.get(f"/batch/export/{job.job_id}/xml/setup")

    assert response.status_code == 200
    assert "Профил и страни" in response.text
    assert "Процедура" in response.text
    assert "Стокови редове" in response.text
    assert "Запази настройките" in response.text
    assert "Върни се към Класификация и Стойност" in response.text
    assert "Declaration domain readiness" not in response.text
    assert "Readiness JSON" not in response.text
    assert "Save BG415A setup" not in response.text


def test_bg415a_setup_marks_required_inputs_inline_and_disables_submit(
    bg415a_app_client: tuple[TestClient, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing Step 4 metadata should be shown on its actual form inputs."""

    import app.main as app_main
    from customs_assistant.batch.domain_readiness import (
        DomainReadinessState,
        ReadinessDimension,
        ReadinessStatus,
        build_readiness_aggregate,
    )

    client, batch_processor = bg415a_app_client
    job = _complete_job()
    job.bg415a_export_state = Bg415AExportJobState()
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)
    aggregate = build_readiness_aggregate(
        packet_id=job.job_id,
        snapshot_id="ready-upstream",
        snapshot_sha256="b" * 64,
        states=(
            DomainReadinessState(
                dimension=dimension,
                status=ReadinessStatus.READY,
                check_version="test.ready.v1",
                input_snapshot_id="ready-upstream",
                input_snapshot_sha256="b" * 64,
            )
            for dimension in ReadinessDimension
        ),
    )
    monkeypatch.setattr(
        app_main,
        "_canonical_bg415a_readiness_for_job",
        lambda *_args, **_kwargs: aggregate,
    )

    response = client.get(f"/batch/export/{job.job_id}/xml/setup")

    assert response.status_code == 200
    assert 'name="declarant_tin"' in response.text
    assert 'data-bg415a-required="true"' in response.text
    assert 'aria-invalid="true"' in response.text
    assert "Задължително поле" in response.text
    before_button_id, after_button_id = response.text.split(
        'id="bg415a-save-setup"',
        1,
    )
    button_tag = before_button_id.rsplit("<button", 1)[1] + after_button_id.split(">", 1)[0]
    assert "disabled" in button_tag
    assert 'data-bg415a-error-for="declarant_tin"' in response.text
    assert "Readiness (" not in response.text


def test_bg415a_xml_route_does_not_export_from_job_state(
    bg415a_app_client: tuple[TestClient, object],
) -> None:
    """Mutable job metadata/context cannot substitute for an approved snapshot."""

    client, batch_processor = bg415a_app_client
    job = _complete_job()
    batch_processor.jobs[job.job_id] = bind_job_to_client(client, job)

    response = client.get(f"/batch/export/{job.job_id}/xml?acknowledge_review=true")

    assert response.status_code == 409
    assert "approved declaration snapshot_id is required" in response.text


def test_bg415a_setup_post_persists_attributable_field_audit(
    bg415a_app_client: tuple[TestClient, object],
) -> None:
    """Reviewer-entered setup values must remain attributable after persistence."""

    client, batch_processor = bg415a_app_client
    job = bind_job_to_client(client, _complete_job())
    batch_processor.jobs[job.job_id] = job

    response = client.post(
        f"/batch/export/{job.job_id}/xml/setup",
        data={
            "sender": "REVIEWED-SENDER",
            "lrn": "260000000008312H900003",
            "message_id": "26000000000003",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    saved = batch_processor.jobs[job.job_id].bg415a_export_state
    assert saved is not None
    assert saved.reviewer_profile.sender == "REVIEWED-SENDER"
    assert {item.field_key for item in saved.setup_audit_commands} == {
        "lrn",
        "message_id",
        "sender",
    }
    assert all(item.actor_id == job.owner_id for item in saved.setup_audit_commands)


def test_bg415a_route_happy_path_create_approve_acknowledge_download(
    bg415a_app_client: tuple[TestClient, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production routes should export only after every durable review gate."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    import app.routes.batch_review_surface as review_route
    from customs_assistant.batch.document_intelligence.models import DocumentBundle
    from customs_assistant.batch.document_intelligence.review_commands import (
        PacketReviewCommandLog,
    )
    from customs_assistant.batch.document_intelligence.snapshots import (
        PacketSnapshotLedger,
        ReviewedPacketSnapshot,
    )
    from customs_assistant.batch.domain_readiness import (
        DomainReadinessState,
        ReadinessDimension,
        ReadinessStatus,
        build_readiness_aggregate,
    )
    from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
    from tests.test_snapshot_bound_domain_dossiers import _snapshot

    client, batch_processor = bg415a_app_client
    job = bind_job_to_client(client, _complete_job())
    job.status = JobStatus.AWAITING_REVIEW
    batch_processor.jobs[job.job_id] = job
    setup_values = {
        "sender": "TRA.APP",
        "sender_code": "BG000000008312",
        "recipient": "MISV.BG",
        "recipient_code": "BG005800",
        "test_indicator": "1",
        "lrn": "260000000008312H900002",
        "message_id": "26000000000002",
        "invoice_currency": "EUR",
        "lodging_office_code": "BG005800",
        "lodging_office_country": "BG",
        "declarant_tin": "BGDECLTIN001",
        "importer_tin": "BGIMPTIN001",
        "exporter_tin": "TREXPTIN001",
        "declaration_code": "H1",
        "declaration_type": "IM",
        "additional_declaration_type": "A",
        "requested_procedure": "40",
        "previous_procedure": "00",
        "additional_procedures": "000",
    }
    setup = client.post(
        f"/batch/export/{job.job_id}/xml/setup",
        data=setup_values,
        follow_redirects=False,
    )
    assert setup.status_code == 303
    job = batch_processor.get_job(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert job is not None

    rendered = _build_bg415a_draft_export(
        batch_id=job.job_id,
        lines=job.normalized_declaration_lines,
        metadata_profile_data=build_bg415a_metadata_profile_payload_for_job(job),
        mapping_context=build_bg415a_mapping_context_for_job(job),
        acknowledge_review=True,
    )
    assert rendered.xml_bytes
    now = datetime.now(UTC)
    log = PacketReviewCommandLog(base_artifact_sha256="a" * 64)
    source = _snapshot()
    packet = ReviewedPacketSnapshot.build(
        snapshot_id="route-packet-snapshot",
        packet_id=job.job_id,
        owner_id=job.owner_id,
        revision=0,
        base_artifact_hashes=dict(source.base_artifact_hashes),
        command_log_position=0,
        reviewed_values=dict(source.reviewed_values),
        reviewed_links=(),
        actor_id=job.owner_id,
        created_at=now,
    )
    job.packet_review_command_log = log
    job.packet_snapshot_ledger = PacketSnapshotLedger.empty(
        packet_id=job.job_id, owner_id=job.owner_id
    ).add_snapshot(packet)
    job.document_bundle = DocumentBundle(bundle_id=job.job_id)
    ready_states = tuple(
        DomainReadinessState(
            dimension=dimension,
            status=ReadinessStatus.READY,
            check_version="route.v1",
            input_snapshot_id=packet.snapshot_id,
            input_snapshot_sha256=packet.content_sha256,
        )
        for dimension in (
            ReadinessDimension.EXTRACTION,
            ReadinessDimension.TRIAGE_SEGMENTATION,
            ReadinessDimension.DECLARATION_LINES,
        )
    )
    job.domain_readiness = build_readiness_aggregate(
        packet_id=job.job_id,
        snapshot_id=packet.snapshot_id,
        snapshot_sha256=packet.content_sha256,
        states=ready_states,
    )
    line = job.normalized_declaration_lines[0]
    job.declaration_taric_enrichments = [
        DeclarationTaricEnrichment(
            line_id=line.line_id,
            taric_code=line.hs_code or "8413910090",
            origin_country=line.origin_country or "US",
            regulatory_context=TaricRegulatoryContext.model_validate(
                {
                    "effective_date": "2024-01-15",
                    "origin_country": line.origin_country or "US",
                    "destination_country": "BG",
                    "customs_procedure": "4000",
                    "preference": "none",
                }
            ),
            mfn_duty_rate=0.0,
        )
    ]
    batch_processor.save_authorized_job(job)

    import app.main as main_module

    metadata_timestamps: list[datetime | None] = []

    def build_metadata_once(
        current_job: BatchJob,
        *,
        generated_at: datetime | None = None,
    ) -> object:
        metadata_timestamps.append(generated_at)
        return build_bg415a_metadata_profile_payload_for_job(
            current_job,
            generated_at=generated_at,
        )

    monkeypatch.setattr(
        main_module,
        "_bg415a_metadata_profile_payload_for_job",
        build_metadata_once,
    )
    monkeypatch.setattr(
        review_route,
        "build_material_approval_gate",
        lambda _job: SimpleNamespace(
            status=SimpleNamespace(value="ready"),
            blockers=(),
            can_approve=True,
        ),
    )

    # Seed the audited review prerequisite through the shared command adapter.
    # XML routes have no dependency on the retired extraction screen.
    from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType

    for domain in ("classification", "origin", "valuation", "duty", "packet"):
        current = batch_processor.get_job(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
        assert current is not None and current.packet_review_command_log is not None
        revision = current.packet_review_command_log.revision
        review_route.append_packet_review_command(
            current, actor_id=job.owner_id, expected_revision=revision,
            command_type=ReviewCommandType.APPROVE_DOMAIN, target_id=domain,
            reason=f"Reviewed {domain} evidence",
        )
        batch_processor.save_reviewed_job(current, expected_revision=revision)

    setup_page = client.get(f"/batch/export/{job.job_id}/xml/setup")
    assert setup_page.status_code == 200
    assert 'data-bg415a-upstream-gate="true"' in setup_page.text
    assert "Има нерешени проблеми в предходни стъпки." in setup_page.text
    assert 'id="bg415a-domain-readiness"' not in setup_page.text
    assert "Readiness JSON" not in setup_page.text
    readiness_response = client.get(f"/batch/export/{job.job_id}/xml/readiness")
    assert readiness_response.status_code == 409
    readiness_payload = readiness_response.json()
    assert readiness_payload["schema_version"] == "batch_domain_readiness.v1"
    route_readiness = {
        state["dimension"]: state["status"]
        for state in readiness_payload["dimensions"]
    }
    assert route_readiness["xsd"] == "not_checked"
    assert route_readiness["taric_ntm"] == "not_checked"

    snapshot_request = {
        "snapshot_id": f"declaration:{job.job_id}:browser-replay:{uuid4().hex}",
        "snapshot_generated_at": "2000-01-01T00:00:00+00:00",
    }
    metadata_calls_before_snapshot = len(metadata_timestamps)
    created = client.post(f"/batch/export/{job.job_id}/xml/snapshots", data=snapshot_request)
    assert created.status_code == 201, created.text
    repeated_creation = client.post(
        f"/batch/export/{job.job_id}/xml/snapshots",
        data=snapshot_request,
    )
    assert repeated_creation.status_code == 201, repeated_creation.text
    assert len(metadata_timestamps) == metadata_calls_before_snapshot + 1
    assert metadata_timestamps[-1] is not None
    draft = created.json()
    assert (
        draft["metadata_profile_data"]["message_header"]["preparation_date_and_time"]
        != snapshot_request["snapshot_generated_at"]
    )
    assert repeated_creation.json() == draft
    assert draft["product_mode"] == "review_draft"
    readiness_by_dimension = {
        state["dimension"]: state for state in draft["domain_readiness"]
    }
    assert all(
        state["input_snapshot_id"] == draft["packet_snapshot_id"]
        and state["input_snapshot_sha256"] == draft["packet_snapshot_sha256"]
        for state in draft["domain_readiness"]
    ), draft["domain_readiness"]
    assert {
        dimension
        for dimension, state in readiness_by_dimension.items()
        if state["status"] == "ready"
    } == {
        "extraction",
        "triage_segmentation",
        "packet_completeness",
        "review",
        "declaration_lines",
        "classification",
        "origin",
        "valuation",
        "duty",
        "xsd",
    }
    assert readiness_by_dimension["bg415a_mapping"]["status"] == "needs_review"
    assert readiness_by_dimension["taric_ntm"]["status"] == "not_checked"
    assert readiness_by_dimension["external_business_rules"]["status"] == "not_checked"
    wrong_hash = client.post(
        f"/batch/export/{job.job_id}/xml/snapshots/{draft['snapshot_id']}/approve",
        data={"snapshot_sha256": "0" * 64, "reason": "wrong hash"},
    )
    assert wrong_hash.status_code == 409
    approved = client.post(
        f"/batch/export/{job.job_id}/xml/snapshots/{draft['snapshot_id']}/approve",
        data={"snapshot_sha256": draft["content_sha256"], "reason": "reviewed declaration"},
    )
    assert approved.status_code == 201, approved.text
    repeated_approval = client.post(
        f"/batch/export/{job.job_id}/xml/snapshots/{draft['snapshot_id']}/approve",
        data={"snapshot_sha256": draft["content_sha256"], "reason": "reviewed declaration"},
    )
    assert repeated_approval.status_code == 201, repeated_approval.text
    assert repeated_approval.json()["approval_id"] == approved.json()["approval_id"]
    acknowledged = client.post(
        f"/batch/export/{job.job_id}/xml/acknowledgements",
        data={
            "snapshot_id": draft["snapshot_id"],
            "snapshot_sha256": draft["content_sha256"],
            "acknowledgement_id": "route-acknowledgement-1",
        },
    )
    assert acknowledged.status_code == 201, acknowledged.text
    ack_id = acknowledged.json()["acknowledgement_id"]
    repeated_acknowledgement = client.post(
        f"/batch/export/{job.job_id}/xml/acknowledgements",
        data={
            "snapshot_id": draft["snapshot_id"],
            "snapshot_sha256": draft["content_sha256"],
            "acknowledgement_id": ack_id,
        },
    )
    assert repeated_acknowledgement.status_code == 201, repeated_acknowledgement.text
    assert repeated_acknowledgement.json()["acknowledgement_id"] == ack_id
    downloaded = client.get(
        f"/batch/export/{job.job_id}/xml?snapshot_id={draft['snapshot_id']}&acknowledgement_id={ack_id}"
    )
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content.startswith(b"<?xml")
    assert downloaded.headers["X-Customs-Product-Mode"] == "review_draft"
    assert "taric_ntm" in downloaded.headers["X-Customs-Incomplete-Domains"]
    assert "external_business_rules" in downloaded.headers["X-Customs-Incomplete-Domains"]

    import base64
    import json

    from itsdangerous import TimestampSigner

    owner_cookie = client.cookies.get("session_")
    assert owner_cookie
    other_actor_cookie = TimestampSigner("customs-assistant-dev-secret").sign(
        base64.b64encode(json.dumps({"session_id": "other-browser-actor"}).encode())
    ).decode()
    client.cookies.clear()
    client.cookies.set("session_", other_actor_cookie)
    denied = client.get(
        f"/batch/export/{job.job_id}/xml?snapshot_id={draft['snapshot_id']}&acknowledgement_id={ack_id}"
    )
    client.cookies.clear()
    client.cookies.set("session_", owner_cookie)
    assert denied.status_code == 404

    changed_setup = client.post(
        f"/batch/export/{job.job_id}/xml/setup",
        data={**setup_values, "message_id": "26000000000003"},
        follow_redirects=False,
    )
    assert changed_setup.status_code == 303
    stale_page = client.get(
        f"/batch/export/{job.job_id}/xml/setup?snapshot_id={draft['snapshot_id']}"
    )
    assert "Има нерешени проблеми в предходни стъпки." in stale_page.text
    assert "Download unsigned BG415A draft" not in stale_page.text
    stale_download = client.get(
        f"/batch/export/{job.job_id}/xml?snapshot_id={draft['snapshot_id']}&acknowledgement_id={ack_id}"
    )
    assert stale_download.status_code == 409
    assert "stale" in stale_download.text

    replacement = client.post(f"/batch/export/{job.job_id}/xml/snapshots")
    assert replacement.status_code == 201, replacement.text
    replacement_draft = replacement.json()
    replacement_approval = client.post(
        f"/batch/export/{job.job_id}/xml/snapshots/{replacement_draft['snapshot_id']}/approve",
        data={
            "snapshot_sha256": replacement_draft["content_sha256"],
            "reason": "reviewed declaration replacement",
        },
    )
    assert replacement_approval.status_code == 201, replacement_approval.text
    replacement_acknowledgement = client.post(
        f"/batch/export/{job.job_id}/xml/acknowledgements",
        data={
            "snapshot_id": replacement_draft["snapshot_id"],
            "snapshot_sha256": replacement_draft["content_sha256"],
            "acknowledgement_id": "route-acknowledgement-2",
        },
    )
    assert replacement_acknowledgement.status_code == 201, replacement_acknowledgement.text
    replacement_download = client.get(
        f"/batch/export/{job.job_id}/xml?snapshot_id={replacement_draft['snapshot_id']}"
        f"&acknowledgement_id={replacement_acknowledgement.json()['acknowledgement_id']}"
    )
    assert replacement_download.status_code == 200, replacement_download.text

    import customs_assistant.misv.bg415a.snapshot_export as snapshot_export

    monkeypatch.setattr(snapshot_export, "validate_bg415a_xml", lambda *_args, **_kwargs: SimpleNamespace(valid=False))
    xsd_blocked = client.get(
        f"/batch/export/{job.job_id}/xml?snapshot_id={replacement_draft['snapshot_id']}"
        f"&acknowledgement_id={replacement_acknowledgement.json()['acknowledgement_id']}"
    )
    assert xsd_blocked.status_code == 409
    assert xsd_blocked.headers["content-type"].startswith("application/json")
    assert not xsd_blocked.content.startswith(b"<?xml")


@pytest.fixture()
def bg415a_app_client(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, object]]:
    """Return the FastHTML app client with BG415A export enabled."""

    previous_config = get_config()
    set_config(
        previous_config.model_copy(
            update={
                "feature_xml_export": True,
                "batch_job_repository_path": str(tmp_path / "bg415a-route.sqlite"),
            }
        )
    )

    import app.main as app_main
    from app.state import build_batch_processor

    # The route keeps a module-level processor reference created at app import.
    # Rebuild and patch that reference after the test configuration is installed
    # so both the batch job and immutable declaration snapshots use this test's
    # isolated database.  Clearing the former shared processor could delete a
    # developer's durable jobs and still leaves declaration snapshots elsewhere.
    isolated_processor = build_batch_processor(get_config())
    monkeypatch.setattr(app_main, "batch_processor", isolated_processor)
    isolated_processor.clear_jobs()
    try:
        with TestClient(app_main.app) as client:
            yield client, isolated_processor
    finally:
        isolated_processor.clear_jobs()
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
            lrn="260000000008312H900002",
            message_id="26000000000002",
            reviewer_profile=Bg415AWorkspaceProfile(
                sender="TRA.APP",
                sender_code="BG000000008312",
                recipient="MISV.BG",
                recipient_code="BG005800",
                lodging_office_code="BG005800",
                declarant=Bg415AProfileParty(tin="BGDECLTIN001"),
                importer=Bg415AProfileParty(tin="BGIMPTIN001"),
                exporter=Bg415AProfileParty(tin="TREXPTIN001"),
            ),
        ),
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: str,
) -> DeclarationFact:
    """Return one synthetic declaration header fact."""

    return DeclarationFact(key=key, category=category, value=value, material=True)
