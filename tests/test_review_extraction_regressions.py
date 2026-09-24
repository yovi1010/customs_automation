"""Cross-boundary regressions found in the September implementation review."""

import json

import pytest

from customs_assistant.batch.mistral_ocr_client import MistralOcrResponse
from customs_assistant.batch.ocr import DocumentExtractor
from customs_assistant.batch.document_intelligence.extraction_editor import DocumentExtractionEditor
from customs_assistant.batch.document_intelligence.models import DocumentType
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent
from customs_assistant.batch.document_intelligence.conflicts import party_identity_relation


def test_actual_mistral_block_shape_preserves_geometry_and_confidence() -> None:
    payload = MistralOcrResponse.model_validate({"pages": [{
        "index": 0, "markdown": "INVOICE INV-1", "dimensions": {"width": 600, "height": 800},
        "blocks": [{"type": "text", "content": "INVOICE INV-1", "top_left_x": 10,
                    "top_left_y": 20, "bottom_right_x": 200, "bottom_right_y": 40,
                    "confidence_scores": {"average_content_confidence_score": 0.97, "minimum_content_confidence_score": 0.94}}],
    }]})
    page = DocumentExtractor.__new__(DocumentExtractor)._page_layout_from_mistral_page(
        payload.pages[0], page_number=1, source_provider="mistral"
    )
    block = page.blocks[0]
    assert block.bbox is not None
    assert block.bbox.x0 == 10
    assert block.confidence_available
    assert block.confidence == 0.97
    assert page.confidence == 0.97
    assert "provider_confidence_missing" not in page.extraction_warnings


@pytest.mark.parametrize("chunks", [["cover", "COMPOSITION: polypropylene"], ["COMPOSITION: polypropylene", "cover"]])
@pytest.mark.asyncio
async def test_chunk_absence_does_not_remove_supported_later_fact(chunks) -> None:
    class Provider:
        async def generate(self, prompt, **kwargs):
            present = "COMPOSITION: polypropylene" in prompt
            return json.dumps({"classification": {"document_type": "unknown", "verdict": "unknown"},
                "fields": [{"key": "goods.material_family", "verdict": "replace" if present else "absent",
                            "value": "polypropylene" if present else None,
                            "source_excerpt": "composition: polypropylene" if present else ""}]})

    result = await DocumentExtractionEditor(Provider()).generate(
        ocr_text="", filename="technical.pdf", schema=get_review_schema(DocumentType.UNKNOWN),
        draft={}, deterministic_type=DocumentType.UNKNOWN, type_locked=True, evidence_chunks=chunks,
    )
    assert result is not None
    assert result.fields[0].value == "polypropylene"
    assert not result.unresolved_field_conflicts


@pytest.mark.parametrize("key,excerpt", [
    ("invoice.total_amount", "TOTAL USD 100.00"),
    ("incoterm.code", "CIF VARNA, BULGARIA"),
    ("invoice.invoice_date", "Date: 23.09.2026"),
    ("party.buyer", "Buyer\nAcme Ltd"),
])
def test_ordinary_invoice_labels_are_supported(key, excerpt) -> None:
    assert DocumentObjectExtractionAgent._candidate_field_role_supported(key, excerpt)


def test_equal_party_name_does_not_hide_different_countries() -> None:
    assert party_identity_relation(
        {"name": "Acme Trading Ltd", "country": "DE"},
        {"name": "Acme Trading Ltd", "country": "TR"},
    ).value == "conflict"


@pytest.mark.asyncio
async def test_chunk_confirm_and_identical_replacement_are_not_a_conflict():
    class Provider:
        calls = 0
        async def generate(self, prompt, **kwargs):
            self.calls += 1
            return json.dumps({"classification": {"document_type": "unknown", "verdict": "unknown"},
                "fields": [{"key": "goods.material_family", "verdict": "confirm" if self.calls == 1 else "replace",
                            "value": None if self.calls == 1 else "polypropylene"}]})
    result = await DocumentExtractionEditor(Provider()).generate(
        ocr_text="", filename="technical.pdf", schema=get_review_schema(DocumentType.UNKNOWN),
        draft={"goods.material_family": "polypropylene"}, deterministic_type=DocumentType.UNKNOWN,
        type_locked=True, evidence_chunks=["composition", "composition again"])
    assert not result.unresolved_field_conflicts
    assert len(result.fields) == 1
