"""Cross-document entity graph contract tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityConflict,
    EntityConflictCandidate,
    EntityFact,
    EntityGraphLink,
    GraphEntity,
    LinkDecision,
    PacketEntityGraph,
    detect_entity_conflicts,
    detect_transaction_scoped_conflicts,
)


def _entities() -> list[GraphEntity]:
    return [
        GraphEntity(entity_id="invoice-1", entity_type="invoice"),
        GraphEntity(entity_id="invoice-2", entity_type="invoice"),
        GraphEntity(entity_id="transport-1", entity_type="transport_document"),
    ]


def test_many_to_many_links_preserve_stable_order_and_duplicates_fail() -> None:
    links = [
        EntityGraphLink(
            link_id="link-b",
            source_entity_id="transport-1",
            target_entity_id="invoice-2",
            link_type="covers_shipment",
            observation_ids=["obs-2"],
            confidence="0.9",
            decision=LinkDecision.APPROVED,
        ),
        EntityGraphLink(
            link_id="link-a",
            source_entity_id="transport-1",
            target_entity_id="invoice-1",
            link_type="covers_shipment",
            observation_ids=["obs-1"],
            confidence="0.9",
            decision=LinkDecision.APPROVED,
        ),
    ]
    graph = PacketEntityGraph(entities=_entities(), links=links)

    assert [link.link_id for link in graph.links] == ["link-a", "link-b"]
    assert len(graph.approved_links()) == 2

    with pytest.raises(ValidationError, match="duplicate link_id"):
        PacketEntityGraph(entities=_entities(), links=[links[0], links[0]])


def test_approved_override_requires_evidence_or_reviewer_command() -> None:
    with pytest.raises(ValidationError, match="evidence"):
        EntityGraphLink(
            link_id="link-1",
            source_entity_id="transport-1",
            target_entity_id="invoice-1",
            link_type="covers_shipment",
            confidence="0.8",
            decision=LinkDecision.APPROVED,
        )

    link = EntityGraphLink(
        link_id="link-1",
        source_entity_id="transport-1",
        target_entity_id="invoice-1",
        link_type="covers_shipment",
        confidence="0.8",
        decision=LinkDecision.APPROVED,
        reviewer_command_id="command-1",
    )
    assert link.reviewer_command_id == "command-1"


def test_unknown_entity_reference_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown entity"):
        PacketEntityGraph(
            entities=_entities(),
            links=[
                EntityGraphLink(
                    link_id="link-1",
                    source_entity_id="missing",
                    target_entity_id="invoice-1",
                    link_type="covers_shipment",
                    observation_ids=["obs-1"],
                    confidence="0.8",
                )
            ],
        )


def test_conflict_comparison_normalizes_equivalent_localized_amounts() -> None:
    assert (
        detect_entity_conflicts(
            [
                EntityFact(
                    entity_id="invoice-1",
                    field_key="invoice.total_amount",
                    value="41,859.00 USD",
                    observation_ids=("obs-1",),
                ),
                EntityFact(
                    entity_id="invoice-2",
                    field_key="invoice.total_amount",
                    value="41859 USD",
                    observation_ids=("obs-2",),
                ),
            ]
        )
        == []
    )


def test_transaction_conflicts_preserve_cross_document_candidates() -> None:
    graph = PacketEntityGraph(
        entities=[
            GraphEntity(entity_id="transaction-1", entity_type="transaction"),
            GraphEntity(entity_id="invoice-1", entity_type="invoice"),
            GraphEntity(entity_id="certificate-1", entity_type="document"),
        ],
        links=[
            EntityGraphLink(
                link_id="link-invoice",
                source_entity_id="invoice-1",
                target_entity_id="transaction-1",
                link_type="belongs_to_transaction",
                observation_ids=("obs-link-invoice",),
                confidence="1",
                decision=LinkDecision.APPROVED,
                usable_for=("origin",),
            ),
            EntityGraphLink(
                link_id="link-certificate",
                source_entity_id="certificate-1",
                target_entity_id="transaction-1",
                link_type="supports_transaction",
                observation_ids=("obs-link-certificate",),
                confidence="1",
                decision=LinkDecision.APPROVED,
                usable_for=("origin",),
            ),
        ],
    )

    conflicts = detect_transaction_scoped_conflicts(
        graph,
        "transaction-1",
        [
            EntityFact(
                entity_id="invoice-1",
                field_key="country.origin_country",
                value="TR",
                observation_ids=("obs-origin-invoice",),
            ),
            EntityFact(
                entity_id="certificate-1",
                field_key="country.origin_country",
                value="CN",
                observation_ids=("obs-origin-certificate",),
            ),
        ],
    )

    assert len(conflicts) == 1
    assert conflicts[0].entity_ids == ("certificate-1", "invoice-1")
    assert conflicts[0].values == ("CN", "TR")
    assert conflicts[0].observation_ids == (
        "obs-origin-certificate",
        "obs-origin-invoice",
    )
    assert [
        (candidate.entity_id, candidate.value, candidate.observation_ids) for candidate in conflicts[0].candidates
    ] == [
        ("certificate-1", "CN", ("obs-origin-certificate",)),
        ("invoice-1", "TR", ("obs-origin-invoice",)),
    ]


def test_conflict_resolution_preserves_candidates_and_requires_reviewer_authority() -> None:
    payload = {
        "conflict_id": "conflict:origin",
        "field_key": "country.origin_country",
        "entity_ids": ("certificate-1", "invoice-1"),
        "values": ("CN", "TR"),
        "observation_ids": ("obs-cn", "obs-tr"),
        "suggested_reviewer_action": "Confirm origin.",
    }

    unresolved = EntityConflict(**payload)
    assert unresolved.resolved is False
    assert unresolved.values == ("CN", "TR")

    with pytest.raises(ValidationError, match="requires selected value and reviewer command"):
        EntityConflict(**payload, resolved=True)
    with pytest.raises(ValidationError, match="preserved candidate"):
        EntityConflict(
            **payload,
            resolved=True,
            selected_value="US",
            reviewer_command_id="command-1",
        )

    resolved = EntityConflict(
        **payload,
        resolved=True,
        selected_value="TR",
        reviewer_command_id="command-1",
    )
    assert resolved.values == ("CN", "TR")
    assert resolved.observation_ids == ("obs-cn", "obs-tr")


def test_conflict_candidate_contract_matches_legacy_preserved_unions() -> None:
    payload = {
        "conflict_id": "conflict:origin:candidates",
        "field_key": "country.origin_country",
        "entity_ids": ("certificate-1", "invoice-1"),
        "values": ("CN", "TR"),
        "observation_ids": ("obs-cn", "obs-tr"),
        "suggested_reviewer_action": "Confirm origin.",
    }
    candidates = (
        EntityConflictCandidate(
            entity_id="certificate-1",
            value="CN",
            observation_ids=("obs-cn",),
        ),
        EntityConflictCandidate(
            entity_id="invoice-1",
            value="TR",
            observation_ids=("obs-tr",),
        ),
    )

    conflict = EntityConflict(**payload, candidates=candidates)
    assert conflict.candidates == candidates
    reordered_citation = EntityConflictCandidate(
        entity_id="invoice-1",
        value="TR",
        observation_ids=("obs-z", "obs-a", "obs-z"),
    )
    assert reordered_citation.observation_ids == ("obs-a", "obs-z")
    with pytest.raises(ValidationError, match="entity/value pairs"):
        EntityConflict(
            **payload,
            candidates=(
                candidates[0],
                candidates[1].model_copy(update={"value": "US"}),
            ),
        )
    with pytest.raises(ValidationError, match="observation union"):
        EntityConflict(
            **payload,
            candidates=(
                candidates[0],
                candidates[1].model_copy(update={"observation_ids": ("obs-other",)}),
            ),
        )


def test_packet_graph_validates_conflict_ids_and_entity_references() -> None:
    conflict = EntityConflict(
        conflict_id="conflict:origin:stable",
        field_key="country.origin_country",
        entity_ids=("invoice-1", "missing-certificate"),
        values=("TR", "CN"),
        observation_ids=("obs-tr", "obs-cn"),
        suggested_reviewer_action="Confirm origin.",
    )

    with pytest.raises(ValidationError, match="unknown conflict entity reference"):
        PacketEntityGraph(entities=_entities(), conflicts=(conflict,))

    known_conflict = conflict.model_copy(update={"entity_ids": ("invoice-1", "invoice-2")})
    with pytest.raises(ValidationError, match="duplicate conflict_id"):
        PacketEntityGraph(
            entities=_entities(),
            conflicts=(known_conflict, known_conflict),
        )


def test_conflict_affected_entities_are_sorted_and_must_exist() -> None:
    """Affected shipment/line scope is deterministic and graph validated."""

    conflict = EntityConflict(
        conflict_id="conflict:weight:scope",
        field_key="package.gross_weight",
        entity_ids=("invoice-1", "transport-1"),
        values=("54838 KG", "54800 KG"),
        observation_ids=("obs-packing", "obs-transport"),
        suggested_reviewer_action="Confirm shipment gross weight.",
        affected_entity_ids=("line-1", "transaction-1", "line-1"),
    )
    assert conflict.affected_entity_ids == ("line-1", "transaction-1")

    with pytest.raises(ValidationError, match="unknown conflict affected entity"):
        PacketEntityGraph(
            entities=_entities(),
            conflicts=(conflict,),
        )
