from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.testing.document_ai_eval import (
    TIER_1_DOCUMENT_FAMILIES,
    EvaluationCohort,
    EvaluationEvidence,
    EvaluationReport,
    LiveEvalConfiguration,
    LiveEvalMetadata,
    MetricResult,
    PromotionPolicy,
    ProtectedPopulationEvidence,
    evaluate_report_thresholds,
    execute_live_evaluation,
)


def test_default_live_eval_is_skipped_without_calling_provider() -> None:
    calls = 0

    def provider() -> list[object]:
        nonlocal calls
        calls += 1
        raise AssertionError("provider must remain offline")

    result = execute_live_evaluation(
        LiveEvalConfiguration(enabled=False),
        metadata=None,
        provider_runner=provider,
    )

    assert result.status == "not_checked"
    assert result.readiness == "not_checked"
    assert calls == 0


def test_explicit_live_eval_fails_closed_when_version_metadata_is_missing() -> None:
    with pytest.raises(ValueError, match="metadata is required"):
        execute_live_evaluation(
            LiveEvalConfiguration(enabled=True, authorization_token="approved-run"),
            metadata=None,
            provider_runner=lambda: [],
        )

    with pytest.raises(ValidationError):
        LiveEvalMetadata(
            provider="azure-document-intelligence",
            model="layout",
            prompt_version="",
            parser_version="v1",
            config_version="v1",
            code_version="abc123",
            corpus_version="packet-corpus.v1",
        )


def test_provider_failure_becomes_needs_review_without_leaking_exception() -> None:
    metadata = LiveEvalMetadata(
        provider="provider",
        model="model",
        prompt_version="prompt-v1",
        parser_version="parser-v1",
        config_version="config-v1",
        code_version="abc1234",
        corpus_version="packet-corpus.v1",
    )

    result = execute_live_evaluation(
        LiveEvalConfiguration(enabled=True, authorization_token="approved-run"),
        metadata=metadata,
        provider_runner=lambda: (_ for _ in ()).throw(RuntimeError("customer payload")),
    )

    assert result.status == "provider_failed"
    assert result.readiness == "needs_review"
    assert result.observation_count == 0
    assert "customer payload" not in result.model_dump_json()


def test_tier_1_family_list_matches_shared_epic_contract() -> None:
    assert TIER_1_DOCUMENT_FAMILIES == (
        "commercial_invoice",
        "packing_list",
        "bill_of_lading_transport_document",
        "certificate_of_origin",
        "insurance_evidence",
        "freight_service_terminal_invoice",
        "payment_order",
        "health_quality_analysis_certificate",
        "notice_of_arrival",
        "dispatch_instruction",
    )


def test_population_denominators_fail_closed_per_active_family() -> None:
    metadata = LiveEvalMetadata(
        provider="provider",
        model="model",
        prompt_version="prompt-v1",
        parser_version="parser-v1",
        config_version="config-v1",
        code_version="abc1234",
        corpus_version="corpus-v1",
    )
    perfect = MetricResult.from_counts(2_000, 2_000)
    report = EvaluationReport(
        metadata=metadata,
        rollback_metadata=metadata,
        evidence=EvaluationEvidence(
            evaluation_kind="golden",
            population="synthetic_golden",
            prediction_source="runtime_workflow",
            evaluated_packet_count=2_000,
            required_packet_count=2_000,
            evaluated_required_packet_count=2_000,
        ),
        sample_count=2_000,
        metrics={
            "line_item_recall": perfect,
            "line_item_precision": perfect,
            "exact_money_currency_match": perfect,
            "auto_accept_precision": perfect,
            "classifier_calibration": perfect,
            "provider_success_rate": perfect,
            "silent_loss_rate": MetricResult.from_counts(0, 2_000),
        },
        cohorts=[
            EvaluationCohort(
                document_family="commercial_invoice",
                template_cohort="held_out",
                sample_count=2_000,
                metrics={"line_item_recall": perfect},
            )
        ],
        population_evidence=ProtectedPopulationEvidence(
            document_family_counts={"commercial_invoice": 200},
            held_out_document_family_counts={"commercial_invoice": 49},
            commercial_invoice_count=200,
            invoice_row_count=500,
            auto_accept_decision_count=500,
        ),
    )

    decision = evaluate_report_thresholds(report, PromotionPolicy())

    assert decision.status == "insufficient_evidence"
    assert "held_out_family_minimum:commercial_invoice" in decision.blockers
