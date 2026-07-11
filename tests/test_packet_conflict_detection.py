"""Evidence-backed packet conflict detection tests."""

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityFact,
    detect_entity_conflicts,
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
