"""Evidence-backed packet conflict detection tests."""

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityFact,
    EntityGraphLink,
    GraphEntity,
    LinkDecision,
    PacketEntityGraph,
    detect_entity_conflicts,
    detect_transaction_scoped_conflicts,
)


def test_material_conflicts_include_evidence_and_reviewer_action() -> None:
    facts = [
        EntityFact(entity_id="invoice-1", field_key="currency", value="EUR", observation_ids=["obs-1"]),
        EntityFact(entity_id="invoice-2", field_key="currency", value="USD", observation_ids=["obs-2"]),
        EntityFact(entity_id="invoice-1", field_key="origin_country", value="TR", observation_ids=["obs-3"]),
        EntityFact(entity_id="certificate-1", field_key="origin_country", value="DE", observation_ids=["obs-4"]),
        EntityFact(entity_id="packing-1", field_key="gross_weight", value="1000.000", observation_ids=["obs-5"]),
        EntityFact(entity_id="transport-1", field_key="gross_weight", value="1050.000", observation_ids=["obs-6"]),
    ]

    conflicts = detect_entity_conflicts(facts)

    assert [item.field_key for item in conflicts] == ["currency", "gross_weight", "origin_country"]
    assert all(len(item.observation_ids) == 2 for item in conflicts)
    assert all(item.suggested_reviewer_action for item in conflicts)


def test_equal_normalized_values_do_not_conflict() -> None:
    facts = [
        EntityFact(entity_id="invoice-1", field_key="total", value="1,000.00", observation_ids=["obs-1"]),
        EntityFact(entity_id="invoice-2", field_key="total", value="1000.00", observation_ids=["obs-2"]),
    ]

    assert detect_entity_conflicts(facts) == []


def test_transaction_logistics_conflict_names_affected_shipment_and_lines() -> None:
    """Scoped logistics conflicts identify downstream shipment and line entities."""

    graph = PacketEntityGraph(
        entities=(
            GraphEntity(entity_id="transaction-1", entity_type="transaction"),
            GraphEntity(entity_id="line-1", entity_type="line"),
            GraphEntity(entity_id="packing-1", entity_type="document"),
            GraphEntity(entity_id="transport-1", entity_type="transport_document"),
        ),
        links=(
            EntityGraphLink(
                link_id="line-transaction",
                source_entity_id="line-1",
                target_entity_id="transaction-1",
                link_type="shipment_contains_line",
                observation_ids=("obs-link-line",),
                confidence="1",
                decision=LinkDecision.APPROVED,
            ),
            EntityGraphLink(
                link_id="packing-transaction",
                source_entity_id="packing-1",
                target_entity_id="transaction-1",
                link_type="supports_shipment",
                observation_ids=("obs-link-packing",),
                confidence="1",
                decision=LinkDecision.APPROVED,
            ),
            EntityGraphLink(
                link_id="transport-transaction",
                source_entity_id="transport-1",
                target_entity_id="transaction-1",
                link_type="supports_shipment",
                observation_ids=("obs-link-transport",),
                confidence="1",
                decision=LinkDecision.APPROVED,
            ),
        ),
    )

    conflicts = detect_transaction_scoped_conflicts(
        graph,
        "transaction-1",
        [
            EntityFact(
                entity_id="packing-1",
                field_key="package.gross_weight",
                value="54838 KG",
                observation_ids=("obs-packing",),
            ),
            EntityFact(
                entity_id="transport-1",
                field_key="package.gross_weight",
                value="54800 KG",
                observation_ids=("obs-transport",),
            ),
        ],
    )

    assert len(conflicts) == 1
    assert conflicts[0].affected_entity_ids == ("line-1", "transaction-1")
