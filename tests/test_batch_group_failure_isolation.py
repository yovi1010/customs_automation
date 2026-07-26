"""Fault-injection coverage for declaration-group classification isolation."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.pages.batch.fasthtml_routes import review_grid_row_payload
from customs_assistant.batch import decision_pipeline as pipeline_module
from customs_assistant.batch.decision_pipeline import (
    BatchDecisionPipeline,
    BatchDecisionPipelineResult,
)
from customs_assistant.batch.declaration_lines import (
    DeclarationLineNormalizationResult,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_failures import (
    DecisionDomain,
    DomainFailureOutcome,
    DomainInputUnavailableError,
)
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityIssue,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.processor import _merge_domain_failure_history

from .batch_set1_helpers import hostalen_classification_result, hostalen_document_bundle


class SelectiveClassifier:
    """Offline classifier seam that fails only the requested declaration groups."""

    def __init__(self, failures: dict[str, Exception]) -> None:
        self.failures = failures
        self.seen_descriptions: list[str] = []

    async def classify(self, item: object) -> object:
        description = str(getattr(item, "description", ""))
        self.seen_descriptions.append(description)
        failure = self.failures.get(description)
        if failure is not None:
            raise failure
        return hostalen_classification_result()


class EmptyExpansionProvider:
    """Offline document-code expansion seam for group-isolation tests."""

    async def expand(self, code: str, *, language: str | None = None, reference_date=None) -> list[object]:
        _ = code, language, reference_date
        return []


def _line(line_id: str, description: str) -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=f"source-{line_id}",
        description=description,
        value="100.00",
        currency="EUR",
        hs_code="39012090",
    )


async def _run_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    lines: list[NormalizedDeclarationLine],
    classifier: SelectiveClassifier,
    *,
    integrity: LineSetIntegrityReport | None = None,
    job: BatchJob | None = None,
) -> tuple[BatchJob, BatchDecisionPipelineResult]:
    """Run the pipeline with deterministic lines and no live downstream providers."""

    bundle = hostalen_document_bundle()
    normalization = DeclarationLineNormalizationResult(
        lines=lines,
        source_line_ids_in_scope=tuple(line.source_line_id for line in lines),
    )
    monkeypatch.setattr(pipeline_module, "normalize_declaration_lines", lambda *_args, **_kwargs: normalization)
    monkeypatch.setattr(
        pipeline_module,
        "pipeline_line_set_integrity_report",
        lambda **_kwargs: integrity or LineSetIntegrityReport(status=LineSetIntegrityStatus.READY),
    )
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])
    active_job = job or BatchJob(job_id=bundle.bundle_id)
    result = await pipeline.run(
        job=active_job,
        document_bundle=bundle,
        classifier=classifier,
        document_code_expansion_provider=EmptyExpansionProvider(),
    )
    return active_job, result


@pytest.mark.asyncio
async def test_middle_group_provider_failure_preserves_prior_and_later_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expected failure blocks only its group and continues in group order."""

    lines = [
        _line("line-a", "Polyethylene alpha"),
        _line("line-b", "Polypropylene beta"),
        _line("line-c", "Polyamide gamma"),
    ]
    classifier = SelectiveClassifier({"Polypropylene beta": TimeoutError("supplier payload")})

    job, result = await _run_pipeline(monkeypatch, lines, classifier)

    assert classifier.seen_descriptions == ["Polyamide gamma", "Polyethylene alpha", "Polypropylene beta"]
    assert [line.line_id for line in result.normalized_lines] == ["line-a", "line-b", "line-c"]
    assert [item.line_id for item in result.processed_items] == ["line-a", "line-b", "line-c"]
    assert [summary.line_id for summary in result.synthesis.line_summaries] == ["line-a", "line-b", "line-c"]
    assert result.synthesis.classification_total_line_count == 3
    assert result.synthesis.classification_classified_line_count == 2
    assert result.synthesis.classification_blocked_line_count == 1
    failed = result.domain_failures
    assert len(failed) == 1
    assert failed[0].domain is DecisionDomain.CLASSIFICATION
    assert failed[0].code == "classification.timeout"
    assert failed[0].affected_line_ids == ["line-b"]
    workbenches = {workbench.line_id: workbench for workbench in result.classification_workbenches}
    assert failed[0].group_id == workbenches["line-b"].classification_group_id
    assert failed[0].safe_message == "Classification could not complete. Review the goods evidence and retry."
    assert job.domain_failures == failed
    assert workbenches["line-a"].candidates
    assert workbenches["line-b"].candidates == []
    assert workbenches["line-b"].can_advance_to_taric_enrichment is False
    assert workbenches["line-c"].candidates
    failed_item = next(item for item in result.processed_items if item.line_id == "line-b")
    assert failed_item.classification_failure_code == "classification.timeout"
    assert "supplier payload" not in (failed_item.classification_reasoning or "")


@pytest.mark.asyncio
async def test_group_ids_and_memberships_are_deterministic_across_input_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Classification group identities and member coverage do not depend on input order."""

    lines = [
        _line("line-b", "Polyethylene alpha"),
        _line("line-a", "Polyethylene alpha"),
        _line("line-c", "Polypropylene beta"),
    ]
    _job, forward = await _run_pipeline(monkeypatch, lines, SelectiveClassifier({}))
    _job, reversed_result = await _run_pipeline(
        monkeypatch,
        list(reversed(lines)),
        SelectiveClassifier({}),
    )

    def group_memberships(result: BatchDecisionPipelineResult) -> list[tuple[str | None, tuple[str, ...]]]:
        memberships = {
            (
                workbench.classification_group_id,
                tuple(workbench.classification_group_member_line_ids),
            )
            for workbench in result.classification_workbenches
        }
        return sorted(memberships, key=lambda membership: (membership[0] or "", membership[1]))

    assert group_memberships(forward) == group_memberships(reversed_result)
    assert ("line-a", "line-b") in [membership[1] for membership in group_memberships(forward)]
    assert len({item.line_id for item in forward.processed_items}) == len(forward.processed_items)


@pytest.mark.asyncio
async def test_retry_does_not_duplicate_group_rows_or_failure_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-running the same snapshot preserves exactly one row and failure per line/group."""

    lines = [
        _line("line-a", "Polyethylene alpha"),
        _line("line-b", "Polypropylene beta"),
        _line("line-c", "Polyamide gamma"),
    ]
    classifier = SelectiveClassifier({"Polypropylene beta": TimeoutError("retryable")})
    job, first = await _run_pipeline(monkeypatch, lines, classifier)
    _job, retry = await _run_pipeline(monkeypatch, lines, classifier, job=job)

    assert len(first.domain_failures) == len(retry.domain_failures) == 1
    assert retry.domain_failures[0].affected_line_ids == ["line-b"]
    assert [item.line_id for item in retry.processed_items] == ["line-a", "line-b", "line-c"]
    assert len({item.line_id for item in retry.processed_items}) == 3
    assert len(retry.classification_workbenches) == 3
    assert len({workbench.line_id for workbench in retry.classification_workbenches}) == 3
    assert job.domain_failures == retry.domain_failures


@pytest.mark.asyncio
async def test_new_snapshot_replaces_current_group_results_without_mutating_old_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new reviewed snapshot receives new workbenches instead of reusing old output."""

    bundle = hostalen_document_bundle()
    owner_id = "owner-1"
    first_snapshot = _reviewed_snapshot(
        snapshot_id="snapshot-1",
        packet_id=bundle.bundle_id,
        owner_id=owner_id,
        revision=0,
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id=owner_id,
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id=bundle.bundle_id,
            owner_id=owner_id,
        ).add_snapshot(first_snapshot),
    )
    monkeypatch.setattr(pipeline_module, "requires_approved_extraction_handoff", lambda _ledger: False)
    lines = [_line("line-a", "Polyethylene alpha")]

    _job, first = await _run_pipeline(monkeypatch, lines, SelectiveClassifier({}), job=job)
    second_snapshot = _reviewed_snapshot(
        snapshot_id="snapshot-2",
        packet_id=bundle.bundle_id,
        owner_id=owner_id,
        revision=1,
    )
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.add_snapshot(second_snapshot)
    _job, second = await _run_pipeline(monkeypatch, lines, SelectiveClassifier({}), job=job)

    assert {workbench.source_snapshot_id for workbench in first.classification_workbenches} == {"snapshot-1"}
    assert {workbench.source_snapshot_id for workbench in second.classification_workbenches} == {"snapshot-2"}
    assert {workbench.source_snapshot_id for workbench in job.classification_workbenches} == {"snapshot-2"}
    assert {workbench.source_snapshot_sha256 for workbench in first.classification_workbenches} == {
        first_snapshot.content_sha256
    }
    assert {workbench.source_snapshot_sha256 for workbench in second.classification_workbenches} == {
        second_snapshot.content_sha256
    }


@pytest.mark.asyncio
async def test_new_snapshot_global_block_clears_old_classification_workbenches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A globally blocked new snapshot cannot leave prior workbenches looking current."""

    bundle = hostalen_document_bundle()
    owner_id = "owner-1"
    first_snapshot = _reviewed_snapshot(
        snapshot_id="snapshot-1",
        packet_id=bundle.bundle_id,
        owner_id=owner_id,
        revision=0,
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id=owner_id,
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id=bundle.bundle_id,
            owner_id=owner_id,
        ).add_snapshot(first_snapshot),
    )
    monkeypatch.setattr(pipeline_module, "requires_approved_extraction_handoff", lambda _ledger: False)
    lines = [_line("line-a", "Polyethylene alpha")]
    _job, first = await _run_pipeline(monkeypatch, lines, SelectiveClassifier({}), job=job)
    assert first.classification_workbenches

    second_snapshot = _reviewed_snapshot(
        snapshot_id="snapshot-2",
        packet_id=bundle.bundle_id,
        owner_id=owner_id,
        revision=1,
    )
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.add_snapshot(second_snapshot)
    blocked = LineSetIntegrityReport(
        status=LineSetIntegrityStatus.BLOCKED,
        issues=(
            LineSetIntegrityIssue(
                issue_id="line_set.ambiguous_ownership",
                code="ambiguous_ownership",
                severity="blocking",
                reason="A source row cannot be assigned safely.",
                reviewer_action="Resolve source row ownership.",
            ),
        ),
    )

    with pytest.raises(pipeline_module.LineSetIntegrityBlockedError):
        await _run_pipeline(
            monkeypatch,
            lines,
            SelectiveClassifier({}),
            integrity=blocked,
            job=job,
        )

    assert job.classification_workbenches == []
    assert job.declaration_classification_workbenches == []
    assert job.declaration_line_groups == []


@pytest.mark.asyncio
async def test_one_line_missing_classification_input_keeps_nine_safe_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A line-local missing input produces one review row and preserves the other nine."""

    descriptions = [
        "Polymer amber",
        "Polymer birch",
        "Polymer cedar",
        "Polymer dogwood",
        "Polymer elm",
        "Polymer fir",
        "Polymer ginkgo",
        "Polymer hemlock",
        "Polymer ivy",
        "Polymer juniper",
    ]
    lines = [_line(f"line-{index:02d}", description) for index, description in enumerate(descriptions)]
    classifier = SelectiveClassifier(
        {"Polymer fir": DomainInputUnavailableError("missing technical detail")}
    )

    _job, result = await _run_pipeline(monkeypatch, lines, classifier)

    assert [item.line_id for item in result.processed_items] == [line.line_id for line in lines]
    assert sum(bool(workbench.candidates) for workbench in result.classification_workbenches) == 9
    failed_item = next(item for item in result.processed_items if item.line_id == "line-05")
    assert failed_item.classification_failure_code == "classification.missing_input"
    assert failed_item.taric_code == "39012090"
    assert failed_item.missing_classification_attributes == ["classification.missing_input"]
    assert result.domain_failures[0].affected_line_ids == ["line-05"]


@pytest.mark.asyncio
async def test_global_line_set_block_stops_all_group_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Global ambiguity remains fatal rather than becoming a partial group outcome."""

    blocked = LineSetIntegrityReport(
        status=LineSetIntegrityStatus.BLOCKED,
        issues=(
            LineSetIntegrityIssue(
                issue_id="line_set.ambiguous_ownership",
                code="ambiguous_ownership",
                severity="blocking",
                reason="A source row cannot be assigned safely.",
                reviewer_action="Resolve source row ownership.",
            ),
        ),
    )
    classifier = SelectiveClassifier({})

    with pytest.raises(pipeline_module.LineSetIntegrityBlockedError):
        await _run_pipeline(monkeypatch, [_line("line-a", "Polyethylene alpha")], classifier, integrity=blocked)

    assert classifier.seen_descriptions == []


def test_group_failure_history_deduplicates_retry_and_retains_new_snapshot() -> None:
    """A retry cannot duplicate one group failure, while a refreshed snapshot stays auditable."""

    original = DomainFailureOutcome(
        domain=DecisionDomain.CLASSIFICATION,
        code="classification.timeout",
        retryable=True,
        safe_message="Classification could not complete. Review the goods evidence and retry.",
        stage="decision_pipeline.classification",
        source_snapshot_id="snapshot-1",
        source_snapshot_sha256="a" * 64,
        group_id="group-b",
        affected_line_ids=["line-b"],
    )
    job = BatchJob(job_id="group-failure-history", domain_failure_history=[original])

    assert _merge_domain_failure_history(job, [original]) == [original]
    refreshed = original.model_copy(
        update={"source_snapshot_id": "snapshot-2", "source_snapshot_sha256": "b" * 64}
    )
    history = _merge_domain_failure_history(job, [original, refreshed])

    assert [failure.source_snapshot_id for failure in history] == ["snapshot-1", "snapshot-2"]
    assert all(failure.group_id == "group-b" for failure in history)


def test_group_failure_binds_the_current_snapshot_lineage() -> None:
    """The local failure record retains the exact reviewed snapshot, not provider text."""

    job = SimpleNamespace(
        packet_snapshot_ledger=SimpleNamespace(
            snapshots=[object()],
            current_snapshot=SimpleNamespace(
                snapshot_id="snapshot-current",
                content_sha256="c" * 64,
            ),
        )
    )

    failure = pipeline_module._domain_failure_from_exception(
        job,
        domain=DecisionDomain.CLASSIFICATION,
        error=TimeoutError("raw supplier payload"),
        group_id="group-b",
        affected_line_ids=["line-b"],
    )

    assert failure.source_snapshot_id == "snapshot-current"
    assert failure.source_snapshot_sha256 == "c" * 64
    assert failure.group_id == "group-b"
    assert "raw supplier payload" not in failure.safe_message


@pytest.mark.asyncio
async def test_grid_payload_exposes_failed_classification_as_blocked_without_provider_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The table keeps the row and gives a blocked, safe reviewer-facing state."""

    classifier = SelectiveClassifier({"Polypropylene beta": TimeoutError("secret provider response")})
    _job, result = await _run_pipeline(
        monkeypatch,
        [_line("line-a", "Polyethylene alpha"), _line("line-b", "Polypropylene beta")],
        classifier,
    )
    failed_item = next(item for item in result.processed_items if item.line_id == "line-b")
    successful_item = next(item for item in result.processed_items if item.line_id == "line-a")

    payload = review_grid_row_payload(1, failed_item)
    success_payload = review_grid_row_payload(0, successful_item)

    assert payload["workflow_key"] == "blocked"
    assert payload["taric_code_raw"] == "39012090"
    assert "secret provider response" not in str(payload)
    assert successful_item.classification_failure_code is None
    assert success_payload["workflow_key"] != "blocked"


def _reviewed_snapshot(
    *,
    snapshot_id: str,
    packet_id: str,
    owner_id: str,
    revision: int,
) -> ReviewedPacketSnapshot:
    """Build a minimal immutable reviewed snapshot for lineage tests."""

    return ReviewedPacketSnapshot.build(
        snapshot_id=snapshot_id,
        packet_id=packet_id,
        owner_id=owner_id,
        revision=revision,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={"revision": revision},
        schema_versions={"schema_extraction_result": "schema_extraction_result.v1"},
        actor_id="reviewer",
        created_at=datetime(2026, 7, 26, tzinfo=UTC),
    )
