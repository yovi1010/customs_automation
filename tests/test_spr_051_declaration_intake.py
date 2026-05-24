"""Tests for SPR-051 declaration document intake lineage."""

from __future__ import annotations

import json
import os
import threading
from io import BytesIO

import pytest
from fastcore.xml import to_xml
from fasthtml.common import database
from openpyxl import load_workbook

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import app.main as app_main
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    FileQueueItem,
    _add_batch_file_column,
    _is_duplicate_column_error,
)
from customs_assistant.batch.export import generate_excel
from customs_assistant.batch.models import ProcessedLineItem, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.declaration_intake import (
    create_declaration_intake_record,
    declaration_intake_job_id,
    declaration_upload_actor,
    infer_declaration_source_type,
)


def test_declaration_intake_record_adds_checksum_job_and_lineage() -> None:
    """Uploaded declaration files receive immutable evidence lineage."""

    intake_job_id = declaration_intake_job_id("session-123", nonce="upload-1")
    record = create_declaration_intake_record(
        filename="commercial_invoice.pdf",
        content=b"%PDF-1.4 invoice",
        mime_type="application/pdf",
        session_id="session-123",
        intake_job_id=intake_job_id,
        upload_sequence=1,
    )

    lineage = json.loads(record.lineage_json())
    assert record.source_type == "invoice"
    assert record.intake_job_id == intake_job_id
    assert record.evidence_id.startswith("ev-")
    assert record.upload_actor == declaration_upload_actor("session-123")
    assert "session-123" not in record.upload_actor
    assert record.checksum_sha256 == lineage["checksum_sha256"]
    assert lineage["source_type"] == "invoice"
    assert lineage["upload_sequence"] == 1
    assert lineage["storage_uri"] == (
        f"sqlite://batch_files/{intake_job_id}/{record.evidence_id}/commercial_invoice.pdf"
    )


def test_declaration_intake_ids_are_unique_per_batch_and_duplicate_file() -> None:
    """Intake and evidence identifiers stay distinct for duplicate uploads."""

    first_job_id = declaration_intake_job_id("session-123", nonce="upload-1")
    second_job_id = declaration_intake_job_id("session-123", nonce="upload-2")

    assert first_job_id != second_job_id

    first_record = create_declaration_intake_record(
        filename="invoice.pdf",
        content=b"%PDF-1.4 same",
        mime_type="application/pdf",
        session_id="session-123",
        intake_job_id=first_job_id,
        upload_sequence=1,
    )
    duplicate_record = create_declaration_intake_record(
        filename="invoice.pdf",
        content=b"%PDF-1.4 same",
        mime_type="application/pdf",
        session_id="session-123",
        intake_job_id=first_job_id,
        upload_sequence=2,
    )

    assert first_record.evidence_id != duplicate_record.evidence_id
    assert first_record.storage_uri != duplicate_record.storage_uri


def test_declaration_lineage_models_are_frozen() -> None:
    """Persisted evidence metadata cannot be mutated after validation."""

    record = create_declaration_intake_record(
        filename="commercial_invoice.pdf",
        content=b"%PDF-1.4 invoice",
        mime_type="application/pdf",
        session_id="session-123",
        intake_job_id="decl-test",
    )

    with pytest.raises(Exception, match="frozen"):
        record.lineage.upload_actor = "session:tampered"


def test_declaration_intake_infers_supported_source_types() -> None:
    """Common declaration document names map to stable source types."""

    assert infer_declaration_source_type("packing-list.xlsx") == "packing_list"
    assert infer_declaration_source_type("air_waybill.pdf") == "transport_document"
    assert infer_declaration_source_type("supplier_declaration.pdf") == "supplier_declaration"
    assert infer_declaration_source_type("bom.csv") == "bom"
    assert infer_declaration_source_type("sku_master.xlsx") == "product_master"


def test_file_queue_item_hides_lineage_metadata_during_upload() -> None:
    """Batch queue rows keep lineage metadata out of the upload-phase row."""

    set_lang("en")
    html = to_xml(
        FileQueueItem(
            {
                "id": 42,
                "filename": "supplier_declaration.pdf",
                "is_primary": False,
                "checksum_sha256": "abcd1234efef5678",
                "source_type": "supplier_declaration",
                "evidence_id": "ev-123",
                "intake_job_id": "decl-456",
                "upload_actor": "session_actor:reviewer",
                "size_bytes": 2048,
                "immutable_lineage_json": json.dumps(
                    {"captured_at": "2026-05-21T10:30:00+00:00"}
                ),
            }
        )
    )

    assert "Supplier Declaration" in html
    assert "Technical Details" not in html
    assert "abcd1234efef" not in html
    assert "ev-123" not in html
    assert "decl-456" not in html
    assert "session_actor:reviewer" not in html
    assert "2026-05-21 10:30:00" not in html
    assert "2.0 KB" in html


def test_primary_selection_refuses_cross_session_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set-primary only mutates files visible in the active session."""

    class FakeBatchFiles:
        def __init__(self) -> None:
            self.updates: list[tuple[int, bool]] = []

        def update(self, payload: dict[str, bool], row_id: int) -> None:
            self.updates.append((row_id, payload["is_primary"]))

    fake_table = FakeBatchFiles()
    monkeypatch.setattr(app_main, "batch_files", fake_table)
    monkeypatch.setattr(
        app_main,
        "get_session_batch_files",
        lambda session_id: [
            {"id": 10, "session_id": session_id, "is_primary": True},
            {"id": 11, "session_id": session_id, "is_primary": False},
        ],
    )

    assert app_main._set_primary_batch_file("session-a", 999) is False
    assert fake_table.updates == []

    assert app_main._set_primary_batch_file("session-a", 11) is True
    assert fake_table.updates == [(10, False), (11, False), (11, True)]


def test_stream_lookup_is_session_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Raw uploaded bytes are only returned for the owning session."""

    monkeypatch.setattr(
        app_main,
        "get_session_batch_files",
        lambda session_id: [
            {"id": 10, "session_id": session_id, "filename": "owned.pdf", "content": b"owned"}
        ],
    )

    assert app_main._get_session_batch_file("session-a", 10) is not None
    assert app_main._get_session_batch_file("session-a", 999) is None


def test_uploaded_invoice_carries_validated_declaration_lineage() -> None:
    """Downstream batch jobs receive persisted evidence lineage contracts."""

    record = create_declaration_intake_record(
        filename="commercial_invoice.pdf",
        content=b"%PDF-1.4 invoice",
        mime_type="application/pdf",
        session_id="session-123",
        intake_job_id="decl-test",
    )
    lineages = app_main._declaration_lineage_for_files(
        [{"id": 1, "immutable_lineage_json": record.lineage_json()}]
    )

    invoice = UploadedInvoice(
        filename="commercial_invoice.pdf",
        file_type="pdf",
        raw_content=b"%PDF-1.4 invoice",
        declaration_evidence_lineage=lineages,
    )

    assert invoice.declaration_evidence_lineage[0].evidence_id == record.evidence_id
    assert invoice.declaration_evidence_lineage[0].checksum_sha256 == record.checksum_sha256


def test_batch_job_and_export_retain_declaration_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Processing jobs and audit exports keep intake lineage references."""

    record = create_declaration_intake_record(
        filename="commercial_invoice.pdf",
        content=b"%PDF-1.4 invoice",
        mime_type="application/pdf",
        session_id="session-123",
        intake_job_id="decl-test",
    )
    invoice = UploadedInvoice(
        filename="commercial_invoice.pdf",
        file_type="pdf",
        raw_content=b"%PDF-1.4 invoice",
        declaration_evidence_lineage=[record.lineage],
    )
    processor = BatchProcessor.__new__(BatchProcessor)
    processor.jobs = {}
    processor._lock = threading.Lock()

    class FakeThread:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def start(self) -> None:
            pass

    monkeypatch.setattr(processor, "_cleanup_stale_jobs", lambda max_age_minutes=120: None)
    monkeypatch.setattr("customs_assistant.batch.processor.threading.Thread", FakeThread)

    job_id = processor.submit_job(invoice)
    job = processor.jobs[job_id]
    item = ProcessedLineItem(
        line_number=1,
        description="Widget",
        declaration_evidence_ids=[record.evidence_id],
        declaration_source_types=[record.source_type],
        declaration_lineage_json=[record.lineage_json()],
    )

    assert job.declaration_evidence_lineage[0].evidence_id == record.evidence_id

    workbook = load_workbook(BytesIO(generate_excel([item])))
    audit_sheet = workbook["Decision Audit"]
    headers = [
        audit_sheet.cell(row=1, column=column).value
        for column in range(1, audit_sheet.max_column + 1)
    ]
    evidence_col = headers.index("Declaration Evidence IDs") + 1
    source_col = headers.index("Declaration Source Types") + 1
    lineage_col = headers.index("Declaration Lineage JSON") + 1

    assert audit_sheet.cell(row=2, column=evidence_col).value == record.evidence_id
    assert audit_sheet.cell(row=2, column=source_col).value == "invoice"
    assert record.evidence_id in audit_sheet.cell(row=2, column=lineage_col).value
    workbook.close()


def test_batch_file_helpers_use_real_session_scoped_db(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Session-scoped file lookup and primary updates work against real rows."""

    db = database(str(tmp_path / "batch_files_test.db"))
    table = db.t.batch_files
    table.create(
        id=int,
        filename=str,
        content=bytes,
        is_primary=bool,
        session_id=str,
        checksum_sha256=str,
        source_type=str,
        upload_actor=str,
        intake_job_id=str,
        evidence_id=str,
        mime_type=str,
        size_bytes=int,
        storage_uri=str,
        immutable_lineage_json=str,
        pk="id",
    )
    own_record = create_declaration_intake_record(
        filename="own.pdf",
        content=b"%PDF-1.4 own",
        mime_type="application/pdf",
        session_id="session-a",
        intake_job_id="decl-a",
    )
    other_record = create_declaration_intake_record(
        filename="other.pdf",
        content=b"%PDF-1.4 other",
        mime_type="application/pdf",
        session_id="session-b",
        intake_job_id="decl-b",
    )
    table.insert(
        filename="own.pdf",
        content=b"%PDF-1.4 own",
        is_primary=True,
        session_id="session-a",
        checksum_sha256=own_record.checksum_sha256,
        source_type=own_record.source_type,
        upload_actor=own_record.upload_actor,
        intake_job_id=own_record.intake_job_id,
        evidence_id=own_record.evidence_id,
        mime_type=own_record.mime_type,
        size_bytes=own_record.size_bytes,
        storage_uri=own_record.storage_uri or "",
        immutable_lineage_json=own_record.lineage_json(),
    )
    table.insert(
        filename="other.pdf",
        content=b"%PDF-1.4 other",
        is_primary=True,
        session_id="session-b",
        checksum_sha256=other_record.checksum_sha256,
        source_type=other_record.source_type,
        upload_actor=other_record.upload_actor,
        intake_job_id=other_record.intake_job_id,
        evidence_id=other_record.evidence_id,
        mime_type=other_record.mime_type,
        size_bytes=other_record.size_bytes,
        storage_uri=other_record.storage_uri or "",
        immutable_lineage_json=other_record.lineage_json(),
    )
    own_id = next(table.rows_where("session_id = ?", ["session-a"]))["id"]
    other_id = next(table.rows_where("session_id = ?", ["session-b"]))["id"]
    monkeypatch.setattr(app_main, "batch_files", table)
    monkeypatch.setattr(
        app_main,
        "get_session_batch_files",
        lambda session_id: table.rows_where("session_id = ?", [session_id], order_by="id"),
    )

    assert app_main._get_session_batch_file("session-a", own_id) is not None
    assert app_main._get_session_batch_file("session-a", other_id) is None
    assert app_main._set_primary_batch_file("session-a", other_id) is False


def test_batch_schema_migration_ignores_duplicate_column_races(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Existing-DB migrations tolerate another worker adding the same column."""

    class DuplicateColumnDb:
        def execute(self, sql: str) -> None:
            raise RuntimeError("duplicate column name: checksum_sha256")

    class BrokenDb:
        def execute(self, sql: str) -> None:
            raise RuntimeError("database is locked")

    import app.pages.batch.fasthtml_routes as batch_routes

    assert _is_duplicate_column_error(RuntimeError("duplicate column name: foo")) is True

    monkeypatch.setattr(batch_routes, "db", DuplicateColumnDb())
    _add_batch_file_column("checksum_sha256", "TEXT")

    monkeypatch.setattr(batch_routes, "db", BrokenDb())
    with pytest.raises(RuntimeError, match="database is locked"):
        _add_batch_file_column("checksum_sha256", "TEXT")
