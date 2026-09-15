"""Mixed PDFs must retain logical document boundaries during enrichment."""

import pytest

from app import main as app_main
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle, DocumentRecord, DocumentRole, DocumentType,
)
from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent


@pytest.mark.asyncio
async def test_finalization_scopes_schema_and_recovery_to_logical_pages(monkeypatch):
    calls = []
    layouts = []

    class Agent(DocumentObjectExtractionAgent):
        async def enrich_bundle(self, **kwargs):
            calls.append(("schema", kwargs["filename"], kwargs["ocr_text"], kwargs["document_type_override"]))
            layouts.append(kwargs["layout_artifact"])
            return kwargs["base_bundle"]

        async def recover_technical_facts(self, **kwargs):
            calls.append(("recovery", kwargs["filename"], kwargs["cached_text"], None))
            return kwargs["bundle"]

    monkeypatch.setattr(app_main, "DocumentObjectExtractionAgent", lambda: Agent(enabled=False))
    monkeypatch.setattr(app_main, "_publish_scan_fact_preview", lambda *_: None)
    file_id = 889912
    records = [DocumentRecord(
        document_id=f"segment-{page}", source_file_id=file_id,
        filename=f"mixed.pdf#pages={page}", parent_filename="mixed.pdf",
        document_type=kind, reviewer_confirmed=True,
        role=DocumentRole.PRIMARY_GOODS_INVOICE if page == 1 else DocumentRole.IGNORE,
        page_range=[page],
    ) for page, kind, text in [
        (1, DocumentType.COMMERCIAL_INVOICE, "INVOICE Current goods"),
        (2, DocumentType.OTHER, "Email about a prior shipment"),
    ]]
    monkeypatch.setitem(app_main._ocr_page_text_cache, file_id, ["INVOICE Current goods", "Email about a prior shipment"])
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageLayout
    monkeypatch.setitem(app_main._ocr_layout_artifact_cache, file_id, OcrLayoutArtifact(
        normalized_text="INVOICE Current goods\nEmail about a prior shipment",
        pages=[OcrPageLayout(page_number=1), OcrPageLayout(page_number=2)],
    ))
    bundle = DocumentBundle(documents=records, primary_goods_document=records[0].filename,
                            primary_goods_document_id=records[0].document_id)
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id="synthetic-segments", session_id="synthetic", files=({"id": file_id, "filename": "mixed.pdf", "is_primary": True},),
        form={}, ocr_text="INVOICE Current goods\nEmail about a prior shipment", origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(), language="en", packet_input_hash="synthetic",
    )
    await app_main._enrich_finalized_shipment_bundle(request, active_file_id=file_id, shipment_bundle=bundle)
    assert [(c[0], c[1], c[2]) for c in calls] == [
        (stage, record.filename, app_main._ocr_page_text_cache[file_id][record.page_range[0] - 1])
        for stage in ("schema", "recovery") for record in records
    ]
    assert calls[1][3] == DocumentType.OTHER
    assert [[page.page_number for page in layout.pages] if layout else [] for layout in layouts] == [[1], [2]]


def test_metadata_refresh_preserves_reviewed_supporting_invoice_role():
    record = DocumentRecord(filename="upstream.pdf", document_type=DocumentType.COMMERCIAL_INVOICE,
                            role=DocumentRole.SUPPORTING_VALUATION, reviewer_confirmed=True)
    bundle = DocumentBundle(documents=[record])
    DocumentObjectExtractionAgent(enabled=False)._apply_classification_metadata(
        bundle, filename=record.filename, document_type=record.document_type,
    )
    assert record.role == DocumentRole.SUPPORTING_VALUATION


def test_same_filename_uploads_never_share_extraction_pages(monkeypatch):
    records = [DocumentRecord(
        document_id=f'file-{file_id}', source_file_id=file_id,
        filename=f'upload.pdf#pages={file_id}', parent_filename='upload.pdf',
        document_type=DocumentType.PACKING_LIST, page_range=[file_id],
    ) for file_id in (1, 2)]
    monkeypatch.setitem(app_main._ocr_page_text_cache, 1, ['FIRST', 'FIRST CONTINUED'])
    targets = app_main._logical_extraction_targets(
        DocumentBundle(documents=records), file_id=1, filename='upload.pdf', text='FIRST',
    )
    assert [(record.document_id, text) for record, text in targets] == [('file-1', 'FIRST')]


def test_filename_fallback_cannot_target_another_identified_upload():
    record = DocumentRecord(source_file_id=2, filename='upload.pdf', document_type=DocumentType.PACKING_LIST)
    targets = app_main._logical_extraction_targets(
        DocumentBundle(documents=[record]), file_id=1, filename='upload.pdf', text='FIRST',
    )
    assert targets == []


def test_legacy_filename_fallback_is_retained_without_conflicting_uploads():
    record = DocumentRecord(filename='upload.pdf', document_type=DocumentType.PACKING_LIST)
    assert app_main._logical_extraction_targets(
        DocumentBundle(documents=[record]), file_id=1, filename='upload.pdf', text='FIRST',
    ) == [(record, 'FIRST')]
