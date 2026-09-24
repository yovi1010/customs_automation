"""Regressions from the manual draft review; all providers are offline fakes."""

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from app.pages.batch_flow import routes
from app.pages.batch_flow.ui import taric_code_html
from customs_assistant.batch.models import BatchJob
from tests.test_packet_comparison_matrix import _happy_bundle


def test_short_taric_is_not_padded_into_an_apparently_declarable_code():
    text = BeautifulSoup(to_xml(taric_code_html("390410")), "html.parser").get_text(" ")
    assert "00" not in text
    assert "3904" in text and "10" in text


def test_openai_client_is_not_reused_across_worker_event_loops(monkeypatch):
    import openai
    from customs_assistant.core.llm_providers import OpenAIProvider

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setattr(openai, "AsyncOpenAI", Mock(side_effect=lambda **_: SimpleNamespace(close=AsyncMock())))
    provider = OpenAIProvider("gpt-6-luna")

    async def use():
        first = provider.client
        assert provider.client is first
        await provider.close()
        return first

    assert asyncio.run(use()) is not asyncio.run(use())


@pytest.mark.asyncio
async def test_draft_entry_starts_one_preview_without_approval(monkeypatch):
    start = Mock()
    monkeypatch.setattr(routes, "start_provisional_decision", start)
    job = BatchJob(job_id="auto-draft", owner_id="owner", document_bundle=_happy_bundle())
    routes._prepare_flow_draft(SimpleNamespace(batch_processor=Mock()), job)
    start.assert_called_once()
    assert job.packet_snapshot_ledger.active_approval is None


def test_extraction_review_hold_is_not_a_failed_calculation():
    from customs_assistant.batch.models import JobStatus

    job = BatchJob(job_id="review-hold", document_bundle=_happy_bundle(),
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        error="Packet validation needs reviewer confirmation before customs decisions can start.")
    assert routes._draft_refresh_state(job) == "unavailable"
    assert "flow-banner-err" not in to_xml(routes._draft_body({}, job))


@pytest.mark.asyncio
async def test_extraction_review_hold_starts_and_displays_taric_preview():
    from customs_assistant.batch.models import JobStatus, ProcessedLineItem
    from customs_assistant.batch import provisional_decision as previews

    job = BatchJob(job_id="review-hold-preview", owner_id="owner", document_bundle=_happy_bundle(),
        status=JobStatus.BLOCKED_BEFORE_DECISION,
        error="Packet validation needs reviewer confirmation before customs decisions can start.")
    result = SimpleNamespace(processed_items=[ProcessedLineItem(line_number=1,
        description="Synthetic goods", taric_code="2809200000")],
        classification_workbenches=[], origin_preferences=[], valuation_worksheet=None)
    stored = {"job": job}
    processor = Mock()
    processor.decision_pipeline.run = AsyncMock(return_value=result)
    processor.get_job.side_effect = lambda *args, **kwargs: stored["job"]
    processor.save_reviewed_job.side_effect = lambda updated, **kwargs: stored.update(job=updated)
    routes._prepare_flow_draft(SimpleNamespace(batch_processor=processor), job)
    assert routes._draft_refresh_state(job) == "refreshing"
    await previews._tasks[(job.job_id, previews.preview_input_hash(job))]
    latest = stored["job"]
    assert routes._draft_refresh_state(latest) == "provisional"
    assert previews.preview_view(latest).items[0].taric_code == "2809200000"
    assert latest.packet_snapshot_ledger.active_approval is None
    assert not latest.packet_review_command_log.commands
    processor.decision_pipeline.run.assert_awaited_once()
    # Revisiting must not launch another calculation or approve the packet.
    routes._prepare_flow_draft(SimpleNamespace(batch_processor=processor), latest)
    processor.decision_pipeline.run.assert_awaited_once()


def test_failed_draft_footer_has_at_most_three_actions():
    job = BatchJob(job_id="footer", document_bundle=_happy_bundle(), error="Calculation failed")
    document = BeautifulSoup(to_xml(routes._draft_body({}, job)), "html.parser")
    footer = document.select_one(".flow-footer-bar")
    assert footer is not None
    assert len(footer.select("button, a")) <= 3


def test_new_packet_date_ignores_old_invoice_and_old_session_context():
    session = {"invoice_date": "2020-10-02", "batch_regulatory_context": {"effective_date": "2026-07-28"}}
    assert routes._flow_declaration_date(session) == date.today().isoformat()
    session["flow_declaration_date"] = "2026-09-01"
    assert routes._flow_declaration_date(session) == "2026-09-01"


def test_upload_exposes_today_and_submits_the_selected_declaration_date():
    from app.pages.batch_flow.upload import render_flow_upload_page

    document = BeautifulSoup(to_xml(render_flow_upload_page([])), "html.parser")
    assert document.select_one("#flow-declaration-date")["value"] == date.today().isoformat()
    assert document.select_one('[hx-post="/batch/flow/analyze"]')["hx-include"] == "#flow-declaration-date"


def test_approved_worker_failure_keeps_current_successful_preview_visible():
    from customs_assistant.batch.models import ProcessedLineItem, ProvisionalDecisionPreview
    from customs_assistant.batch.provisional_decision import preview_input_hash, preview_view
    from tests.test_batch_approved_stage_resume import _approved_job

    job, _ = _approved_job("preview-after-failure")
    job.items = []
    job.decision_outputs_stale = True
    job.error = "Approved decision processing failed"
    job.provisional_decision_preview = ProvisionalDecisionPreview(
        snapshot_sha256=job.packet_snapshot_ledger.current_snapshot.content_sha256,
        input_sha256=preview_input_hash(job), status="completed",
        items=[ProcessedLineItem(line_number=1, description="Synthetic goods", package_count="18", gross_mass="22840")],
    )
    view = preview_view(job)
    assert view.items[0].package_count == "18" and view.items[0].gross_mass == "22840"
    assert job.items == []
    assert routes._draft_refresh_state(job) == "failed"


def test_taric_sheet_limits_considered_alternatives_to_three():
    from app.pages.batch_flow.draft import render_taric_sheet
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.core.models import Alternative

    item = ProcessedLineItem(line_number=1, description="Synthetic", taric_code="7318159500",
        alternatives=[Alternative(code=f"7318159{i}00", description="Synthetic alternative", reason_rejected="Other dimension")
                      for i in range(5)])
    document = BeautifulSoup(to_xml(render_taric_sheet("test", item)), "html.parser")
    assert len(document.select(".flow-candidate-row")) == 3


def test_six_digit_prefix_does_not_broaden_by_stripping_significant_zero():
    from customs_assistant.core.duty_service import TaricDutyService

    found = []
    TaricDutyService()._extract_codes_recursive(
        [{"name": "3904100080", "description": "Synthetic correct leaf", "children": []},
         {"name": "3904190080", "description": "Synthetic sibling", "children": []}], "390410", found)
    assert [code for code, _ in found] == ["3904100080"]


def test_provisional_line_edit_is_saved_without_publishing_approved_outputs(tmp_path):
    from app.routes.batch_flow_resolution import ensure_job_packet_review_state
    from customs_assistant.batch.models import ProcessedLineItem, ProvisionalDecisionPreview
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.provisional_decision import preview_input_hash, preview_view

    job = BatchJob(job_id="editable-preview", owner_id="owner", document_bundle=_happy_bundle())
    ensure_job_packet_review_state(job)
    job.provisional_decision_preview = ProvisionalDecisionPreview(
        snapshot_sha256=job.packet_snapshot_ledger.current_snapshot.content_sha256,
        input_sha256=preview_input_hash(job), status="completed",
        items=[ProcessedLineItem(line_number=1, description="Synthetic", customs_value=100)],
    )
    repository = BatchJobRepository(tmp_path / "preview.sqlite")
    repository[job.job_id] = job
    view = preview_view(job)
    expected = view.items[0].model_copy(deep=True)
    view.items[0].customs_value = 120
    assert repository.save_item(view, item_index=0, expected_item=expected)
    saved = repository[job.job_id]
    assert preview_view(saved).items[0].customs_value == 120
    assert saved.items == [] and saved.packet_snapshot_ledger.active_approval is None
    assert not repository.save_item(view, item_index=0, expected_item=expected)


@pytest.mark.asyncio
async def test_date_edit_invalidates_approval_and_preserves_invoice_date(monkeypatch):
    from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state

    job = _completed_draft_with_review_state()
    job.invoice_date = date(2020, 10, 2)
    processor = Mock()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    monkeypatch.setattr(routes, "_appmain", lambda: SimpleNamespace(batch_processor=processor))
    request = SimpleNamespace(form=AsyncMock(return_value={"expected_revision": str(job.packet_review_command_log.revision), "value": "2026-09-24"}))
    await routes._save_draft_review(request, job.job_id, {}, action="date")
    saved = processor.save_reviewed_job.call_args.args[0]
    assert saved.regulatory_context.effective_date == date(2026, 9, 24)
    assert saved.invoice_date == date(2020, 10, 2)
    assert saved.packet_snapshot_ledger.active_approval is None
    assert saved.decision_outputs_stale


@pytest.mark.asyncio
async def test_classifier_children_are_date_bound_and_officially_validated():
    from customs_assistant.classification.classifier import TARICClassifier

    classifier = object.__new__(TARICClassifier)
    classifier.duty_service = SimpleNamespace(get_valid_children=AsyncMock(return_value=[("3904100080", "PVC: Other")]))
    classifier._children_cache = {}
    await classifier._get_verified_children("390410", "en", reference_date=date(2026, 9, 24))
    kwargs = classifier.duty_service.get_valid_children.call_args.kwargs
    assert kwargs["validate_declarability"] is True
    assert kwargs["reference_date"] == date(2026, 9, 24)


@pytest.mark.asyncio
async def test_single_verified_child_replaces_invalid_parent_but_keeps_review():
    from customs_assistant.classification.evidence_comparison import compare_candidates
    from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, Item

    result = ClassificationResult(taric_code="3904100000", taric_code_formatted="3904 10 00 00",
                                  description="PVC", confidence=ConfidenceLevel.MEDIUM, reasoning="Source prefix")
    result = await compare_candidates(Item(description="PVC"), result,
        retrieve=AsyncMock(return_value=[("3904100080", "PVC: Other")]), generate=AsyncMock())
    assert result.taric_code == "3904100080"
    assert result.evidence_comparison.status == "needs_review"
    assert result.requires_final_confirmation


@pytest.mark.asyncio
async def test_unavailable_sibling_validation_is_not_treated_as_complete_coverage(tmp_path, monkeypatch):
    import json
    from customs_assistant.core import duty_service

    (tmp_path / "39_en.json").write_text(json.dumps({"name": "39", "children": [
        {"name": "3904100080", "description": "Synthetic one", "children": []},
        {"name": "3904100085", "description": "Synthetic two", "children": []},
    ]}), encoding="utf-8")
    monkeypatch.setattr(duty_service, "TARIC_CACHE_DIR", tmp_path)
    service = duty_service.TaricDutyService()
    service.check_declarable_status = AsyncMock(side_effect=[
        duty_service.DeclarabilityCheckResult("3904100080", True, duty_service.DeclarabilityStatus.AVAILABLE),
        duty_service.DeclarabilityCheckResult("3904100085", None, duty_service.DeclarabilityStatus.DEGRADED),
    ])
    assert await service.get_valid_children("390410", language="en", validate_declarability=True) == []
