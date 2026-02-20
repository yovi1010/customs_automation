import pytest
from unittest.mock import MagicMock, patch
from customs_assistant.valuation.ingestion import DocumentIngestion

@pytest.fixture
def ingestion():
    with patch("customs_assistant.valuation.ingestion.Mistral"):
        return DocumentIngestion(api_key="dummy")

def test_validate_extraction_happy_path(ingestion):
    extracted = {
        "header": {
            "invoiceNumber": "INV-001",
            "invoiceDate": "2023-10-27",
            "currency": "EUR",
            "incoterm": "CIF",
            "issuer": {"country": "DE"},
            "receiver": {"country": "BG"}
        },
        "items": [
            {"description": "Product A", "quantity": 10, "unitPrice": 100, "totalAmount": 1000}
        ],
        "totals": {
            "subtotal": 1000,
            "total": 1000
        }
    }
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert not requires_review
    assert len(issues) == 0

def test_validate_extraction_missing_header_fields(ingestion):
    extracted = {
        "header": {
            # "invoiceNumber" missing
            # "invoiceDate" missing
            # "currency" missing
            "incoterm": "CIF",
            "issuer": {"country": "DE"},
            "receiver": {"country": "BG"}
        },
        "items": [],
        "totals": {"total": 0}
    }
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert requires_review
    assert any("MISSING_INVOICE_NUMBER" in i for i in issues)
    assert any("MISSING_INVOICE_DATE" in i for i in issues)
    assert any("MISSING_CURRENCY" in i for i in issues)

def test_validate_extraction_incoterm_issues(ingestion):
    # Missing incoterm
    extracted = {
        "header": {
            "invoiceNumber": "INV-001",
            "invoiceDate": "2023-10-27",
            "currency": "EUR",
            "incoterm": "NOT_FOUND",
            "issuer": {"country": "DE"},
            "receiver": {"country": "BG"}
        },
        "items": [],
        "totals": {"total": 0}
    }
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert requires_review
    assert any("MISSING_INCOTERM" in i for i in issues)

    # Invalid incoterm
    extracted["header"]["incoterm"] = "INVALID"
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert requires_review
    assert any("INVALID_INCOTERM" in i for i in issues)

def test_validate_extraction_missing_costs(ingestion):
    # EXW requires freight
    extracted = {
        "header": {
            "invoiceNumber": "INV-001",
            "invoiceDate": "2023-10-27",
            "currency": "EUR",
            "incoterm": "EXW",
            "issuer": {"country": "DE"},
            "receiver": {"country": "BG"}
        },
        "items": [],
        "totals": {
            "total": 1000,
            "freightCost": -1,
            "insuranceCost": -1
        }
    }
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert requires_review
    assert any("MISSING_FREIGHT" in i for i in issues)
    assert any("MISSING_INSURANCE" in i for i in issues)

    # CIF doesn't strictly require separate freight/insurance (they are included)
    extracted["header"]["incoterm"] = "CIF"
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert not requires_review
    assert len(issues) == 0

def test_validate_extraction_subtotal_mismatch(ingestion):
    extracted = {
        "header": {
            "invoiceNumber": "INV-001",
            "invoiceDate": "2023-10-27",
            "currency": "EUR",
            "incoterm": "CIF",
            "issuer": {"country": "DE"},
            "receiver": {"country": "BG"}
        },
        "items": [
            {"description": "Item 1", "totalAmount": 500},
            {"description": "Item 2", "totalAmount": 400}
        ],
        "totals": {
            "subtotal": 1000, # Should be 900
            "total": 1000
        }
    }
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert requires_review
    assert any("SUBTOTAL_MISMATCH" in i for i in issues)
    assert "900.00" in [i for i in issues if "SUBTOTAL_MISMATCH" in i][0]
    assert "1000.00" in [i for i in issues if "SUBTOTAL_MISMATCH" in i][0]

def test_validate_extraction_missing_countries(ingestion):
    extracted = {
        "header": {
            "invoiceNumber": "INV-001",
            "invoiceDate": "2023-10-27",
            "currency": "EUR",
            "incoterm": "CIF",
            "issuer": {"name": "Seller"}, # missing country
            "receiver": {"name": "Buyer"}  # missing country
        },
        "items": [],
        "totals": {"total": 0}
    }
    issues, requires_review = ingestion.validate_extraction(extracted, "")
    assert requires_review
    assert any("MISSING_SELLER_COUNTRY" in i for i in issues)
    assert any("MISSING_BUYER_COUNTRY" in i for i in issues)
