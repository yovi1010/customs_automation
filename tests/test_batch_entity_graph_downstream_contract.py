from datetime import UTC, datetime

import pytest

from customs_assistant.batch.decision_pipeline import (
    _approved_entity_graph_for_snapshot,
    _validate_entity_graph_scope,
)
from customs_assistant.batch.declaration_lines import _entity_links_by_source
from customs_assistant.batch.document_intelligence.entity_graph import LinkDecision
from customs_assistant.batch.document_intelligence.legacy_link_migration import (
    LegacyLinkProjectionBlocked,
    migrate_legacy_document_links,
    project_bundle_links_for_legacy_normalizer,
)
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentRecord,
)
from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationEngine,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.models import EvidenceProvenance


def _bundle(invoice_name: str, support_name: str) -> DocumentBundle:
    records = [
        DocumentRecord(document_id="doc-invoice", filename=invoice_name),
        DocumentRecord(document_id="doc-origin", filename=support_name),
    ]
    migrated = migrate_legacy_document_links(
        packet_id="packet-1",
        tenant_id="tenant-1",
        records=records,
        links=[
            DocumentLink(
                source_filename=support_name,
                target_filename=invoice_name,
                relation="supports_origin",
                usable_for=[DocumentEvidenceUse.ORIGIN],
                evidence=[
                    EvidenceProvenance(
                        source_document=support_name,
                        field_path="origin",
                        observation_ids=["obs-origin"],
                    )
                ],
            )
        ],
    )
    return DocumentBundle(
        bundle_id="packet-1",
        documents=records,
        entity_graph=migrated.graph,
        primary_goods_document=invoice_name,
        primary_goods_document_id="doc-invoice",
    )


def test_filename_rename_does_not_change_relationship_identity() -> None:
    first = _bundle("invoice.pdf", "origin.pdf")
    renamed = _bundle("renamed-invoice.pdf", "renamed-origin.pdf")

    assert first.entity_graph.entities == renamed.entity_graph.entities
    assert first.entity_graph.links == renamed.entity_graph.links
    assert first.linked_supporting_documents(DocumentEvidenceUse.ORIGIN) == ["origin.pdf"]
    assert renamed.linked_supporting_documents(DocumentEvidenceUse.ORIGIN) == ["renamed-origin.pdf"]
    first_live_links = _entity_links_by_source(first.entity_graph, first.documents)
    renamed_live_links = _entity_links_by_source(renamed.entity_graph, renamed.documents)
    assert first_live_links["doc-origin"].usable_for == renamed_live_links["doc-origin"].usable_for
    assert first_live_links["doc-origin"].applicability == renamed_live_links["doc-origin"].applicability
    # A persisted fact keeps this stable key even if the reviewer-visible filename changes.
    assert renamed_live_links["doc-origin"].applicability == first_live_links["doc-origin"].applicability


def test_graph_preserves_multiple_approved_relationships() -> None:
    bundle = _bundle("invoice.pdf", "origin.pdf")
    link = bundle.entity_graph.links[0]
    second = link.model_copy(
        update={
            "link_id": "second-link",
            "source_entity_id": "doc-origin-2",
            "observations": tuple(
                item.model_copy(update={"source_entity_id": "doc-origin-2"}) for item in link.observations
            ),
        }
    )
    graph = bundle.entity_graph.model_copy(
        update={
            "entities": (
                *bundle.entity_graph.entities,
                bundle.entity_graph.entities[1].model_copy(
                    update={"entity_id": "doc-origin-2", "source_document_id": "doc-origin-2"}
                ),
            ),
            "links": (link, second),
        }
    )
    assert all(item.decision is LinkDecision.APPROVED for item in graph.links)
    assert {item.source_entity_id for item in graph.links} == {"doc-origin", "doc-origin-2"}


def test_downstream_graph_excludes_candidate_links_from_approved_snapshot() -> None:
    bundle = _bundle("invoice.pdf", "origin.pdf")
    approved = bundle.entity_graph.links[0]
    candidate = approved.model_copy(
        update={
            "link_id": "candidate-link",
            "decision": LinkDecision.CANDIDATE,
            "reviewer_command_id": None,
            "reviewer_command_ids": (),
        }
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-1",
        packet_id="packet-1",
        owner_id="tenant-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        reviewed_entities=bundle.entity_graph.entities,
        reviewed_links=(approved, candidate),
        actor_id="reviewer",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )

    projected = _approved_entity_graph_for_snapshot(bundle.entity_graph, snapshot)

    assert [link.link_id for link in projected.links] == [approved.link_id]
    assert projected.entities == bundle.entity_graph.entities


def test_graph_scope_is_packet_and_tenant_bound() -> None:
    bundle = _bundle("invoice.pdf", "origin.pdf")
    assert bundle.entity_graph.packet_id == bundle.bundle_id
    assert bundle.entity_graph.tenant_id == "tenant-1"


def test_duplicate_display_filename_cannot_authorize_legacy_normalizer() -> None:
    bundle = _bundle("invoice.pdf", "same.pdf")
    bundle.documents.append(DocumentRecord(document_id="doc-origin-duplicate", filename="same.pdf"))

    with pytest.raises(LegacyLinkProjectionBlocked) as raised:
        project_bundle_links_for_legacy_normalizer(bundle)

    assert raised.value.issues[0].code == "ambiguous_filename"
    assert raised.value.issues[0].reviewer_action
    assert bundle.entity_graph.links


def test_cross_tenant_graph_is_rejected_by_decision_boundary() -> None:
    bundle = _bundle("invoice.pdf", "origin.pdf")

    with pytest.raises(PermissionError, match="tenant scope"):
        _validate_entity_graph_scope(
            BatchJob(job_id="packet-1", owner_id="other-owner", tenant_id="other-tenant"),
            bundle,
        )


def test_historical_link_migration_issue_is_a_reviewable_workflow_state() -> None:
    records = [
        DocumentRecord(document_id="doc-1", filename="same.pdf"),
        DocumentRecord(document_id="doc-2", filename="same.pdf"),
    ]
    migration = migrate_legacy_document_links(
        packet_id="packet-1",
        records=records,
        links=[DocumentLink(source_filename="same.pdf", target_filename="same.pdf", relation="supports")],
    )
    bundle = DocumentBundle(bundle_id="packet-1", documents=records, entity_graph=migration.graph)

    report = DocumentValidationEngine().validate(bundle)

    assert report.status is not DocumentValidationStatus.PASS
    surfaced = {issue.issue_id: issue for issue in report.issues}
    for issue in migration.issues:
        assert surfaced[issue.issue_id].suggested_action


def test_serialized_legacy_bundle_is_migrated_and_persisted_before_validation() -> None:
    payload = DocumentBundle(
        bundle_id="packet-legacy",
        documents=[
            DocumentRecord(document_id="doc-invoice", filename="invoice.pdf"),
            DocumentRecord(document_id="doc-origin", filename="origin.pdf"),
        ],
        document_links=[
            DocumentLink(
                source_filename="origin.pdf",
                target_filename="invoice.pdf",
                relation="supports_origin",
                evidence=[EvidenceProvenance(field_path="origin", observation_ids=["obs-origin"])],
            )
        ],
    ).model_dump_json()
    loaded = DocumentBundle.model_validate_json(payload)
    assert loaded.entity_graph.links == ()

    DocumentValidationEngine().validate(loaded)

    assert loaded.entity_graph.links[0].source_entity_id == "doc-origin"
    reloaded = DocumentBundle.model_validate_json(loaded.model_dump_json())
    assert reloaded.entity_graph.links == loaded.entity_graph.links
    assert reloaded.entity_graph.migration_audit
