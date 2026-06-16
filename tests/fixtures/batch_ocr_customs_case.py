"""Fixture loader for the sanitized Batch OCR customs regression case."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict

from customs_assistant.batch.document_intelligence import DocumentType


class CaseSegment(TypedDict, total=False):
    """Expected logical document segment from the sanitized OCR manifest."""

    page_range: list[int]
    document_type: str
    role: str


class CaseDocument(TypedDict, total=False):
    """Sanitized OCR document fixture entry."""

    filename: str
    expected_document_type: str
    expected_role: str
    expected_segments: list[CaseSegment]
    pages: list[dict[str, object]]
    expected_goods_line: dict[str, object]
    expected_invoice: dict[str, object]
    expected_origin_proof_type: str


class CaseManifest(TypedDict):
    """Sanitized OCR case manifest."""

    case_id: str
    schema_version: int
    description: str
    documents: list[CaseDocument]


MANIFEST_PATH = Path(__file__).with_name("batch_ocr_customs_case_manifest.json")


def load_manifest() -> CaseManifest:
    """Load the sanitized Batch OCR customs case manifest.

    Returns:
        Parsed manifest with sanitized OCR text and expected outcomes.

    Raises:
        AssertionError: If the fixture does not match the expected top-level
            structure.
    """

    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert data.get("schema_version") == 1
    documents = data.get("documents")
    assert isinstance(documents, list)
    return data


def case_documents() -> list[CaseDocument]:
    """Return sanitized OCR document fixtures.

    Returns:
        Document entries in manifest order.

    Raises:
        AssertionError: If a document entry is malformed.
    """

    documents = load_manifest()["documents"]
    for document in documents:
        assert isinstance(document.get("filename"), str)
        assert isinstance(document.get("pages"), list)
        assert isinstance(document.get("expected_segments"), list)
    return documents


def document_by_filename(filename: str) -> CaseDocument:
    """Return one sanitized OCR document fixture by filename.

    Args:
        filename: Fixture filename to locate.

    Returns:
        Matching document fixture.

    Raises:
        StopIteration: If the filename is not present in the manifest.
    """

    return next(document for document in case_documents() if document["filename"] == filename)


def document_filename(document: CaseDocument) -> str:
    """Return a fixture document filename.

    Args:
        document: Manifest document entry.

    Returns:
        Sanitized fixture filename.
    """

    return document["filename"]


def page_texts(document: CaseDocument) -> list[str]:
    """Return sanitized OCR text split by page.

    Args:
        document: Manifest document entry.

    Returns:
        One OCR text string per page.

    Raises:
        AssertionError: If the page entries are malformed.
    """

    page_values = document["pages"]
    texts: list[str] = []
    for page in page_values:
        lines = page.get("lines", [])
        assert isinstance(lines, list)
        texts.append("\n".join(str(line) for line in lines))
    return texts


def full_text(document: CaseDocument) -> str:
    """Return the full sanitized OCR text for a fixture document.

    Args:
        document: Manifest document entry.

    Returns:
        Page text joined with blank lines.
    """

    return "\n\n".join(page_texts(document))


def expected_segments(document: CaseDocument) -> list[CaseSegment]:
    """Return expected logical document segments.

    Args:
        document: Manifest document entry.

    Returns:
        Expected page ranges, document types, and document roles.
    """

    return document["expected_segments"]


def expected_type_by_page(document: CaseDocument) -> list[DocumentType]:
    """Return expected document type for every OCR page.

    Args:
        document: Manifest document entry.

    Returns:
        Document types in page order.

    Raises:
        AssertionError: If a segment references an invalid page number.
    """

    expected = [DocumentType.UNKNOWN for _page_text in page_texts(document)]
    for segment in expected_segments(document):
        document_type = DocumentType(segment["document_type"])
        for page_number in segment["page_range"]:
            assert 1 <= page_number <= len(expected)
            expected[page_number - 1] = document_type
    return expected
