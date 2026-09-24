"""Synthetic regressions for packet identity across enrichment and selection."""

import pytest

from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord, DocumentRole, DocumentType
from customs_assistant.batch.document_intelligence.primary_pinning import pin_user_primary_records
from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DocumentType.INSPECTION_CERTIFICATE, DocumentType.COMMERCIAL_INVOICE])
async def test_enrichment_schema_belongs_to_target_not_first_packet_document(kind):
    target = DocumentRecord(filename="target.pdf", document_type=kind, reviewer_confirmed=True)
    bundle = DocumentBundle(documents=[
        DocumentRecord(filename="first.pdf", document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE), target,
    ])
    result = await DocumentObjectExtractionAgent(enabled=False).enrich_bundle(
        ocr_text="Synthetic document", base_bundle=bundle, filename="target.pdf",
    )
    assert result.extraction_run_traces[-1].schema_document_type == kind
    assert result.documents[1].document_type == kind
    assert result.documents[0].document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE


def test_selecting_one_invoice_does_not_reclassify_another_as_a_service():
    records = [DocumentRecord(filename=name, document_type=DocumentType.COMMERCIAL_INVOICE,
                              role=DocumentRole.PRIMARY_GOODS_INVOICE) for name in ["current.pdf", "upstream.pdf"]]
    selected = pin_user_primary_records(records, user_primary_filename="current.pdf")
    assert selected is records[0]
    assert records[1].document_type == DocumentType.COMMERCIAL_INVOICE
    assert records[1].role == DocumentRole.SUPPORTING_VALUATION


def test_matching_producer_exporters_do_not_establish_contractual_seller():
    from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix
    from customs_assistant.batch.document_intelligence.models import DeclarationFactCategory
    from tests.test_packet_comparison_matrix import _fact

    bundle = DocumentBundle(documents=[DocumentRecord(filename="packing.pdf", document_type=DocumentType.PACKING_LIST)])
    bundle.declaration_facts.parties.exporter = _fact("party.exporter", DeclarationFactCategory.PARTY, "Synthetic Producer Ltd", "packing.pdf")
    field = next(f for f in build_packet_comparison_matrix(bundle).fields if f.field_key == "party.seller")
    assert field.comparison_basis == "missing"
    assert field.action == "enter_value"
    assert not field.requires_question
    assert not field.agreed_value
