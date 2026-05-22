"""Tests for model-cost and latency guardrails."""

from customs_assistant.core.config import LLMProvider, ModelConfig
from customs_assistant.observability.guardrails import (
    BatchRateLimitSnapshot,
    CacheReuseSnapshot,
    GuardrailCategory,
    GuardrailSeverity,
    GuardrailWorkflow,
    LatencyBudget,
    LatencyStatus,
    ModelCostRate,
    ModelTokenUsage,
    assess_latency,
    build_workflow_guardrail_snapshot,
    estimate_workflow_cost,
)


def test_estimate_workflow_cost_uses_input_and_output_rates() -> None:
    """Token usage converts to a stable USD estimate."""

    estimate = estimate_workflow_cost(
        GuardrailWorkflow.CLASSIFICATION,
        ModelTokenUsage(input_tokens=12_000, output_tokens=2_000, provider="openai", model_id="gpt-test"),
        rate=ModelCostRate(input_usd_per_1m=2.0, output_usd_per_1m=10.0, source="test_rate"),
    )

    assert estimate.estimated_cost_usd == 0.044
    assert estimate.usage.total_tokens == 14_000
    assert estimate.rate.source == "test_rate"


def test_assess_latency_marks_slow_and_over_budget() -> None:
    """Latency budgets produce stable status bands."""

    budget = LatencyBudget(target_ms=1_000, warning_ms=2_000)

    assert assess_latency("origin", 800, budget=budget).status == LatencyStatus.OK
    assert assess_latency("origin", 1_500, budget=budget).status == LatencyStatus.SLOW
    assert assess_latency("origin", 2_500, budget=budget).status == LatencyStatus.OVER_BUDGET


def test_guardrail_snapshot_warns_for_disabled_live_lookup_and_missing_fallback() -> None:
    """Mock/local lookup states surface clear operator warnings."""

    snapshot = build_workflow_guardrail_snapshot(
        GuardrailWorkflow.ORIGIN,
        model_config=ModelConfig(
            provider=LLMProvider.MOCK,
            model="mock",
        ),
        token_usage=ModelTokenUsage(input_tokens=1_000, output_tokens=250),
        latency_ms=25_500,
        cache=CacheReuseSnapshot(
            cache_hits=0,
            cache_misses=4,
            local_fallback_available=False,
        ),
    )

    categories = {warning.category for warning in snapshot.warnings}

    assert snapshot.live_lookup_enabled is False
    assert snapshot.cost_estimate is not None
    assert snapshot.cost_estimate.estimated_cost_usd == 0.0
    assert snapshot.latency is not None
    assert snapshot.latency.status == LatencyStatus.OVER_BUDGET
    assert snapshot.cache is not None
    assert snapshot.cache.cache_hit_rate == 0.0
    assert {
        GuardrailCategory.LIVE_LOOKUP,
        GuardrailCategory.LATENCY,
        GuardrailCategory.CACHE,
        GuardrailCategory.FALLBACK,
    } <= categories
    assert any(warning.severity == GuardrailSeverity.WARNING for warning in snapshot.warnings)


def test_batch_rate_limit_snapshot_estimates_remaining_runtime() -> None:
    """Batch guardrails expose throughput pressure from rate limits."""

    snapshot = build_workflow_guardrail_snapshot(
        GuardrailWorkflow.BATCH,
        batch_rate_limit=BatchRateLimitSnapshot(
            total_items=100,
            processed_items=20,
            requests_per_minute=20,
            requests_per_item=2,
        ),
    )

    assert snapshot.batch_rate_limit is not None
    assert snapshot.batch_rate_limit.remaining_items == 80
    assert snapshot.batch_rate_limit.estimated_remaining_seconds == 480.0
    assert any(warning.category == GuardrailCategory.RATE_LIMIT for warning in snapshot.warnings)
