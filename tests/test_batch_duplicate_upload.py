"""Tests for duplicate batch file upload protection."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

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


@pytest.fixture()
def fake_upload_table(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBatchFiles]:
    """Patch batch upload persistence with an in-memory table.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        Fake batch-files table populated by upload requests.
    """

    fake_table = FakeBatchFiles()

    def fake_get_session_batch_files(session_id: str) -> list[dict[str, object]]:
        """Return rows scoped to the active session."""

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
        """Return deterministic declaration intake metadata."""

        content = kwargs["content"]
        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        checksum = hashlib.sha256(content).hexdigest()
        return SimpleNamespace(
            checksum_sha256=checksum,
            source_type="commercial_invoice",
            upload_actor=kwargs.get("upload_actor") or "actor",
            intake_job_id=kwargs.get("intake_job_id") or "job",
            evidence_id=f"ev-{len(fake_table.rows) + 1}",
            mime_type=kwargs["mime_type"],
            size_bytes=len(content),
            storage_uri="",
            lineage_json=lambda: "{}",
        )

    monkeypatch.setattr(app_main, "batch_files", fake_table)
    monkeypatch.setattr(app_main, "get_session_batch_files", fake_get_session_batch_files)
    monkeypatch.setattr(app_main, "validate_upload", fake_validate_upload)
    monkeypatch.setattr(
        app_main,
        "create_declaration_intake_record",
        fake_create_declaration_intake_record,
    )
    monkeypatch.setattr(app_main, "_emit_upload_analytics", lambda **_kwargs: None)

    yield fake_table


def test_batch_upload_skips_duplicate_file_from_second_request(
    fake_upload_table: FakeBatchFiles,
) -> None:
    """Picker upload followed by drop upload keeps a single queue row."""

    client = TestClient(app_main.app)
    first = client.post(
        "/batch/upload",
        files={"files": ("inv_1.pdf", b"same-content", "application/pdf")},
    )
    second = client.post(
        "/batch/upload",
        files={"files": ("inv_1.pdf", b"same-content", "application/pdf")},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert [row["filename"] for row in fake_upload_table.rows] == ["inv_1.pdf"]


def test_batch_upload_skips_duplicate_file_within_same_request(
    fake_upload_table: FakeBatchFiles,
) -> None:
    """A multipart request with the same file twice inserts only one row."""

    client = TestClient(app_main.app)
    response = client.post(
        "/batch/upload",
        files=[
            ("files", ("inv_1.pdf", b"same-content", "application/pdf")),
            ("files", ("inv_1.pdf", b"same-content", "application/pdf")),
        ],
    )

    assert response.status_code == 200
    assert [row["filename"] for row in fake_upload_table.rows] == ["inv_1.pdf"]


def test_batch_upload_allows_same_filename_when_content_differs(
    fake_upload_table: FakeBatchFiles,
) -> None:
    """A revised file with the same name but different bytes is still accepted."""

    client = TestClient(app_main.app)
    client.post(
        "/batch/upload",
        files={"files": ("inv_1.pdf", b"first-version", "application/pdf")},
    )
    client.post(
        "/batch/upload",
        files={"files": ("inv_1.pdf", b"second-version", "application/pdf")},
    )

    assert [row["filename"] for row in fake_upload_table.rows] == [
        "inv_1.pdf",
        "inv_1.pdf",
    ]
    assert fake_upload_table.rows[0]["is_primary"] is True
    assert fake_upload_table.rows[1]["is_primary"] is False
