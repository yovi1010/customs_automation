import io
import zipfile

import pytest
from pypdf import PdfWriter

from app.uploads.validate import UploadValidationError, _check_structured_document_limits
from customs_assistant.core.config import get_config


def test_pdf_page_limit_fails_closed(monkeypatch):
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    payload = io.BytesIO()
    writer.write(payload)
    monkeypatch.setattr(get_config(), "max_pdf_pages", 0)
    with pytest.raises(UploadValidationError, match="limit"):
        _check_structured_document_limits(payload.getvalue(), "packet.pdf")


def test_malformed_pdf_fails_closed():
    with pytest.raises(UploadValidationError, match="Malformed"):
        _check_structured_document_limits(b"%PDF-broken", "packet.pdf")


def test_expanded_office_archive_limit(monkeypatch):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/sharedStrings.xml", b"x" * 2048)
    monkeypatch.setattr(get_config(), "max_archive_expanded_mb", 0)
    with pytest.raises(UploadValidationError, match="Expanded"):
        _check_structured_document_limits(payload.getvalue(), "packet.xlsx")


def test_office_archive_member_count_limit(monkeypatch):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("a", b"a")
        archive.writestr("b", b"b")
    monkeypatch.setattr(get_config(), "max_archive_members", 1)
    with pytest.raises(UploadValidationError, match="too many"):
        _check_structured_document_limits(payload.getvalue(), "packet.xlsx")


def test_office_archive_compression_ratio_limit(monkeypatch):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/data.xml", b"x" * 10000)
    monkeypatch.setattr(get_config(), "max_archive_compression_ratio", 2)
    with pytest.raises(UploadValidationError, match="compression ratio"):
        _check_structured_document_limits(payload.getvalue(), "packet.xlsx")
