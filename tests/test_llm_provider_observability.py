"""Tests for provider-level latency and usage telemetry."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from customs_assistant.core.llm_providers import BaseLLMProvider, _record_provider_usage
from customs_assistant.costs import usage_recorder
from customs_assistant.observability import metrics_registry


class _DummyProvider:
    model = "dummy-model"

    async def generate(self) -> str:
        """Return a fake provider response."""

        return "ok"


@pytest.mark.asyncio
async def test_llm_call_with_retry_records_latency_without_prompt_text() -> None:
    """Every provider call records latency through the shared wrapper."""

    metrics_registry.reset()
    try:
        response = await BaseLLMProvider._call_with_retry(_DummyProvider().generate)
        snapshot = metrics_registry.snapshot()
    finally:
        metrics_registry.reset()

    assert response == "ok"
    assert snapshot.durations_ms["llm.call.duration"][0] >= 0


def test_provider_usage_recording_accepts_sdk_usage_objects() -> None:
    """Provider usage objects are converted to actual usage records."""

    metrics_registry.reset()
    usage_recorder.reset()
    try:
        _record_provider_usage(
            "openai",
            "gpt-test",
            SimpleNamespace(prompt_tokens=100, completion_tokens=25, total_tokens=125),
        )
        records = usage_recorder.records()
        snapshot = metrics_registry.snapshot()
    finally:
        usage_recorder.reset()
        metrics_registry.reset()

    assert len(records) == 1
    assert records[0].input_tokens == 100
    assert records[0].output_tokens == 25
    assert records[0].total_tokens == 125
    assert snapshot.counters["cost.actual.total_tokens"] == 125
