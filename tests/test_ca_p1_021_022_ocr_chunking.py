"""Tests for CA-P1-021/022 OCR and chunking robustness."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.chunked_extractor import ChunkedExtractor
from customs_assistant.batch.chunker import DocumentChunker
from customs_assistant.batch.models import OcrResult, PageInfo, UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor


class FakeStatusError(Exception):
    """Provider error carrying an HTTP status code."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _settings(**overrides: object) -> SimpleNamespace:
    defaults: dict[str, object] = {
        "mistral_api_key": None,
        "chunking_enabled": False,
        "chunk_max_chars": 30_000,
        "chunk_overlap_pages": 1,
        "chunk_paragraph_target_chars": 3_000,
        "chunk_line_bin_size": 200,
        "invoice_extraction_max_tokens": 8_192,
        "invoice_extraction_max_token_cap": 20_000,
        "invoice_extraction_large_line_threshold": 40,
        "invoice_extraction_chunk_line_count": 30,
        "ocr_low_confidence_threshold": 0.85,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_ocr_result_distinguishes_empty_document() -> None:
    """OcrResult carries empty-document state separately from provider failure."""
    result = OcrResult(
        text="",
        source="empty",
        error=None,
        error_type=None,
        retries_attempted=0,
        page_confidences=[],
        warnings=["Document contains no extractable text."],
    )

    assert result.source == "empty"
    assert result.error is None
    assert result.warnings


@pytest.mark.parametrize("status_code", [429, 500, 503])
@pytest.mark.asyncio
async def test_mistral_transient_status_codes_retry_and_preserve_confidence(
    status_code: int,
) -> None:
    """Mistral 429/5xx responses are retried and page confidence is preserved."""
    extractor = DocumentExtractor()
    page = SimpleNamespace(markdown="Steel bars", confidence=0.5)
    response = SimpleNamespace(pages=[page])
    client = MagicMock()
    client.ocr.process_async = AsyncMock(
        side_effect=[FakeStatusError(status_code), response]
    )

    with (
        patch("customs_assistant.batch.ocr.HAS_MISTRAL", True),
        patch("customs_assistant.batch.ocr.Mistral", return_value=client),
        patch(
            "customs_assistant.batch.ocr.get_settings",
            return_value=_settings(mistral_api_key="key"),
        ),
    ):
        result = await extractor._extract_mistral_ocr_result(
            b"pdf",
            max_retries=2,
            retry_base_delay=0,
        )

    assert result.text == "Steel bars"
    assert result.retries_attempted == 1
    assert result.page_confidences == [0.5]
    assert "low on page 1" in " ".join(result.warnings)
    assert client.ocr.process_async.call_count == 2


@pytest.mark.asyncio
async def test_mistral_non_transient_error_does_not_retry() -> None:
    """A non-transient provider error should fail without retrying."""
    extractor = DocumentExtractor()
    client = MagicMock()
    client.ocr.process_async = AsyncMock(side_effect=FakeStatusError(400))

    with (
        patch("customs_assistant.batch.ocr.HAS_MISTRAL", True),
        patch("customs_assistant.batch.ocr.Mistral", return_value=client),
        patch(
            "customs_assistant.batch.ocr.get_settings",
            return_value=_settings(mistral_api_key="key"),
        ),
    ):
        result = await extractor._extract_mistral_ocr_result(
            b"pdf",
            max_retries=3,
            retry_base_delay=0,
        )

    assert result.error_type == "FakeStatusError"
    assert result.retries_attempted == 0
    assert client.ocr.process_async.call_count == 1


@pytest.mark.asyncio
async def test_mistral_failure_falls_back_to_pypdf(caplog: pytest.LogCaptureFixture) -> None:
    """A failed Mistral OCR result should explicitly fall back to pypdf."""
    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "01-01-2026",
                "items": [{"description": "Steel bars", "value": 100, "currency": "EUR"}],
            }
        )
    )
    extractor = DocumentExtractor()
    mistral_failure = OcrResult(
        text="",
        source="mistral_ocr",
        error="HTTP 503",
        error_type="FakeStatusError",
        retries_attempted=2,
        page_confidences=[],
        warnings=["Mistral OCR failed; local PDF fallback is required."],
    )
    invoice = UploadedInvoice(
        filename="invoice.pdf",
        file_type="pdf",
        raw_content=b"pdf",
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch(
            "customs_assistant.batch.ocr.get_valuation_config",
            return_value=SimpleNamespace(max_tokens=8_192),
        ),
        patch(
            "customs_assistant.batch.ocr.get_settings",
            return_value=_settings(mistral_api_key="key"),
        ),
        patch.object(
            extractor,
            "_extract_mistral_ocr_result",
            AsyncMock(return_value=mistral_failure),
        ),
        patch.object(extractor, "_extract_pdf_text", return_value="PDF TEXT") as pdf_text,
        caplog.at_level("WARNING"),
    ):
        items, invoice_date = await extractor.extract_items(invoice)

    assert invoice_date is not None
    assert items[0]["description"] == "Steel bars"
    assert any("Mistral OCR failed" in info for info in items[0]["missing_information"])
    pdf_text.assert_called_once()
    assert "falling back to local pypdf extraction" in caplog.text


def test_rejection_exact_match_rejects() -> None:
    """Exact normalized reviewer rejection removes the extracted item."""
    extractor = DocumentExtractor()
    items = [{"description": "Steel bars"}]
    verified_text = "GOODS CANDIDATE 1: Steel bars\nGOODS CANDIDATE 1 DECISION: reject"

    assert extractor._filter_rejected_goods_items(items, verified_text) == []


def test_rejection_substring_does_not_reject_distinct_item() -> None:
    """A rejected substring should not reject a more specific goods line."""
    extractor = DocumentExtractor()
    items = [{"description": "Stainless steel bars"}]
    verified_text = "GOODS CANDIDATE 1: Steel bars\nGOODS CANDIDATE 1 DECISION: reject"

    assert extractor._filter_rejected_goods_items(items, verified_text) == items


def test_rejection_high_token_similarity_rejects() -> None:
    """High Jaccard token similarity still matches reordered descriptions."""
    extractor = DocumentExtractor()
    items = [{"description": "Round steel bars"}]
    verified_text = (
        "GOODS CANDIDATE 1: Steel round bars\n"
        "GOODS CANDIDATE 1 DECISION: reject"
    )

    assert extractor._filter_rejected_goods_items(items, verified_text) == []


@pytest.mark.asyncio
async def test_large_invoice_adds_dynamic_tokens_and_incomplete_warning() -> None:
    """A 50-line invoice gets a larger token budget and an explicit warning if short."""
    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "01-01-2026",
                "items": [
                    {"description": f"Product {idx}", "value": idx, "currency": "EUR"}
                    for idx in range(1, 50)
                ],
            }
        )
    )
    invoice_text = "\n".join(
        f"{idx}, Product {idx}, {idx}.00 EUR" for idx in range(1, 51)
    )
    invoice = UploadedInvoice(
        filename="large.csv",
        file_type="csv",
        raw_content=b"unused",
        additional_context=invoice_text,
        ocr_verified=True,
    )
    extractor = DocumentExtractor()

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch(
            "customs_assistant.batch.ocr.get_valuation_config",
            return_value=SimpleNamespace(max_tokens=8_192),
        ),
        patch("customs_assistant.batch.ocr.get_settings", return_value=_settings()),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert len(items) == 49
    assert provider.generate.call_args.kwargs["max_tokens"] > 8_192
    assert any(
        "may be incomplete" in warning
        for warning in items[0]["missing_information"]
    )


@pytest.mark.asyncio
async def test_large_invoice_controls_detect_unnumbered_rows() -> None:
    """Unnumbered product rows still trigger large-invoice protections."""
    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "01-01-2026",
                "items": [
                    {"description": f"Product {idx}", "value": idx, "currency": "EUR"}
                    for idx in range(1, 50)
                ],
            }
        )
    )
    invoice_text = "\n".join(
        f"Product {idx}, 1 pcs, {idx}.00 EUR" for idx in range(1, 51)
    )
    invoice = UploadedInvoice(
        filename="large.csv",
        file_type="csv",
        raw_content=b"unused",
        additional_context=invoice_text,
        ocr_verified=True,
    )
    extractor = DocumentExtractor()

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch(
            "customs_assistant.batch.ocr.get_valuation_config",
            return_value=SimpleNamespace(max_tokens=8_192),
        ),
        patch("customs_assistant.batch.ocr.get_settings", return_value=_settings()),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert len(items) == 49
    assert provider.generate.call_args.kwargs["max_tokens"] > 8_192
    assert any(
        "may be incomplete" in warning
        for warning in items[0]["missing_information"]
    )


def test_malformed_response_error_log_redacts_raw_invoice_data(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed parser logs length/hash at ERROR and raw payload only at DEBUG."""
    extractor = DocumentExtractor()
    raw_response = '{"invoice_date":"01-01-2026","items":[{"description":"Sensitive Co steel bars"'

    with caplog.at_level("ERROR"), pytest.raises(ValueError):
        extractor._parse_invoice_json_response(raw_response)

    assert "response_len=" in caplog.text
    assert "response_sha=" in caplog.text
    assert "Sensitive Co" not in caplog.text


def test_oversized_single_page_flagged() -> None:
    """Oversized pages are visible on chunk metadata and warnings."""
    chunker = DocumentChunker(max_chars_per_chunk=30, overlap_pages=0)
    pages = [
        PageInfo(page_num=1, text="A" * 40, char_count=40, source="pypdf"),
    ]

    chunk = chunker.create_chunks(pages)[0]

    assert chunk.oversized_page is True
    assert "exceeds the configured chunk size" in " ".join(chunk.chunk_warnings)


def test_paragraph_fallback_target_uses_config() -> None:
    """pypdf paragraph fallback uses the configured pseudo-page target."""
    with patch(
        "customs_assistant.batch.chunker.get_settings",
        return_value=_settings(chunk_paragraph_target_chars=20),
    ):
        chunker = DocumentChunker()
        pages = chunker.split_pages("A" * 18 + "\n\n\n" + "B" * 18, source="pypdf")

    assert len(pages) == 2


def test_ocr_verified_line_bins_mark_degraded_provenance() -> None:
    """Verified OCR line-bin fallback marks page provenance as degraded."""
    chunker = DocumentChunker(max_chars_per_chunk=10_000)
    pages = chunker.split_pages(
        "\n".join(f"line {idx}" for idx in range(205)),
        source="ocr_verified",
    )

    assert len(pages) == 2
    assert all(page.page_provenance_degraded for page in pages)


def test_overlap_reduction_is_logged_and_flagged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Overlap reduction due to too few pages is logged and stored on the chunk."""
    chunker = DocumentChunker(max_chars_per_chunk=10, overlap_pages=1)
    pages = [
        PageInfo(page_num=1, text="A" * 8, char_count=8, source="pypdf"),
        PageInfo(page_num=2, text="B" * 8, char_count=8, source="pypdf"),
    ]

    with caplog.at_level("WARNING"):
        chunks = chunker.create_chunks(pages)

    assert chunks[1].overlap_reduced is True
    assert "Reduced chunk overlap" in caplog.text


@pytest.mark.asyncio
async def test_chunk_warnings_propagate_to_extraction_result() -> None:
    """Chunk warnings are included in prompts and final item review metadata."""
    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "header": {"invoice_date": "01-01-2026", "currency": "EUR"},
                "items": [{"description": "Oversized page goods", "value": 10}],
            }
        )
    )
    chunker = DocumentChunker(max_chars_per_chunk=30, overlap_pages=0)
    extractor = ChunkedExtractor(provider=provider, chunker=chunker)

    items, _invoice_date = await extractor.extract_all("A" * 40, source="pypdf")

    prompt = provider.generate.call_args.args[0]
    assert "Section provenance warnings" in prompt
    assert any(
        "Document chunk warning" in warning
        for warning in items[0]["missing_information"]
    )
