from __future__ import annotations

from customs_assistant.testing.document_ai_eval import (
    EvaluationCohort,
    EvaluationReport,
    LiveEvalMetadata,
    MetricResult,
    PromotionPolicy,
    detect_drift,
    evaluate_promotion,
)


def _metadata(version: str) -> LiveEvalMetadata:
    return LiveEvalMetadata(
        provider="provider",
        model="model",
        prompt_version=version,
        parser_version="parser-v1",
        config_version=version,
        code_version="abc1234",
        corpus_version="packet-corpus.v1",
    )


def _report(*, safety: float = 1.0, samples: int = 100, invoice_recall: float = 0.98) -> EvaluationReport:
    metrics = {
        "line_item_recall": MetricResult(value=0.98, sample_count=samples, confidence_interval_95=(0.95, 0.99)),
        "line_item_precision": MetricResult(value=0.98, sample_count=samples, confidence_interval_95=(0.95, 0.99)),
        "exact_money_currency_match": MetricResult(value=0.99, sample_count=samples, confidence_interval_95=(0.96, 1.0)),
        "auto_accept_precision": MetricResult(value=safety, sample_count=samples, confidence_interval_95=(safety, safety)),
        "classifier_calibration": MetricResult(value=0.95, sample_count=samples, confidence_interval_95=(0.92, 0.97)),
        "provider_success_rate": MetricResult(value=0.99, sample_count=samples, confidence_interval_95=(0.97, 1.0)),
    }
    return EvaluationReport(
        metadata=_metadata("candidate"),
        rollback_metadata=_metadata("baseline"),
        sample_count=samples,
        metrics=metrics,
        cohorts=[
            EvaluationCohort(
                document_family="commercial_invoice",
                template_cohort="digital",
                sample_count=samples,
                metrics={"line_item_recall": metrics["line_item_recall"].model_copy(update={"value": invoice_recall})},
            )
        ],
        redacted_failure_ids=[],
        total_cost_usd="1.25",
        latency_p95_ms=900,
    )


def test_better_average_cannot_override_worse_safety_metric() -> None:
    decision = evaluate_promotion(_report(safety=0.98), _report(safety=1.0), PromotionPolicy())
    assert decision.status == "rejected"
    assert "auto_accept_precision" in decision.blockers


def test_insufficient_sample_size_cannot_be_promoted() -> None:
    decision = evaluate_promotion(_report(samples=10), _report(), PromotionPolicy(minimum_sample_count=50))
    assert decision.status == "insufficient_evidence"


def test_per_family_regression_blocks_global_promotion() -> None:
    decision = evaluate_promotion(_report(invoice_recall=0.80), _report(invoice_recall=0.98), PromotionPolicy())
    assert decision.status == "rejected"
    assert any("commercial_invoice" in blocker for blocker in decision.blockers)
    alert = detect_drift(_report(invoice_recall=0.80), _report(invoice_recall=0.98))[0]
    assert alert.disposition == "needs_review"
    assert alert.quarantined is True
