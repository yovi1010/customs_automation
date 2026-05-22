"""Tests for SPR-042 declaration export roadmap contracts."""

from __future__ import annotations

from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessField,
    DeclarationCompletenessLineResult,
    DeclarationCompletenessResolution,
    DeclarationCompletenessScope,
    DeclarationCompletenessStatus,
)
from customs_assistant.batch.declaration_export_roadmap import (
    DeclarationExportReadinessStatus,
    DeclarationExportTarget,
    DeclarationExportTargetMaturity,
    build_declaration_export_roadmap,
    declaration_export_target_contracts,
)
from customs_assistant.core.approval import ReviewerRole


def _field(
    field_key: str,
    *,
    status: DeclarationCompletenessStatus = DeclarationCompletenessStatus.COMPLETE,
    line_id: str = "line-001",
    blocking: bool = False,
) -> DeclarationCompletenessField:
    return DeclarationCompletenessField(
        field_key=field_key,
        label=field_key.replace(".", " ").title(),
        scope=DeclarationCompletenessScope.LINE,
        responsible_role=ReviewerRole.PREPARER,
        status=status,
        line_id=line_id,
        reason="Complete." if not blocking else f"{field_key} must be resolved.",
        blocking=blocking,
        evidence_refs=[f"evidence:{field_key}"] if not blocking else [],
    )


def _resolution(
    extra_fields: list[DeclarationCompletenessField] | None = None,
) -> DeclarationCompletenessResolution:
    fields = [
        _field("line.description"),
        _field("line.quantity"),
        _field("line.value"),
        _field("line.currency"),
        _field("line.origin_country"),
        _field("line.document_references"),
        _field("classification.approval"),
        _field("taric.enrichment"),
        _field("origin.preference"),
        _field("valuation.approval"),
    ]
    if extra_fields:
        index = {field.field_key: position for position, field in enumerate(fields)}
        for field in extra_fields:
            position = index.get(field.field_key)
            if position is None:
                fields.append(field)
            else:
                fields[position] = field
    blockers = [field for field in fields if field.blocking]
    return DeclarationCompletenessResolution(
        shipment_id="decl-001",
        lines=[
            DeclarationCompletenessLineResult(
                line_id="line-001",
                description="Industrial power supply",
                fields=fields,
                can_approve=not blockers,
            )
        ],
        blockers=blockers,
        can_approve=not blockers,
        summary="Complete." if not blockers else "Blocked.",
    )


def test_target_contracts_define_current_and_future_formats_without_export_bytes() -> None:
    """Roadmap contracts enumerate targets without duplicating exporter implementation."""

    contracts = declaration_export_target_contracts()
    by_target = {contract.target: contract for contract in contracts}

    assert tuple(by_target) == (
        DeclarationExportTarget.CSV,
        DeclarationExportTarget.EXCEL,
        DeclarationExportTarget.AUDIT_JSON,
        DeclarationExportTarget.BROKER_HANDOFF,
        DeclarationExportTarget.XML,
        DeclarationExportTarget.NATIONAL_CUSTOMS_DECLARATION,
    )
    assert by_target[DeclarationExportTarget.CSV].artifact_names == ("declaration.csv",)
    assert by_target[DeclarationExportTarget.EXCEL].artifact_names == ("declaration.xlsx",)
    assert "audit.json" in by_target[DeclarationExportTarget.AUDIT_JSON].artifact_names
    assert by_target[DeclarationExportTarget.BROKER_HANDOFF].depends_on == (
        DeclarationExportTarget.CSV,
        DeclarationExportTarget.EXCEL,
        DeclarationExportTarget.AUDIT_JSON,
    )
    assert by_target[DeclarationExportTarget.XML].maturity is DeclarationExportTargetMaturity.CONTRACT_ONLY
    assert (
        by_target[DeclarationExportTarget.NATIONAL_CUSTOMS_DECLARATION].maturity
        is DeclarationExportTargetMaturity.PLANNED
    )


def test_roadmap_marks_available_targets_ready_when_required_fields_are_complete() -> None:
    """Completeness gates allow concrete targets while keeping future formats distinct."""

    roadmap = build_declaration_export_roadmap(_resolution())

    assert roadmap.shipment_id == "decl-001"
    assert roadmap.target(DeclarationExportTarget.CSV).can_export is True
    assert roadmap.target(DeclarationExportTarget.EXCEL).can_export is True
    assert roadmap.target(DeclarationExportTarget.AUDIT_JSON).can_export is True
    assert roadmap.target(DeclarationExportTarget.BROKER_HANDOFF).can_export is True
    assert roadmap.target(DeclarationExportTarget.XML).status is DeclarationExportReadinessStatus.READY
    assert roadmap.target(DeclarationExportTarget.XML).can_export is False
    assert (
        roadmap.target(DeclarationExportTarget.NATIONAL_CUSTOMS_DECLARATION).status
        is DeclarationExportReadinessStatus.PLANNED
    )


def test_roadmap_surfaces_completeness_blockers_per_target() -> None:
    """Blocking completeness fields appear in target gates and readiness summaries."""

    blocked_value = _field(
        "line.value",
        status=DeclarationCompletenessStatus.MISSING,
        blocking=True,
    )

    roadmap = build_declaration_export_roadmap(_resolution(extra_fields=[blocked_value]))
    csv = roadmap.target(DeclarationExportTarget.CSV)
    broker_handoff = roadmap.target(DeclarationExportTarget.BROKER_HANDOFF)
    value_gate = next(gate for gate in broker_handoff.gates if gate.field_key == "line.value")

    assert csv.status is DeclarationExportReadinessStatus.PARTIAL
    assert csv.can_export is False
    assert broker_handoff.status is DeclarationExportReadinessStatus.PARTIAL
    assert broker_handoff.blocking_field_keys == ("line.value",)
    assert value_gate.complete is False
    assert value_gate.status is DeclarationCompletenessStatus.MISSING
    assert "line.value" in broker_handoff.summary


def test_missing_resolution_keeps_targets_blocked_or_planned() -> None:
    """A roadmap without completeness input is contract-only and not final-export ready."""

    roadmap = build_declaration_export_roadmap()

    assert roadmap.shipment_id is None
    assert roadmap.target(DeclarationExportTarget.CSV).status is DeclarationExportReadinessStatus.PARTIAL
    assert roadmap.target(DeclarationExportTarget.CSV).can_export is False
    assert (
        roadmap.target(DeclarationExportTarget.NATIONAL_CUSTOMS_DECLARATION).status
        is DeclarationExportReadinessStatus.PLANNED
    )
