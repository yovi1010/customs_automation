import pytest
from pydantic import ValidationError

from customs_assistant.batch.document_intelligence.entity_graph import PacketEntityGraph
from customs_assistant.batch.document_intelligence.legacy_link_migration import (
    migrate_legacy_document_links,
    project_entity_graph_links,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentEvidenceUse,
    DocumentLink,
    DocumentRecord,
)
from customs_assistant.core.models import EvidenceProvenance


def _record(name: str, stable_id: str) -> DocumentRecord:
    return DocumentRecord(filename=name, segment_id=stable_id)


def test_migration_is_deterministic_idempotent_and_preserves_audit_metadata():
    records = [_record("invoice.pdf", "doc-invoice"), _record("packing.pdf", "doc-packing")]
    link = DocumentLink(
        source_filename="packing.pdf",
        target_filename="invoice.pdf",
        relation="supports",
        scope="item",
        applicability="linked",
        usable_for=["classification"],
        evidence=[EvidenceProvenance(source_document="packing.pdf", field_path="items", observation_ids=["obs-1"])],
    )
    first = migrate_legacy_document_links(packet_id="p1", records=records, links=[link])
    second = migrate_legacy_document_links(packet_id="p1", records=reversed(records), links=[link, link])
    assert first == second
    assert first.graph.links[0].source_entity_id == "doc-packing"
    assert first.graph.links[0].target_entity_id == "doc-invoice"
    assert first.graph.links[0].observation_ids == ("obs-1",)
    assert first.audit[0].usable_for == ("classification",)
    assert first.audit[0].relation == "supports"
    reloaded = PacketEntityGraph.model_validate_json(first.graph.model_dump_json())
    assert reloaded.migration_audit[0].provenance_json == first.audit[0].provenance_json


def test_stored_link_observation_rejects_tampered_evidence_payload() -> None:
    records = [_record("invoice.pdf", "doc-invoice"), _record("packing.pdf", "doc-packing")]
    result = migrate_legacy_document_links(
        packet_id="p1",
        records=records,
        links=[
            DocumentLink(
                source_filename="packing.pdf",
                target_filename="invoice.pdf",
                relation="supports",
                evidence=[EvidenceProvenance(field_path="items", observation_ids=["obs-1"])],
            )
        ],
    )
    payload = result.graph.model_dump(mode="json")
    payload["links"][0]["observations"][0]["evidence_payload_json"] = "{}"

    with pytest.raises(ValidationError, match="digest does not match"):
        PacketEntityGraph.model_validate(payload)


def test_duplicate_filename_is_ambiguous_and_never_guessed():
    result = migrate_legacy_document_links(
        packet_id="p1",
        records=[_record("same.pdf", "doc-1"), _record("same.pdf", "doc-2")],
        links=[DocumentLink(source_filename="same.pdf", target_filename="other.pdf", relation="supports")],
    )
    assert result.graph.links == ()
    assert {"ambiguous_filename", "missing_document", "relationship_not_migrated"} <= {
        issue.code for issue in result.issues
    }


def test_missing_stable_id_is_blocking_without_guessing_from_filename():
    result = migrate_legacy_document_links(
        packet_id="p1",
        records=[DocumentRecord(filename="a.pdf"), _record("b.pdf", "p2:doc-b")],
        links=[DocumentLink(source_filename="a.pdf", target_filename="b.pdf", relation="supports")],
    )
    assert result.graph.links == ()
    assert {"missing_stable_id", "relationship_not_migrated"} <= {item.code for item in result.issues}


def test_classification_code_validation_permission_is_preserved_in_projection():
    records = [_record("invoice.pdf", "doc-invoice"), _record("technical.pdf", "doc-technical")]

    def projected(validated: bool):
        result = migrate_legacy_document_links(
            packet_id="p1",
            records=records,
            links=[
                DocumentLink(
                    source_filename="technical.pdf",
                    target_filename="invoice.pdf",
                    relation="supports",
                    usable_for=[DocumentEvidenceUse.CLASSIFICATION],
                    classification_code_validated=validated,
                    evidence=[
                        EvidenceProvenance(
                            source_document="technical.pdf",
                            field_path="code",
                            observation_ids=["obs-code"],
                        )
                    ],
                )
            ],
        )
        return project_entity_graph_links(graph=result.graph, records=records)[0]

    assert DocumentEvidenceUse.CLASSIFICATION in projected(False).usable_for
    assert projected(False).classification_code_validated is False
    assert DocumentEvidenceUse.CLASSIFICATION in projected(True).usable_for
    assert projected(True).classification_code_validated is True
