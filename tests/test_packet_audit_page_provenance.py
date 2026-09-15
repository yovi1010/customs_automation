"""Page and OCR provenance must survive an unchanged review submission."""

from app.pages.batch.fasthtml_routes import normalize_ocr_review_text
from customs_assistant.batch.document_intelligence.segments import _segment_filename


def test_segment_reference_is_not_nested_on_rebuild():
    assert _segment_filename("packet.pdf#pages=1", [1]) == "packet.pdf#pages=1"


def test_unchanged_normalized_review_preserves_page_cache(monkeypatch):
    import app.main as batch_app

    pages = ["# INVOICE\n\nItem    Quantity\nWidget   10", "# CREDIT NOTE\nPrevious invoice credit 20 EUR"]
    text = "\n\n".join(pages)
    monkeypatch.setitem(batch_app._ocr_page_text_cache, 91001, pages)
    monkeypatch.setitem(batch_app._ocr_cache, 91001, text)
    batch_app._persist_review_override_page_cache(91001, normalize_ocr_review_text(text))
    assert batch_app._ocr_page_text_cache[91001] == pages
    assert 91001 not in batch_app._ocr_page_result_cache


def test_semantically_unchanged_review_is_not_a_page_override():
    import app.main as batch_app

    assert not batch_app._active_text_overrides_page_cache(
        file_id=1, active_file_id=1, normalized_text="First page\nSecond page",
        page_texts=["First page", "Second page"], page_results=[],
    )


def test_independent_certificates_do_not_merge_by_document_family():
    from customs_assistant.batch.document_intelligence import DocumentType, DocumentRole, DocumentTriageGroup
    from customs_assistant.batch.document_intelligence.segments import _split_groups_at_authority_boundaries

    pages = [f"MOVEMENT CERTIFICATE\nA.TR. Nr. A {100000 + index}\nExporter: Synthetic" for index in range(10)]
    group = DocumentTriageGroup(document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                                role=DocumentRole.SUPPORTING_ORIGIN, page_range=list(range(1, 11)))
    groups = _split_groups_at_authority_boundaries([group], pages)
    assert [item.page_range for item in groups] == [[index] for index in range(1, 11)]


def test_certificate_continuation_without_new_identity_stays_attached():
    from customs_assistant.batch.document_intelligence import DocumentType, DocumentRole, DocumentTriageGroup
    from customs_assistant.batch.document_intelligence.segments import _split_groups_at_authority_boundaries

    pages = ["CERTIFICATE OF ORIGIN\nCertificate No: A123", "Continuation: additional goods", "CERTIFICATE OF ORIGIN\nCertificate No: A124"]
    group = DocumentTriageGroup(document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                                role=DocumentRole.SUPPORTING_ORIGIN, page_range=[1, 2, 3])
    assert [g.page_range for g in _split_groups_at_authority_boundaries([group], pages)] == [[1, 2], [3]]


def test_persisted_artifact_cache_restores_pages_and_quality(monkeypatch):
    import app.main as batch_app
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageLayout, OcrLayoutBlock

    artifact = OcrLayoutArtifact(source="embedded_text", provider="pypdf", normalized_text="INVOICE\fEMAIL", pages=[
        OcrPageLayout(page_number=1, source_provider="pypdf", confidence=.9, blocks=[OcrLayoutBlock(text="INVOICE")]),
        OcrPageLayout(page_number=2, source_provider="pypdf", confidence=.6, blocks=[OcrLayoutBlock(text="EMAIL")]),
    ])
    entry = batch_app._OcrPreviewCacheEntry(text=artifact.normalized_text, layout_artifact=artifact)
    batch_app._rehydrate_ocr_preview_cache(91007, entry, "synthetic")
    assert batch_app._ocr_page_text_cache[91007] == ["INVOICE", "EMAIL"]
    pages = batch_app._ocr_page_result_cache[91007]
    assert [p.quality_score for p in pages] == [.9, .6]
    assert all(p.source == "embedded_text" for p in pages)


def test_truncated_persisted_pdf_artifact_is_not_reused(monkeypatch):
    from io import BytesIO
    from pypdf import PdfWriter
    import app.main as batch_app
    from customs_assistant.batch.ocr_quality import OcrLayoutArtifact, OcrPageLayout

    writer = PdfWriter()
    writer.add_blank_page(width=300, height=400)
    writer.add_blank_page(width=300, height=400)
    buffer = BytesIO()
    writer.write(buffer)
    artifact = OcrLayoutArtifact(normalized_text="Only first page", pages=[OcrPageLayout(page_number=1)])
    monkeypatch.setattr(batch_app._ocr_layout_artifact_store, "find_by_source_sha256", lambda *a, **k: artifact)
    assert batch_app._load_persisted_ocr_artifact({"filename": "two.pdf", "content": buffer.getvalue()}) is None
