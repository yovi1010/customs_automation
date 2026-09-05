"""Draft override route recalculates duty after TARIC/origin/percent edits."""

from __future__ import annotations

from customs_assistant.batch.models import (
    BatchJob,
    ItemStatus,
    JobStatus,
    ProcessedLineItem,
)
from tests.batch_session_scope import bind_job_to_client


def _complete_job(job_id: str) -> BatchJob:
    return BatchJob(
        job_id=job_id,
        owner_id="owner-1",
        status=JobStatus.COMPLETE,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="HDPE pipe",
                taric_code="3917219000",
                origin_country="DE",
                customs_value=25712.50,
                currency="EUR",
                duty_rate=None,
                status=ItemStatus.SUCCESS,
            )
        ],
    )


def test_origin_override_looks_up_duty_for_current_taric(
    monkeypatch,
) -> None:
    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    calls: list[tuple[str, str]] = []

    async def fake_refresh(item, *, duty_service=None, **_kwargs):
        calls.append((str(item.taric_code), str(item.origin_country)))
        item.duty_rate = 6.5
        item.duty_amount = 1671.31

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.refresh_line_duty_from_taric",
        fake_refresh,
    )
    job = _complete_job("flow-duty-origin-1")

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "origin", "value": "TR"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert response.status_code == 200
    assert 'id="flow-draft-body"' in response.text
    assert "6.5" in response.text
    assert calls == [("3917219000", "TR")]
    assert stored is not None
    assert stored.items[0].origin_country == "TR"
    assert stored.items[0].duty_rate == 6.5
    assert stored.items[0].duty_amount == 1671.31


def test_taric_override_looks_up_duty_for_current_origin(monkeypatch) -> None:
    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    calls: list[tuple[str, str]] = []

    async def fake_refresh(item, *, duty_service=None, **_kwargs):
        calls.append((str(item.taric_code), str(item.origin_country)))
        item.duty_rate = 5.5
        item.duty_amount = 1414.19

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.refresh_line_duty_from_taric",
        fake_refresh,
    )
    job = _complete_job("flow-duty-taric-1")

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "taric", "value": "3901209000"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert response.status_code == 200
    assert calls == [("3901209000", "DE")]
    assert stored is not None
    assert stored.items[0].taric_code == "3901209000"
    assert stored.items[0].duty_rate == 5.5


def test_taric_override_stores_zero_rate_for_new_code(monkeypatch) -> None:
    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    calls: list[tuple[str, str]] = []

    async def fake_refresh(item, *, duty_service=None, **_kwargs):
        calls.append((str(item.taric_code), str(item.origin_country)))
        item.duty_rate = 0.0
        item.duty_amount = 0.0

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.refresh_line_duty_from_taric",
        fake_refresh,
    )
    job = _complete_job("flow-duty-taric-zero")

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "taric", "value": "8703809000"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert response.status_code == 200
    assert calls == [("8703809000", "DE")]
    assert stored is not None
    assert stored.items[0].taric_code == "8703809000"
    assert stored.items[0].duty_rate == 0.0
    assert 'value="0"' in response.text


def test_manual_duty_percent_saves_without_taric_lookup(monkeypatch) -> None:
    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)

    async def fail_if_called(item, *, duty_service=None, **_kwargs):
        raise AssertionError("manual percent must not call TARIC")

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.refresh_line_duty_from_taric",
        fail_if_called,
    )
    job = _complete_job("flow-duty-manual-1")

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "duty", "value": "6,5"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert response.status_code == 200
    assert "flow-hint" in response.text
    assert stored is not None
    assert stored.items[0].duty_rate == 6.5
    assert stored.items[0].duty_rate_override == 6.5
    assert stored.items[0].duty_amount == 1671.31


def test_value_override_recomputes_amount_from_existing_rate(monkeypatch) -> None:
    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)

    async def fail_if_called(item, *, duty_service=None, **_kwargs):
        raise AssertionError("value edits must not call TARIC")

    monkeypatch.setattr(
        "app.pages.batch_flow.routes.refresh_line_duty_from_taric",
        fail_if_called,
    )
    job = _complete_job("flow-duty-value-1")
    job.items[0].duty_rate = 10.0
    job.items[0].duty_amount = 2571.25

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "value", "value": "200"},
        )
        stored = processor.get_job(
            job.job_id, owner_id=job.owner_id, tenant_id="default"
        )

    assert response.status_code == 200
    assert stored is not None
    assert stored.items[0].customs_value == 200.0
    assert stored.items[0].duty_amount == 20.0


def test_invalid_duty_percent_is_rejected(monkeypatch) -> None:
    import app.main as app_main
    from starlette.testclient import TestClient

    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = _complete_job("flow-duty-bad-1")

    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        processor.jobs[job.job_id] = job
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override",
            data={"kind": "duty", "value": "abc"},
        )

    assert response.status_code == 200
    assert "flow-banner-err" in response.text
