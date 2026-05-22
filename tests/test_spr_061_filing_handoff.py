"""Tests for SPR-061 filing handoff adapter contracts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from customs_assistant.batch.declaration_export import (
    DeclarationExportPackage,
    build_declaration_export_package,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.filing_handoff import (
    FilingCorrectionRequest,
    FilingHandoffAdapterCapability,
    FilingHandoffChannel,
    FilingHandoffComment,
    FilingHandoffIntent,
    FilingHandoffStatus,
    FilingHandoffStatusUpdate,
    apply_filing_handoff_update,
    build_filing_handoff_payload,
    prepare_filing_handoff_record,
)
from customs_assistant.core.approval import ApprovalState, ApprovalTargetType

DECIDED_AT = datetime(2026, 5, 22, 11, 30, tzinfo=UTC)


def _line() -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine.model_validate(
        {
            "line_id": "decl-line-001",
            "source_line_id": "src-line-1",
            "description": "Industrial power supply",
            "quantity": 4,
            "unit": "pcs",
            "net_mass": "12 kg",
            "gross_mass": "14 kg",
            "value": "1000.00",
            "currency": "EUR",
            "origin_country": "VN",
            "hs_code": "8504409090",
        }
    )


def _package() -> DeclarationExportPackage:
    return build_declaration_export_package(declaration_id="decl-001", lines=[_line()])


def _capability() -> FilingHandoffAdapterCapability:
    return FilingHandoffAdapterCapability(
        adapter_id="broker-suite",
        channel=FilingHandoffChannel.BROKER_SOFTWARE,
        display_name="Broker Suite",
        required_file_paths=("audit.json", "evidence_dossier.json"),
    )


def test_handoff_payload_exposes_package_files_and_evidence_refs() -> None:
    """Broker handoff payloads carry typed file metadata, not raw API calls."""

    payload = build_filing_handoff_payload(
        package=_package(),
        capability=_capability(),
        recipient="broker-ops",
        handoff_id="handoff-001",
    )

    required_paths = {file.path for file in payload.files if file.required}

    assert payload.schema_version == "SPR-061.filing_handoff.v1"
    assert payload.handoff_id == "handoff-001"
    assert payload.declaration_id == "decl-001"
    assert payload.channel is FilingHandoffChannel.BROKER_SOFTWARE
    assert payload.intent is FilingHandoffIntent.BROKER_REVIEW
    assert payload.can_file is True
    assert required_paths == {"audit.json", "evidence_dossier.json"}
    assert set(payload.evidence_dossier_refs) >= {"audit.json", "evidence_dossier.json"}


def test_direct_filing_rejects_blocked_or_incomplete_packages() -> None:
    """Direct customs filing must not bypass unresolved package blockers."""

    package = _package()
    blocked_manifest = package.manifest.model_copy(update={"can_file": False})
    blocked_package = package.model_copy(update={"manifest": blocked_manifest})

    with pytest.raises(ValueError, match="direct filing handoff requires"):
        build_filing_handoff_payload(
            package=blocked_package,
            capability=_capability(),
            recipient="national-customs-api",
            intent=FilingHandoffIntent.DIRECT_FILING,
        )


def test_status_import_preserves_broker_comments_and_correction_loop() -> None:
    """Imported broker comments and correction requests stay attached to the handoff."""

    record = prepare_filing_handoff_record(
        build_filing_handoff_payload(
            package=_package(),
            capability=_capability(),
            recipient="broker-ops",
            handoff_id="handoff-001",
        )
    )
    update = FilingHandoffStatusUpdate(
        status=FilingHandoffStatus.CORRECTION_REQUESTED,
        source_system="broker-suite",
        external_reference="BRK-42",
        comments=(
            FilingHandoffComment(
                comment_id="comment-1",
                author="broker-reviewer",
                body="Confirm the preferential origin proof reference.",
                source_system="broker-suite",
                created_at=DECIDED_AT,
            ),
        ),
        correction_requests=(
            FilingCorrectionRequest(
                correction_id="correction-1",
                field_id="line.origin_country",
                reason="Origin proof reference missing from broker screen.",
                requested_by="broker-reviewer",
                created_at=DECIDED_AT,
            ),
        ),
        received_at=DECIDED_AT,
    )

    updated = apply_filing_handoff_update(record, update)

    assert updated.status is FilingHandoffStatus.CORRECTION_REQUESTED
    assert updated.external_reference == "BRK-42"
    assert updated.comments[0].body.startswith("Confirm the preferential origin")
    assert updated.correction_requests[0].field_id == "line.origin_country"
    assert updated.approval_record is None


def test_filed_status_import_creates_filing_approval_record() -> None:
    """Filed references are captured in the shared approval state machine."""

    record = prepare_filing_handoff_record(
        build_filing_handoff_payload(
            package=_package(),
            capability=_capability(),
            recipient="broker-ops",
            handoff_id="handoff-001",
        )
    )
    update = FilingHandoffStatusUpdate(
        status=FilingHandoffStatus.FILED,
        source_system="broker-suite",
        external_reference="BRK-42",
        filed_reference="MRN-26BG1234567890",
        received_at=DECIDED_AT,
    )

    updated = apply_filing_handoff_update(record, update, actor_id="broker-suite-sync")

    assert updated.status is FilingHandoffStatus.FILED
    assert updated.filed_reference == "MRN-26BG1234567890"
    assert updated.approval_record is not None
    assert updated.approval_record.current_state is ApprovalState.FILED
    assert updated.approval_record.target_type is ApprovalTargetType.FILING_HANDOFF
    assert updated.approval_record.decisions[-1].filed_reference == "MRN-26BG1234567890"


def test_filed_status_requires_filed_reference() -> None:
    """A filed adapter update without an official reference is rejected."""

    with pytest.raises(ValidationError, match="filed_reference"):
        FilingHandoffStatusUpdate(
            status=FilingHandoffStatus.FILED,
            source_system="broker-suite",
        )
