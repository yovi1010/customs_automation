import asyncio

from customs_assistant.batch.document_intelligence import DocumentObjectExtractionAgent, DocumentReconciler
from customs_assistant.batch.document_intelligence.models import (
    ExtractionRunStatus,
    ExtractionRunTrace,
)
from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
from customs_assistant.core.extraction_profiles import (
    CANDIDATE_R3_EXTRACTION_PROFILE,
    MISTRAL_LUNA_V1_EXTRACTION_PROFILE,
)


def _bundle_with_profile_trace(profile_version: str):
    filename = "invoice.pdf"
    text = "COMMERCIAL INVOICE\nWidget sample\nQuantity 2"
    bundle = DocumentReconciler().reconcile_text(text, filename=filename)
    owner = DocumentObjectExtractionAgent(
        deployment_profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE
    )
    record = owner._target_document_record(bundle, filename=filename)
    assert record is not None
    builder = owner._new_trace_builder(
        bundle=bundle,
        filename=filename,
        ocr_text=text,
        schema=get_review_schema(record.document_type),
    )
    trace = ExtractionRunTrace(
        run_id=f"run-{profile_version}",
        document_id=builder.document_id,
        segment_id=builder.segment_id,
        schema_document_type=builder.schema_document_type,
        schema_role=builder.schema_role,
        prompt_version="prompt-v1",
        extractor_version="extractor-v1",
        extraction_profile_version=profile_version,
        terminal_status=ExtractionRunStatus.COMPLETE,
    )
    bundle.extraction_run_traces.append(trace)
    return bundle


def test_completed_trace_from_another_profile_does_not_satisfy_pinned_agent() -> None:
    bundle = _bundle_with_profile_trace(CANDIDATE_R3_EXTRACTION_PROFILE.version)
    pinned_agent = DocumentObjectExtractionAgent(
        deployment_profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE
    )

    assert not pinned_agent.has_completed_extraction_run(
        bundle, filename="invoice.pdf"
    )


def test_matching_profile_trace_satisfies_pinned_agent() -> None:
    bundle = _bundle_with_profile_trace(MISTRAL_LUNA_V1_EXTRACTION_PROFILE.version)
    pinned_agent = DocumentObjectExtractionAgent(
        deployment_profile=MISTRAL_LUNA_V1_EXTRACTION_PROFILE
    )

    assert pinned_agent.has_completed_extraction_run(
        bundle, filename="invoice.pdf"
    )


def test_finalization_cache_key_includes_pinned_profile() -> None:
    import app.main as app_main

    base = dict(
        job_id="profile-cache",
        session_id="owner",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="same-packet",
    )
    profile_a = app_main._ConfirmedBatchFinalizationRequest(
        **base,
        extraction_profile_name="mistral_luna_v1",
        extraction_profile_version="mistral_luna_v1.profile.v1",
    )
    profile_b = app_main._ConfirmedBatchFinalizationRequest(
        **base,
        extraction_profile_name="candidate_r3",
        extraction_profile_version="candidate_r3.profile.v3",
    )

    assert app_main._confirmed_packet_cache_key(profile_a) != (
        app_main._confirmed_packet_cache_key(profile_b)
    )


def test_extraction_cache_keeps_only_matching_profile_artifacts() -> None:
    import app.main as app_main
    from customs_assistant.batch.document_intelligence.models import (
        SchemaExtractionResult,
    )

    bundle = _bundle_with_profile_trace(MISTRAL_LUNA_V1_EXTRACTION_PROFILE.version)
    matching_trace = bundle.extraction_run_traces[0]
    other_trace = matching_trace.model_copy(
        update={
            "run_id": "other-profile-run",
            "extraction_profile_version": CANDIDATE_R3_EXTRACTION_PROFILE.version,
        }
    )
    matching_result = SchemaExtractionResult(
        run_id=matching_trace.run_id,
        document_id=matching_trace.document_id,
        document_type=matching_trace.schema_document_type,
        role=matching_trace.schema_role,
        status="complete",
    )
    other_result = matching_result.model_copy(
        update={"run_id": other_trace.run_id}
    )
    bundle.extraction_run_traces.append(other_trace)
    bundle.schema_extraction_results.extend([matching_result, other_result])

    filtered = app_main._extraction_cache_for_profile(
        bundle, MISTRAL_LUNA_V1_EXTRACTION_PROFILE.version
    )

    assert [trace.run_id for trace in filtered.extraction_run_traces] == [
        matching_trace.run_id
    ]
    assert [result.run_id for result in filtered.schema_extraction_results] == [
        matching_trace.run_id
    ]


def test_unavailable_profile_blocks_finalization_before_triage(monkeypatch) -> None:
    import app.main as app_main
    from customs_assistant.batch.models import (
        JobStatus,
        PacketFinalizationStage,
        PacketFinalizationStatus,
    )
    from customs_assistant.batch.processor import BatchProcessor

    processor = BatchProcessor()
    reservation = processor.reserve_job(
        owner_id="profile-guard-owner",
        intake_idempotency_key="profile-guard",
        packet_input_hash="profile-guard-packet",
    )
    request = app_main._ConfirmedBatchFinalizationRequest(
        job_id=reservation.job_id,
        session_id="profile-guard-owner",
        files=(),
        form={},
        ocr_text="",
        origin_config={},
        regulatory_context=app_main.TaricRegulatoryContext(),
        language="en",
        packet_input_hash="profile-guard-packet",
        extraction_profile_name="mistral_luna_v1",
        extraction_profile_version="removed-or-changed-version",
    )
    triage_calls: list[bool] = []

    async def triage_must_not_run(_request: object) -> None:
        triage_calls.append(True)

    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(app_main, "_triage_confirmed_packet", triage_must_not_run)

    try:
        asyncio.run(app_main._finalize_confirmed_batch_job(request))
    except app_main._PacketFinalizationStopped:
        pass
    else:
        raise AssertionError("unavailable pinned profile did not stop finalization")

    job = processor.get_job(reservation.job_id, owner_id="profile-guard-owner")
    assert triage_calls == []
    assert job is not None
    assert job.status == JobStatus.BLOCKED_BEFORE_DECISION
    assert job.packet_finalization.stage == PacketFinalizationStage.TRIAGE
    assert job.packet_finalization.status == PacketFinalizationStatus.FAILED


def test_scan_profile_is_resolved_before_context_rebuild() -> None:
    import app.main as app_main
    from customs_assistant.batch.models import BatchJob

    job = BatchJob(
        job_id="scan-profile-guard",
        extraction_profile_name="mistral_luna_v1",
        extraction_profile_version="removed-or-changed-version",
    )

    try:
        asyncio.run(
            app_main.apply_flow_scan_type_overrides(
                job,
                files=(),
                session_id="owner",
                overlays={},
            )
        )
    except ValueError as exc:
        assert "profile version is unavailable" in str(exc)
    else:
        raise AssertionError("unavailable scan profile was not rejected")
