from __future__ import annotations

from decimal import Decimal

from customs_assistant.testing.document_ai_eval import (
    EvaluationCohort,
    EvaluationEvidence,
    EvaluationReport,
    LiveEvalMetadata,
    MetricResult,
    PromotionApproval,
    PromotionPolicy,
    ProtectedPopulationEvidence,
    detect_drift,
    evaluate_promotion,
    evaluate_report_thresholds,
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


def _report(
    *,
    safety: float = 1.0,
    samples: int = 2_000,
    invoice_recall: float = 0.98,
    lower_bounds: dict[str, float] | None = None,
) -> EvaluationReport:
    lower_bounds = lower_bounds or {}

    def metric(name: str, value: float) -> MetricResult:
        return MetricResult(
            value=value,
            sample_count=samples,
            confidence_interval_95=(lower_bounds.get(name, value), value),
        )

    metrics = {
        "line_item_recall": metric("line_item_recall", 0.98),
        "line_item_precision": metric("line_item_precision", 0.99),
        "exact_money_currency_match": metric("exact_money_currency_match", 0.995),
        "auto_accept_precision": metric("auto_accept_precision", safety),
        "classifier_calibration": metric("classifier_calibration", 0.95),
        "provider_success_rate": metric("provider_success_rate", 0.99),
        "silent_loss_rate": metric("silent_loss_rate", 0.0),
    }
    return EvaluationReport(
        metadata=_metadata("candidate"),
        rollback_metadata=_metadata("baseline"),
        evidence=EvaluationEvidence(
            evaluation_kind="golden",
            population="synthetic_golden",
            prediction_source="runtime_workflow",
            evaluated_packet_count=samples,
            required_packet_count=samples,
            evaluated_required_packet_count=samples,
        ),
        sample_count=samples,
        metrics=metrics,
        cohorts=[
            EvaluationCohort(
                document_family="commercial_invoice",
                template_cohort="digital",
                sample_count=samples,
                metrics={
                    "line_item_recall": metrics["line_item_recall"].model_copy(
                        update={
                            "value": invoice_recall,
                            "confidence_interval_95": (invoice_recall, invoice_recall),
                        }
                    )
                },
            )
        ],
        redacted_failure_ids=[],
        total_cost_usd="1.25",
        latency_p95_ms=900,
        evaluator_versions=("evaluator-v1",),
        population_evidence=ProtectedPopulationEvidence(
            document_family_counts={"commercial_invoice": samples},
            held_out_document_family_counts={"commercial_invoice": samples},
            commercial_invoice_count=samples,
            invoice_row_count=samples,
            auto_accept_decision_count=samples,
        ),
    )


def test_better_average_cannot_override_worse_safety_metric() -> None:
    decision = evaluate_promotion(_report(safety=0.98), _report(safety=1.0), PromotionPolicy())
    assert decision.status == "rejected"
    assert "auto_accept_precision" in decision.blockers


def test_insufficient_sample_size_cannot_be_promoted() -> None:
    decision = evaluate_promotion(_report(samples=10), _report(), PromotionPolicy(minimum_sample_count=50))
    assert decision.status == "insufficient_evidence"


def test_epic_threshold_defaults_are_not_weaker_than_issue_464() -> None:
    policy = PromotionPolicy()

    assert policy.minimum_metrics["line_item_recall"] == 0.95
    assert policy.minimum_metrics["line_item_precision"] == 0.98
    assert policy.minimum_metrics["exact_money_currency_match"] == 0.99
    assert policy.minimum_metrics["auto_accept_precision"] == 0.998


def test_point_estimate_cannot_pass_when_lower_confidence_bound_misses_floor() -> None:
    report = _report(
        lower_bounds={"line_item_precision": 0.979},
    )

    decision = evaluate_report_thresholds(report, PromotionPolicy())

    assert decision.status == "insufficient_evidence"
    assert "confidence_lower_bound:line_item_precision" in decision.blockers


def test_missing_metric_denominator_is_not_checked_and_cannot_pass() -> None:
    report = _report()
    report.metrics["exact_money_currency_match"] = MetricResult.not_checked()

    decision = evaluate_report_thresholds(report, PromotionPolicy())

    assert decision.status == "insufficient_evidence"
    assert "metric_evidence:exact_money_currency_match" in decision.blockers


def test_silent_error_or_missing_required_packet_blocks_threshold_gate() -> None:
    report = _report().model_copy(
        update={
            "evidence": _report().evidence.model_copy(
                update={
                    "critical_silent_error_count": 1,
                    "missing_required_packet_ids": ["packet-opaque-001"],
                    "evaluated_required_packet_count": 1_999,
                }
            )
        }
    )

    decision = evaluate_report_thresholds(report, PromotionPolicy())

    assert decision.status == "rejected"
    assert "critical_silent_errors" in decision.blockers
    assert "missing_required_packets" in decision.blockers


def test_per_family_regression_blocks_global_promotion() -> None:
    decision = evaluate_promotion(_report(invoice_recall=0.80), _report(invoice_recall=0.98), PromotionPolicy())
    assert decision.status == "rejected"
    assert any("commercial_invoice" in blocker for blocker in decision.blockers)
    alert = detect_drift(_report(invoice_recall=0.80), _report(invoice_recall=0.98))[0]
    assert alert.disposition == "needs_review"
    assert alert.quarantined is True


def test_missing_candidate_family_cannot_hide_behind_global_average() -> None:
    candidate = _report().model_copy(update={"cohorts": []})

    decision = evaluate_promotion(candidate, _report(), PromotionPolicy())

    assert decision.status == "insufficient_evidence"
    assert "family_metrics:commercial_invoice" in decision.blockers
    assert "missing_candidate_cohort:commercial_invoice/digital" in decision.blockers


def test_unknown_critical_failure_blocks_profile_promotion() -> None:
    report = _report().model_copy(
        update={"evidence": _report().evidence.model_copy(update={"unknown_critical_failure_count": 1})}
    )

    decision = evaluate_report_thresholds(report, PromotionPolicy())

    assert decision.status == "rejected"
    assert "unknown_critical_failures" in decision.blockers


def test_cost_exception_requires_bound_product_owner_approval() -> None:
    candidate = _report().model_copy(
        update={"total_cost_usd": Decimal("2.00"), "product_owner_cost_exception": True}
    )
    report_hash = candidate.approval_payload_sha256()
    approved_candidate = type(candidate).model_validate(
        {
            **candidate.model_dump(mode="json"),
            "promotion_approvals": [
                PromotionApproval(
                    role="product_owner",
                    actor_id="product-owner-1",
                    report_sha256=report_hash,
                )
            ],
        }
    )

    rejected = evaluate_promotion(candidate, _report(), PromotionPolicy())
    approved = evaluate_promotion(approved_candidate, _report(), PromotionPolicy())

    assert "cost_regression" in rejected.blockers
    assert "cost_regression" not in approved.blockers
