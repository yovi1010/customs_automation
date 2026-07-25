from datetime import UTC, datetime
from decimal import Decimal

import pytest

from customs_assistant.batch.approved_snapshot_handoff import (
    build_approved_extraction_snapshot_handoff,
    requires_approved_extraction_handoff,
)
from customs_assistant.batch.declaration_lines import (
    DeclarationLineNormalizationResult,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    LinkDecision,
)
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.document_intelligence.review_commands import ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.line_set_integrity import line_set_snapshot_from_reviewed_rows
from customs_assistant.core.observations import ExactCustomsNumber


def _row(line_id: str, description: str, amount: str) -> ReviewedGoodsRow:
    return ReviewedGoodsRow(
        line_id=line_id,
        description=description,
        quantity=ExactCustomsNumber.parse("1", locale="en-US"),
        unit="EA",
        line_value=ExactCustomsNumber.parse(amount, locale="en-US", currency="EUR"),
        currency="EUR",
        observation_ids=(f"obs-{line_id}",),
    )


def _approved_ledger(
    rows: tuple[ReviewedGoodsRow, ...],
    *,
    persisted_rows: tuple[ReviewedGoodsRow, ...] | None = None,
) -> PacketSnapshotLedger:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-approved",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=rows,
        line_set_snapshot=line_set_snapshot_from_reviewed_rows(persisted_rows if persisted_rows is not None else rows),
        reviewed_links=(
            EntityGraphLink(
                link_id="approved-class-link",
                source_entity_id="source-1",
                target_entity_id="target-1",
                link_type="supports_line",
                observation_ids=("obs-link",),
                confidence=Decimal("1"),
                decision=LinkDecision.APPROVED,
                usable_for=("classification",),
            ),
            EntityGraphLink(
                link_id="candidate-origin-link",
                source_entity_id="source-2",
                target_entity_id="target-2",
                link_type="supports_line",
                observation_ids=("obs-candidate",),
                confidence=Decimal("0.7"),
                decision=LinkDecision.CANDIDATE,
                usable_for=("origin",),
            ),
        ),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    ledger = PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1").add_snapshot(snapshot)
    return ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer",
        owner_id="owner-1",
        reason="Reviewed invoice rows are complete.",
        approved_at=datetime(2026, 7, 17, tzinfo=UTC),
    )


def test_legacy_bundle_without_schema_result_retains_migration_path() -> None:
    """Persisted pre-schema packets remain processable during the migration."""

    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-without-schema-result",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "b" * 64},
        command_log_position=0,
        reviewed_values={},
        schema_versions={"document_bundle": "document_bundle.v1"},
        actor_id="system",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    ledger = PacketSnapshotLedger.empty(
        packet_id="packet-1",
        owner_id="owner-1",
    ).add_snapshot(snapshot)

    assert requires_approved_extraction_handoff(ledger) is False


def test_approved_set8_rows_create_exactly_two_snapshot_bound_lines() -> None:
    rows = (
        _row("candidate-001", "Approved first product", "100.10"),
        _row("candidate-002", "Approved second product", "200.20"),
    )
    normalization = DeclarationLineNormalizationResult(
        lines=[
            NormalizedDeclarationLine(
                line_id="decl-1",
                source_line_id="candidate-001",
                description="Raw first candidate",
            ),
            NormalizedDeclarationLine(
                line_id="decl-2",
                source_line_id="candidate-002",
                description="Raw second candidate",
            ),
            NormalizedDeclarationLine(
                line_id="decl-unapproved",
                source_line_id="candidate-003",
                description="Unapproved candidate",
            ),
        ],
        source_line_ids_in_scope=("candidate-001", "candidate-002", "candidate-003"),
    )

    handoff = build_approved_extraction_snapshot_handoff(
        ledger=_approved_ledger(rows),
        normalization=normalization,
        bundle=DocumentBundle(bundle_id="packet-1"),
    )

    assert handoff.status == "ready"
    assert [line.source_line_id for line in handoff.normalized_lines] == [
        "candidate-001",
        "candidate-002",
    ]
    assert [line.description for line in handoff.normalized_lines] == [
        "Approved first product",
        "Approved second product",
    ]
    assert all(line.approved_snapshot_sha256 == handoff.snapshot_sha256 for line in handoff.normalized_lines)
    assert all(line.approved_line_set_sha256 == handoff.line_set_sha256 for line in handoff.normalized_lines)
    assert handoff.approved_link_ids == ("approved-class-link",)
    assert "candidate-origin-link" not in handoff.approved_link_ids


def test_zero_approved_rows_returns_one_actionable_blocker() -> None:
    handoff = build_approved_extraction_snapshot_handoff(
        ledger=_approved_ledger(()),
        normalization=DeclarationLineNormalizationResult(),
        bundle=DocumentBundle(bundle_id="packet-1"),
    )

    assert handoff.status == "blocked"
    assert [issue.issue_id for issue in handoff.issues] == ["approved_handoff.no_approved_rows"]
    assert handoff.normalized_lines == ()
    assert handoff.domain_states.classification == "blocked"


def test_stale_line_coverage_never_falls_back_to_raw_candidates() -> None:
    approved = (_row("candidate-001", "Reviewed product", "10.00"),)
    stale = (_row("candidate-001", "Old product", "9.00"),)

    handoff = build_approved_extraction_snapshot_handoff(
        ledger=_approved_ledger(approved, persisted_rows=stale),
        normalization=DeclarationLineNormalizationResult(
            lines=[
                NormalizedDeclarationLine(
                    line_id="raw-line",
                    source_line_id="candidate-001",
                    description="Raw candidate must stay excluded",
                )
            ]
        ),
        bundle=DocumentBundle(bundle_id="packet-1"),
    )

    assert handoff.status == "blocked"
    assert handoff.normalized_lines == ()
    assert handoff.issues[0].issue_id == "approved_handoff.stale_line_coverage"


@pytest.mark.parametrize("enabled", [False])
def test_disabled_handoff_marks_domains_not_runnable_without_raw_fallback(enabled: bool) -> None:
    rows = (_row("candidate-001", "Reviewed product", "10.00"),)
    handoff = build_approved_extraction_snapshot_handoff(
        ledger=_approved_ledger(rows),
        normalization=DeclarationLineNormalizationResult(),
        bundle=DocumentBundle(bundle_id="packet-1"),
        enabled=enabled,
    )

    assert handoff.status == "blocked"
    assert handoff.issues[0].issue_id == "approved_handoff.disabled"
    assert handoff.normalized_lines == ()
