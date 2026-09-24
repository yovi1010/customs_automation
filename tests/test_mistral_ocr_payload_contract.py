from __future__ import annotations

import json
from pathlib import Path

import pytest

from customs_assistant.batch.ocr import DocumentExtractor


FIXTURE = Path(__file__).parent / "fixtures" / "mistral_ocr_response_sanitized.json"


@pytest.mark.parametrize("block_key,cell_key", [("text", "content"), ("content", "text")])
def test_typed_response_preserves_text_aliases(block_key: str, cell_key: str) -> None:
    """Nullable provider aliases must not hide the populated text field."""
    from customs_assistant.batch.mistral_ocr_client import MistralOcrResponse

    response = MistralOcrResponse.model_validate({"pages": [{
        "markdown": "Synthetic goods 25 kg",
        "blocks": [{block_key: "Synthetic goods 25 kg"}],
        "tables": [{"id": "table-1", "cells": [{
            "row_index": 0, "column_index": 0, cell_key: "25 kg",
        }]}],
    }]})
    page = DocumentExtractor()._page_layout_from_mistral_page(
        response.pages[0], page_number=1, source_provider="mistral",
    )

    assert page.blocks[0].text == "Synthetic goods 25 kg"
    assert page.tables[0].cells[0].text == "25 kg"


def test_actual_mistral_shape_preserves_blocks_geometry_usage_and_table_html() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    extractor = DocumentExtractor()

    page = extractor._page_layout_from_mistral_page(
        payload["pages"][0], page_number=1, source_provider="mistral"
    )
    table = extractor._layout_table_from_mistral_table(
        payload["pages"][0]["tables"][0], page_number=1
    )

    assert page.page_number == 1
    assert page.provider_metadata["provider_page_index"] == 0
    assert (page.width, page.height) == (1240, 1754)
    assert len(page.blocks) == 17
    assert all(block.bbox is not None for block in page.blocks)
    assert page.blocks[0].text == "COMMERCIAL INVOICE"
    assert page.blocks[0].bbox is not None
    assert page.blocks[0].bbox.x1 == 640
    assert page.blocks[0].confidence_available is True
    assert page.blocks[1].confidence == 0
    assert page.blocks[1].confidence_available is False
    assert page.confidence == 0
    assert page.extraction_warnings == ["provider_confidence_missing"]
    assert page.provider_metadata["header"] == "NORTHSTAR EXPORTS"
    assert page.provider_metadata["footer"] == "Page 1 of 1"
    assert table.html_content.startswith("<table>")
    assert table.confidence_available is False
    assert any(cell.row_span == 2 for cell in table.cells)
    assert any(cell.column_span == 2 for cell in table.cells)
    assert all(cell.bbox is None for cell in table.cells)
    assert all(cell.confidence_available is False for cell in table.cells)


def test_measured_zero_block_confidence_is_not_dropped_from_page_aggregate() -> None:
    page = DocumentExtractor()._page_layout_from_mistral_page(
        {
            "index": 0,
            "markdown": "Low confidence plus high confidence",
            "dimensions": {"width": 1000, "height": 1400},
            "blocks": [
                {
                    "type": "text",
                    "content": "uncertain",
                    "confidence": 0.0,
                    "bbox": {
                        "top_left_x": 1,
                        "top_left_y": 2,
                        "bottom_right_x": 3,
                        "bottom_right_y": 4,
                    },
                },
                {
                    "type": "text",
                    "content": "clear",
                    "confidence": 0.98,
                    "bbox": {
                        "top_left_x": 5,
                        "top_left_y": 6,
                        "bottom_right_x": 7,
                        "bottom_right_y": 8,
                    },
                },
            ],
        },
        page_number=1,
        source_provider="mistral",
    )

    assert page.blocks[0].confidence == 0.0
    assert page.blocks[0].confidence_available is True
    assert page.confidence == 0.0
    assert "provider_confidence_missing" not in page.extraction_warnings


def test_mistral_http_request_profile_is_explicit() -> None:
    from customs_assistant.batch.mistral_ocr_client import MistralOcrRequest

    request = MistralOcrRequest(document={"type": "document_url", "document_url": "data:application/pdf;base64,AA=="})
    assert request.model == "mistral-ocr-latest"
    assert request.table_format == "html"
    assert request.include_blocks is True
    assert request.confidence_scores_granularity == "block"
    assert request.include_image_base64 is False
    assert request.extract_header is True
    assert request.extract_footer is True


@pytest.mark.asyncio
async def test_mistral_client_surfaces_transient_http_errors_and_malformed_json() -> None:
    import httpx

    from customs_assistant.batch.mistral_ocr_client import MistralOcrClient, MistralOcrPayloadError

    def rate_limited(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "busy"})

    transport = httpx.MockTransport(rate_limited)
    client = MistralOcrClient("test-key", transport=transport)
    document = {"type": "document_url", "document_url": "data:application/pdf;base64,AA=="}
    with pytest.raises(httpx.HTTPStatusError):
        await client.process(document=document)
    await client.aclose()

    malformed = MistralOcrClient(
        "test-key", transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"not-json"))
    )
    with pytest.raises(MistralOcrPayloadError):
        await malformed.process(document=document)
    await malformed.aclose()

    timed_out = MistralOcrClient(
        "test-key",
        transport=httpx.MockTransport(
            lambda _request: (_ for _ in ()).throw(httpx.ReadTimeout("timed out"))
        ),
    )
    with pytest.raises(httpx.ReadTimeout):
        await timed_out.process(document=document)
    await timed_out.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page",
    [
        {"markdown": "valid OCR text", "blocks": "not-a-list", "tables": "not-a-list"},
        {"markdown": "valid OCR text", "blocks": ["not-a-block"]},
        {"markdown": "valid OCR text", "tables": [{"content": 42}]},
    ],
)
async def test_mistral_client_rejects_wrong_nested_json_shapes(page: dict[str, object]) -> None:
    """Valid JSON with malformed page structures must not silently lose layout."""

    import httpx

    from customs_assistant.batch.mistral_ocr_client import MistralOcrClient, MistralOcrPayloadError

    client = MistralOcrClient(
        "test-key",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"model": "mistral-ocr-latest", "pages": [page]},
            )
        ),
    )
    document = {"type": "document_url", "document_url": "data:application/pdf;base64,AA=="}
    try:
        with pytest.raises(MistralOcrPayloadError):
            await client.process(document=document)
    finally:
        await client.aclose()
