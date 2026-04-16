"""
Tests for ORIG-018: Language Parameter in Batch Adapter

Covers:
- Batch adapter populates request.language from batch job configuration
- Default to "en" when no language is specified
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.origin import (
    OriginBatchProcessor,
    OcrDocumentFields,
    map_ocr_to_origin_request,
)
from customs_assistant.core.models import OriginRequest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run(coro):
    """Run an async coroutine with a fresh event loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_engine() -> MagicMock:
    """Create a mock OriginEngine for batch processor tests."""
    engine = MagicMock()
    engine.determine_origin = AsyncMock()
    return engine


# ---------------------------------------------------------------------------
# map_ocr_to_origin_request language parameter tests
# ---------------------------------------------------------------------------


class TestMapOcrToOriginRequestLanguage:
    """ORIG-018: Test that language parameter is passed through map_ocr_to_origin_request."""

    def test_language_from_config_passed_to_request(self):
        """Batch adapter: language from config is passed to OriginRequest."""
        ocr_fields = OcrDocumentFields(
            seller_country="Germany",
            invoice_description="Test product",
        )
        result = map_ocr_to_origin_request(
            ocr_fields=ocr_fields,
            trade_direction="export",
            hs_code="8471.30",
            language="bg",
        )
        assert result.language == "bg"

    def test_language_defaults_to_en_when_not_specified(self):
        """Batch adapter: language defaults to "en" when not specified."""
        ocr_fields = OcrDocumentFields(
            seller_country="Germany",
            invoice_description="Test product",
        )
        result = map_ocr_to_origin_request(
            ocr_fields=ocr_fields,
            trade_direction="export",
            hs_code="8471.30",
            # language NOT specified - should default to "en"
        )
        assert result.language == "en"

    def test_language_none_explicitly_becomes_en(self):
        """Batch adapter: explicit None for language becomes "en"."""
        ocr_fields = OcrDocumentFields(
            seller_country="Germany",
            invoice_description="Test product",
        )
        result = map_ocr_to_origin_request(
            ocr_fields=ocr_fields,
            trade_direction="export",
            hs_code="8471.30",
            language=None,
        )
        assert result.language == "en"


# ---------------------------------------------------------------------------
# OriginBatchProcessor language parameter tests
# ---------------------------------------------------------------------------


class TestOriginBatchProcessorLanguage:
    """ORIG-018: Test that OriginBatchProcessor passes language through."""

    def test_process_item_passes_language_to_request(self):
        """Batch processor: language is passed to OriginRequest."""
        engine = _make_engine()
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            seller_country="Germany",
            invoice_description="Test product",
        )

        # Mock determine_origin to return a final status immediately
        from customs_assistant.core.models import OriginFlowResult
        mock_result = OriginFlowResult(
            status="preferential",
            trade_direction="export",
            agreement="Test Agreement",
            explanation="Test explanation",
        )
        engine.determine_origin = AsyncMock(return_value=mock_result)

        _run(processor.process_item(
            ocr_fields=ocr_fields,
            trade_direction="export",
            hs_code="8471.30",
            language="bg",
        ))

        # Check that determine_origin was called with language="bg"
        engine.determine_origin.assert_called_once()
        call_args = engine.determine_origin.call_args
        request_arg = call_args.args[0]
        assert isinstance(request_arg, OriginRequest)
        assert request_arg.language == "bg"

    def test_process_item_defaults_language_to_en(self):
        """Batch processor: language defaults to "en" when not specified."""
        engine = _make_engine()
        processor = OriginBatchProcessor(engine)

        ocr_fields = OcrDocumentFields(
            seller_country="Germany",
            invoice_description="Test product",
        )

        # Mock determine_origin to return a final status immediately
        from customs_assistant.core.models import OriginFlowResult
        mock_result = OriginFlowResult(
            status="preferential",
            trade_direction="export",
            agreement="Test Agreement",
            explanation="Test explanation",
        )
        engine.determine_origin = AsyncMock(return_value=mock_result)

        _run(processor.process_item(
            ocr_fields=ocr_fields,
            trade_direction="export",
            hs_code="8471.30",
            # language NOT specified
        ))

        # Check that determine_origin was called with language="en"
        engine.determine_origin.assert_called_once()
        call_args = engine.determine_origin.call_args
        request_arg = call_args.args[0]
        assert isinstance(request_arg, OriginRequest)
        assert request_arg.language == "en"

    def test_process_batch_passes_language_to_all_items(self):
        """Batch processor: process_batch passes language to all items."""
        engine = _make_engine()
        processor = OriginBatchProcessor(engine)

        ocr_fields1 = OcrDocumentFields(seller_country="Germany")
        ocr_fields2 = OcrDocumentFields(seller_country="France")

        # Mock determine_origin to return a final status immediately
        from customs_assistant.core.models import OriginFlowResult
        mock_result = OriginFlowResult(
            status="preferential",
            trade_direction="import",
            agreement="Test Agreement",
            explanation="Test explanation",
        )
        engine.determine_origin = AsyncMock(return_value=mock_result)

        items = [
            (ocr_fields1, "8471.30", ""),
            (ocr_fields2, "8501.10", ""),
        ]

        _run(processor.process_batch(
            items=items,
            trade_direction="import",
            language="bg",
        ))

        # Check that determine_origin was called twice with language="bg"
        assert engine.determine_origin.call_count == 2
        for call_args in engine.determine_origin.call_args_list:
            request_arg = call_args.args[0]
            assert isinstance(request_arg, OriginRequest)
            assert request_arg.language == "bg"
