from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline, _approved_domain_dossiers
from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, LinkDecision
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType, ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.observations import ExactCustomsNumber


def _snapshot() -> ReviewedPacketSnapshot:
    link = EntityGraphLink(
        link_id="link-1",
        source_entity_id="doc-1",
        target_entity_id="line-1",
        link_type="supports",
        covered_entity_ids=("line-1",),
        observation_ids=("obs-product",),
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED,
    )
    return ReviewedPacketSnapshot.build(
        snapshot_id="snap-1",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=1,
        reviewed_values={
            "classification.line-1.material": "polyethylene",
            "valuation.line-1.invoice_amount": "100.00 EUR",
            "origin.line-1.country_marking": "TR",
        },
        reviewed_links=(link,),
        schema_versions={"rules": "2026-07"},
        actor_id="reviewer",
        created_at=datetime(2026, 7, 12),
    )


def test_dossiers_are_snapshot_bound_domain_separated_and_deterministic() -> None:
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=_snapshot(), bundle=DocumentBundle(bundle_id="packet-1"), line_ids=["line-1"]
    )
    assert dossiers.classification.snapshot_sha256 == _snapshot().content_sha256
    assert dossiers.classification.facts[0].field_key == "material"
    assert dossiers.valuation.amounts[0].amount == Decimal("100.00")
    assert dossiers.origin.evidence[0].evidence_kind == "country_marking"
    assert "invoice_amount" not in dossiers.classification.model_dump_json()
    assert (
        dossiers.model_dump_json()
        == build_snapshot_bound_domain_dossiers(
            snapshot=_snapshot(), bundle=DocumentBundle(bundle_id="packet-1"), line_ids=["line-1"]
        ).model_dump_json()
    )


def test_missing_packet_information_requires_review_instead_of_silent_success() -> None:
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=_snapshot(),
        bundle=DocumentBundle(bundle_id="packet-1", missing_information=["invoice.incoterm"]),
        line_ids=["line-1"],
    )

    assert dossiers.classification.status == "needs_review"
    assert dossiers.origin.status == "needs_review"
    assert dossiers.valuation.status == "needs_review"


@pytest.mark.asyncio
async def test_pipeline_exposes_dossiers_only_for_active_approved_snapshot() -> None:
    snapshot = _snapshot()
    ledger = PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1")
    ledger = ledger.add_snapshot(snapshot).approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer",
        owner_id="owner-1",
        reason="review complete",
        approved_at=datetime(2026, 7, 12),
    )
    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="packet-1", packet_snapshot_ledger=ledger),
        document_bundle=DocumentBundle(bundle_id="packet-1"),
    )
    assert result.domain_dossiers is not None
    assert result.domain_dossiers.classification.snapshot_sha256 == snapshot.content_sha256
    assert result.domain_dossiers.classification.status == "ready"

    unapproved = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="packet-1"),
        document_bundle=DocumentBundle(bundle_id="packet-1"),
    )
    assert unapproved.domain_dossiers is None


def test_reviewed_rows_populate_all_domain_dossiers_through_line_lineage() -> None:
    base = _snapshot()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-reviewed-row",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=(
            ReviewedGoodsRow(
                line_id="source-line-1",
                description="Reviewed polyethylene granules",
                quantity=ExactCustomsNumber.parse("10", locale=None),
                unit="KG",
                line_value=ExactCustomsNumber.parse("125.50", locale=None, currency="EUR"),
                currency="EUR",
                origin_country="DE",
                observation_ids=("obs-row-1",),
            ),
        ),
        reviewed_links=base.reviewed_links,
        actor_id="reviewer",
        created_at=datetime(2026, 7, 12),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["decl-line-1"],
        line_id_mapping={"source-line-1": ("decl-line-1",)},
    )

    assert dossiers.classification.status == "ready"
    assert dossiers.classification.facts[0].value == "Reviewed polyethylene granules"
    assert dossiers.classification.facts[0].line_ids == ("decl-line-1",)
    assert dossiers.classification.facts[0].observation_ids == ("obs-row-1",)
    assert dossiers.origin.status == "ready"
    assert dossiers.origin.evidence[0].value == "DE"
    assert dossiers.origin.evidence[0].line_ids == ("decl-line-1",)
    assert dossiers.valuation.status == "ready"
    assert dossiers.valuation.amounts[0].amount == Decimal("125.50")
    assert dossiers.valuation.amounts[0].currency == "EUR"


@pytest.mark.parametrize(
    "mapping",
    [{}, {"source-line-1": ("decl-line-1", "decl-line-2")}],
)
def test_unmapped_or_ambiguous_reviewed_row_fails_closed(mapping: dict[str, tuple[str, ...]]) -> None:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-unmapped-row",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=(ReviewedGoodsRow(line_id="source-line-1", description="Do not guess"),),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 12),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["decl-line-1", "decl-line-2"],
        line_id_mapping=mapping,
    )

    assert dossiers.classification.facts == ()
    assert dossiers.classification.status == "needs_review"
    assert any("reviewed_row_lineage" in item for item in dossiers.classification.missing_facts)


def test_reviewed_rows_outside_normalized_source_scope_do_not_create_lineage_gaps() -> None:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-suppressed-row",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=(
            ReviewedGoodsRow(line_id="goods-1", description="Polyethylene granules"),
            ReviewedGoodsRow(line_id="total-1", description="Total"),
            ReviewedGoodsRow(line_id="package-1", description="20 pallets"),
            ReviewedGoodsRow(line_id="support-1", description="Supporting packing-list row"),
        ),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 12),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["decl-line-1"],
        line_id_mapping={"goods-1": ("decl-line-1",)},
        source_line_ids_in_scope=("goods-1",),
    )

    assert dossiers.classification.status == "ready"
    assert dossiers.classification.missing_facts == ()
    assert dossiers.classification.facts[0].value == "Polyethylene granules"


def test_in_scope_reviewed_row_without_lineage_still_fails_closed() -> None:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-lost-row",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        reviewed_rows=(ReviewedGoodsRow(line_id="lost-1", description="Selected goods"),),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 12),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["decl-line-1"],
        line_id_mapping={},
        source_line_ids_in_scope=("lost-1",),
    )

    assert dossiers.classification.status == "needs_review"
    assert "reviewed_row_lineage.unmapped.lost-1" in dossiers.classification.missing_facts


def test_reviewer_added_row_is_in_dossier_scope_and_fails_closed_until_normalized() -> None:
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-base",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={},
        actor_id="system",
        created_at=datetime(2026, 7, 13, tzinfo=UTC),
    )
    job = BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id="packet-1", owner_id="owner-1"
        ).add_snapshot(snapshot),
    )
    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.ADD_GOODS_ROW,
        target_id="reviewer-row-1",
        reason="Missing invoice row added from source page",
        description="Reviewer-added goods",
    )
    current = job.packet_snapshot_ledger.current_snapshot
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.approve(
        snapshot_id=current.snapshot_id,
        expected_sha256=current.content_sha256,
        actor_id="reviewer",
        owner_id="owner-1",
        reason="Approved packet",
        approved_at=datetime(2026, 7, 13, tzinfo=UTC),
    )

    dossiers = _approved_domain_dossiers(
        job=job,
        bundle=DocumentBundle(bundle_id="packet-1"),
        lines=[],
        groups=[],
        source_line_ids_in_scope=(),
    )

    assert dossiers is not None
    assert dossiers.classification.status == "needs_review"
    assert (
        "reviewed_row_lineage.unmapped.reviewer-row-1"
        in dossiers.classification.missing_facts
    )
