"""Legacy result aggregator must not mark failed jobs complete."""

from __future__ import annotations

from customs_assistant.batch.aggregator import ResultAggregator
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem


def test_aggregator_marks_job_error_when_a_result_is_exception() -> None:
    """An exception result is a failed job, not a successful complete rollup."""

    job = BatchJob(
        job_id="agg-error",
        total_items=2,
        items=[
            ProcessedLineItem(line_number=1, description="ok line", taric_code="3901209000"),
            ProcessedLineItem(line_number=2, description="failed line", taric_code="3901209000"),
        ],
    )
    ResultAggregator().aggregate(job, [job.items[0], RuntimeError("origin failed")])

    assert job.status is JobStatus.ERROR
    assert job.status is not JobStatus.COMPLETE
    assert job.items[1].status is ItemStatus.ERROR


def test_aggregator_does_not_mark_placeholder_taric_success() -> None:
    """Placeholder TARIC codes are warnings, not successes."""

    job = BatchJob(
        job_id="agg-placeholder",
        total_items=1,
        items=[ProcessedLineItem(line_number=1, description="unclassified", taric_code="0000000000")],
    )
    ResultAggregator().aggregate(job, [job.items[0]])

    assert job.items[0].status is ItemStatus.WARNING
    assert job.status is JobStatus.COMPLETE
