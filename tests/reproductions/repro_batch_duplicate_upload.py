"""Reproduce duplicate batch uploads across picker and drop actions."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for path in (ROOT_DIR, SRC_DIR):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)

import app.main as app_main
from app.uploads.validate import ValidatedUpload


class FakeBatchFiles:
    """In-memory replacement for the batch file table."""

    def __init__(self) -> None:
        """Initialize an empty table."""

        self.rows: list[dict[str, object]] = []
        self.next_id = 1

    def insert(self, **kwargs: object) -> dict[str, object]:
        """Insert a fake row.

        Args:
            **kwargs: Persisted batch-file fields.

        Returns:
            Inserted row.
        """

        row = {"id": self.next_id, **kwargs}
        self.next_id += 1
        self.rows.append(row)
        return row


def _install_fakes(fake_table: FakeBatchFiles) -> dict[str, object]:
    """Patch upload dependencies so the endpoint can run without disk I/O.

    Args:
        fake_table: In-memory table used by the route.

    Returns:
        Original dependency values for restoration.
    """

    originals = {
        "batch_files": app_main.batch_files,
        "get_session_batch_files": app_main.get_session_batch_files,
        "validate_upload": app_main.validate_upload,
        "create_declaration_intake_record": app_main.create_declaration_intake_record,
        "_emit_upload_analytics": app_main._emit_upload_analytics,
    }

    def fake_get_session_batch_files(session_id: str) -> list[dict[str, object]]:
        """Return fake rows scoped to the requested session."""

        return [row for row in fake_table.rows if row.get("session_id") == session_id]

    def fake_validate_upload(
        filename: str,
        content: bytes,
        current_session_bytes: int = 0,
    ) -> ValidatedUpload:
        """Return a validated upload without MIME sniffing."""

        return ValidatedUpload(
            filename=filename,
            content=content,
            mime_type="application/pdf",
            size_bytes=len(content),
        )

    def fake_create_declaration_intake_record(**kwargs: object) -> SimpleNamespace:
        """Return stable intake metadata for fake uploads."""

        content = kwargs["content"]
        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        checksum = hashlib.sha256(content).hexdigest()
        evidence_id = f"ev-{len(fake_table.rows) + 1}"
        return SimpleNamespace(
            checksum_sha256=checksum,
            source_type="commercial_invoice",
            upload_actor=kwargs.get("upload_actor") or "actor",
            intake_job_id=kwargs.get("intake_job_id") or "job",
            evidence_id=evidence_id,
            mime_type=kwargs["mime_type"],
            size_bytes=len(content),
            storage_uri="",
            lineage_json=lambda: "{}",
        )

    app_main.batch_files = fake_table
    app_main.get_session_batch_files = fake_get_session_batch_files
    app_main.validate_upload = fake_validate_upload
    app_main.create_declaration_intake_record = fake_create_declaration_intake_record
    app_main._emit_upload_analytics = lambda **_kwargs: None
    return originals


def _restore_fakes(originals: dict[str, object]) -> None:
    """Restore patched upload dependencies.

    Args:
        originals: Values returned by `_install_fakes`.

    Returns:
        None.
    """

    app_main.batch_files = originals["batch_files"]
    app_main.get_session_batch_files = originals["get_session_batch_files"]
    app_main.validate_upload = originals["validate_upload"]
    app_main.create_declaration_intake_record = originals["create_declaration_intake_record"]
    app_main._emit_upload_analytics = originals["_emit_upload_analytics"]


def main() -> None:
    """Run the duplicate upload reproduction."""

    fake_table = FakeBatchFiles()
    originals = _install_fakes(fake_table)
    try:
        client = TestClient(app_main.app)
        upload = {"files": ("inv_1.pdf", b"same-content", "application/pdf")}
        first = client.post("/batch/upload", files=upload)
        second = client.post(
            "/batch/upload",
            files={"files": ("inv_1.pdf", b"same-content", "application/pdf")},
        )

        assert first.status_code == 200
        assert second.status_code == 200
        assert len(fake_table.rows) == 1, (
            "Uploading the same file through picker and drop should keep one "
            f"queue row, got {len(fake_table.rows)}."
        )
    finally:
        _restore_fakes(originals)


if __name__ == "__main__":
    main()
