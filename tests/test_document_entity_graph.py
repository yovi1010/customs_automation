"""Cross-document entity graph contract tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    GraphEntity,
    LinkDecision,
    PacketEntityGraph,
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
