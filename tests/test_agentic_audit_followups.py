"""Synthetic regressions for the five implementation-review findings."""

import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import app.pages.batch_flow.routes as routes
from app.routes.batch_flow_resolution import apply_diff_value_pick, apply_explicit_unknown_origin
from app.routes.batch_review_surface import append_packet_review_command, approve_packet_after_flow_diffs
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence.models import DeclarationFactCategory
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
from customs_assistant.batch.draft_duty import apply_manual_duty_percent, refresh_line_duty_from_taric
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.duty_service import DutyResult
from tests.test_agentic_review_to_xml_acceptance import (
    _CaptureClassifier,
    _LocalTaric,
    _LocalValuation,
    _NoOriginRules,
    _review_job,
)
from tests.test_flow_document_inclusion import _bundle, _fact, _job
from tests.test_flow_duty_refresh_context import _context, _DelayedStrictService, _item
from tests.test_flow_revised_draft_refresh import _completed_draft_with_review_state


def _ignore(job: BatchJob) -> None:
    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        field_key="document.role",
        after_value="ignore",
        reason="synthetic unrelated source",
        idempotency_key="followup-ignore",
    )


def test_partial_exclusion_does_not_promote_machine_description() -> None:
    bundle = _bundle()
    line = bundle.declaration_facts.goods.lines[0]
    line.description = _fact(
        "goods.description",
        DeclarationFactCategory.GOODS,
        "Ignored description",
        source_id="support-1",
        source_document="support.pdf",
    )
    line.quantity = _fact(
        "goods.quantity", DeclarationFactCategory.GOODS, "10", source_id="invoice-1", source_document="invoice.pdf"
    )
    job = _job(bundle)
    _ignore(job)
    effective = project_reviewed_packet(bundle, job.packet_snapshot_ledger.current_snapshot)
    assert effective.declaration_facts.goods.lines[0].description is None
    assert effective.declaration_facts.goods.lines[0].quantity.value == "10"
    assert "source_only_evidence_gap:goods.description" in effective.missing_information
    from customs_assistant.misv.bg415a.wip_export import current_draft_xml_lines

    job.items = [_item(line_id="line-1", source_line_id="line-1", description="Ignored description")]
    assert current_draft_xml_lines(job)[0].description == ""
    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=1,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        field_key="document.role",
        after_value="support",
        reason="synthetic reinclusion",
        idempotency_key="followup-reinclude",
    )
    restored = project_reviewed_packet(bundle, job.packet_snapshot_ledger.current_snapshot)
    assert restored.declaration_facts.goods.lines[0].description.value == "Ignored description"


@pytest.mark.asyncio
async def test_excluded_sole_row_does_not_return_in_pipeline() -> None:
    bundle = _bundle()
    bundle.declaration_facts.goods.lines[0].description = _fact(
        "goods.description",
        DeclarationFactCategory.GOODS,
        "Ignored sole row",
        source_id="support-1",
        source_document="support.pdf",
    )
    job = _job(bundle)
    _ignore(job)
    result = await BatchDecisionPipeline().run(job=job, document_bundle=bundle)
    assert result.normalized_lines == []
    assert result.processed_items == []


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_date", [False, True])
async def test_late_duty_response_cannot_replace_newer_decision(newer_date: bool) -> None:
    item = _item()
    service = _DelayedStrictService()
    task = asyncio.create_task(refresh_line_duty_from_taric(item, duty_service=service, regulatory_context=_context()))
    await service.started.wait()
    if newer_date:

        class NewService:
            async def get_duty_rate_with_warnings(self, *args, **kwargs):
                return DutyResult(rate=9.0, source="synthetic-new-date")

        await refresh_line_duty_from_taric(
            item, duty_service=NewService(), regulatory_context=_context(effective_date=date(2025, 1, 1))
        )
    else:
        apply_manual_duty_percent(item, 8.0)
    service.release.set()
    await task
    assert item.duty_rate == (9.0 if newer_date else 8.0)
    assert item.duty_rate_override == (None if newer_date else 8.0)


def test_legacy_completed_draft_requires_refresh_after_edit() -> None:
    job = _completed_draft_with_review_state()
    job.approved_extraction_handoff = None
    append_packet_review_command(
        job,
        actor_id="reviewer",
        expected_revision=0,
        command_type=ReviewCommandType.EDIT_GOODS_ROW,
        target_id=job.items[0].source_line_id,
        field_key="description",
        description="New description",
        reason="synthetic revision",
        idempotency_key="followup-edit",
    )
    approve_packet_after_flow_diffs(job, actor_id="reviewer", reason="synthetic refresh")
    schedule = Mock()
    routes._maybe_schedule_flow_resume(
        SimpleNamespace(batch_processor=SimpleNamespace(schedule_approved_job_resume=schedule)), job
    )
    schedule.assert_called_once()
    assert routes._draft_refresh_state(job) != "fresh"


@pytest.mark.asyncio
async def test_unknown_origin_invalidates_calculated_duty() -> None:
    job = _job(_bundle())
    item = _item(origin_country_source="packet_default", duty_rate=8.0, duty_amount=8.0)
    job.items = [item]
    apply_explicit_unknown_origin(job, actor_id="reviewer")
    await routes._apply_diffs_origin_and_refresh_duty(job)
    assert item.origin_country is None
    assert item.duty_rate is None
    assert item.duty_amount is None
    assert item.duty_treatment_review_required


@pytest.mark.asyncio
async def test_pipeline_preserves_packet_origin_inheritance(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _review_job("followup-inheritance", source_line_origins=False)
    apply_diff_value_pick(job, field_key="country.origin_country", value="JP", actor_id="reviewer")
    result = await BatchDecisionPipeline().run(
        job=job,
        document_bundle=job.document_bundle,
        classifier=_CaptureClassifier(),
        valuation_provider=_LocalValuation(),
        origin_rule_provider=_NoOriginRules(),
        taric_risk_provider=_LocalTaric(),
    )
    job.items = result.processed_items
    assert all(item.origin_country_source == "packet_default" for item in job.items)
    apply_diff_value_pick(job, field_key="country.origin_country", value="CN", actor_id="reviewer")

    async def fake_refresh(*args, **kwargs):
        return None

    monkeypatch.setattr(routes, "_refresh_line_duty_with_job_context", fake_refresh)
    await routes._apply_diffs_origin_and_refresh_duty(job)
    assert [item.origin_country for item in job.items] == ["CN", "CN"]


def test_approved_handoff_keeps_excluded_sole_row_inactive() -> None:
    from customs_assistant.batch.approved_snapshot_handoff import build_approved_extraction_snapshot_handoff
    from customs_assistant.batch.declaration_lines import DeclarationLineNormalizationResult

    bundle = _bundle()
    bundle.declaration_facts.goods.lines[0].description = _fact(
        "goods.description",
        DeclarationFactCategory.GOODS,
        "Ignored sole row",
        source_id="support-1",
        source_document="support.pdf",
    )
    job = _job(bundle)
    _ignore(job)
    ledger = job.packet_snapshot_ledger
    snapshot = ledger.current_snapshot
    job.packet_snapshot_ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer",
        owner_id=job.owner_id,
        reason="synthetic approval",
        approved_at=snapshot.created_at,
    )
    result = build_approved_extraction_snapshot_handoff(
        ledger=job.packet_snapshot_ledger,
        normalization=DeclarationLineNormalizationResult(),
        bundle=project_reviewed_packet(bundle, snapshot),
        command_log=job.packet_review_command_log,
    )
    assert result.status == "blocked"
    assert result.normalized_lines == ()
    assert result.issues[0].issue_id == "approved_handoff.no_active_rows"


@pytest.mark.asyncio
async def test_unknown_origin_preserves_manual_duty_for_review() -> None:
    job = _job(_bundle())
    item = _item(origin_country_source="packet_default")
    apply_manual_duty_percent(item, 8.0)
    job.items = [item]
    apply_explicit_unknown_origin(job, actor_id="reviewer")
    await routes._apply_diffs_origin_and_refresh_duty(job)
    assert item.duty_rate_override == 8.0
    assert item.duty_treatment_review_required


def test_persisted_late_lookup_cannot_replace_a_newer_manual_rate(tmp_path: Path) -> None:
    from customs_assistant.batch.orchestration import BatchJobRepository

    repository = BatchJobRepository(tmp_path / "late-duty.sqlite")
    job = _job(_bundle())
    job.items = [_item()]
    repository[job.job_id] = job
    waiting = repository[job.job_id]
    expected = waiting.items[0].model_copy(deep=True)
    latest = repository[job.job_id]
    apply_manual_duty_percent(latest.items[0], 8.0)
    repository.save_item(latest, item_index=0)
    waiting.items[0].duty_rate = 6.5
    assert repository.save_item(waiting, item_index=0, expected_item=expected) is False
    assert repository[job.job_id].items[0].duty_rate_override == 8.0
