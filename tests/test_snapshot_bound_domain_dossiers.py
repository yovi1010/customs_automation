from datetime import datetime
from decimal import Decimal

import pytest

from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, LinkDecision
from customs_assistant.batch.document_intelligence.models import DocumentBundle
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.batch.models import BatchJob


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
