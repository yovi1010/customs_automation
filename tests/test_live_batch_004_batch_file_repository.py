"""Acceptance coverage for concurrency-safe raw batch-file persistence."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from itsdangerous import TimestampSigner
from starlette.testclient import TestClient

from app.db.batch_files import BatchFileRepository

if TYPE_CHECKING:
    from pathlib import Path


def _insert_packet(
    repository: BatchFileRepository,
    *,
    owner_id: str,
    tenant_id: str = "default",
    count: int = 20,
) -> list[int]:
    """Insert a synthetic packet and return its row identifiers."""

    row_ids: list[int] = []
    for index in range(count):
        row = repository.insert(
            filename=(
                "commercial_invoice.pdf" if index == 0 else f"support_{index}.pdf"
            ),
            content=f"%PDF-1.4\nsynthetic-{index}".encode(),
            is_primary=index == 0,
            session_id=owner_id,
            tenant_id=tenant_id,
            checksum_sha256=f"checksum-{index}",
            source_type="commercial_invoice" if index == 0 else "supporting_document",
            upload_actor="synthetic-test",
            intake_job_id="synthetic-packet",
            evidence_id=f"evidence-{index}",
            mime_type="application/pdf",
            size_bytes=24,
            storage_uri="",
            immutable_lineage_json="{}",
            review_state_json="",
        )
        row_ids.append(int(row["id"]))
    return row_ids


def _client_session_id(client: TestClient) -> str:
    """Initialize and decode the test client's signed session ID."""

    client.get("/batch")
    cookie = client.cookies.get("session_")
    assert cookie
    encoded = TimestampSigner("customs-assistant-dev-secret").unsign(cookie)
    return str(json.loads(base64.b64decode(encoded))["session_id"])


def test_repository_uses_wal_busy_timeout_and_no_shared_connection(tmp_path: Path) -> None:
    """Repository policy must be explicit and connections must remain operation-local."""

    repository = BatchFileRepository(tmp_path / "batch_files.sqlite", busy_timeout_ms=4321)

    policy = repository.storage_policy()

    assert policy.journal_mode == "wal"
    assert policy.busy_timeout_ms == 4321
    assert policy.transaction_mode == "IMMEDIATE"
    assert not hasattr(repository, "connection")
    assert not hasattr(repository, "cursor")


def test_repository_parallel_twenty_document_access_is_atomic_and_owner_scoped(
    tmp_path: Path,
) -> None:
    """Concurrent reads and writes must preserve one primary and owner isolation."""

    repository = BatchFileRepository(tmp_path / "batch_files.sqlite")
    owner_a_ids = _insert_packet(repository, owner_id="owner-a")
    owner_b_ids = _insert_packet(repository, owner_id="owner-b", count=2)
    other_tenant_ids = _insert_packet(
        repository, owner_id="owner-a", tenant_id="tenant-b", count=2
    )

    def access(index: int) -> tuple[int, int, bool]:
        target_id = owner_a_ids[index % len(owner_a_ids)]
        repository.update_for_owner(
            "owner-a",
            target_id,
            {"review_state_json": json.dumps({"reviewed": index})},
        )
        primary_updated = repository.set_primary_for_owner("owner-a", target_id)
        row = repository.get_for_owner("owner-a", target_id)
        return index, len(repository.list_for_owner("owner-a")), bool(
            primary_updated and row
        )

    with ThreadPoolExecutor(max_workers=12) as executor:
        results = list(executor.map(access, range(80)))

    assert len(results) == 80
    owner_a_rows = repository.list_for_owner("owner-a")
    assert len(owner_a_rows) == 20
    assert sum(bool(row["is_primary"]) for row in owner_a_rows) == 1
    assert repository.get_for_owner("owner-b", owner_a_ids[0]) is None
    assert repository.update_for_owner(
        "owner-b", owner_a_ids[0], {"review_state_json": "cross-owner"}
    ) is False
    assert repository.set_primary_for_owner("owner-b", owner_a_ids[0]) is False
    assert repository.delete_for_owner("owner-b", owner_a_ids[0]) is False
    assert [int(row["id"]) for row in repository.list_for_owner("owner-b")] == owner_b_ids
    assert repository.get_for_owner("owner-a", other_tenant_ids[0]) is None
    assert [
        int(row["id"])
        for row in repository.list_for_owner("owner-a", tenant_id="tenant-b")
    ] == other_tenant_ids


def test_parallel_batch_routes_have_no_connection_thread_failures(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Verify, stream, primary, and OCR progress routes tolerate concurrent access."""

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    import app.main as app_main
    import app.pages.batch.fasthtml_routes as batch_routes

    repository = BatchFileRepository(tmp_path / "batch_files.sqlite")
    monkeypatch.setattr(app_main, "batch_files", repository)
    monkeypatch.setattr(batch_routes, "batch_files", repository)

    async def fake_ocr(row: object, _session_id: str) -> str:
        await asyncio.sleep(0)
        filename = row.get("filename", "") if isinstance(row, Mapping) else ""
        return f"OCR TEXT FOR {filename}"

    monkeypatch.setattr(app_main, "_ocr_and_triage_batch_file", fake_ocr)

    with TestClient(app_main.app) as client:
        session_id = _client_session_id(client)
        row_ids = _insert_packet(repository, owner_id=session_id)
        for row in repository.list_for_owner(session_id):
            app_main._ocr_cache[int(row["id"])] = f"OCR TEXT FOR {row['filename']}"

        requests = []
        for row_id in row_ids:
            requests.extend(
                [
                    ("GET", f"/batch/file/{row_id}/stream"),
                    ("GET", f"/batch/verify/{row_id}"),
                    ("POST", f"/batch/file/{row_id}/primary"),
                    ("GET", "/batch/ocr/run"),
                ]
            )

        def make_request(spec: tuple[str, str]) -> tuple[int, str]:
            response = client.request(spec[0], spec[1])
            return response.status_code, response.text[:200]

        try:
            with ThreadPoolExecutor(max_workers=12) as executor:
                responses = list(executor.map(make_request, requests))
        finally:
            for row_id in row_ids:
                app_main._ocr_cache.pop(row_id, None)

    assert len(responses) == 80
    assert all(status < 500 for status, _body in responses)
    assert not any("thread" in body.lower() and "connection" in body.lower() for _, body in responses)
    rows = repository.list_for_owner(session_id)
    assert len(rows) == 20
    assert sum(bool(row["is_primary"]) for row in rows) == 1

    with TestClient(app_main.app) as other_client:
        _client_session_id(other_client)
        assert other_client.get(f"/batch/file/{row_ids[0]}/stream").status_code == 404
        assert other_client.delete(f"/batch/file/{row_ids[0]}/delete").status_code == 404
        other_client.post(f"/batch/file/{row_ids[0]}/primary")
    assert len(repository.list_for_owner(session_id)) == 20
