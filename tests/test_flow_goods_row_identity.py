"""Regression coverage for Draft edits keyed to reviewed source rows."""

from __future__ import annotations

from starlette.testclient import TestClient

from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    ProcessedLineItem,
)
from customs_assistant.batch.processor import BatchProcessor
from tests.batch_session_scope import bind_job_to_client
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def test_draft_goods_route_edits_explicit_source_row_without_creating_a_row(
    monkeypatch,
) -> None:
    """A normalized item ID must not become a new reviewed source row."""

    import app.main as app_main

    fixture = build_happy_path_golden_packet()
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    source_lines = fixture.document_bundle.declaration_facts.goods.lines
    job = BatchJob(
        job_id="flow-goods-source-id",
        document_bundle=fixture.document_bundle,
        document_validation_report=fixture.validation_report,
        normalized_declaration_lines=fixture.normalized_lines,
        items=[
            ProcessedLineItem(
                line_number=index,
                line_id=normalized.line_id,
                source_line_id=normalized.source_line_id,
                description=normalized.description,
                quantity=normalized.quantity,
                unit=normalized.unit,
                status=ItemStatus.SUCCESS,
            )
            for index, normalized in enumerate(fixture.normalized_lines, start=1)
        ],
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        ledger, command_log = initialize_packet_review_state(
            packet_id=job.job_id,
            owner_id=job.owner_id,
            bundle=fixture.document_bundle,
            validation_report=fixture.validation_report,
        )
        job.packet_snapshot_ledger = ledger
        job.packet_review_command_log = command_log
        processor.jobs[job.job_id] = job

        first = client.post(
            f"/batch/flow/{job.job_id}/line/1/goods",
            data={"field": "description", "value": "Reviewed synthetic HDPE resin"},
        )
        retry = client.post(
            f"/batch/flow/{job.job_id}/line/1/goods",
            data={"field": "description", "value": "Reviewed synthetic HDPE resin"},
        )
        stored = processor.get_job(
            job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )

    assert first.status_code == 200
    assert retry.status_code == 200
    assert stored is not None
    assert stored.packet_snapshot_ledger is not None
    assert stored.packet_review_command_log is not None
    reloaded = BatchJob.model_validate_json(stored.model_dump_json())
    rows = reloaded.packet_snapshot_ledger.current_snapshot.reviewed_rows
    assert [row.line_id for row in rows] == [line.line_id for line in source_lines]
    assert rows[0].description == "Reviewed synthetic HDPE resin"
    assert rows[1].description == source_lines[1].description.value
    assert len(stored.packet_review_command_log.commands) == 1


def test_draft_goods_route_rejects_unknown_source_without_partial_mutation(
    monkeypatch,
) -> None:
    """A bad source reference must not change the visible item or snapshot."""

    import app.main as app_main

    fixture = build_happy_path_golden_packet()
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = BatchJob(
        job_id="flow-goods-invalid-source",
        document_bundle=fixture.document_bundle,
        normalized_declaration_lines=fixture.normalized_lines,
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="decl-line-001",
                source_line_id="missing-source-row",
                description="Original synthetic description",
                status=ItemStatus.SUCCESS,
            )
        ],
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        ledger, command_log = initialize_packet_review_state(
            packet_id=job.job_id,
            owner_id=job.owner_id,
            bundle=fixture.document_bundle,
        )
        job.packet_snapshot_ledger = ledger
        job.packet_review_command_log = command_log
        processor.jobs[job.job_id] = job

        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/goods",
            data={"field": "description", "value": "Must not persist"},
        )
        stored = processor.get_job(
            job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )

    assert response.status_code == 200
    assert "source identity" in response.text
    assert stored is not None
    assert stored.items[0].description == "Original synthetic description"
    assert stored.packet_review_command_log is not None
    assert stored.packet_review_command_log.revision == 0


def test_draft_goods_route_rejects_duplicate_display_number(
    monkeypatch,
) -> None:
    """Presentation-number collisions cannot select an arbitrary source row."""

    import app.main as app_main

    fixture = build_happy_path_golden_packet()
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = BatchJob(
        job_id="flow-goods-duplicate-display",
        document_bundle=fixture.document_bundle,
        normalized_declaration_lines=fixture.normalized_lines,
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id=line.line_id,
                source_line_id=line.source_line_id,
                description=line.description,
                status=ItemStatus.SUCCESS,
            )
            for line in fixture.normalized_lines
        ],
    )

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        ledger, command_log = initialize_packet_review_state(
            packet_id=job.job_id,
            owner_id=job.owner_id,
            bundle=fixture.document_bundle,
        )
        job.packet_snapshot_ledger = ledger
        job.packet_review_command_log = command_log
        processor.jobs[job.job_id] = job

        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/goods",
            data={"field": "description", "value": "Must not choose a row"},
        )
        stored = processor.get_job(
            job.job_id,
            owner_id=job.owner_id,
            tenant_id=job.tenant_id,
        )

    assert response.status_code == 200
    assert "line number is ambiguous" in response.text
    assert stored is not None
    assert stored.packet_review_command_log is not None
    assert stored.packet_review_command_log.revision == 0
