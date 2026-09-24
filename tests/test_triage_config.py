"""Document triage must use its own model config accessor."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.config import get_config, get_triage_config, reset_config, set_config
from customs_assistant.batch.document_intelligence import DocumentTriageClassifier


def test_get_triage_config_uses_task_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """CUSTOMS_TRIAGE_* overrides must win over the generic model config."""

    monkeypatch.setenv("CUSTOMS_TRIAGE_PROVIDER", "openai")
    monkeypatch.setenv("CUSTOMS_TRIAGE_MODEL", "triage-test-model")
    reset_config()
    try:
        config = get_triage_config()
        assert config.model == "triage-test-model"
        assert config.provider.value == "openai"
    finally:
        reset_config()


@pytest.mark.asyncio
async def test_triage_llm_uses_triage_config_not_valuation() -> None:
    """Triage LLM calls must resolve the triage model config, not valuation."""

    previous = get_config()
    set_config(previous)
    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.9,
                "evidence_snippets": ["Commercial Invoice"],
                "missing_signals": [],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
                "rationale": "Invoice heading.",
            }
        )
    )
    with patch(
        "customs_assistant.batch.document_intelligence.triage.get_triage_config",
        wraps=get_triage_config,
    ) as triage_config:
        classifier = DocumentTriageClassifier(provider=provider)
        await classifier._classify_with_llm(
            "Commercial Invoice INV-1 seller buyer goods value EUR 10",
            filename="invoice.pdf",
            page_number=1,
        )

    triage_config.assert_called()
    reset_config()
