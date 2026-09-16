"""Tests for diffs-screen value picks flowing into reviewed packet state."""

from __future__ import annotations

import pytest

from app.routes.batch_flow_resolution import (
    COMPARISON_FIELD_KEYS,
    apply_diff_value_pick,
    comparison_matrix_for_job,
    matrix_selected_values,
)
from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
    project_reviewed_packet,
)
from customs_assistant.batch.models import BatchJob
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    source_document: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"Synthetic evidence for {key}: {value}",
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def _job_with_gross_weight_conflict() -> BatchJob:
    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "25680 kg",
        "synthetic_invoice.pdf",
    )
    bundle.declaration_facts.alternatives.append(
        _fact(
            "package.gross_weight",
            DeclarationFactCategory.PACKAGE,
            "24000 kg",
            "synthetic_cmr.pdf",
        )
    )
    ledger, command_log = initialize_packet_review_state(
        packet_id="packet-diff-pick",
        owner_id="owner-1",
        bundle=bundle,
    )
    return BatchJob(
        job_id="packet-diff-pick",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )


def test_diff_pick_records_correct_fact_and_updates_snapshot() -> None:
    """A value pick appends CORRECT_FACT and lands in reviewed snapshot values."""

    job = _job_with_gross_weight_conflict()

    appended = apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )

    assert appended is True
    assert job.packet_review_command_log is not None
    command = job.packet_review_command_log.commands[-1]
    assert command.command_type.value == "correct_fact"
    assert command.target_id == "package.gross_weight"
    assert command.after_value == "25680 kg"
    snapshot = job.packet_snapshot_ledger.current_snapshot
    assert snapshot.reviewed_values["package.gross_weight"] == "25680 kg"


def test_diff_pick_projects_into_effective_bundle() -> None:
    """Picked values reach the projected bundle consumed by downstream domains."""

    job = _job_with_gross_weight_conflict()
    # Pick the CMR value, which differs from the invoice value on the bundle,
    # so the projection must apply a reviewer correction.
    apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="24000 kg",
        actor_id="reviewer-1",
    )

    effective = project_reviewed_packet(
        job.document_bundle,
        job.packet_snapshot_ledger.current_snapshot,
    )

    corrected = effective.declaration_facts.packages.gross_weight
    assert corrected is not None
    assert corrected.value == "24000 kg"
    assert corrected.value_origin.value == "reviewer"


def test_incoterm_pick_projects_and_syncs_valuation_evidence() -> None:
    """Incoterm picks correct both declaration facts and valuation evidence."""

    job = _job_with_gross_weight_conflict()
    apply_diff_value_pick(
        job,
        field_key="incoterm.code",
        value="FCA Istanbul",
        actor_id="reviewer-1",
    )

    effective = project_reviewed_packet(
        job.document_bundle,
        job.packet_snapshot_ledger.current_snapshot,
    )

    incoterm = effective.declaration_facts.incoterms.incoterm
    assert incoterm is not None
    assert incoterm.value == "FCA Istanbul"
    assert effective.valuation_evidence.incoterm is not None
    assert effective.valuation_evidence.incoterm.value == "FCA Istanbul"


def test_diff_pick_is_idempotent_for_identical_retry() -> None:
    """Retrying the same pick does not duplicate audit commands."""

    job = _job_with_gross_weight_conflict()
    first = apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )
    command_count = len(job.packet_review_command_log.commands)

    second = apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )

    assert first is True
    assert second is False
    assert len(job.packet_review_command_log.commands) == command_count


def test_diff_pick_can_reselect_a_previous_value() -> None:
    """Switching away from a value and back must not collide on the pick key."""

    job = _job_with_gross_weight_conflict()
    apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )
    apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="24000 kg",
        actor_id="reviewer-1",
    )

    restored = apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )

    assert restored is True
    assert matrix_selected_values(job)["package.gross_weight"] == "25680 kg"


def test_diff_pick_rejects_unknown_field_key() -> None:
    """Unsupported field keys fail loudly instead of silently recording."""

    job = _job_with_gross_weight_conflict()

    with pytest.raises(ValueError, match="Unsupported comparison field key"):
        apply_diff_value_pick(
            job,
            field_key="not.a_field",
            value="anything",
            actor_id="reviewer-1",
        )


def test_matrix_reflects_selected_pick() -> None:
    """The comparison matrix carries the reviewer's recorded selection."""

    job = _job_with_gross_weight_conflict()
    apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )

    assert matrix_selected_values(job) == {"package.gross_weight": "25680 kg"}
    matrix = comparison_matrix_for_job(job)
    field = next(
        field for field in matrix.fields if field.field_key == "package.gross_weight"
    )
    assert field.selected_value == "25680 kg"


def test_comparison_field_keys_cover_expert_checklist() -> None:
    """The pickable fields cover the broker's nine-point checklist."""

    assert {
        "party.seller",
        "party.buyer",
        "goods.description",
        "transport.mode",
        "transport.vessel_or_vehicle",
        "incoterm.code",
        "invoice.total_amount",
        "package.gross_weight",
        "package.net_weight",
        "country.origin_country",
    } <= COMPARISON_FIELD_KEYS


def test_diff_pick_initializes_snapshot_when_ledger_is_missing() -> None:
    """Choosing a diffs value must not fail just because scan skipped the snapshot."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    bundle.declaration_facts.packages.gross_weight = _fact(
        "package.gross_weight",
        DeclarationFactCategory.PACKAGE,
        "25680 kg",
        "synthetic_invoice.pdf",
    )
    job = BatchJob(
        job_id="packet-diff-pick-no-snapshot",
        owner_id="owner-1",
        document_bundle=bundle,
    )

    appended = apply_diff_value_pick(
        job,
        field_key="package.gross_weight",
        value="25680 kg",
        actor_id="reviewer-1",
    )

    assert appended is True
    assert job.packet_snapshot_ledger is not None
    assert job.packet_snapshot_ledger.snapshots
    assert job.packet_review_command_log is not None
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_values[
        "package.gross_weight"
    ] == "25680 kg"
