"""Tests for per-decision cost estimates and safe caches."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from customs_assistant.core.config import LLMProvider, ModelConfig
from customs_assistant.costs import (
    ActualUsageContext,
    DecisionCache,
    DecisionCostDomain,
    ModelCostRate,
    PerDecisionCostEstimator,
    classification_cache_key,
    reset_actual_usage_context,
    retrieval_cache_key,
    set_actual_usage_context,
    usage_recorder,
)
from customs_assistant.costs.per_decision_estimator import record_actual_usage
from customs_assistant.observability import metrics_registry


def test_estimator_math_uses_domain_provider_and_model_rates() -> None:
    """Expected cost is input plus output token cost."""

    estimator = PerDecisionCostEstimator(
        rates=[
            ModelCostRate(
                provider="openai",
                model_id="gpt-test",
                input_usd_per_1m=1.0,
                output_usd_per_1m=3.0,
            )
        ]
    )

    estimate = estimator.estimate(
        DecisionCostDomain.CLASSIFICATION,
        ModelConfig(provider=LLMProvider.OPENAI, model="gpt-test"),
        input_tokens=10_000,
        output_tokens=2_000,
    )

    assert estimate.estimated_cost_usd == 0.016
    assert estimate.usage.total_tokens == 12_000
    assert estimate.domain == DecisionCostDomain.CLASSIFICATION


def test_classification_cache_key_is_hash_only_and_version_sensitive() -> None:
    """Classification keys do not expose product text and change by TARIC version."""

    key_a = classification_cache_key(
        description="Secret Supplier Ltd titanium bolts",
        material="Titanium",
        intended_use="Aircraft",
        chapter_hint="81",
        taric_version="2026-01-01",
    )
    key_b = classification_cache_key(
        description="Secret Supplier Ltd titanium bolts",
        material="Titanium",
        intended_use="Aircraft",
        chapter_hint="81",
        taric_version="2026-05-26",
    )

    assert "Secret" not in key_a.cache_key
    assert "Supplier" not in key_a.cache_key
    assert key_a.input_hash == key_b.input_hash
    assert key_a.cache_key != key_b.cache_key


def test_classification_cache_key_changes_for_decision_context_fields() -> None:
    """Decision-changing context is hashed into the classification cache key."""

    base = classification_cache_key(
        description="titanium bolts",
        material="Titanium",
        intended_use="Aircraft",
        chapter_hint="81",
        taric_version="2026-05-26",
        country_of_origin="CN",
        additional_context="Spec sheet A",
        image_fingerprint="image-a",
        importer_eori="BG123456789",
    )
    changed = classification_cache_key(
        description="titanium bolts",
        material="Titanium",
        intended_use="Aircraft",
        chapter_hint="81",
        taric_version="2026-05-26",
        country_of_origin="US",
        additional_context="Spec sheet B",
        image_fingerprint="image-b",
        importer_eori="BG987654321",
    )

    assert base.cache_key != changed.cache_key
    assert "Spec sheet" not in base.cache_key
    assert "BG123" not in base.cache_key


def test_classification_cache_hit_miss_and_ttl_metrics() -> None:
    """Repeat classification requests hit cache until the seven-day TTL expires."""

    cache = DecisionCache()
    metrics_registry.reset()
    now = datetime(2026, 5, 26, tzinfo=UTC)
    key = classification_cache_key(
        description="steel bolt",
        material="steel",
        intended_use="fastening",
        chapter_hint="73",
        taric_version="2026-05-26",
    )

    try:
        assert cache.get_classification(key, now=now) is None
        cache.set_classification(key, {"taric_code": "7318156890"}, now=now)
        assert cache.get_classification(key, now=now) == {"taric_code": "7318156890"}
        assert cache.get_classification(key, now=now + timedelta(days=8)) is None
        snapshot = metrics_registry.snapshot()
    finally:
        metrics_registry.reset()

    assert snapshot.counters["classification.cache.miss"] == 2
    assert snapshot.counters["classification.cache.hit"] == 1


def test_retrieval_cache_key_changes_when_taric_version_changes() -> None:
    """BTI/ECJ cache keys include version-sensitive fields."""

    key_a = retrieval_cache_key(
        retrieval_type="ecj",
        code="7318156890",
        description="Secret customer fastener",
        taric_version="2026-01-01",
    )
    key_b = retrieval_cache_key(
        retrieval_type="ecj",
        code="7318156890",
        description="Secret customer fastener",
        taric_version="2026-05-26",
    )

    assert key_a.description_hash == key_b.description_hash
    assert key_a.cache_key != key_b.cache_key
    assert "Secret" not in key_a.cache_key
    assert "customer" not in key_a.cache_key


def test_bti_retrieval_cache_key_is_importer_sensitive_without_eori_leak() -> None:
    """BTI holder matching cannot be reused across importers."""

    importer_a = retrieval_cache_key(
        retrieval_type="bti",
        code="7318156890",
        description="fastener",
        taric_version="2026-05-26",
        importer_eori="BG123456789",
    )
    importer_b = retrieval_cache_key(
        retrieval_type="bti",
        code="7318156890",
        description="fastener",
        taric_version="2026-05-26",
        importer_eori="BG987654321",
    )

    assert importer_a.cache_key != importer_b.cache_key
    assert "BG123456789" not in importer_a.cache_key
    assert "BG987654321" not in importer_b.cache_key


def test_actual_usage_recording_emits_cache_safe_metrics() -> None:
    """Actual token counts can be recorded without prompt or document text."""

    metrics_registry.reset()
    usage_recorder.reset()
    try:
        record = record_actual_usage(
            provider="openai",
            model_id="gpt-test",
            input_tokens=100,
            output_tokens=25,
            domain=DecisionCostDomain.VALUATION,
        )
        snapshot = metrics_registry.snapshot()
    finally:
        usage_recorder.reset()
        metrics_registry.reset()

    assert record.total_tokens == 125
    assert snapshot.counters["cost.actual.input_tokens"] == 100
    assert snapshot.counters["cost.actual.output_tokens"] == 25
    assert snapshot.counters["cost.actual.total_tokens"] == 125
    assert snapshot.counters["cost.actual.domain.valuation"] == 1


def test_actual_usage_context_tags_records_per_decision() -> None:
    """Provider usage can be attributed to a decision or declaration context."""

    usage_recorder.reset()
    token = set_actual_usage_context(
        ActualUsageContext(
            decision_id="decision-1",
            domain=DecisionCostDomain.CLASSIFICATION,
            session_id="session-1",
            bundle_id="bundle-1",
        )
    )
    try:
        record = record_actual_usage(
            provider="openai",
            model_id="gpt-test",
            input_tokens=10,
            output_tokens=5,
        )
    finally:
        reset_actual_usage_context(token)
        usage_recorder.reset()

    assert record.decision_id == "decision-1"
    assert record.domain == DecisionCostDomain.CLASSIFICATION
    assert record.session_id == "session-1"
    assert record.bundle_id == "bundle-1"


def test_ocr_cache_is_disabled_without_explicit_policy() -> None:
    """Raw OCR text is not cached by the cross-decision cache."""

    assert DecisionCache().should_cache_ocr() is False
