"""Release-evidence regressions for paired golden and live evaluation reports."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from customs_assistant.testing.document_ai_eval import (
    EvaluationEvidence,
    EvaluationReport,
    LiveEvalConfiguration,
    LiveEvalMetadata,
    MetricResult,
    PromotionApproval,
    PromotionPolicy,
    ProtectedPopulationEvidence,
    build_evaluation_report_from_corpus,
    evaluate_evaluation_suite,
    evaluate_report_thresholds,
    execute_live_corpus_evaluation,
    minimum_perfect_sample_count,
    render_evaluation_report_markdown,
)
from customs_assistant.testing.packet_corpus import (
    CorpusPrediction,
    evaluate_corpus,
    load_corpus_manifest,
)

CORPUS_PATH = Path("tests/fixtures/packet_corpus/manifest.json")


def _metadata(corpus_version: str) -> LiveEvalMetadata:
    return LiveEvalMetadata(
        provider="google",
        model="gemini-test",
        prompt_version="prompt-v1",
        parser_version="parser-v1",
        config_version="config-v1",
        code_version="abc1234",
        corpus_version=corpus_version,
    )


def _report(kind: str, *, population: str, samples: int = 2_000) -> EvaluationReport:
    metrics = {
        "line_item_recall": MetricResult.from_counts(samples, samples),
        "line_item_precision": MetricResult.from_counts(samples, samples),
        "exact_money_currency_match": MetricResult.from_counts(samples, samples),
        "auto_accept_precision": MetricResult.from_counts(samples, samples),
        "classifier_calibration": MetricResult.from_counts(samples, samples),
        "provider_success_rate": MetricResult.from_counts(samples, samples),
        "silent_loss_rate": MetricResult.from_counts(0, samples),
    }
    report = EvaluationReport(
        metadata=_metadata(f"{kind}-v1"),
        rollback_metadata=_metadata("baseline-v1"),
        evidence=EvaluationEvidence(
            evaluation_kind=kind,
            population=population,
            prediction_source="runtime_workflow",
            evaluated_packet_count=samples,
            required_packet_count=samples,
            evaluated_required_packet_count=samples,
        ),
        sample_count=samples,
        metrics=metrics,
        total_cost_usd=Decimal("1.25"),
        latency_p95_ms=500,
        evaluator_versions=("evaluator-v1",),
        population_evidence=ProtectedPopulationEvidence(
            document_family_counts={"commercial_invoice": samples},
            held_out_document_family_counts={"commercial_invoice": samples},
            commercial_invoice_count=samples,
            invoice_row_count=samples,
            auto_accept_decision_count=samples,
        ),
        cohorts=[
            {
                "document_family": "commercial_invoice",
                "template_cohort": "all",
                "sample_count": samples,
                "metrics": {"line_item_recall": metrics["line_item_recall"]},
            }
        ],
    )
    if kind != "live":
        return report
    report_hash = report.approval_payload_sha256()
    return EvaluationReport.model_validate(
        {
            **report.model_dump(mode="json"),
            "promotion_approvals": [
                PromotionApproval(
                    role="product_owner",
                    actor_id="product-owner-1",
                    report_sha256=report_hash,
                ),
                PromotionApproval(
                    role="customs_compliance_reviewer",
                    actor_id="compliance-reviewer-1",
                    report_sha256=report_hash,
                ),
                PromotionApproval(
                    role="engineering_owner",
                    actor_id="engineering-owner-1",
                    report_sha256=report_hash,
                ),
            ],
        }
    )


def test_paired_golden_and_approved_live_reports_can_pass_strict_gate() -> None:
    decision = evaluate_evaluation_suite(
        _report("golden", population="synthetic_golden"),
        _report("live", population="approved_redacted_live"),
        PromotionPolicy(),
    )

    assert decision.status == "approved"
    assert decision.blockers == []


def test_paired_reports_require_three_distinct_role_approvals() -> None:
    live = _report("live", population="approved_redacted_live").model_copy(update={"promotion_approvals": []})

    decision = evaluate_evaluation_suite(
        _report("golden", population="synthetic_golden"),
        live,
        PromotionPolicy(),
    )

    assert decision.status == "insufficient_evidence"
    assert set(decision.blockers) >= {
        "live:missing_approval:product_owner",
        "live:missing_approval:customs_compliance_reviewer",
        "live:missing_approval:engineering_owner",
    }


def test_role_approvals_must_reference_the_exact_redacted_report() -> None:
    report = _report("live", population="approved_redacted_live")
    approvals = list(report.promotion_approvals)
    approvals[-1] = approvals[-1].model_copy(update={"report_sha256": "b" * 64})

    with pytest.raises(ValidationError, match="one report hash"):
        EvaluationReport.model_validate(
            {**report.model_dump(mode="json"), "promotion_approvals": approvals}
        )

    wrong_report_approvals = [
        approval.model_copy(update={"report_sha256": "b" * 64})
        for approval in report.promotion_approvals
    ]
    with pytest.raises(ValidationError, match="match the redacted report hash"):
        EvaluationReport.model_validate(
            {
                **report.model_dump(mode="json"),
                "promotion_approvals": wrong_report_approvals,
            }
        )


def test_minimum_perfect_denominators_are_explicit_for_epic_thresholds() -> None:
    assert minimum_perfect_sample_count(0.95) == 73
    assert minimum_perfect_sample_count(0.98) == 189
    assert minimum_perfect_sample_count(0.99) == 381
    assert minimum_perfect_sample_count(0.998) == 1_917


def test_authorized_private_pilot_is_not_release_evidence() -> None:
    decision = evaluate_evaluation_suite(
        _report("golden", population="synthetic_golden"),
        _report("live", population="authorized_private_pilot", samples=10),
        PromotionPolicy(),
    )

    assert decision.status == "insufficient_evidence"
    assert "live:population_not_approved" in decision.blockers


def test_live_report_with_unknown_cost_or_latency_cannot_pass() -> None:
    report = _report("live", population="approved_redacted_live").model_copy(
        update={"total_cost_usd": None, "latency_p95_ms": None}
    )

    decision = evaluate_report_thresholds(report, PromotionPolicy())

    assert decision.status == "insufficient_evidence"
    assert "cost_evidence" in decision.blockers
    assert "latency_evidence" in decision.blockers


def test_markdown_report_contains_counts_intervals_thresholds_and_no_metadata_secrets() -> None:
    report = _report("golden", population="synthetic_golden")

    rendered = render_evaluation_report_markdown(report, PromotionPolicy())

    assert "2000/2000" in rendered
    assert "95% CI" in rendered
    assert "99.80%" in rendered
    assert "authorization" not in rendered.casefold()


def test_corpus_bridge_preserves_exact_denominators_and_release_coverage() -> None:
    manifest = load_corpus_manifest(CORPUS_PATH)
    corpus_report = evaluate_corpus(
        manifest,
        [CorpusPrediction.from_expected(packet) for packet in manifest.packets],
    )

    report = build_evaluation_report_from_corpus(
        corpus_report,
        metadata=_metadata(manifest.corpus_version),
        rollback_metadata=_metadata("baseline-v1"),
        evaluation_kind="golden",
        population="synthetic_golden",
        prediction_source="evaluator_contract",
    )

    line_recall = report.metrics["line_item_recall"]
    assert line_recall.numerator == corpus_report.metrics["line_item_recall"].numerator
    assert line_recall.denominator == corpus_report.metrics["line_item_recall"].denominator
    assert report.evidence.required_packet_count == 6
    assert report.evidence.evaluated_required_packet_count == 6
    decision = evaluate_report_thresholds(report, PromotionPolicy())
    assert decision.status == "insufficient_evidence"
    assert "runtime_predictions_not_evaluated" in decision.blockers


@pytest.mark.asyncio
async def test_live_corpus_runner_is_gated_and_emits_no_report_when_disabled() -> None:
    calls = 0

    async def provider_runner() -> list[CorpusPrediction]:
        nonlocal calls
        calls += 1
        raise AssertionError("provider runner must remain offline")

    result = await execute_live_corpus_evaluation(
        LiveEvalConfiguration(enabled=False),
        metadata=None,
        rollback_metadata=None,
        manifest=load_corpus_manifest(CORPUS_PATH),
        population="approved_redacted_live",
        prediction_runner=provider_runner,
    )

    assert result.execution.status == "not_checked"
    assert result.report is None
    assert result.decision is None
    assert calls == 0


@pytest.mark.asyncio
async def test_live_runner_rejects_false_approved_label_before_provider_call() -> None:
    calls = 0

    async def provider_runner() -> list[CorpusPrediction]:
        nonlocal calls
        calls += 1
        return []

    with pytest.raises(ValueError, match="approved-anonymized"):
        await execute_live_corpus_evaluation(
            LiveEvalConfiguration(enabled=True, authorization_token="approved-run"),
            metadata=_metadata("synthetic-v1"),
            rollback_metadata=_metadata("baseline-v1"),
            manifest=load_corpus_manifest(CORPUS_PATH),
            population="approved_redacted_live",
            prediction_runner=provider_runner,
        )

    assert calls == 0
