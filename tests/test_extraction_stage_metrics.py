from datetime import UTC, datetime, timedelta
from decimal import Decimal

from customs_assistant.batch.document_intelligence.models import (
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
    ExtractionStage,
    ExtractionStageEvent,
)
from customs_assistant.testing.document_ai_eval import build_extraction_stage_metrics


def _event(
    sequence: int,
    stage: ExtractionStage,
    status: ExtractionRunStatus,
    *,
    duration_ms: int,
    provider_failure: bool = False,
) -> ExtractionStageEvent:
    started = datetime(2026, 7, 17, tzinfo=UTC) + timedelta(seconds=sequence)
    return ExtractionStageEvent(
        sequence=sequence,
        stage=stage,
        status=status,
        reason_codes=["provider_failed"] if provider_failure else [],
        started_at=started,
        completed_at=started + timedelta(milliseconds=duration_ms),
        duration_ms=duration_ms,
        candidate_counts={"provider_failures": 1} if provider_failure else {},
        error_class="RuntimeError" if provider_failure else None,
    )


def _trace(run_id: str, events: list[ExtractionStageEvent]) -> ExtractionRunTrace:
    first_failure = next(
        (event.stage for event in events if event.status is not ExtractionRunStatus.COMPLETE),
        None,
    )
    return ExtractionRunTrace(
        run_id=run_id,
        document_id=f"document-{run_id}",
        schema_document_type=DocumentType.COMMERCIAL_INVOICE,
        schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        provider="mock-provider",
        model_id="mock-model",
        prompt_version="prompt-v3",
        extractor_version="extractor-v3",
        terminal_status=(ExtractionRunStatus.COMPLETE if first_failure is None else ExtractionRunStatus.NEEDS_REVIEW),
        first_failing_stage=first_failure,
        events=events,
    )


def test_stage_report_measures_every_extraction_stage_separately() -> None:
    events = [
        _event(index, stage, ExtractionRunStatus.COMPLETE, duration_ms=index * 10)
        for index, stage in enumerate(ExtractionStage, start=1)
    ]

    report = build_extraction_stage_metrics(
        [_trace("successful-run", events)],
        parser_versions=("parser-v3",),
        evaluator_versions=("coverage-v2",),
        cost_estimate_usd=Decimal("0.0125"),
    )

    assert [metric.stage for metric in report.stages] == list(ExtractionStage)
    assert all(metric.status == "ready" for metric in report.stages)
    assert all(metric.success.sample_count == 1 for metric in report.stages)
    assert report.prompt_versions == ("prompt-v3",)
    assert report.parser_versions == ("parser-v3",)
    assert report.extractor_versions == ("extractor-v3",)
    assert report.evaluator_versions == ("coverage-v2",)
    assert report.cost_estimate_usd == Decimal("0.0125")


def test_stage_report_keeps_provider_failure_and_redacted_run_identity() -> None:
    generation = _event(
        1,
        ExtractionStage.GENERATION,
        ExtractionRunStatus.NEEDS_REVIEW,
        duration_ms=125,
        provider_failure=True,
    )

    report = build_extraction_stage_metrics([_trace("sensitive customer filename.pdf", [generation])])
    by_stage = {metric.stage: metric for metric in report.stages}

    assert by_stage[ExtractionStage.GENERATION].provider_failure_count == 1
    assert by_stage[ExtractionStage.GENERATION].success.value == 0
    assert by_stage[ExtractionStage.PARSE].status == "not_checked"
    assert report.redacted_failure_ids[0].startswith("extract-")
    assert "customer" not in report.model_dump_json()


def test_stage_latency_uses_nearest_rank_p95() -> None:
    traces = [
        _trace(
            f"latency-run-{index}",
            [
                _event(
                    1,
                    ExtractionStage.GENERATION,
                    ExtractionRunStatus.COMPLETE,
                    duration_ms=index,
                )
            ],
        )
        for index in range(1, 31)
    ]

    report = build_extraction_stage_metrics(traces)
    generation = next(metric for metric in report.stages if metric.stage is ExtractionStage.GENERATION)

    assert generation.latency_p95_ms == 29
