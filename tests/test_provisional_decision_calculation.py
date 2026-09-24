"""Draft calculations cannot approve inputs or publish an export handoff."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.routes.batch_flow_resolution import ensure_job_packet_review_state
from customs_assistant.batch.models import BatchJob, ProcessedLineItem, ProvisionalDecisionPreview
from customs_assistant.batch.provisional_decision import calculate_provisional_decision, current_preview, preview_view, preview_input_hash
from tests.test_packet_comparison_matrix import _happy_bundle


@pytest.mark.asyncio
async def test_preview_is_snapshot_bound_and_does_not_publish_working_job():
    job = BatchJob(job_id="preview", owner_id="owner", document_bundle=_happy_bundle())
    ensure_job_packet_review_state(job)
    snapshot = job.packet_snapshot_ledger.current_snapshot
    job.provisional_decision_preview = ProvisionalDecisionPreview(snapshot_sha256=snapshot.content_sha256, input_sha256=preview_input_hash(job))
    item = ProcessedLineItem(line_number=1, description="Synthetic goods", taric_code="7318159500")

    async def pipeline(**kwargs):
        assert kwargs["provisional"] is True
        kwargs["job"].items = [item]
        kwargs["job"].decision_outputs_stale = False
        return SimpleNamespace(processed_items=[item], classification_workbenches=[], origin_preferences=[], valuation_worksheet=None)

    processor = SimpleNamespace(decision_pipeline=SimpleNamespace(run=pipeline), declaration_classifier=None,
        document_code_expansion_provider=None, declaration_valuation_provider=None,
        declaration_origin_rule_provider=None, declaration_taric_risk_provider=None,
        get_job=Mock(return_value=job), save_reviewed_job=Mock())
    await calculate_provisional_decision(processor, job.model_copy(deep=True), expected_revision=0)
    saved = processor.save_reviewed_job.call_args.args[0]
    assert saved.items == []
    assert saved.packet_snapshot_ledger.active_approval is None
    assert saved.approved_extraction_handoff is None
    assert saved.provisional_decision_preview.status == "completed"
    assert preview_view(saved).items[0].taric_code == "7318159500"
    changed = saved.model_copy(update={"target_market": "DE"})
    assert current_preview(changed) is None
    changed_evidence = saved.model_copy(deep=True)
    changed_evidence.document_bundle.missing_information.append("new extraction evidence")
    assert current_preview(changed_evidence) is None
    saved.provisional_decision_preview.snapshot_sha256 = "superseded"
    assert current_preview(saved) is None
    assert preview_view(saved).items == []


def test_document_stages_follow_explicit_profile_and_legacy_keeps_config():
    from customs_assistant.core.config import ModelConfig, extraction_stage_model_config
    from customs_assistant.core.extraction_profiles import LEGACY_EXTRACTION_PROFILE, MISTRAL_LUNA_V1_EXTRACTION_PROFILE
    stage = ModelConfig(provider="openai", model="configured-model", max_tokens=1200)
    assert extraction_stage_model_config(stage, LEGACY_EXTRACTION_PROFILE).model == "configured-model"
    selected = extraction_stage_model_config(stage, MISTRAL_LUNA_V1_EXTRACTION_PROFILE)
    assert selected.model == "gpt-6-luna"
    assert selected.max_tokens == 1200


@pytest.mark.asyncio
async def test_preview_failure_diagnostics_are_redacted_and_stage_scoped(caplog):
    from customs_assistant.batch.provisional_decision import set_preview_stage
    job = BatchJob(job_id="failure-preview", owner_id="owner", document_bundle=_happy_bundle())
    ensure_job_packet_review_state(job)
    job.provisional_decision_preview = ProvisionalDecisionPreview(
        snapshot_sha256=job.packet_snapshot_ledger.current_snapshot.content_sha256,
        input_sha256=preview_input_hash(job))
    async def fail(**kwargs):
        set_preview_stage("valuation")
        raise ValueError("SENSITIVE RAW PROVIDER PAYLOAD")
    processor = SimpleNamespace(decision_pipeline=SimpleNamespace(run=fail), declaration_classifier=None,
        document_code_expansion_provider=None, declaration_valuation_provider=None,
        declaration_origin_rule_provider=None, declaration_taric_risk_provider=None,
        get_job=Mock(return_value=job), save_reviewed_job=Mock())
    await calculate_provisional_decision(processor, job.model_copy(deep=True), expected_revision=0)
    preview = processor.save_reviewed_job.call_args.args[0].provisional_decision_preview
    assert preview.status == "failed"
    assert preview.failure_stage == "valuation"
    assert preview.failure_code == "ValueError"
    assert preview.correlation_id and preview.duration_ms >= 0
    assert "SENSITIVE" not in caplog.text
    assert preview.correlation_id in caplog.text
