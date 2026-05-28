"""
Tests for Layer 2: Transport document ingestion pipeline.

Tests the extraction prompt schema, validation logic, and classification.
LLM calls are mocked — these test the processing logic, not the LLM itself.
"""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.valuation.ingestion import (
    EU_COUNTRIES,
    EU_ENTRY_POINTS,
    TRANSPORT_INVOICE_SCHEMA,
    DocumentIngestion,
    TransportIngestionResult,
)
from customs_assistant.valuation.models import (
    TransportInvoiceExtraction,
)
from customs_assistant.valuation.reconciliation import (
    DocumentType,
    classify_document,
)

# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def ingestion():
    """DocumentIngestion with mocked Mistral client."""
    with patch.dict("os.environ", {"MISTRAL_API_KEY": "test-key"}):
        with patch("customs_assistant.valuation.ingestion.Mistral"):
            ing = DocumentIngestion(api_key="test-key")
        ing.client = MagicMock()
        return ing


def _mock_chat_response(content: dict) -> MagicMock:
    """Build a mock Mistral chat response returning JSON content."""
    response = MagicMock()
    response.choices = [MagicMock()]
    response.choices[0].message.content = json.dumps(content)
    return response


# ============================================================================
# Transport Invoice Schema Tests
# ============================================================================

class TestTransportInvoiceSchema:
    """Verify the JSON schema structure is valid for Mistral."""

    def test_schema_has_required_fields(self):
        schema = TRANSPORT_INVOICE_SCHEMA["json_schema"]["schema"]
        assert "totalAmount" in schema["required"]
        assert "freightSplitDetected" in schema["required"]

    def test_schema_legs_structure(self):
        schema = TRANSPORT_INVOICE_SCHEMA["json_schema"]["schema"]
        legs_schema = schema["properties"]["legs"]["items"]
        assert "origin" in legs_schema["properties"]
        assert "destination" in legs_schema["properties"]
        assert "amount" in legs_schema["properties"]
        assert "is_pre_eu_entry" in legs_schema["properties"]
        required = legs_schema.get("required", [])
        assert "origin" in required
        assert "destination" in required
        assert "amount" in required

    def test_schema_nullable_fields(self):
        schema = TRANSPORT_INVOICE_SCHEMA["json_schema"]["schema"]
        props = schema["properties"]
        # These should accept null
        assert "null" in props["freightToEuBorder"]["type"]
        assert "null" in props["freightInternalEu"]["type"]
        assert "null" in props["euEntryPoint"]["type"]


# ============================================================================
# Validation Tests
# ============================================================================

class TestTransportValidation:
    """Test validate_transport_extraction logic."""

    def test_valid_split_invoice(self, ingestion):
        """A well-formed split invoice should pass with no issues."""
        extracted = {
            "transportInvoiceNumber": "FR-2024-001",
            "carrierName": "Maersk Line",
            "currency": "EUR",
            "totalAmount": 1500.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 1200.0,
            "freightInternalEu": 300.0,
            "euEntryPoint": "Rotterdam",
            "legs": [
                {
                    "origin": "Shanghai",
                    "destination": "Rotterdam",
                    "amount": 1200.0,
                    "is_pre_eu_entry": True,
                },
                {
                    "origin": "Rotterdam",
                    "destination": "Munich",
                    "amount": 300.0,
                    "is_pre_eu_entry": False,
                },
            ],
        }
        issues, review = ingestion.validate_transport_extraction(extracted, "")
        assert len(issues) == 0
        assert review is False

    def test_missing_total(self, ingestion):
        extracted = {
            "totalAmount": 0,
            "freightSplitDetected": False,
        }
        issues, review = ingestion.validate_transport_extraction(extracted, "")
        assert any("MISSING_TOTAL" in i for i in issues)
        assert review is True

    def test_leg_sum_mismatch(self, ingestion):
        extracted = {
            "transportInvoiceNumber": "T-001",
            "carrierName": "DHL",
            "totalAmount": 1000.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 600.0,
            "freightInternalEu": 200.0,
            "euEntryPoint": "Hamburg",
            "legs": [
                {"origin": "A", "destination": "B", "amount": 500.0, "is_pre_eu_entry": True},
                {"origin": "B", "destination": "C", "amount": 200.0, "is_pre_eu_entry": False},
            ],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("LEG_SUM_MISMATCH" in i for i in issues)

    def test_unclassified_legs(self, ingestion):
        extracted = {
            "transportInvoiceNumber": "T-002",
            "carrierName": "Carrier",
            "totalAmount": 500.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 500.0,
            "euEntryPoint": "Antwerp",
            "legs": [
                {
                    "origin": "Somewhere",
                    "destination": "Elsewhere",
                    "amount": 500.0,
                    "is_pre_eu_entry": None,  # unclassified
                },
            ],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("UNCLASSIFIED_LEGS" in i for i in issues)

    def test_split_inconsistency(self, ingestion):
        """Split detected but neither border nor internal populated."""
        extracted = {
            "transportInvoiceNumber": "T-003",
            "carrierName": "Carrier",
            "totalAmount": 800.0,
            "freightSplitDetected": True,
            "freightToEuBorder": None,
            "freightInternalEu": None,
            "euEntryPoint": "Piraeus",
            "legs": [],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("SPLIT_INCONSISTENCY" in i for i in issues)

    def test_split_sum_mismatch(self, ingestion):
        extracted = {
            "transportInvoiceNumber": "T-004",
            "carrierName": "Carrier",
            "totalAmount": 1000.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 700.0,
            "freightInternalEu": 200.0,  # 700 + 200 = 900 ≠ 1000
            "euEntryPoint": "Genoa",
            "legs": [],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("SPLIT_SUM_MISMATCH" in i for i in issues)

    def test_no_split_lump_sum_warning(self, ingestion):
        """Lump-sum invoice should warn about conservative approach."""
        extracted = {
            "transportInvoiceNumber": "T-005",
            "carrierName": "Carrier",
            "totalAmount": 2000.0,
            "freightSplitDetected": False,
            "freightToEuBorder": None,
            "freightInternalEu": None,
            "legs": [],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("NO_SPLIT_DETECTED" in i for i in issues)

    def test_unknown_eu_entry_point(self, ingestion):
        extracted = {
            "transportInvoiceNumber": "T-006",
            "carrierName": "Carrier",
            "totalAmount": 500.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 400.0,
            "freightInternalEu": 100.0,
            "euEntryPoint": "Narnia",  # not a real port
            "legs": [],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("UNKNOWN_EU_ENTRY_POINT" in i for i in issues)

    def test_missing_eu_entry_with_split(self, ingestion):
        extracted = {
            "transportInvoiceNumber": "T-007",
            "carrierName": "Carrier",
            "totalAmount": 500.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 400.0,
            "freightInternalEu": 100.0,
            "euEntryPoint": None,
            "legs": [],
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("MISSING_EU_ENTRY_POINT" in i for i in issues)

    def test_missing_metadata(self, ingestion):
        extracted = {
            "totalAmount": 500.0,
            "freightSplitDetected": False,
        }
        issues, _ = ingestion.validate_transport_extraction(extracted, "")
        assert any("MISSING_TRANSPORT_INVOICE_NUMBER" in i for i in issues)
        assert any("MISSING_CARRIER" in i for i in issues)


# ============================================================================
# Ingestion Pipeline Tests (with mocked OCR + LLM)
# ============================================================================

class TestTransportIngestion:
    """Test the full ingest_transport pipeline."""

    @pytest.mark.asyncio
    async def test_ingest_transport_split_invoice(self, ingestion):
        """End-to-end: split transport invoice → TransportIngestionResult."""
        # Mock OCR
        ingestion.ocr_document = AsyncMock(
            return_value=("mocked markdown for freight invoice", 1, ["mocked markdown for freight invoice"])
        )

        # Mock LLM extraction (extract_transport_data uses get_llm_provider, not self.client)
        llm_response = {
            "transportInvoiceNumber": "FRT-2024-100",
            "transportInvoiceDate": "2024-03-15",
            "carrierName": "Hapag-Lloyd",
            "currency": "EUR",
            "totalAmount": 2500.0,
            "freightSplitDetected": True,
            "freightToEuBorder": 2000.0,
            "freightInternalEu": 500.0,
            "euEntryPoint": "Hamburg",
            "originLocation": "Shenzhen",
            "finalDestination": "Prague",
            "legs": [
                {
                    "origin": "Shenzhen",
                    "destination": "Hamburg",
                    "amount": 2000.0,
                    "is_pre_eu_entry": True,
                    "description": "Ocean freight - main carriage",
                },
                {
                    "origin": "Hamburg",
                    "destination": "Prague",
                    "amount": 500.0,
                    "is_pre_eu_entry": False,
                    "description": "Inland haulage - on-carriage",
                },
            ],
        }
        ingestion.extract_transport_data = AsyncMock(return_value=llm_response)

        result = await ingestion.ingest_transport("fake_path.pdf")

        assert isinstance(result, TransportIngestionResult)
        assert result.pages_processed == 1
        assert result.extracted_data is not None

        data = result.extracted_data
        assert isinstance(data, TransportInvoiceExtraction)
        assert data.freight_split_detected is True
        assert data.freight_to_eu_border == Decimal("2000.0")
        assert data.freight_internal_eu == Decimal("500.0")
        assert data.total_amount == Decimal("2500.0")
        assert data.eu_entry_point == "Hamburg"
        assert len(data.legs) == 2
        assert data.legs[0].is_pre_eu_entry is True
        assert data.legs[1].is_pre_eu_entry is False

        # Valid split — no issues
        assert len(result.validation_issues) == 0
        assert result.requires_human_review is False

    @pytest.mark.asyncio
    async def test_ingest_transport_lump_sum(self, ingestion):
        """Lump-sum freight invoice → warns about conservative approach."""
        ingestion.ocr_document = AsyncMock(return_value=("markdown", 1, ["markdown"]))

        llm_response = {
            "transportInvoiceNumber": "FRT-2024-200",
            "transportInvoiceDate": "2024-06-01",
            "carrierName": "MSC",
            "currency": "USD",
            "totalAmount": 3000.0,
            "freightSplitDetected": False,
            "freightToEuBorder": None,
            "freightInternalEu": None,
            "euEntryPoint": None,
            "originLocation": "Ho Chi Minh City",
            "finalDestination": "Warsaw",
            "legs": [],
        }
        ingestion.extract_transport_data = AsyncMock(return_value=llm_response)

        result = await ingestion.ingest_transport("fake.pdf")

        assert result.extracted_data.freight_split_detected is False
        assert result.extracted_data.total_amount == Decimal("3000.0")
        assert result.extracted_data.freight_to_eu_border is None
        assert result.requires_human_review is True
        assert any("NO_SPLIT_DETECTED" in i for i in result.validation_issues)


# ============================================================================
# Classification Tests
# ============================================================================

class TestDocumentClassification:
    """Test that document classification recognizes transport invoices."""

    def _mock_classify(self, response_text):
        """Helper to mock the classification LLM call."""
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = response_text
        return mock_response

    @patch("customs_assistant.valuation.reconciliation._get_client")
    def test_classify_transport_invoice(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.chat.complete.return_value = self._mock_classify("TRANSPORT_INVOICE")

        result = classify_document("some freight invoice markdown")
        assert result == DocumentType.TRANSPORT_INVOICE

    @patch("customs_assistant.valuation.reconciliation._get_client")
    def test_classify_invoice_still_works(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.chat.complete.return_value = self._mock_classify("INVOICE")

        result = classify_document("some commercial invoice markdown")
        assert result == DocumentType.INVOICE

    @patch("customs_assistant.valuation.reconciliation._get_client")
    def test_classify_packing_list_still_works(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.chat.complete.return_value = self._mock_classify("PACKING_LIST")

        result = classify_document("some packing list markdown")
        assert result == DocumentType.PACKING_LIST

    @patch("customs_assistant.valuation.reconciliation._get_client")
    def test_classify_unknown(self, mock_get_client):
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        mock_client.chat.complete.return_value = self._mock_classify("UNKNOWN")

        result = classify_document("unrecognizable document")
        assert result == DocumentType.UNKNOWN


# ============================================================================
# EU Entry Points Reference Data Tests
# ============================================================================

class TestEuReferenceData:
    """Verify the reference data sets are reasonable."""

    def test_major_ports_present(self):
        for port in ["rotterdam", "antwerp", "hamburg", "piraeus", "genoa"]:
            assert port in EU_ENTRY_POINTS, f"{port} missing from EU_ENTRY_POINTS"

    def test_major_countries_present(self):
        for cc in ["DE", "FR", "NL", "IT", "ES", "PL", "BG", "RO", "GR"]:
            assert cc in EU_COUNTRIES, f"{cc} missing from EU_COUNTRIES"

    def test_non_eu_excluded(self):
        for cc in ["US", "CN", "GB", "TR", "CH"]:
            assert cc not in EU_COUNTRIES, f"{cc} should not be in EU_COUNTRIES"
