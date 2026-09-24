"""Mixed PDFs and same-source OCR retries preserve their evidence bindings."""
import json

from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.ocr_quality import OcrIntakePlan, OcrLayoutArtifact, OcrPageLayout, OcrPageResult


def test_mixed_pdf_artifact_covers_native_and_ocr_pages():
    result = DocumentExtractor()._combine_preview_page_results([
        OcrPageResult(page_number=1, source="mistral_ocr", text="Scanned invoice"),
        OcrPageResult(page_number=2, source="embedded_text", text="Native terms")],
        layout_artifacts=[OcrLayoutArtifact(provider="mistral", pages=[OcrPageLayout(page_number=1)])],
        source_content=b"synthetic-pdf", plan=OcrIntakePlan(file_type="pdf"), attempts=1)
    assert [page.page_number for page in result.layout_artifact.pages] == [1, 2]
    assert result.layout_artifact.pages[1].blocks[0].text == "Native terms"
    assert result.layout_artifact.pages[1].blocks[0].bbox is None


def test_same_source_retry_creates_new_draft_and_keeps_prior_revision(tmp_path, monkeypatch):
    import app.main as app
    from tests.test_batch_ocr_draft_autosave_conflicts import _configure_bound_file
    from customs_assistant.batch.ocr_artifacts import canonicalize_layout_artifact
    row, repository, store = _configure_bound_file(tmp_path, monkeypatch, owner_id="owner")
    fields = {"field_document_type": "commercial_invoice", "field_invoice_number": "SYN-1"}
    old = app._persist_bound_review_draft(session_id="owner", row=row, fields=fields)
    repository.update_for_owner("owner", row["id"], {"ocr_review_draft_ref_json": old.model_dump_json()})
    reference = json.loads(row["ocr_artifact_ref_json"])
    artifact = app._ocr_layout_artifact_store.load(reference["artifact_id"])
    new_artifact = canonicalize_layout_artifact(artifact.model_copy(update={"normalized_text": "Improved synthetic OCR"}),
        source_content=row["content"], run_id="retry", provider_config_version=app._ocr_provider_config_version())
    new_ref = app._ocr_layout_artifact_store.save(new_artifact)
    repository.update_for_owner("owner", row["id"], {"ocr_artifact_ref_json": new_ref.model_dump_json()})
    row = repository.get_for_owner("owner", row["id"])
    new = app._persist_bound_review_draft(session_id="owner", row=row, fields=fields)
    assert new.draft_id != old.draft_id
    assert store.load(new.draft_id).prior_draft_id == old.draft_id
    assert store.load(old.draft_id).base_artifact_id == old.base_artifact_id
