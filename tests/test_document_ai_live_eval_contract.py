from __future__ import annotations

import pytest
from pydantic import ValidationError

from customs_assistant.testing.document_ai_eval import (
    LiveEvalConfiguration,
    LiveEvalMetadata,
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
