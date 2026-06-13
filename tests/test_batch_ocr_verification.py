import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.models import SupportingDocContext, UploadedInvoice
from customs_assistant.batch.ocr import DocumentExtractor, OcrResult
from customs_assistant.batch.processor import merge_supporting_context
from customs_assistant.core.config import get_settings


@pytest.fixture
def mock_llm_provider():
    mock = MagicMock()
    mock.generate = AsyncMock(
        return_value=json.dumps(
            {"invoice_date": "01-01-2023", "items": [{"description": "Item 1", "value": 100, "currency": "EUR"}]}
        )
    )
    mock.generate_with_image = AsyncMock(
        return_value=json.dumps(
            {"invoice_date": "01-01-2023", "items": [{"description": "Item 1", "value": 100, "currency": "EUR"}]}
        )
    )
    return mock


@pytest.mark.asyncio
async def test_extract_items_ocr_verified_skips_extraction(mock_llm_provider):
    """Verify that when ocr_verified is True, it skips extraction and uses additional_context as content."""
    extractor = DocumentExtractor()

    invoice = UploadedInvoice(
        filename="test.pdf",
        file_type="pdf",
        raw_content=b"pdf content",
        additional_context="VERIFIED OCR TEXT",
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=mock_llm_provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

        assert len(items) == 1
        assert items[0]["description"] == "Item 1"

        # Verify provider.generate was called with the VERIFIED OCR TEXT
        mock_llm_provider.generate.assert_called_once()
        args, _kwargs = mock_llm_provider.generate.call_args
        prompt_sent = args[0]
        assert "VERIFIED OCR TEXT" in prompt_sent
        assert "Invoice Content:" in prompt_sent
        # It should NOT be injected as "Additional context from user" in this path
        assert "Additional context from user:" not in prompt_sent


@pytest.mark.asyncio
async def test_extract_items_not_ocr_verified_injects_context(mock_llm_provider):
    """Verify that when ocr_verified is False, it performs extraction and injects additional_context."""
    extractor = DocumentExtractor()

    invoice = UploadedInvoice(
        filename="test.pdf",
        file_type="pdf",
        raw_content=b"pdf content",
        additional_context="USER INSTRUCTIONS",
        ocr_verified=False,
    )

    with (
        patch(
            "customs_assistant.batch.ocr.get_llm_provider",
            return_value=mock_llm_provider,
        ),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
        patch.object(
            extractor,
            "_extract_pdf_text_result",
            return_value=OcrResult(
                text="EXTRACTED PDF TEXT",
                source="pypdf",
                provider="pypdf",
                success=True,
                attempts=1,
            ),
        ) as mock_extract,
        patch("customs_assistant.batch.ocr.get_settings") as mock_settings,
    ):
        real_settings = get_settings()
        mock_settings.return_value = real_settings
        mock_settings.return_value.mistral_api_key = None

        _items, _invoice_date = await extractor.extract_items(invoice)

        mock_extract.assert_called_once()
        mock_llm_provider.generate.assert_called_once()
        args, _kwargs = mock_llm_provider.generate.call_args
        prompt_sent = args[0]
        assert "EXTRACTED PDF TEXT" in prompt_sent
        assert "USER INSTRUCTIONS" in prompt_sent
        assert "Additional context from user:" in prompt_sent


@pytest.mark.asyncio
async def test_extract_items_image_not_ocr_verified_injects_context(mock_llm_provider):
    """Verify that when an image is not ocr_verified, it injects context into generate_with_image."""
    extractor = DocumentExtractor()

    invoice = UploadedInvoice(
        filename="test.png",
        file_type="png",
        raw_content=b"image content",
        additional_context="USER INSTRUCTIONS",
        ocr_verified=False,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=mock_llm_provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        _items, _invoice_date = await extractor.extract_items(invoice)

        mock_llm_provider.generate_with_image.assert_called_once()
        args, _kwargs = mock_llm_provider.generate_with_image.call_args
        prompt_sent = args[0]
        assert "USER INSTRUCTIONS" in prompt_sent
        assert "Additional context from user:" in prompt_sent


@pytest.mark.asyncio
async def test_transport_invoice_goods_descriptor_fallback():
    """Transport invoices can still provide classifiable goods descriptors."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "12-03-2019",
                "items": [],
            }
        )
    )
    extractor = DocumentExtractor()
    transport_invoice_text = """
    GARTNER
    THE WORLD OF TRANSPORT
    # RECHNUNG
    Rechnungsdatum: 12.03.2019
    <table>
    <tr><td>von:</td><td>Despak Tarim Ürünleri Paketleme</td></tr>
    <tr><td>nach:</td><td>BG - Grenze</td></tr>
    <tr><td>Produkt</td><td>0 EWP Zitrusfrüchte</td><td>Gewicht 0 / 0</td></tr>
    <tr><td>Fracht</td><td></td><td>1.850,00 EUR o</td></tr>
    </table>
    <table>
    <tr><td>Produkt 33 EWP Zitrusfrüchte Gewicht 0 / 0 750,00 EUR o</td></tr>
    </table>
    """
    invoice = UploadedInvoice(
        filename="transport.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=transport_invoice_text,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, invoice_date = await extractor.extract_items(invoice)

    assert invoice_date.isoformat() == "2019-03-12"
    assert len(items) == 1
    assert items[0]["description"] == "Zitrusfrüchte"
    assert items[0]["value"] is None
    assert items[0]["currency"] == ""
    assert items[0]["manual_signoff_required"] is True
    assert "Commercial invoice value missing" in " ".join(items[0]["missing_information"])


@pytest.mark.asyncio
async def test_reviewer_goods_value_without_currency_requires_currency_review():
    """Reviewer-entered goods values must not silently default to EUR."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "12-03-2019",
                "items": [],
            }
        )
    )
    extractor = DocumentExtractor()
    verified_text = """
    === Verified Docs ===
    VERIFIED SUMMARY:
    GOODS CANDIDATE 1: Ford Fusion 2017 accidented vehicle
    GOODS CANDIDATE 1 VALUE: 2600.00
    GOODS CANDIDATE 1 DECISION: use
    """
    invoice = UploadedInvoice(
        filename="reviewed.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=verified_text,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert items[0]["value"] == 2600.0
    assert items[0]["currency"] == ""
    assert items[0]["manual_signoff_required"] is True
    assert "Reviewer did not provide goods currency." in items[0]["missing_information"]


@pytest.mark.asyncio
async def test_rejected_transport_goods_candidate_is_not_reintroduced():
    """Reviewer-ignored support-doc goods candidates are excluded from fallback extraction."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "12-03-2019",
                "items": [],
            }
        )
    )
    extractor = DocumentExtractor()
    verified_text = """
    === Verified Docs ===
    VERIFIED SUMMARY:
    GOODS CANDIDATE 1: Zitrusfrüchte
    GOODS CANDIDATE 1 DECISION: ignore

    LINE ITEMS / RAW CONTENT:
    <table>
    <tr><td>Produkt 33 EWP Zitrusfrüchte Gewicht 0 / 0 750,00 EUR o</td></tr>
    <tr><td>Fracht</td><td>750,00 EUR</td></tr>
    </table>
    """
    invoice = UploadedInvoice(
        filename="transport.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=verified_text,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert items == []


@pytest.mark.asyncio
async def test_removed_all_goods_candidates_are_not_reintroduced():
    """Removing every structured goods row should suppress raw OCR fallback items."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "invoice_date": "12-03-2019",
                "items": [
                    {
                        "description": "Ford Fusion 2017 accidented vehicle",
                        "value": 2100.0,
                        "currency": "CAD",
                    }
                ],
            }
        )
    )
    extractor = DocumentExtractor()
    verified_text = """
    === Verified Docs ===
    VERIFIED SUMMARY:
    GOODS CANDIDATES REMOVED ALL: true
    GOODS CANDIDATE 1: Ford Fusion 2017 accidented vehicle
    GOODS CANDIDATE 1 VALUE: 2100.0 CAD
    GOODS CANDIDATE 1 DECISION: use

    LINE ITEMS / RAW CONTENT:
    Item: Ford Fusion 2017 accidented vehicle
    Value: 2100.0 CAD
    """
    invoice = UploadedInvoice(
        filename="vehicle_invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=verified_text,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert items == []
    provider.generate.assert_not_called()


@pytest.mark.asyncio
async def test_reviewer_added_goods_candidate_overrides_deterministic_items():
    """Reviewer-added structured goods lines should become extracted batch items."""

    provider = MagicMock()
    provider.generate = AsyncMock(return_value=json.dumps({"invoice_date": "", "items": []}))
    extractor = DocumentExtractor()
    verified_text = """
    === Verified Docs ===
    VERIFIED SUMMARY:
    GOODS CANDIDATE 1: Chevrolet Volt 2016 accidented vehicle
    GOODS CANDIDATE 1 VALUE: 2600.0 CAD
    GOODS CANDIDATE 1 DECISION: use
    GOODS CANDIDATE 2: Ford Fusion 2017 accidented vehicle
    GOODS CANDIDATE 2 VALUE: 2100.0 CAD
    GOODS CANDIDATE 2 DECISION: use

    LINE ITEMS / RAW CONTENT:
    Item: Chevrolet Volt 2016 accidented vehicle
    Value: 2600.0 CAD
    """
    invoice = UploadedInvoice(
        filename="vehicle_invoice.pdf",
        file_type="pdf",
        raw_content=b"unused",
        additional_context=verified_text,
        ocr_verified=True,
    )

    with (
        patch("customs_assistant.batch.ocr.get_llm_provider", return_value=provider),
        patch("customs_assistant.batch.ocr.get_valuation_config"),
    ):
        items, _invoice_date = await extractor.extract_items(invoice)

    assert [item["description"] for item in items] == [
        "Chevrolet Volt 2016 accidented vehicle",
        "Ford Fusion 2017 accidented vehicle",
    ]
    assert items[1]["value"] == 2100.0
    assert items[1]["currency"] == "CAD"
    provider.generate.assert_not_awaited()


def test_deterministic_supporting_context_is_merged_with_llm_context():
    """Document reconciliation facts survive sparse LLM context extraction."""

    extracted = SupportingDocContext(
        origin_certificates=[],
        country_of_origin=None,
        raw_summary="LLM summary",
    )
    deterministic = SupportingDocContext(
        origin_certificates=[
            {
                "cert_type": "EUR.1",
                "details": "Movement Certificate EUR.1",
                "citation": "eur1.pdf line 2",
            }
        ],
        claimed_origin_country="Norway",
        country_of_dispatch="Norway",
        direct_transport_hint=True,
        direct_transport_evidence=["Goods transported directly under a single transport document."],
        raw_summary="Deterministic summary",
    )

    merged = merge_supporting_context(extracted, deterministic)

    assert merged is not None
    assert merged.origin_certificates == deterministic.origin_certificates
    assert merged.claimed_origin_country == "Norway"
    assert merged.country_of_dispatch == "Norway"
    assert merged.direct_transport_hint is True
    assert merged.direct_transport_evidence == ["Goods transported directly under a single transport document."]
    assert merged.raw_summary.startswith("Deterministic summary")
