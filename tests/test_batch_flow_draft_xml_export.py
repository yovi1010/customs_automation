"""Draft-screen XML/Excel export: best-effort BG415A, no snapshot gate."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest
from lxml import etree
from starlette.testclient import TestClient

from tests.batch_session_scope import bind_job_to_client

os.environ.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
os.environ.setdefault("OPENAI_API_KEY", "test-key")

from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.misv.bg415a.wip_export import (
    WorkInProgressBg415AExportError,
    build_work_in_progress_bg415a_xml,
)

GENERATED_AT = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)


def test_wip_xml_omits_empty_lrn_tin_and_lodging_office() -> None:
    """Incomplete draft state still serializes classified goods without fake IDs."""

    export = build_work_in_progress_bg415a_xml(
        _incomplete_job("wip-xml-unit"),
        generated_at=GENERATED_AT,
    )
    root = etree.fromstring(export.xml_bytes)

    assert export.xml_bytes.startswith(b"<?xml")
    assert root.tag == "BG415A"
    assert root.findtext("MessageType") == "BG415A"
    assert root.find("DECHEA/Lrn") is None
    assert root.find("DECLARANT") is None
    assert root.find("LODGINGOFFICE") is None
    item = root.find("./GOODSSHIPMENT/GOODITEM")
    assert item is not None
    assert item.findtext("Commodity/descriptionOfGoods") == "S-PVC resin grade K-67"
    assert item.findtext("Commodity/CommodityCode/harmonizedSystemSubheadingCode") == "390410"
    assert item.findtext("Commodity/CommodityCode/combinedNomenclatureCode") == "00"
    assert item.findtext("Commodity/CommodityCode/taricCode") == "25"
    assert item.findtext("ORIGIN/CountryOfOrigin") == "TR"


def test_wip_xml_requires_draft_lines() -> None:
    """Jobs without goods lines cannot emit an empty declaration body."""

    job = BatchJob(job_id="wip-xml-empty", status=JobStatus.COMPLETE)
    with pytest.raises(WorkInProgressBg415AExportError, match="no draft lines"):
        build_work_in_progress_bg415a_xml(job)


def test_draft_xml_route_returns_incomplete_bg415a(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /batch/flow/{job}/export/xml returns unsigned BG415A without snapshot_id."""

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.config import get_config, set_config

    previous = get_config()
    set_config(previous.model_copy(update={"feature_xml_export": False}))
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _incomplete_job("draft-xml-route")

    try:
        with TestClient(app_main.app) as client:
            job = bind_job_to_client(client, job)
            processor.jobs[job.job_id] = job
            response = client.get(f"/batch/flow/{job.job_id}/export/xml")
            snapshot = client.get(f"/batch/export/{job.job_id}/xml")
            excel = client.get(f"/batch/export/{job.job_id}/excel")
    finally:
        set_config(previous)

    assert response.status_code == 200
    assert "application/xml" in response.headers["content-type"]
    assert response.headers["x-bg415a-draft-only"] == "true"
    assert response.headers["x-bg415a-incomplete"] == "true"
    assert response.content.startswith(b"<?xml")
    assert b"BG415A" in response.content
    assert b"390410" in response.content
    assert b"<Lrn>" not in response.content
    assert snapshot.status_code == 404
    assert excel.status_code == 200
    assert excel.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def test_official_xml_route_still_requires_snapshot_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The snapshot export path stays gated when the feature flag is on."""

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.core.config import get_config, set_config

    previous = get_config()
    set_config(previous.model_copy(update={"feature_xml_export": True}))
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _incomplete_job("draft-xml-snapshot-gate")

    try:
        with TestClient(app_main.app) as client:
            job = bind_job_to_client(client, job)
            processor.jobs[job.job_id] = job
            response = client.get(f"/batch/export/{job.job_id}/xml")
    finally:
        set_config(previous)

    assert response.status_code == 409
    assert "approved declaration snapshot_id is required" in response.text


def _incomplete_job(job_id: str) -> BatchJob:
    """Return a draft job missing LRN, lodging office, and declarant TIN."""

    return BatchJob(
        job_id=job_id,
        status=JobStatus.COMPLETE,
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="line-001",
                description="S-PVC resin grade K-67",
                taric_code="3904100025",
                origin_country="TR",
                customs_value=22975.0,
                currency="EUR",
                status=ItemStatus.SUCCESS,
            )
        ],
    )
