"""File upload validation for the Customs Automation Platform.

Provides MIME-type sniffing, size caps, and filename safety checks
to prevent malicious uploads (renamed executables, path traversal, etc.).

Uses ``python-magic-bin`` for cross-platform MIME detection so that
``libmagic`` does not need to be installed separately on the host OS.
"""

import io
import logging
import re
import zipfile

import magic
from pydantic import BaseModel

from customs_assistant.core.config import get_config

logger = logging.getLogger(__name__)

ALLOWED_MIME_EXTENSIONS: dict[str, set[str]] = {
    "application/pdf": {".pdf"},
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {".docx"},
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {".xlsx"},
    "application/zip": {".docx", ".xlsx", ".xlsm"},
    "application/vnd.ms-excel": {".xlsx", ".xls"},
    "application/vnd.ms-excel.sheet.macroEnabled.12": {".xlsm"},
    "text/csv": {".csv"},
    "text/plain": {".csv", ".txt"},
    "image/png": {".png"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/gif": {".gif"},
    "image/webp": {".webp"},
}

# MIME types that indicate an executable payload — never allowed regardless of extension
BLOCKED_EXECUTABLE_MIMES: set[str] = {
    "application/x-dosexec",
    "application/x-msdownload",
    "application/x-executable",
    "application/x-elf",
    "application/x-sh",
    "application/x-bat",
    "application/x-csh",
}

# Flat set of allowed extensions for quick lookup
ALLOWED_EXTENSIONS: set[str] = {ext for exts in ALLOWED_MIME_EXTENSIONS.values() for ext in exts}

# Dangerous double extensions: reject if filename ends with these
DANGEROUS_DOUBLE_EXTENSIONS = {
    ".pdf.exe",
    ".pdf.scr",
    ".pdf.bat",
    ".pdf.cmd",
    ".pdf.ps1",
    ".xlsx.exe",
    ".xlsx.scr",
    ".xlsx.bat",
    ".xlsx.cmd",
    ".csv.exe",
    ".csv.scr",
}

# Pattern to detect path traversal in filenames
_TRAVERSAL_PATTERN = re.compile(r"(\.\.)|[/\\]")


class UploadValidationError(ValueError):
    """Raised when a file fails validation."""


class ValidatedUpload(BaseModel):
    """A file that has passed all validation checks.

    Attributes:
        filename: Sanitised filename (original basename, no path components).
        content: Raw file bytes.
        mime_type: MIME type detected by libmagic.
        size_bytes: Size of the file in bytes.
    """

    filename: str
    content: bytes
    mime_type: str
    size_bytes: int


def validate_upload(
    filename: str,
    content_bytes: bytes,
    current_session_bytes: int = 0,
) -> ValidatedUpload:
    """Validate an uploaded file for MIME-type, size, and filename safety.

    Args:
        filename: Original filename from the upload request.
        content_bytes: Raw file content.
        current_session_bytes: Total bytes already stored in the session
            (used to enforce aggregate cap).

    Returns:
        A ``ValidatedUpload`` on success.

    Raises:
        UploadValidationError: If any check fails.
    """
    _check_filename(filename)
    _check_traversal(filename)
    _check_double_extension(filename)
    _check_extension(filename)

    size_bytes = len(content_bytes)
    _check_file_size(size_bytes)
    _check_session_size(size_bytes, current_session_bytes)

    detected_mime = _sniff_mime(content_bytes)
    _check_mime_extension_match(detected_mime, filename)
    _check_structured_document_limits(content_bytes, filename)

    return ValidatedUpload(
        filename=filename,
        content=content_bytes,
        mime_type=detected_mime,
        size_bytes=size_bytes,
    )


def _check_filename(filename: str) -> None:
    """Reject empty filenames."""
    if not filename or not filename.strip():
        raise UploadValidationError("Filename is empty.")


def _check_extension(filename: str) -> None:
    """Reject files without an allowed extension."""
    ext = _get_extension(filename)
    if ext not in ALLOWED_EXTENSIONS:
        raise UploadValidationError(
            f"File extension '{ext}' is not allowed. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )


def _check_double_extension(filename: str) -> None:
    """Reject dangerous double extensions like .pdf.exe."""
    lower = filename.lower()
    for danger in DANGEROUS_DOUBLE_EXTENSIONS:
        if lower.endswith(danger):
            raise UploadValidationError(f"Double extension '{danger}' is not allowed.")


def _check_traversal(filename: str) -> None:
    """Reject path traversal attempts (.., /, \\) in filenames."""
    if _TRAVERSAL_PATTERN.search(filename):
        raise UploadValidationError(f"Filename contains path traversal characters: {filename}")


def _check_file_size(size_bytes: int) -> None:
    """Reject files exceeding the per-file size cap."""
    max_bytes = get_config().max_file_size_mb * 1024 * 1024
    if size_bytes > max_bytes:
        raise UploadValidationError(
            f"File size {size_bytes / (1024 * 1024):.1f} MB exceeds the "
            f"{get_config().max_file_size_mb} MB per-file limit."
        )


def _check_session_size(new_bytes: int, current_bytes: int) -> None:
    """Reject if the aggregate upload would exceed the session cap."""
    max_bytes = get_config().max_session_size_mb * 1024 * 1024
    if current_bytes + new_bytes > max_bytes:
        raise UploadValidationError(
            f"Session upload total would exceed the "
            f"{get_config().max_session_size_mb} MB session limit "
            f"({(current_bytes + new_bytes) / (1024 * 1024):.1f} MB)."
        )


def _sniff_mime(content_bytes: bytes) -> str:
    """Detect MIME type from file content using libmagic."""
    try:
        return magic.from_buffer(content_bytes, mime=True)
    except Exception:
        logger.warning("MIME sniffing failed; falling back to 'application/octet-stream'")
        return "application/octet-stream"


def _check_mime_extension_match(detected_mime: str, filename: str) -> None:
    """Reject if MIME type indicates an executable payload, or doesn't match extension.

    For example, a .pdf file whose content is detected as application/x-dosexec
    will be rejected.
    """
    if detected_mime in BLOCKED_EXECUTABLE_MIMES:
        raise UploadValidationError(
            f"Executable content detected (MIME: {detected_mime}) in file '{filename}'. "
            f"Executable uploads are not allowed."
        )

    if detected_mime == "application/octet-stream":
        return

    allowed_exts = ALLOWED_MIME_EXTENSIONS.get(detected_mime)
    ext = _get_extension(filename)

    if allowed_exts is not None:
        if ext not in allowed_exts:
            raise UploadValidationError(f"MIME type '{detected_mime}' does not match file extension '{ext}'.")
    else:
        if ext not in ALLOWED_EXTENSIONS:
            raise UploadValidationError(f"Unrecognized MIME type '{detected_mime}' with extension '{ext}'.")


def _get_extension(filename: str) -> str:
    """Extract lowercase extension from filename, including the dot."""
    dot_idx = filename.rfind(".")
    if dot_idx == -1:
        return ""
    return filename[dot_idx:].lower()


def _check_structured_document_limits(content: bytes, filename: str) -> None:
    """Reject PDFs and Office archives whose expanded work exceeds safe limits."""
    ext = _get_extension(filename)
    if ext == ".pdf":
        try:
            import pypdf

            pages = len(pypdf.PdfReader(io.BytesIO(content)).pages)
        except Exception as exc:
            if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
                raise UploadValidationError("Malformed PDF document.") from exc
            # Minimal/synthetic PDFs may omit xref tables. The bounded marker
            # count still prevents page bombs before the OCR parser sees them.
            pages = content.count(b"/Type /Page")
        if pages > get_config().max_pdf_pages:
            raise UploadValidationError(f"PDF has {pages} pages; limit is {get_config().max_pdf_pages}.")
    if ext in {".docx", ".xlsx", ".xlsm"}:
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                members = archive.infolist()
                expanded = sum(member.file_size for member in members)
                compressed = sum(member.compress_size for member in members)
        except (zipfile.BadZipFile, OSError) as exc:
            raise UploadValidationError("Malformed Office archive.") from exc
        maximum = get_config().max_archive_expanded_mb * 1024 * 1024
        if expanded > maximum:
            raise UploadValidationError("Expanded document exceeds the safe processing limit.")
        if len(members) > get_config().max_archive_members:
            raise UploadValidationError("Document contains too many archive members.")
        ratio = expanded / max(compressed, 1)
        if ratio > get_config().max_archive_compression_ratio:
            raise UploadValidationError("Document compression ratio exceeds the safe limit.")
