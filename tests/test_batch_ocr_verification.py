import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.config import get_settings


@pytest.fixture
def mock_llm_provider():
    mock = MagicMock()
    mock.generate = AsyncMock(return_value=json.dumps({
        "invoice_date": "01-01-2023",
        "items": [{"description": "Item 1", "value": 100, "currency": "EUR"}]
    }))
    mock.generate_with_image = AsyncMock(return_value=json.dumps({
        "invoice_date": "01-01-2023",
        "items": [{"description": "Item 1", "value": 100, "currency": "EUR"}]
    }))
    return mock

@pytest.mark.asyncio
async def test_extract_items_ocr_verified_skips_extraction(mock_llm_provider):
    """Verify that when ocr_verified is True, it skips extraction and uses additional_context as content."""
    processor = BatchProcessor()

    invoice = UploadedInvoice(
        filename="test.pdf",
        file_type="pdf",
        raw_content=b"pdf content",
        additional_context="VERIFIED OCR TEXT",
        ocr_verified=True
    )

    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=mock_llm_provider), \
         patch("customs_assistant.batch.ocr.get_valuation_config"):

        items, invoice_date = await processor.extractor.extract_items(invoice)

        assert len(items) == 1
        assert items[0]["description"] == "Item 1"

        # Verify provider.generate was called with the VERIFIED OCR TEXT
        mock_llm_provider.generate.assert_called_once()
        args, kwargs = mock_llm_provider.generate.call_args
        prompt_sent = args[0]
        assert "VERIFIED OCR TEXT" in prompt_sent
        assert "Invoice Content:" in prompt_sent
        # It should NOT be injected as "Additional context from user" in this path
        assert "Additional context from user:" not in prompt_sent

@pytest.mark.asyncio
async def test_extract_items_not_ocr_verified_injects_context(mock_llm_provider):
    """Verify that when ocr_verified is False, it performs extraction and injects additional_context."""
    processor = BatchProcessor()

    invoice = UploadedInvoice(
        filename="test.pdf",
        file_type="pdf",
        raw_content=b"pdf content",
        additional_context="USER INSTRUCTIONS",
        ocr_verified=False
    )

    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=mock_llm_provider), \
         patch("customs_assistant.batch.ocr.get_valuation_config"), \
         patch.object(processor.extractor, "_extract_pdf_text", return_value="EXTRACTED PDF TEXT") as mock_extract:

        # Ensure Mistral OCR is not used for this test
        with patch("customs_assistant.batch.ocr.get_settings") as mock_settings:
            real_settings = get_settings()
            mock_settings.return_value = real_settings
            mock_settings.return_value.mistral_api_key = None

            items, invoice_date = await processor.extractor.extract_items(invoice)

            mock_extract.assert_called_once()
            mock_llm_provider.generate.assert_called_once()
            args, kwargs = mock_llm_provider.generate.call_args
            prompt_sent = args[0]
            assert "EXTRACTED PDF TEXT" in prompt_sent
            assert "USER INSTRUCTIONS" in prompt_sent
            assert "Additional context from user:" in prompt_sent

@pytest.mark.asyncio
async def test_extract_items_image_not_ocr_verified_injects_context(mock_llm_provider):
    """Verify that when an image is not ocr_verified, it injects context into generate_with_image."""
    processor = BatchProcessor()

    invoice = UploadedInvoice(
        filename="test.png",
        file_type="png",
        raw_content=b"image content",
        additional_context="USER INSTRUCTIONS",
        ocr_verified=False
    )

    with patch("customs_assistant.batch.ocr.get_llm_provider", return_value=mock_llm_provider), \
         patch("customs_assistant.batch.ocr.get_valuation_config"):

        items, invoice_date = await processor.extractor.extract_items(invoice)

        mock_llm_provider.generate_with_image.assert_called_once()
        args, kwargs = mock_llm_provider.generate_with_image.call_args
        prompt_sent = args[0]
        assert "USER INSTRUCTIONS" in prompt_sent
        assert "Additional context from user:" in prompt_sent
