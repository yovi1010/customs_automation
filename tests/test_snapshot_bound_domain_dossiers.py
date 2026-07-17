from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch.approved_snapshot_handoff import ApprovedSnapshotHandoffBlockedError
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline, _approved_domain_dossiers
from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityConflict,
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    PacketEntityGraph,
    allocate_charge,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType, ReviewedGoodsRow
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedDocumentRole,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.observations import ExactCustomsNumber


def _snapshot(*, missing_information: tuple[str, ...] = ()) -> ReviewedPacketSnapshot:
    link = EntityGraphLink(
        link_id="link-1",
        source_entity_id="doc-1",
        target_entity_id="line-1",
        link_type="supports",
        covered_entity_ids=("line-1",),
        observation_ids=("obs-product",),
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED,
        usable_for=("classification", "origin", "valuation"),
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
        reviewed_missing_information=missing_information,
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


def test_missing_packet_information_blocks_only_the_affected_domain() -> None:
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=_snapshot(missing_information=("invoice.incoterm",)),
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["line-1"],
    )

    assert dossiers.classification.status == "ready"
    assert dossiers.origin.status == "ready"
    assert dossiers.valuation.status == "needs_review"
    assert dossiers.classification.missing_facts == ()
    assert dossiers.origin.missing_facts == ()
    assert dossiers.valuation.missing_facts == ("invoice.incoterm",)


@pytest.mark.parametrize(
    ("missing_key", "blocked_domain"),
    [
        ("commercial_invoice_value", "valuation"),
        ("origin_country", "origin"),
        ("document_supplied_hs_code", "classification"),
        ("direct_transport", "origin"),
    ],
)
def test_legacy_missing_keys_are_routed_without_cross_domain_blocking(
    missing_key: str,
    blocked_domain: str,
) -> None:
    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=_snapshot(missing_information=(missing_key,)),
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["line-1"],
    )

    statuses = {
        "classification": dossiers.classification.status,
        "origin": dossiers.origin.status,
        "valuation": dossiers.valuation.status,
    }
    assert statuses[blocked_domain] == "needs_review"
    assert {status for domain, status in statuses.items() if domain != blocked_domain} == {"ready"}


def test_approved_links_and_observations_are_domain_and_row_scoped() -> None:
    links = (
        EntityGraphLink(
            link_id="link-packing",
            source_entity_id="doc-packing",
            target_entity_id="invoice-1",
            link_type="supports_shipment",
            scope="shipment",
            covered_entity_ids=("line-1",),
            observation_ids=("obs-packing",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("classification",),
        ),
        EntityGraphLink(
            link_id="link-origin",
            source_entity_id="doc-coo",
            target_entity_id="invoice-1",
            link_type="supports_origin",
            scope="line",
            covered_entity_ids=("line-1",),
            observation_ids=("obs-coo",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("origin",),
        ),
        EntityGraphLink(
            link_id="link-insurance",
            source_entity_id="doc-insurance",
            target_entity_id="invoice-1",
            link_type="supports_valuation",
            scope="invoice",
            covered_entity_ids=("line-1",),
            observation_ids=("obs-insurance",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
    )
    reviewed_entities = (
        GraphEntity(entity_id="invoice-1", entity_type=GraphEntityType.INVOICE),
        GraphEntity(
            entity_id="line-1",
            entity_type=GraphEntityType.LINE,
            source_line_id="line-1",
        ),
        GraphEntity(
            entity_id="doc-coo",
            entity_type=GraphEntityType.DOCUMENT,
            source_document_id="coo-record",
        ),
        GraphEntity(entity_id="doc-packing", entity_type=GraphEntityType.DOCUMENT),
        GraphEntity(entity_id="doc-insurance", entity_type=GraphEntityType.CHARGE),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-domain-links",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={
            "classification.line-1.material": "expanded perlite",
            "origin.line-1.preferential_statement": "CN",
            "valuation.line-1.insurance_amount": "25.00 USD",
        },
        reviewed_entities=reviewed_entities,
        reviewed_links=links,
        reviewed_document_roles=(
            ReviewedDocumentRole(
                document_id="coo-record",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
            ),
        ),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )
    bundle = DocumentBundle(
        bundle_id="packet-1",
        documents=(
            DocumentRecord(
                document_id="coo-record",
                filename="presentation-only.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            ),
            DocumentRecord(
                document_id="proof-record",
                filename="mutated-live-record.pdf",
                document_type=DocumentType.PROOF_OF_ORIGIN,
            ),
        ),
        entity_graph=PacketEntityGraph(
            packet_id="packet-1",
            entities=tuple(
                entity.model_copy(update={"source_document_id": "proof-record"})
                if entity.entity_id == "doc-coo"
                else entity
                for entity in reviewed_entities
            ),
        ),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=bundle,
        line_ids=["line-1"],
    )

    assert tuple(link.link_id for link in dossiers.classification.approved_links) == ("link-packing",)
    assert tuple(link.link_id for link in dossiers.origin.approved_links) == ("link-origin",)
    assert tuple(link.link_id for link in dossiers.valuation.approved_links) == ("link-insurance",)
    # Link observations prove coverage; they are not misrepresented as value citations.
    assert dossiers.classification.facts[0].observation_ids == ()
    assert dossiers.origin.evidence[0].observation_ids == ()
    assert dossiers.origin.evidence[0].evidence_kind == "non_preferential"
    assert all(
        evidence.evidence_kind != "preferential"
        for evidence in dossiers.origin.evidence
    )
    assert dossiers.valuation.amounts[0].observation_ids == ()
    assert dossiers.classification.approved_links[0].observation_ids == ("obs-packing",)
    assert dossiers.origin.approved_links[0].observation_ids == ("obs-coo",)
    assert dossiers.valuation.approved_links[0].observation_ids == ("obs-insurance",)
    assert "obs-insurance" not in dossiers.classification.model_dump_json()
    assert "obs-coo" not in dossiers.valuation.model_dump_json()


def test_dossiers_ignore_live_bundle_role_and_missing_information_mutation() -> None:
    reviewed_entities = (
        GraphEntity(
            entity_id="doc-coo",
            entity_type=GraphEntityType.DOCUMENT,
            source_document_id="coo-record",
        ),
        GraphEntity(
            entity_id="line-1",
            entity_type=GraphEntityType.LINE,
            source_line_id="line-1",
        ),
    )
    origin_link = EntityGraphLink(
        link_id="link-coo-line",
        source_entity_id="doc-coo",
        target_entity_id="line-1",
        link_type="supports_origin",
        covered_entity_ids=("line-1",),
        observation_ids=("obs-coo",),
        confidence=Decimal("1"),
        decision=LinkDecision.APPROVED,
        usable_for=("origin",),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-live-mutation",
        packet_id="packet-1",
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={"origin.line-1.preferential_statement": "CN"},
        reviewed_entities=reviewed_entities,
        reviewed_links=(origin_link,),
        reviewed_document_roles=(
            ReviewedDocumentRole(
                document_id="coo-record",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
            ),
        ),
        reviewed_missing_information=("invoice.incoterm",),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )
    original_bundle = DocumentBundle(
        bundle_id="packet-1",
        documents=(
            DocumentRecord(
                document_id="coo-record",
                filename="certificate.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            ),
        ),
        missing_information=["origin_country"],
    )
    mutated_bundle = original_bundle.model_copy(
        update={
            "documents": (
                original_bundle.documents[0].model_copy(update={"document_type": DocumentType.PROOF_OF_ORIGIN}),
            ),
            "missing_information": [],
        }
    )

    before = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=original_bundle,
        line_ids=["line-1"],
    )
    after = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=mutated_bundle,
        line_ids=["line-1"],
    )

    assert before == after
    assert before.origin.evidence[0].evidence_kind == "non_preferential"
    assert before.valuation.missing_facts == ("invoice.incoterm",)


def test_row_scope_does_not_expand_through_invoice_to_sibling_evidence() -> None:
    """Invoice ancestry must not pull sibling-row links or allocations into scope."""

    def link(
        link_id: str,
        source: str,
        target: str,
        *,
        usable_for: tuple[str, ...],
        covered: tuple[str, ...] = (),
    ) -> EntityGraphLink:
        return EntityGraphLink(
            link_id=link_id,
            source_entity_id=source,
            target_entity_id=target,
            link_type="supports",
            scope="item",
            covered_entity_ids=covered,
            observation_ids=(f"obs:{link_id}",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=usable_for,
        )

    links = (
        link(
            "line-1-invoice",
            "line-1",
            "invoice-1",
            usable_for=("origin", "valuation"),
        ),
        link(
            "line-2-invoice",
            "line-2",
            "invoice-1",
            usable_for=("origin", "valuation"),
        ),
        link(
            "origin-line-2",
            "doc-origin-2",
            "invoice-1",
            usable_for=("origin",),
            covered=("line-2",),
        ),
        link(
            "charge-line-2",
            "charge-2",
            "line-2",
            usable_for=("valuation",),
            covered=("line-2",),
        ),
    )
    allocation = allocate_charge(
        "charge-2",
        ExactCustomsNumber.parse("10.00", locale="en-US", currency="USD"),
        ["line-2"],
        observation_ids=("obs:charge-amount",),
    )
    graph = PacketEntityGraph(
        packet_id="packet-row-scope",
        entities=(
            GraphEntity(entity_id="invoice-1", entity_type=GraphEntityType.INVOICE),
            GraphEntity(entity_id="line-1", entity_type=GraphEntityType.LINE),
            GraphEntity(entity_id="line-2", entity_type=GraphEntityType.LINE),
            GraphEntity(entity_id="doc-origin-2", entity_type=GraphEntityType.DOCUMENT),
            GraphEntity(entity_id="charge-2", entity_type=GraphEntityType.CHARGE),
        ),
        links=links,
        charge_allocations=(allocation,),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-row-scope",
        packet_id=graph.packet_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        reviewed_entities=graph.entities,
        reviewed_links=links,
        reviewed_charge_allocations=(allocation,),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id=graph.packet_id, entity_graph=graph),
        line_ids=["line-1"],
    )

    assert {item.link_id for item in dossiers.origin.approved_links} == {"line-1-invoice"}
    assert {item.link_id for item in dossiers.valuation.approved_links} == {"line-1-invoice"}
    assert dossiers.valuation.charge_allocations == ()


def test_line_scope_projects_only_its_share_of_a_conserved_split_allocation() -> None:
    links = (
        EntityGraphLink(
            link_id="line-1-invoice",
            source_entity_id="line-1",
            target_entity_id="invoice-1",
            link_type="invoice_contains_line",
            scope="item",
            observation_ids=("obs-line-1",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
        EntityGraphLink(
            link_id="line-2-invoice",
            source_entity_id="line-2",
            target_entity_id="invoice-1",
            link_type="invoice_contains_line",
            scope="item",
            observation_ids=("obs-line-2",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
        EntityGraphLink(
            link_id="charge-invoice",
            source_entity_id="charge-freight",
            target_entity_id="invoice-1",
            link_type="adjusts_invoice_value",
            scope="invoice",
            observation_ids=("obs-charge-source",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
    )
    allocation = allocate_charge(
        "charge-freight",
        ExactCustomsNumber.parse("100.00", locale="en-US", currency="EUR"),
        ["line-1", "line-2"],
        weights={"line-1": Decimal("0.6"), "line-2": Decimal("0.4")},
        field_key="valuation.freight",
        observation_ids=("obs-charge-amount",),
    )
    graph = PacketEntityGraph(
        packet_id="packet-split-allocation",
        entities=(
            GraphEntity(entity_id="invoice-1", entity_type=GraphEntityType.INVOICE),
            GraphEntity(entity_id="line-1", entity_type=GraphEntityType.LINE),
            GraphEntity(entity_id="line-2", entity_type=GraphEntityType.LINE),
            GraphEntity(entity_id="charge-freight", entity_type=GraphEntityType.CHARGE),
        ),
        links=links,
        charge_allocations=(allocation,),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-split-allocation",
        packet_id=graph.packet_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={"valuation.line-1.invoice_amount": "600.00 EUR"},
        reviewed_entities=graph.entities,
        reviewed_links=links,
        reviewed_charge_allocations=(allocation,),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id=graph.packet_id, entity_graph=graph),
        line_ids=["line-1"],
    )

    [scoped] = dossiers.valuation.charge_allocations
    assert scoped.charge_entity_id == "charge-freight"
    assert scoped.source_amount.value == Decimal("100.00")
    assert scoped.parent_allocation_total == Decimal("100.00")
    assert scoped.in_scope_allocation_total == Decimal("60.00")
    assert tuple(item.target_entity_id for item in scoped.allocations) == ("line-1",)
    assert scoped.excluded_allocation_ids == ("allocation:charge-freight:line-2",)


def test_line_scope_does_not_repeat_a_transaction_level_charge() -> None:
    """A transaction-targeted charge needs explicit line allocation before line use."""

    links = (
        EntityGraphLink(
            link_id="line-1-invoice-transaction-charge",
            source_entity_id="line-1",
            target_entity_id="invoice-1",
            link_type="invoice_contains_line",
            scope="item",
            observation_ids=("obs-line-1",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
        EntityGraphLink(
            link_id="invoice-transaction-charge",
            source_entity_id="invoice-1",
            target_entity_id="transaction-1",
            link_type="invoice_belongs_to_transaction",
            scope="invoice",
            observation_ids=("obs-invoice-transaction",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
        EntityGraphLink(
            link_id="charge-transaction",
            source_entity_id="charge-service",
            target_entity_id="transaction-1",
            link_type="adjusts_transaction_value",
            scope="shipment",
            observation_ids=("obs-charge-source",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
    )
    allocation = allocate_charge(
        "charge-service",
        ExactCustomsNumber.parse("100.00", locale="en-US", currency="EUR"),
        ["transaction-1"],
        field_key="valuation.service_amount",
        observation_ids=("obs-charge-amount",),
    )
    graph = PacketEntityGraph(
        packet_id="packet-transaction-charge",
        entities=(
            GraphEntity(entity_id="transaction-1", entity_type=GraphEntityType.TRANSACTION),
            GraphEntity(entity_id="invoice-1", entity_type=GraphEntityType.INVOICE),
            GraphEntity(entity_id="line-1", entity_type=GraphEntityType.LINE),
            GraphEntity(entity_id="charge-service", entity_type=GraphEntityType.CHARGE),
        ),
        links=links,
        charge_allocations=(allocation,),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-transaction-charge",
        packet_id=graph.packet_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={"valuation.line-1.invoice_amount": "600.00 EUR"},
        reviewed_entities=graph.entities,
        reviewed_links=links,
        reviewed_charge_allocations=(allocation,),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )
    bundle = DocumentBundle(bundle_id=graph.packet_id, entity_graph=graph)

    line_dossier = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=bundle,
        line_ids=["line-1"],
    ).valuation
    packet_dossier = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=bundle,
    ).valuation

    assert line_dossier.charge_allocations == ()
    assert line_dossier.ambiguous_allocation_ids == ("charge-service",)
    assert line_dossier.status == "needs_review"
    [packet_scoped] = packet_dossier.charge_allocations
    assert packet_scoped.in_scope_allocation_total == Decimal("100.00")
    assert packet_dossier.ambiguous_allocation_ids == ()


def test_review_only_charge_coverage_keeps_ambiguous_allocation_blocking() -> None:
    links = (
        EntityGraphLink(
            link_id="line-invoice",
            source_entity_id="line-1",
            target_entity_id="invoice-1",
            link_type="invoice_contains_line",
            scope="item",
            observation_ids=("obs-line",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
        EntityGraphLink(
            link_id="invoice-transaction",
            source_entity_id="invoice-1",
            target_entity_id="transaction-1",
            link_type="represents_transaction",
            scope="invoice",
            observation_ids=("obs-invoice-transaction",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
        EntityGraphLink(
            link_id="service-transaction-candidate",
            source_entity_id="doc-service",
            target_entity_id="transaction-1",
            link_type="possibly_supports_transaction",
            scope="shipment",
            observation_ids=("obs-service-reference",),
            confidence=Decimal("0.65"),
            decision=LinkDecision.CANDIDATE,
            usable_for=("review_only",),
        ),
        EntityGraphLink(
            link_id="charge-service-source",
            source_entity_id="charge-service",
            target_entity_id="doc-service",
            link_type="extracted_from_document",
            scope="shipment",
            observation_ids=("obs-service-amount",),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=("valuation",),
        ),
    )
    allocation = allocate_charge(
        "charge-service",
        ExactCustomsNumber.parse("75.00", locale="en-US", currency="EUR"),
        ["transaction-1"],
        field_key="valuation.service_amount",
        observation_ids=("obs-service-amount",),
    )
    graph = PacketEntityGraph(
        packet_id="packet-ambiguous-service",
        entities=(
            GraphEntity(entity_id="transaction-1", entity_type=GraphEntityType.TRANSACTION),
            GraphEntity(entity_id="invoice-1", entity_type=GraphEntityType.INVOICE),
            GraphEntity(entity_id="line-1", entity_type=GraphEntityType.LINE),
            GraphEntity(entity_id="doc-service", entity_type=GraphEntityType.DOCUMENT),
            GraphEntity(entity_id="charge-service", entity_type=GraphEntityType.CHARGE),
        ),
        links=links,
        charge_allocations=(allocation,),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-ambiguous-service",
        packet_id=graph.packet_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={"valuation.line-1.invoice_amount": "100.00 EUR"},
        reviewed_entities=graph.entities,
        reviewed_links=links,
        reviewed_charge_allocations=(allocation,),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id=graph.packet_id, entity_graph=graph),
        line_ids=["line-1"],
    )

    assert dossiers.valuation.charge_allocations == ()
    assert dossiers.valuation.ambiguous_allocation_ids == ("charge-service",)
    assert dossiers.valuation.status == "needs_review"


def test_candidate_coverage_blocks_only_its_usable_domain() -> None:
    candidate = EntityGraphLink(
        link_id="link-ambiguous-coo",
        source_entity_id="doc-coo",
        target_entity_id="line-1",
        link_type="possible_origin_support",
        scope="line",
        covered_entity_ids=("line-1",),
        observation_ids=("obs-ambiguous",),
        confidence=Decimal("0.65"),
        decision=LinkDecision.CANDIDATE,
        usable_for=("origin",),
    )
    base = _snapshot()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snap-ambiguous-link",
        packet_id=base.packet_id,
        owner_id=base.owner_id,
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values=dict(base.reviewed_values),
        reviewed_links=(*base.reviewed_links, candidate),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id="packet-1"),
        line_ids=["line-1"],
    )

    assert dossiers.classification.status == "ready"
    assert dossiers.valuation.status == "ready"
    assert dossiers.origin.status == "needs_review"
    assert dossiers.origin.ambiguous_link_ids == ("link-ambiguous-coo",)
    assert "obs-ambiguous" not in dossiers.origin.model_dump_json()


def test_untyped_approved_link_is_review_only_for_every_domain() -> None:
    """A legacy link without legal-use scope cannot become domain authority."""

    base = _snapshot()
    untyped = base.reviewed_links[0].model_copy(
        update={
            "link_id": "legacy-untyped-link",
            "usable_for": (),
        }
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-untyped-link",
        packet_id=base.packet_id,
        owner_id=base.owner_id,
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values=dict(base.reviewed_values),
        reviewed_links=(untyped,),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=DocumentBundle(bundle_id=base.packet_id),
        line_ids=["line-1"],
    )

    for dossier in (
        dossiers.classification,
        dossiers.origin,
        dossiers.valuation,
    ):
        assert dossier.approved_links == ()
        assert dossier.ambiguous_link_ids == ("legacy-untyped-link",)
        assert dossier.status == "needs_review"


def test_graph_conflict_blocks_only_the_affected_domain_and_keeps_candidates() -> None:
    conflict = EntityConflict(
        conflict_id="conflict:valuation.currency:invoice-1:invoice-2",
        field_key="valuation.currency",
        entity_ids=("invoice-1", "invoice-2"),
        values=("USD", "EUR"),
        observation_ids=("obs-usd", "obs-eur"),
        suggested_reviewer_action="Confirm the transaction currency.",
    )
    resolved_live_conflict = conflict.model_copy(
        update={
            "resolved": True,
            "selected_value": "EUR",
            "reviewer_command_id": "command-live-resolution",
        }
    )
    bundle = DocumentBundle(
        bundle_id="packet-1",
        entity_graph=PacketEntityGraph(
            packet_id="packet-1",
            entities=(
                GraphEntity(entity_id="invoice-1", entity_type=GraphEntityType.INVOICE),
                GraphEntity(entity_id="invoice-2", entity_type=GraphEntityType.INVOICE),
            ),
            conflicts=(resolved_live_conflict,),
        ),
    )
    base = _snapshot()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-conflict-bound",
        packet_id=base.packet_id,
        owner_id=base.owner_id,
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values=dict(base.reviewed_values),
        reviewed_entities=bundle.entity_graph.entities,
        reviewed_links=base.reviewed_links,
        reviewed_conflicts=(conflict,),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 16, tzinfo=UTC),
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=bundle,
        line_ids=["line-1"],
    )

    assert dossiers.classification.status == "ready"
    assert dossiers.origin.status == "ready"
    assert dossiers.valuation.status == "needs_review"
    assert dossiers.valuation.conflicting_facts == ("valuation.currency",)
    assert dossiers.valuation.entity_conflicts == (conflict,)
    assert dossiers.classification.entity_conflicts == ()
    assert dossiers.origin.entity_conflicts == ()
    assert conflict.values == ("USD", "EUR")
    assert conflict.observation_ids == ("obs-usd", "obs-eur")
    assert bundle.entity_graph.conflicts == (resolved_live_conflict,)


@pytest.mark.asyncio
async def test_pipeline_blocks_approved_snapshot_without_reviewed_rows() -> None:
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
    with pytest.raises(ApprovedSnapshotHandoffBlockedError) as raised:
        await BatchDecisionPipeline().run(
            job=BatchJob(job_id="packet-1", packet_snapshot_ledger=ledger),
            document_bundle=DocumentBundle(bundle_id="packet-1"),
        )
    assert raised.value.handoff.issues[0].issue_id == "approved_handoff.no_approved_rows"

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
        packet_snapshot_ledger=PacketSnapshotLedger.empty(packet_id="packet-1", owner_id="owner-1").add_snapshot(
            snapshot
        ),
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
    assert "reviewed_row_lineage.unmapped.reviewer-row-1" in dossiers.classification.missing_facts
