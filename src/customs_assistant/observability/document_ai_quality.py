"""Quality metrics snapshots for Document AI packet diff results."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.testing.document_ai_packet_diff import (
    PacketDiffFailure,
    PacketDiffResult,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MetricStatus = Literal["ready", "not_checked"]


class DocumentAIQualityStage(StrEnum):
    """Document AI workflow stages used for quality metrics."""

    TRIAGE = "triage"
    EXTRACTION = "extraction"
    LINE_NORMALIZATION = "line_normalization"
    VALUATION = "valuation"
    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    REVIEW_ISSUE = "review_issue"
    EXPORT = "export"


class _QualityModel(BaseModel):
    """Base model for strict quality snapshot contracts."""

    model_config = ConfigDict(extra="forbid")


class DocumentAIQualityMetric(_QualityModel):
    """One stage-specific Document AI quality metric.

    Args:
        metric_key: Stable machine-readable metric key.
        stage: Workflow stage measured by the metric.
        label: Human-readable metric label.
        status: Whether the metric had enough observations to be computed.
        value: Ratio metric value in the range 0..1, when applicable.
        numerator: Passing or matched observation count for ratio metrics.
        denominator: Checked observation count for ratio metrics.
        count: Count value for non-ratio metrics.
    """

    metric_key: str
    stage: DocumentAIQualityStage
    label: str
    status: MetricStatus = "not_checked"
    value: float | None = None
    numerator: int | None = None
    denominator: int | None = None
    count: int | None = None


class DocumentAIQualityPacketSummary(_QualityModel):
    """Packet-level summary included in a quality snapshot.

    Args:
        packet_id: Golden packet identifier.
        passed: Whether the packet diff passed.
        failure_count: Number of diff failures for the packet.
        warning_count: Number of non-fatal diff warnings for the packet.
    """

    packet_id: str
    passed: bool
    failure_count: int
    warning_count: int


class ReviewQuestionEvaluation(_QualityModel):
    """Ground-truth comparison of questions; keys contain no document values."""

    expected_field_keys: frozenset[str]
    actual_field_keys: frozenset[str]
    recovery_seconds: float | None = Field(default=None, ge=0)


def build_review_question_metrics(
    evaluations: Sequence[ReviewQuestionEvaluation],
) -> dict[str, DocumentAIQualityMetric]:
    """Measure unnecessary and missed questions without rewarding silent failures."""
    true_positives = sum(len(e.expected_field_keys & e.actual_field_keys) for e in evaluations)
    asked = sum(len(e.actual_field_keys) for e in evaluations)
    expected = sum(len(e.expected_field_keys) for e in evaluations)
    metrics: dict[str, DocumentAIQualityMetric] = {}
    for key, numerator, denominator in (
        ("meaningful_question_precision", true_positives, asked),
        ("meaningful_question_recall", true_positives, expected),
        ("unnecessary_question_rate", asked - true_positives, asked),
        ("missed_difference_rate", expected - true_positives, expected),
    ):
        metrics[key] = DocumentAIQualityMetric(
            metric_key=key, stage=DocumentAIQualityStage.REVIEW_ISSUE,
            label=key.replace("_", " "), status="ready" if denominator else "not_checked",
            numerator=numerator, denominator=denominator,
            value=numerator / denominator if denominator else None,
        )
    times = sorted(e.recovery_seconds for e in evaluations if e.recovery_seconds is not None)
    median = ((times[(len(times) - 1) // 2] + times[len(times) // 2]) / 2) if times else None
    metrics["median_recovery_ms"] = DocumentAIQualityMetric(
        metric_key="median_recovery_ms", stage=DocumentAIQualityStage.REVIEW_ISSUE,
        label="Median recovery milliseconds", status="ready" if times else "not_checked",
        count=round(median * 1000) if median is not None else None,
    )
    return metrics


class DocumentAIQualitySnapshot(_QualityModel):
    """JSON-serializable Document AI quality snapshot.

    Args:
        schema_version: Stable snapshot schema identifier.
        packet_count: Number of packet diff results included.
        passed_packet_count: Number of passing packet diff results.
        failed_packet_count: Number of failing packet diff results.
        warning_count: Total non-fatal diff warnings.
        failure_counts_by_stage: Diff failure counts keyed by workflow stage.
        failure_counts_by_code: Diff failure counts keyed by stable failure code.
        metrics: Stage-specific quality metrics keyed by metric key.
        packets: Packet-level pass/fail summaries.
    """

    schema_version: str = "document_ai_quality_metrics.v1"
    packet_count: int
    passed_packet_count: int
    failed_packet_count: int
    warning_count: int
    failure_counts_by_stage: dict[str, int] = Field(default_factory=dict)
    failure_counts_by_code: dict[str, int] = Field(default_factory=dict)
    metrics: dict[str, DocumentAIQualityMetric] = Field(default_factory=dict)
    packets: list[DocumentAIQualityPacketSummary] = Field(default_factory=list)

    def human_readable_summary(self) -> str:
        """Return a concise reviewer-facing quality summary."""

        lines = [
            (
                "Document AI quality snapshot: "
                f"{self.packet_count} packet(s), "
                f"{self.passed_packet_count} passed, "
                f"{self.failed_packet_count} failed."
            )
        ]
        for metric in self.metrics.values():
            prefix = f"- {metric.stage.value}/{metric.metric_key}: "
            if metric.status == "not_checked":
                lines.append(prefix + "not checked")
            elif metric.count is not None:
                lines.append(prefix + str(metric.count))
            elif metric.value is not None:
                numerator = metric.numerator if metric.numerator is not None else 0
                denominator = metric.denominator if metric.denominator is not None else 0
                lines.append(
                    prefix
                    + f"{numerator}/{denominator} ({metric.value * 100:.1f}%)"
                )
        return "\n".join(lines)


def build_document_ai_quality_snapshot(
    diff_results: Sequence[PacketDiffResult | Mapping[str, object]],
    *,
    question_evaluations: Sequence[ReviewQuestionEvaluation] | None = None,
) -> DocumentAIQualitySnapshot:
    """Build a quality snapshot from deterministic packet diff results.

    Args:
        diff_results: Packet diff result models or serialized mappings.

    Returns:
        A JSON-serializable snapshot with stage-specific quality metrics.
    """

    results = [_as_diff_result(result) for result in diff_results]
    packet_count = len(results)
    passed_packet_count = sum(1 for result in results if result.passed)
    failures = [failure for result in results for failure in result.failures]
    metrics = _build_metrics(results, failures)
    if question_evaluations is not None:
        metrics.update(build_review_question_metrics(question_evaluations))

    return DocumentAIQualitySnapshot(
        packet_count=packet_count,
        passed_packet_count=passed_packet_count,
        failed_packet_count=packet_count - passed_packet_count,
        warning_count=sum(len(result.warnings) for result in results),
        failure_counts_by_stage=_failure_counts_by_stage(failures),
        failure_counts_by_code=_failure_counts_by_code(failures),
        metrics=metrics,
        packets=[
            DocumentAIQualityPacketSummary(
                packet_id=result.packet_id,
                passed=result.passed,
                failure_count=len(result.failures),
                warning_count=len(result.warnings),
            )
            for result in results
        ],
    )


def _build_metrics(
    results: list[PacketDiffResult],
    failures: list[PacketDiffFailure],
) -> dict[str, DocumentAIQualityMetric]:
    documents_checked = _metric_total(results, "documents_checked")
    document_checked_packets = sum(
        1 for result in results if _metric_total([result], "documents_checked") > 0
    )
    fields_checked = _metric_total(results, "fields_checked")
    lines_checked = _metric_total(results, "lines_checked")
    expected_issues_checked = _metric_total(results, "expected_issues_checked")

    missing_lines = _unique_failure_count(results, {"line_missing"}, "line_id")
    unexpected_lines = _unique_failure_count(results, {"unexpected_line"}, "line_id")
    matched_lines = max(lines_checked - missing_lines, 0)
    produced_lines = matched_lines + unexpected_lines

    return {
        "document_type_accuracy": _accuracy_metric(
            metric_key="document_type_accuracy",
            stage=DocumentAIQualityStage.TRIAGE,
            label="Document type accuracy",
            denominator=documents_checked,
            incorrect_count=_unique_failure_count(
                results,
                {"document_missing", "document_type_mismatch"},
                "document_id",
            ),
        ),
        "document_role_accuracy": _accuracy_metric(
            metric_key="document_role_accuracy",
            stage=DocumentAIQualityStage.TRIAGE,
            label="Document role accuracy",
            denominator=documents_checked,
            incorrect_count=_unique_failure_count(
                results,
                {"document_missing", "document_role_mismatch"},
                "document_id",
            ),
        ),
        "primary_invoice_selection_accuracy": _accuracy_metric(
            metric_key="primary_invoice_selection_accuracy",
            stage=DocumentAIQualityStage.TRIAGE,
            label="Primary invoice selection accuracy",
            denominator=document_checked_packets,
            incorrect_count=_packet_failure_count(
                results,
                {"primary_invoice_mismatch"},
            ),
        ),
        "material_field_exact_match_accuracy": _accuracy_metric(
            metric_key="material_field_exact_match_accuracy",
            stage=DocumentAIQualityStage.EXTRACTION,
            label="Material field exact-match accuracy",
            denominator=fields_checked,
            incorrect_count=_unique_failure_count(
                results,
                {
                    "field_missing",
                    "field_value_mismatch",
                    "field_currency_mismatch",
                },
                "field_key",
                include_code=False,
            ),
        ),
        "line_item_boundary_precision": _fraction_metric(
            metric_key="line_item_boundary_precision",
            stage=DocumentAIQualityStage.LINE_NORMALIZATION,
            label="Line-item boundary precision",
            numerator=matched_lines,
            denominator=produced_lines,
            checked=lines_checked,
        ),
        "line_item_boundary_recall": _fraction_metric(
            metric_key="line_item_boundary_recall",
            stage=DocumentAIQualityStage.LINE_NORMALIZATION,
            label="Line-item boundary recall",
            numerator=matched_lines,
            denominator=lines_checked,
            checked=lines_checked,
        ),
        "customs_value_tolerance_match": _accuracy_metric(
            metric_key="customs_value_tolerance_match",
            stage=DocumentAIQualityStage.VALUATION,
            label="Customs value tolerance match",
            denominator=lines_checked,
            incorrect_count=_unique_failure_count(
                results,
                {"line_missing", "line_customs_value_mismatch"},
                "line_id",
            ),
        ),
        "taric_exact_match": _accuracy_metric(
            metric_key="taric_exact_match",
            stage=DocumentAIQualityStage.CLASSIFICATION,
            label="TARIC exact match",
            denominator=lines_checked,
            incorrect_count=_unique_failure_count(
                results,
                {"line_missing", "line_taric_mismatch"},
                "line_id",
            ),
        ),
        "origin_exact_match": _accuracy_metric(
            metric_key="origin_exact_match",
            stage=DocumentAIQualityStage.ORIGIN,
            label="Origin exact match",
            denominator=lines_checked,
            incorrect_count=_unique_failure_count(
                results,
                {"line_missing", "line_origin_mismatch"},
                "line_id",
            ),
        ),
        "expected_issue_recall": _accuracy_metric(
            metric_key="expected_issue_recall",
            stage=DocumentAIQualityStage.REVIEW_ISSUE,
            label="Expected issue recall",
            denominator=expected_issues_checked,
            incorrect_count=_unique_failure_count(
                results,
                {"expected_issue_missing"},
                "issue_id",
            ),
        ),
        "unexpected_blocking_issue_count": DocumentAIQualityMetric(
            metric_key="unexpected_blocking_issue_count",
            stage=DocumentAIQualityStage.REVIEW_ISSUE,
            label="Unexpected blocking issue count",
            status="ready",
            count=_unique_failure_count(
                results,
                {"forbidden_issue_present"},
                "issue_id",
            ),
        ),
    }


def _as_diff_result(
    result: PacketDiffResult | Mapping[str, object],
) -> PacketDiffResult:
    if isinstance(result, PacketDiffResult):
        return result
    return PacketDiffResult.model_validate(result)


def _accuracy_metric(
    *,
    metric_key: str,
    stage: DocumentAIQualityStage,
    label: str,
    denominator: int,
    incorrect_count: int,
) -> DocumentAIQualityMetric:
    if denominator <= 0:
        return DocumentAIQualityMetric(
            metric_key=metric_key,
            stage=stage,
            label=label,
            denominator=0,
            status="not_checked",
        )
    numerator = max(denominator - incorrect_count, 0)
    return _fraction_metric(
        metric_key=metric_key,
        stage=stage,
        label=label,
        numerator=numerator,
        denominator=denominator,
        checked=denominator,
    )


def _fraction_metric(
    *,
    metric_key: str,
    stage: DocumentAIQualityStage,
    label: str,
    numerator: int,
    denominator: int,
    checked: int,
) -> DocumentAIQualityMetric:
    if checked <= 0 or denominator <= 0:
        return DocumentAIQualityMetric(
            metric_key=metric_key,
            stage=stage,
            label=label,
            denominator=max(denominator, 0),
            status="not_checked",
        )
    bounded_numerator = min(max(numerator, 0), denominator)
    return DocumentAIQualityMetric(
        metric_key=metric_key,
        stage=stage,
        label=label,
        status="ready",
        value=round(bounded_numerator / denominator, 6),
        numerator=bounded_numerator,
        denominator=denominator,
    )


def _metric_total(results: Sequence[PacketDiffResult], key: str) -> int:
    total = 0
    for result in results:
        value = result.metric_summary.get(key, 0)
        if isinstance(value, int):
            total += value
        elif isinstance(value, float):
            total += int(value)
    return total


def _failure_counts_by_stage(failures: Sequence[PacketDiffFailure]) -> dict[str, int]:
    counts: dict[str, int] = {stage.value: 0 for stage in DocumentAIQualityStage}
    for failure in failures:
        area = str(failure.area)
        if area in counts:
            counts[area] += 1
    return counts


def _failure_counts_by_code(failures: Sequence[PacketDiffFailure]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for failure in failures:
        counts[failure.code] = counts.get(failure.code, 0) + 1
    return dict(sorted(counts.items()))


def _unique_failure_count(
    results: Sequence[PacketDiffResult],
    codes: set[str],
    key_attr: Literal["document_id", "field_key", "line_id", "issue_id"],
    *,
    include_code: bool = True,
) -> int:
    keys: set[tuple[str, str, str, str]] = set()
    for result in results:
        for failure in result.failures:
            if failure.code not in codes:
                continue
            key_value = _failure_key_value(failure, key_attr)
            code_key = failure.code if include_code else ""
            keys.add((result.packet_id, str(failure.area), code_key, key_value))
    return len(keys)


def _packet_failure_count(
    results: Sequence[PacketDiffResult],
    codes: set[str],
) -> int:
    return sum(
        1
        for result in results
        if any(failure.code in codes for failure in result.failures)
    )


def _failure_key_value(
    failure: PacketDiffFailure,
    key_attr: Literal["document_id", "field_key", "line_id", "issue_id"],
) -> str:
    value = getattr(failure, key_attr)
    if value:
        return str(value)
    if failure.issue_id:
        return failure.issue_id
    if failure.line_id:
        return failure.line_id
    if failure.field_key:
        return failure.field_key
    if failure.document_id:
        return failure.document_id
    return failure.message
