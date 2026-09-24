from __future__ import annotations

import asyncio

import pytest

from customs_assistant.batch.models import (
    JobStatus,
    PacketFinalizationStage,
    PacketFinalizationStatus,
)
from customs_assistant.batch.processor import BatchProcessor


def test_candidate_profile_reconciliation_budget_scales_with_packet_size() -> None:
    import app.main as app_main

    timeout = app_main._candidate_reconciliation_enrichment_timeout_seconds
    assert timeout(
        extraction_profile_name="mistral_luna_v1",
        file_count=13,
        logical_document_count=13,
        llm_timeout_seconds=30,
    ) == 960.0
    assert timeout(
        extraction_profile_name="mistral_luna_v1",
        file_count=17,
        logical_document_count=17,
        llm_timeout_seconds=30,
    ) == 1140.0


def test_candidate_profile_reconciliation_budget_is_capped() -> None:
    import app.main as app_main

    assert app_main._candidate_reconciliation_enrichment_timeout_seconds(
        extraction_profile_name="mistral_luna_v1",
        file_count=100,
        logical_document_count=100,
        llm_timeout_seconds=30,
    ) == app_main._BATCH_ENRICHMENT_STAGE_MAX_TIMEOUT_SECONDS


def test_other_profiles_keep_existing_finalization_stage_budget() -> None:
    import app.main as app_main

    assert app_main._candidate_reconciliation_enrichment_timeout_seconds(
        extraction_profile_name="legacy",
        file_count=17,
        logical_document_count=24,
        llm_timeout_seconds=30,
    ) == app_main._BATCH_FINALIZATION_STAGE_TIMEOUT_SECONDS


def test_candidate_enrichment_timeout_still_persists_reviewable_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.main as app_main

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="p9-timeout-owner",
        intake_idempotency_key="p9-enrichment-timeout",
        packet_input_hash="p9-enrichment-packet",
    )
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id="p9-timeout-owner",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="p9-enrichment-packet",
        extraction_profile_name="mistral_luna_v1",
        extraction_profile_version="mistral_luna_v1.profile.v1",
    )

    async def slow_enrichment() -> object:
        await asyncio.sleep(0.05)
        return object()

    monkeypatch.setattr(app_main, "batch_processor", processor)
    try:
        asyncio.run(
            app_main._run_packet_finalization_stage(
                request,
                stage=PacketFinalizationStage.RECONCILIATION,
                percent=62,
                safe_message="Synthetic enrichment stage.",
                operation=slow_enrichment,
                timeout_seconds=0.001,
            )
        )
    except app_main._PacketFinalizationStopped:
        pass
    else:
        raise AssertionError("timed-out candidate enrichment did not stop")

    job = processor.get_job(reservation.job_id, owner_id="p9-timeout-owner")
    assert job is not None
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.packet_finalization.stage == PacketFinalizationStage.RECONCILIATION
    assert job.packet_finalization.status == PacketFinalizationStatus.TIMED_OUT
