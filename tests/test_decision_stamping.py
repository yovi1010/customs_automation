"""Tests for MVP-107: Decision stamping (model_id, prompt_sha, taric_version, decided_at).

Validates that result models carry lineage fields and that compute_prompt_sha
produces deterministic fingerprints.
"""

import asyncio
import hashlib
from datetime import datetime
from decimal import Decimal

import pytest

from customs_assistant.core.config import get_config
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.models import (
    ClassificationResult,
    ConfidenceLevel,
    Item,
    OriginResult,
    ValuationResult,
)
from customs_assistant.core.utils import compute_prompt_sha

# ---------------------------------------------------------------------------
# compute_prompt_sha
# ---------------------------------------------------------------------------


def test_prompt_sha_deterministic() -> None:
    """Same prompt text always yields the same SHA."""
    prompt = "You are an expert EU customs classifier."
    assert compute_prompt_sha(prompt) == compute_prompt_sha(prompt)


def test_prompt_sha_is_12_hex_chars() -> None:
    """SHA fingerprint should be exactly 12 hex characters."""
    sha = compute_prompt_sha("test prompt")
    assert len(sha) == 12
    assert all(c in "0123456789abcdef" for c in sha)


def test_prompt_sha_matches_manual_sha256() -> None:
    """Verify that compute_prompt_sha matches manual SHA-256 truncation."""
    prompt = "Classify the following item."
    expected = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
    assert compute_prompt_sha(prompt) == expected


def test_different_prompts_different_shas() -> None:
    """Different prompts should produce different SHAs."""
    assert compute_prompt_sha("prompt A") != compute_prompt_sha("prompt B")


def test_decision_id_deterministic_for_same_lineage() -> None:
    """Same decision payload should produce the same decision ID."""
    decided_at = datetime(2026, 5, 18, 9, 0, 0)
    first = compute_decision_id(
        domain="classification",
        input_fields={"description": "Cotton T-shirt"},
        result_fields={"taric_code": "6109100000", "confidence": ConfidenceLevel.HIGH},
        model_id="gpt-5-mini",
        prompt_sha="abc123def456",
        content_version="2026-01-01",
        decided_at=decided_at,
    )
    second = compute_decision_id(
        domain="classification",
        input_fields={"description": "Cotton T-shirt"},
        result_fields={"confidence": ConfidenceLevel.HIGH, "taric_code": "6109100000"},
        model_id="gpt-5-mini",
        prompt_sha="abc123def456",
        content_version="2026-01-01",
        decided_at=decided_at,
    )
    assert first == second
    assert first.startswith("classification-")


def test_decision_id_changes_when_result_changes() -> None:
    """Decision ID should change when audited result facts change."""
    decided_at = datetime(2026, 5, 18, 9, 0, 0)
    base = compute_decision_id(
        domain="valuation",
        input_fields={"base_price": Decimal("100.00")},
        result_fields={"customs_value": Decimal("100.00")},
        model_id="gpt-5-mini",
        prompt_sha="abc123def456",
        content_version="2026-01-01",
        decided_at=decided_at,
    )
    changed = compute_decision_id(
        domain="valuation",
        input_fields={"base_price": Decimal("100.00")},
        result_fields={"customs_value": Decimal("101.00")},
        model_id="gpt-5-mini",
        prompt_sha="abc123def456",
        content_version="2026-01-01",
        decided_at=decided_at,
    )
    assert base != changed


def test_decision_id_rejects_unsupported_objects() -> None:
    """Decision ID hashing should reject arbitrary runtime objects."""

    class UnsupportedAuditValue:
        """Object without a deterministic lineage representation."""

    with pytest.raises(TypeError, match="Unsupported decision lineage value"):
        compute_decision_id(
            domain="valuation",
            input_fields={"item": UnsupportedAuditValue()},
            result_fields={"customs_value": Decimal("100.00")},
            model_id="gpt-5-mini",
            prompt_sha="abc123def456",
            content_version="2026-01-01",
            decided_at=datetime(2026, 5, 18, 9, 0, 0),
        )


# ---------------------------------------------------------------------------
# ClassificationResult carries lineage fields
# ---------------------------------------------------------------------------


def test_classification_result_carries_model_and_prompt_sha() -> None:
    """ClassificationResult should accept and store lineage fields."""
    sha = compute_prompt_sha("system prompt here")
    result = ClassificationResult(
        taric_code="0202309000",
        taric_code_formatted="0202.30.90.00",
        description="Frozen boneless beef cuts",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Chapter 02, heading 0202",
        model_provider="openai",
        model_id="gpt-5-mini",
        prompt_sha=sha,
        taric_version="2026-01-01",
        decided_at=datetime(2026, 5, 13, 10, 30, 0),
        correlation_id="sess-abc123",
        decision_id="classification-abc123",
    )
    assert result.decision_id == "classification-abc123"
    assert result.model_provider == "openai"
    assert result.model_id == "gpt-5-mini"
    assert result.prompt_sha == sha
    assert result.taric_version == "2026-01-01"
    assert result.correlation_id == "sess-abc123"


def test_classification_result_defaults() -> None:
    """Lineage fields should default to empty strings."""
    result = ClassificationResult(
        taric_code="0202309000",
        taric_code_formatted="0202.30.90.00",
        description="Frozen boneless beef cuts",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Fuzzy match",
    )
    assert result.model_provider == ""
    assert result.model_id == ""
    assert result.prompt_sha == ""
    assert result.taric_version == ""
    assert result.correlation_id == ""


def test_mock_llm_override_is_reflected_in_classification_stamp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lineage should show mock when the global mock override supplies the provider."""

    from customs_assistant.classification.classifier import TARICClassifier
    from customs_assistant.core.config import reset_config
    from customs_assistant.core.llm_providers import shutdown

    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "true")
    monkeypatch.setenv("CUSTOMS_CLASSIFICATION_PROVIDER", "nvidia")
    monkeypatch.setenv("CUSTOMS_CLASSIFICATION_MODEL", "google/gemma-4-31b-it")
    reset_config()
    try:
        classifier = TARICClassifier()
        result = ClassificationResult(
            taric_code="7214200010",
            taric_code_formatted="7214.20.00.10",
            description="Concrete reinforcing bars",
            confidence=ConfidenceLevel.LOW,
            reasoning="Test",
        )

        classifier._stamp_result(result, Item(description="Steel reinforcing bars."))

        assert result.model_provider == "mock"
        assert result.model_id == "mock"
    finally:
        reset_config()
        asyncio.run(shutdown())


# ---------------------------------------------------------------------------
# OriginResult carries lineage fields
# ---------------------------------------------------------------------------


def test_origin_result_carries_lineage() -> None:
    """OriginResult should accept and store lineage fields."""
    result = OriginResult(
        hs_code="0202309000",
        agreement="EU-Mercosur",
        status="likely_qualifies",
        confidence=ConfidenceLevel.HIGH,
        explanation="Meets PSR",
        model_provider="anthropic",
        model_id="claude-sonnet-4-20250514",
        prompt_sha=compute_prompt_sha("origin prompt"),
        taric_version="2026-01-01",
        agreement_version="EU-Mercosur v2024",
        correlation_id="sess-xyz",
    )
    assert result.model_provider == "anthropic"
    assert result.agreement_version == "EU-Mercosur v2024"


# ---------------------------------------------------------------------------
# ValuationResult carries lineage fields
# ---------------------------------------------------------------------------


def test_valuation_result_carries_lineage() -> None:
    """ValuationResult should accept and store lineage fields."""
    from decimal import Decimal

    result = ValuationResult(
        transaction_value=Decimal("10000.00"),
        currency="EUR",
        customs_value=Decimal("10500.00"),
        model_provider="google",
        model_id="gemini-2.0-flash",
        prompt_sha=compute_prompt_sha("valuation prompt"),
        taric_version="2026-01-01",
        correlation_id="sess-val-1",
    )
    assert result.model_provider == "google"
    assert result.model_id == "gemini-2.0-flash"


# ---------------------------------------------------------------------------
# Export includes lineage fields (serialization check)
# ---------------------------------------------------------------------------


def test_export_includes_lineage_fields() -> None:
    """JSON export of any result model should include lineage fields."""
    result = ClassificationResult(
        taric_code="0202309000",
        taric_code_formatted="0202.30.90.00",
        description="Frozen boneless beef cuts",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Test",
        model_provider="openai",
        model_id="gpt-5-mini",
        prompt_sha="abc123def456",
        taric_version="2026-01-01",
        correlation_id="sess-test",
    )
    data = result.model_dump()
    for field in ("decision_id", "model_provider", "model_id", "prompt_sha", "context_sha", "taric_version", "decided_at", "correlation_id"):
        assert field in data, f"Missing lineage field: {field}"


# ---------------------------------------------------------------------------
# Config taric_version
# ---------------------------------------------------------------------------


def test_config_taric_version_default() -> None:
    """Default TARIC version should be set in config."""
    config = get_config()
    assert config.taric_version  # not empty
