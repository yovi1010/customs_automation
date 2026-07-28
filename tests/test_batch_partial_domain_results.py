"""Fault-injection coverage for resilient batch decision-domain outcomes."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch import decision_pipeline as pipeline_module
from customs_assistant.batch.approved_snapshot_handoff import ApprovedSnapshotHandoffBlockedError
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,
    DeclarationOriginPreferenceStatus,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_failures import DecisionDomain, DomainFailureOutcome
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityBlockedError,
    LineSetIntegrityIssue,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import BatchJob, JobStatus
from customs_assistant.batch.processor import BatchProcessor

from .batch_set1_helpers import FakeClassifier, hostalen_classification_result, hostalen_document_bundle


class EmptyExpansionProvider:
    """Offline document-code expansion seam for decision-pipeline tests."""

    async def expand(self, code: str, *, language: str | None = None, reference_date=None) -> list[object]:
        """Return no supplemental candidates without calling TARIC."""

        _ = (code, language, reference_date)
        return []


class TimeoutClassifier:
    """Classifier seam that simulates a recoverable provider timeout."""

    async def classify(self, item: object) -> object:
        """Raise the expected provider failure without revealing source content."""

        _ = item
        raise TimeoutError("classifier timed out")


class UnexpectedClassifier:
    """Classifier seam for proving non-domain failures remain fatal."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def classify(self, item: object) -> object:
        """Raise a non-provider failure from the classification boundary."""

        _ = item
        raise self.error


async def _run_with_faulty_domain(pipeline: BatchDecisionPipeline):
    """Run one synthetic packet while domain seams are explicitly injected."""

    return await pipeline.run(
        job=BatchJob(job_id="partial-domain-job"),
        document_bundle=hostalen_document_bundle(),
        classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=EmptyExpansionProvider(),
    )


@pytest.mark.asyncio
async def test_origin_timeout_preserves_completed_classification() -> None:
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(side_effect=TimeoutError("provider timed out"))
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])

    result = await _run_with_faulty_domain(pipeline)

    assert result.classification_workbenches
    assert result.origin_preferences
    assert result.domain_failures[0].domain == "origin"
    assert result.domain_failures[0].code == "origin.timeout"
    assert result.domain_failures[0].retryable is True


@pytest.mark.asyncio
async def test_classification_timeout_returns_reviewable_line_workbenches() -> None:
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])

    result = await pipeline.run(
        job=BatchJob(job_id="partial-classification-job"),
        document_bundle=hostalen_document_bundle(),
        classifier=TimeoutClassifier(),
        document_code_expansion_provider=EmptyExpansionProvider(),
    )

    assert result.classification_workbenches
    assert result.classification_workbenches[0].can_advance_to_taric_enrichment is False
    assert result.domain_failures[0].code == "classification.timeout"
    assert result.processed_items[0].taric_code == "39012090"
    assert "classification:retry:decl-line-001" in result.processed_items[0].missing_information


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ValueError("classifier invariant"), FileNotFoundError("state missing")])
async def test_unexpected_domain_errors_remain_fatal(error: Exception) -> None:
    pipeline = BatchDecisionPipeline()
    job = BatchJob(job_id="fatal-classification-job")

    with pytest.raises(type(error)):
        await pipeline.run(
            job=job,
            document_bundle=hostalen_document_bundle(),
            classifier=UnexpectedClassifier(error),
            document_code_expansion_provider=EmptyExpansionProvider(),
        )

    assert job.domain_failures == []


@pytest.mark.asyncio
async def test_valuation_parse_failure_preserves_classification_and_origin() -> None:
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])
    original_builder = pipeline_module.declaration_valuation_shipment_input_from_bundle

    def malformed_valuation_input(*args: object, **kwargs: object) -> object:
        _ = (args, kwargs)
        raise ValueError("invalid amount 12345")

    pipeline_module.declaration_valuation_shipment_input_from_bundle = malformed_valuation_input
    try:
        result = await _run_with_faulty_domain(pipeline)
    finally:
        pipeline_module.declaration_valuation_shipment_input_from_bundle = original_builder

    assert result.classification_workbenches
    assert result.valuation_worksheet is None
    assert result.domain_failures[0].domain == "valuation"
    assert result.domain_failures[0].code == "valuation.missing_input"
    assert all(item.customs_value is None for item in result.processed_items)
    assert all(item.duty_rate is None for item in result.processed_items)


@pytest.mark.asyncio
async def test_origin_requires_input_is_a_normal_result_not_domain_failure() -> None:
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(
        return_value=[
            DeclarationOriginPreferenceResult(
                line_id="decl-line-001",
                taric_code="3901209000",
                source_country="DE",
                destination_market="EU",
                status=DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
                missing_evidence=["origin.proof"],
                required_evidence=["origin.proof"],
                finality="requires_input",
                summary="Origin evidence is required.",
            )
        ]
    )
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])

    result = await _run_with_faulty_domain(pipeline)

    assert result.origin_preferences[0].finality == "requires_input"
    assert result.domain_failures == []


@pytest.mark.asyncio
async def test_taric_timeout_preserves_completed_domain_outputs() -> None:
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(side_effect=TimeoutError("TARIC unavailable"))

    result = await _run_with_faulty_domain(pipeline)

    assert result.classification_workbenches
    assert result.taric_enrichments == []
    assert result.domain_failures[0].domain == "taric_enrichment"
    assert result.domain_failures[0].code == "taric_enrichment.timeout"
    assert all(item.duty_amount is None for item in result.processed_items)


@pytest.mark.asyncio
async def test_partial_domain_result_round_trips_and_marks_job_awaiting_review() -> None:
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(side_effect=TimeoutError("payload: supplier name"))
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])
    result = await _run_with_faulty_domain(pipeline)
    current_failure = result.domain_failures[0].model_copy(
        update={
            "source_snapshot_id": "current-snapshot",
            "source_snapshot_sha256": "b" * 64,
        }
    )
    result = result.model_copy(update={"domain_failures": [current_failure]})
    job = BatchJob(
        job_id="partial-domain-persisted",
        document_bundle=hostalen_document_bundle(),
        domain_failure_history=[
            DomainFailureOutcome(
                domain=DecisionDomain.VALUATION,
                code="valuation.timeout",
                retryable=True,
                safe_message="Valuation could not complete. Review the value evidence and retry.",
                stage="decision_pipeline.valuation",
                source_snapshot_id="previous-snapshot",
                source_snapshot_sha256="a" * 64,
            )
        ],
    )

    BatchProcessor._apply_approved_resume_result(object(), job, result)
    restored = BatchJob.model_validate_json(job.model_dump_json())

    assert job.status is JobStatus.AWAITING_REVIEW
    assert job.classification_workbenches
    assert job.packet_decision_trace is not None
    assert job.packet_decision_trace.domain_failures == [current_failure]
    assert restored.domain_failures == result.domain_failures
    assert len(restored.domain_failure_history) == 2
    assert "supplier name" not in job.domain_failures[0].safe_message

    BatchProcessor._apply_approved_resume_result(object(), job, result)

    assert len(job.domain_failure_history) == 2


@pytest.mark.asyncio
async def test_fatal_unapproved_snapshot_handoff_is_not_converted_to_partial_result() -> None:
    bundle = hostalen_document_bundle()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-unapproved",
        packet_id=bundle.bundle_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        schema_versions={"schema_extraction_result": "schema_extraction_result.v1"},
        actor_id="reviewer",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id=bundle.bundle_id,
            owner_id="owner-1",
        ).add_snapshot(snapshot),
    )
    classifier = AsyncMock()

    with pytest.raises(ApprovedSnapshotHandoffBlockedError):
        await BatchDecisionPipeline().run(
            job=job,
            document_bundle=bundle,
            classifier=classifier,
        )

    assert job.domain_failures == []
    classifier.assert_not_awaited()


@pytest.mark.asyncio
async def test_fatal_line_integrity_failure_is_not_converted_to_partial_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = hostalen_document_bundle()
    blocked_report = LineSetIntegrityReport(
        status=LineSetIntegrityStatus.BLOCKED,
        issues=(
            LineSetIntegrityIssue(
                issue_id="line_set.invoice_total_mismatch",
                code="invoice_total_mismatch",
                severity="blocking",
                reason="Invoice total does not reconcile to safely normalized lines.",
                reviewer_action="Review invoice line ownership and totals.",
            ),
        ),
    )
    monkeypatch.setattr(
        pipeline_module,
        "pipeline_line_set_integrity_report",
        lambda **_kwargs: blocked_report,
    )
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])
    classifier = FakeClassifier(hostalen_classification_result())
    job = BatchJob(job_id=bundle.bundle_id)

    with pytest.raises(LineSetIntegrityBlockedError):
        await pipeline.run(
            job=job,
            document_bundle=bundle,
            classifier=classifier,
            document_code_expansion_provider=EmptyExpansionProvider(),
        )

    assert job.domain_failures == []
    assert classifier.items == []
