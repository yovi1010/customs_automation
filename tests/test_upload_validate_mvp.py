"""Tests for MVP-106: File upload validation (MIME sniff, size cap, filename safety).

Validates that ``validate_upload`` correctly:
- Rejects executables renamed as PDFs
- Enforces per-file and per-session size limits
- Rejects path traversal and double-extension filenames
- Rejects disallowed extensions
"""

import pytest

from app.uploads.validate import (
    validate_upload,
    ValidatedUpload,
    UploadValidationError,
)
from customs_assistant.core.config import set_config, CustomsConfig


@pytest.fixture(autouse=True)
def reset_config():
    """Reset config to defaults before each test."""
    set_config(CustomsConfig())
    yield
    set_config(CustomsConfig())


# --- Fixtures ---

# Minimal valid PDF (starts with %PDF- magic bytes)
VALID_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"

# Minimal valid XLSX (ZIP header for Office Open XML)
XLSX_MAGIC = b"PK\x03\x04" + b"\x00" * 60

# A fake EXE payload
FAKE_EXE = b"MZ\x90\x00" + b"\x00" * 100

# A GIF89a header
GIF_HEADER = b"GIF89a" + b"\x00" * 20


# --- Rejection tests ---


def test_rejects_exe_renamed_pdf() -> None:
    """An .exe whose content is an MS-DOS executable should be rejected
    even if the filename says .pdf."""
    with pytest.raises(UploadValidationError, match="[Ee]xecutable|does not match"):
        validate_upload("report.pdf", FAKE_EXE)


def test_rejects_25mb_plus_1() -> None:
    """A file that is 1 byte over the per-file cap should be rejected."""
    cfg = CustomsConfig()
    too_big = b"%PDF-1.4\n" + b"A" * (cfg.max_file_size_mb * 1024 * 1024 + 1)
    with pytest.raises(UploadValidationError, match="exceeds"):
        validate_upload("huge.pdf", too_big)


def test_rejects_traversal_filename() -> None:
    """Filenames containing '..' or '/' should be rejected."""
    with pytest.raises(UploadValidationError, match="path traversal"):
        validate_upload("../../../etc/passwd", VALID_PDF_BYTES)

    with pytest.raises(UploadValidationError, match="path traversal"):
        validate_upload("folder\\file.pdf", VALID_PDF_BYTES)

    with pytest.raises(UploadValidationError, match="path traversal"):
        validate_upload("..\\secret.pdf", VALID_PDF_BYTES)


def test_rejects_double_extension() -> None:
    """Dangerous double extensions like .pdf.exe should be rejected.

    The file fails on extension check (.exe not allowed) but the
    double-extension check guards against .pdf.exe even if .exe
    were ever added to the allow-list.
    """
    with pytest.raises(UploadValidationError, match="double extension|not allowed"):
        validate_upload("invoice.pdf.exe", VALID_PDF_BYTES)


def test_rejects_disallowed_extension() -> None:
    """Files with unallowed extensions (e.g., .py) should be rejected."""
    with pytest.raises(UploadValidationError, match="not allowed"):
        validate_upload("script.py", b"print('hello')")


def test_rejects_empty_filename() -> None:
    """Empty filenames should be rejected."""
    with pytest.raises(UploadValidationError, match="empty"):
        validate_upload("", VALID_PDF_BYTES)


def test_rejects_session_size_overflow() -> None:
    """Aggregate session size cap should be enforced."""
    # current_session_bytes is just under the cap; adding even 1 byte over
    # a small file should fail if it pushes total over.
    cfg = CustomsConfig()
    almost_full = (cfg.max_session_size_mb * 1024 * 1024) - 10
    with pytest.raises(UploadValidationError, match="session"):
        validate_upload("doc.pdf", VALID_PDF_BYTES, current_session_bytes=almost_full)


# --- Acceptance tests ---


def test_accepts_valid_pdf() -> None:
    """A valid PDF should pass validation and return a ValidatedUpload."""
    result = validate_upload("invoice.pdf", VALID_PDF_BYTES)
    assert isinstance(result, ValidatedUpload)
    assert result.filename == "invoice.pdf"
    assert result.size_bytes == len(VALID_PDF_BYTES)
    assert "pdf" in result.mime_type or result.mime_type == "application/octet-stream"


def test_accepts_valid_csv() -> None:
    """A plain-text CSV should be accepted."""
    csv_bytes = b"code,description\n0202309000,Frozen beef"
    result = validate_upload("data.csv", csv_bytes)
    assert result.filename == "data.csv"


def test_session_size_within_limits() -> None:
    """Upload should succeed when session is not yet full."""
    result = validate_upload("doc.pdf", VALID_PDF_BYTES, current_session_bytes=0)
    assert isinstance(result, ValidatedUpload)
