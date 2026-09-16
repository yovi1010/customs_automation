"""Regression tests for draft explanation, weights, and manual-duty affordance."""

from types import SimpleNamespace

from fasthtml.core import to_xml

from app.i18n import set_lang


def test_taric_review_reads_same_line_archived_explanation() -> None:
    from app.pages.batch_flow.routes import _taric_review_data
    from customs_assistant.batch.models import BatchJob, DecisionOutputArchive, ProcessedLineItem

    old = ProcessedLineItem(
        line_number=1,
        line_id="one",
        description="Synthetic",
        taric_code="3901209000",
        classification_reasoning="Recorded reasoning",
    )
    current = old.model_copy(update={"taric_code": None, "classification_reasoning": None})
    job = BatchJob(
        job_id="synthetic",
        items=[current],
        decision_outputs_stale=True,
        decision_output_history=[DecisionOutputArchive(reason="Changed input", items=[old])],
    )
    item, _workbench, historical = _taric_review_data(job, current)
    assert item.classification_reasoning == "Recorded reasoning"
    assert historical
    assert job.items[0].taric_code is None


def test_weights_use_same_european_format() -> None:
    from app.pages.batch_flow.draft import _line_measure_chip

    net = to_xml(_line_measure_chip("job", 1, "net_mass", "23375 kg", "source"))
    gross = to_xml(_line_measure_chip("job", 1, "gross_mass", "23.923,00 KGS", "source"))
    assert 'value="23 375,00"' in net
    assert 'value="23 923,00"' in gross
    assert 'data-raw-value="23375 kg"' in net


def test_manual_duty_has_label_save_and_xml_explanation() -> None:
    from app.pages.batch_flow.draft import _duty_cell

    set_lang("en")
    html = to_xml(_duty_cell("job", SimpleNamespace(line_number=1, duty_rate=None)))
    assert "Enter duty rate manually" in html
    assert "not included in the XML" in html
    assert 'name="refresh_draft"' in html


def test_historical_popup_is_read_only() -> None:
    from app.pages.batch_flow.draft import render_taric_sheet

    set_lang("en")
    html = to_xml(
        render_taric_sheet(
            "job",
            SimpleNamespace(line_number=1, taric_code="3901209000", classification_reasoning="Recorded reasoning"),
            historical=True,
        )
    )
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    assert "Previous analysis" in soup.get_text()
    assert soup.select_one('button[form="flow-sheet-form-taric-accept-1"]').has_attr("disabled")


def test_manual_duty_save_refreshes_draft_but_not_xml(monkeypatch) -> None:
    from datetime import UTC, datetime

    from starlette.testclient import TestClient

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.misv.bg415a.wip_export import build_work_in_progress_bg415a_xml
    from tests.batch_session_scope import bind_job_to_client
    from tests.test_flow_draft_duty_override import _complete_job

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, _complete_job("manual-duty-followup"))
        job.items[0].line_id = "synthetic-line-1"
        job.items[0].source_line_id = "synthetic-source-1"
        processor.jobs[job.job_id] = job
        at = datetime(2026, 9, 14, tzinfo=UTC)
        before = build_work_in_progress_bg415a_xml(job, generated_at=at).xml_bytes
        response = client.post(
            f"/batch/flow/{job.job_id}/line/1/override", data={"kind": "duty", "value": "6,5", "refresh_draft": "1"}
        )
        stored = processor.get_job(job.job_id, owner_id=job.owner_id, tenant_id="default")
        after = build_work_in_progress_bg415a_xml(stored, generated_at=at).xml_bytes
    assert 'id="flow-draft-body"' in response.text
    assert "6.5%" in response.text
    assert stored.items[0].duty_amount == 1671.31
    assert before == after
