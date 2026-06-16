"""Synthetic fixtures for page-first batch document segmentation tests."""

from __future__ import annotations

from typing import TypedDict

from customs_assistant.batch.document_intelligence import DocumentRole, DocumentType


class SegmentExpectation(TypedDict, total=False):
    """Expected logical document segment for a synthetic multi-page fixture."""

    page_range: list[int]
    document_type: DocumentType
    role: DocumentRole


class LogicalDocumentFixture(TypedDict):
    """Synthetic multi-page OCR fixture without customer PDF content."""

    filename: str
    page_texts: list[str]
    expected_segments: list[SegmentExpectation]


def bill_of_lading_fixture() -> LogicalDocumentFixture:
    """Return a B/L fixture with terms pages that mention freight."""

    return {
        "filename": "Bill_of_Landing.pdf",
        "page_texts": [
            "\n".join(
                [
                    "MAERSK",
                    "BILL OF LADING FOR OCEAN TRANSPORT",
                    "Particulars furnished by shipper",
                    "B/L No: BL-TEST-200",
                    "Port of Loading: Ambarli",
                    "Port of Discharge: Burgas",
                ]
            ),
            "\n".join(
                [
                    "BILL OF LADING TERMS AND CONDITIONS",
                    "Freight payable as per agreement",
                    "Carrier liability terms",
                    "Non-negotiable copy page",
                ]
            ),
            "\n".join(
                [
                    "B/L CONTINUATION PAGE",
                    "Container No: MSKU1234567",
                    "Seal No: ABC123",
                    "Particulars furnished by shipper continued",
                ]
            ),
        ],
        "expected_segments": [
            {
                "page_range": [1, 2, 3],
                "document_type": DocumentType.BILL_OF_LADING,
                "role": DocumentRole.SUPPORTING_TRANSPORT,
            }
        ],
    }


def inspection_certificate_fixture() -> LogicalDocumentFixture:
    """Return an inspection certificate with a supporting upstream invoice page."""

    return {
        "filename": "inspection_certificate.pdf",
        "page_texts": [
            "\n".join(
                [
                    "INSPECTION CERTIFICATE",
                    "MATERIAL / QUALITY CERTIFICATE",
                    "Inspection lot: TEST-LOT-001",
                    "Material: PE-HDPE pipe resin compound",
                    "Conformity statement: passed",
                ]
            ),
            "\n".join(
                [
                    "SUPPORTING COMMERCIAL INVOICE",
                    "Supplier invoice for upstream materials",
                    "Invoice No: UPSTREAM-00044",
                    "Description Quantity Unit Price Total",
                    "Raw polymer compound 10 MT 900.00 EUR 9,000.00 EUR",
                    "For support only - not the buyer seller goods invoice",
                ]
            ),
        ],
        "expected_segments": [
            {
                "page_range": [1],
                "document_type": DocumentType.INSPECTION_CERTIFICATE,
                "role": DocumentRole.SUPPORTING_GOODS_DETAIL,
            },
            {
                "page_range": [2],
                "document_type": DocumentType.COMMERCIAL_INVOICE,
                "role": DocumentRole.SUPPORTING_VALUATION,
            },
        ],
    }


def helper_customs_document_fixture() -> LogicalDocumentFixture:
    """Return a helper customs PDF split across transit and declaration pages."""

    return {
        "filename": "some_helper_custom_doc.pdf",
        "page_texts": [
            "\n".join(
                [
                    "TRANSIT ACCOMPANYING DOCUMENT",
                    "NCTS transit declaration",
                    "MRN: 24TR000000000001",
                    "Office of departure: TR customs office",
                ]
            ),
            "\n".join(
                [
                    "TRANSIT ITEM LIST",
                    "Item list for transit declaration",
                    "1 PE-HDPE PIPE - HOSTALEN CRP100 BLACK",
                    "Gross mass 24.100 MT",
                ]
            ),
            "\n".join(
                [
                    "CUSTOMS DECLARATION",
                    "Import customs declaration",
                    "MRN: 24BG005807265632R0",
                    "Importer: Example Import Ltd",
                ]
            ),
        ],
        "expected_segments": [
            {
                "page_range": [1],
                "document_type": DocumentType.TRANSIT_DECLARATION,
                "role": DocumentRole.SUPPORTING_TRANSPORT,
            },
            {
                "page_range": [2],
                "document_type": DocumentType.TRANSIT_ITEM_LIST,
                "role": DocumentRole.SUPPORTING_TRANSPORT,
            },
            {
                "page_range": [3],
                "document_type": DocumentType.CUSTOMS_DECLARATION,
                "role": DocumentRole.IGNORE,
            },
        ],
    }


def logical_document_fixtures() -> list[LogicalDocumentFixture]:
    """Return all synthetic logical-document segmentation fixtures."""

    return [
        bill_of_lading_fixture(),
        inspection_certificate_fixture(),
        helper_customs_document_fixture(),
    ]


def fixture_full_text(fixture: LogicalDocumentFixture) -> str:
    """Return full OCR text with page separators retained."""

    return "\f".join(fixture["page_texts"])
