"""Technical evidence must follow reviewed stable links, never shared basenames."""

import pytest

from customs_assistant.batch.declaration_classification import ClassificationEvidenceDossier, add_linked_packet_evidence
from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, GraphEntity, PacketEntityGraph
from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentLink, DocumentRecord
from customs_assistant.batch.document_intelligence.technical_recovery import recovery_disposition
from customs_assistant.core.models import EvidenceFact


def linked_bundle(*, decision="approved", scope="item", use="classification", shipment="primary_current_shipment"):
    """Build a synthetic invoice and two independent specification segments."""
    records = [
        DocumentRecord(document_id="invoice", filename="packet.pdf#pages=1", document_type="commercial_invoice"),
        DocumentRecord(
            document_id="spec",
            filename="packet.pdf#pages=2",
            document_type="technical_sheet",
            usable_for=["classification"],
            facts=[EvidenceFact(key="goods.product_form", value="granules")],
        ),
        DocumentRecord(
            document_id="unrelated",
            filename="packet.pdf#pages=3",
            document_type="technical_sheet",
            usable_for=["classification"],
            facts=[EvidenceFact(key="goods.product_form", value="liquid")],
        ),
    ]
    return DocumentBundle(
        documents=records,
        primary_goods_document=records[0].filename,
        primary_goods_document_id="invoice",
        entity_graph=PacketEntityGraph(
            entities=tuple(GraphEntity(entity_id=record.document_id, entity_type="document") for record in records),
            links=(
                EntityGraphLink(
                    link_id="reviewed-link",
                    source_entity_id="spec",
                    target_entity_id="invoice",
                    link_type="product",
                    scope=scope,
                    confidence=1,
                    decision=decision,
                    reviewer_command_id="review-link" if decision == "approved" else None,
                    usable_for=(use,),
                    shipment_linkage=shipment,
                ),
            ),
        ),
        document_links=[
            DocumentLink(
                source_filename=records[1].filename,
                target_filename=records[0].filename,
                relation="product",
                scope="item",
                usable_for=["classification"],
            )
        ],
    )


def test_stable_link_does_not_promote_neighboring_segment():
    bundle = linked_bundle()
    dossier = ClassificationEvidenceDossier(line_id="one", product_description="Synthetic granules")
    add_linked_packet_evidence(dossier, bundle, source_document=bundle.primary_goods_document, single_product=True)
    assert [(fact.source_document, fact.value) for fact in dossier.facts] == [("packet.pdf#pages=2", "granules")]
    assert recovery_disposition(bundle, bundle.documents[1], "readable") == "included"
    assert recovery_disposition(bundle, bundle.documents[2], "readable") == "product_lot_linkage_failure"


@pytest.mark.parametrize(
    "change",
    [
        {"decision": "candidate"},
        {"decision": "rejected"},
        {"scope": "shipment"},
        {"use": "review_only"},
        {"shipment": "upstream_reference_only"},
    ],
)
def test_unapproved_or_wrong_scope_link_cannot_promote_facts(change):
    bundle = linked_bundle(**change)
    dossier = ClassificationEvidenceDossier(line_id="one", product_description="Synthetic granules")
    add_linked_packet_evidence(dossier, bundle, source_document=bundle.primary_goods_document, single_product=True)
    assert not dossier.facts
    assert recovery_disposition(bundle, bundle.documents[1], "readable") == "product_lot_linkage_failure"


def test_ambiguous_filename_cannot_select_invoice_authority():
    bundle = linked_bundle()
    bundle.documents[2].filename = bundle.primary_goods_document
    dossier = ClassificationEvidenceDossier(line_id="one", product_description="Synthetic granules")
    add_linked_packet_evidence(dossier, bundle, source_document=bundle.primary_goods_document, single_product=True)
    assert not dossier.facts


def test_evidence_free_legacy_link_does_not_authorize_recovery():
    bundle = linked_bundle()
    bundle.entity_graph = PacketEntityGraph()
    assert recovery_disposition(bundle, bundle.documents[1], "readable") == "product_lot_linkage_failure"


def test_explicit_stable_id_disambiguates_same_filename():
    bundle = linked_bundle()
    bundle.documents[2].filename = bundle.primary_goods_document
    dossier = ClassificationEvidenceDossier(line_id="one", product_description="Synthetic granules")
    add_linked_packet_evidence(
        dossier,
        bundle,
        source_document=bundle.primary_goods_document,
        source_document_id="invoice",
        single_product=True,
    )
    assert [fact.value for fact in dossier.facts] == ["granules"]


def test_link_to_a_different_invoice_cannot_authorize_recovery():
    bundle = linked_bundle()
    bundle.entity_graph = bundle.entity_graph.model_copy(
        update={"links": (bundle.entity_graph.links[0].model_copy(update={"target_entity_id": "unrelated"}),)}
    )
    assert recovery_disposition(bundle, bundle.documents[1], "readable") == "product_lot_linkage_failure"


@pytest.mark.parametrize(
    "document_id,segment_id,expected",
    [
        ("", "unrelated", "extraction_failure"),
        ("spec", "unrelated", "extraction_failure"),
        ("", "spec", "included"),
        ("spec", "spec", "included"),
        ("", "", "included"),
    ],
)
def test_technical_rows_honor_all_explicit_source_ids(document_id, segment_id, expected):
    from customs_assistant.batch.document_intelligence.models import EvidenceProvenance, TechnicalAnalysisRow

    bundle = linked_bundle()
    spec = bundle.documents[1]
    spec.facts = []
    bundle.declaration_facts.technical_analysis_rows = [
        TechnicalAnalysisRow(
            analyte="Density",
            result="0.95",
            source_provenance=[
                EvidenceProvenance(
                    source_document=spec.filename,
                    source_document_id=document_id,
                    source_segment_id=segment_id,
                )
            ],
        )
    ]
    assert recovery_disposition(bundle, spec, "readable") == expected
