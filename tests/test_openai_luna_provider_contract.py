from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel
from customs_assistant.core.llm_providers import _strict_json_schema


def test_strict_wire_schemas_have_no_default_keywords():
    from customs_assistant.batch.document_intelligence.extraction_editor import ExtractionEditorWireResponse
    from customs_assistant.batch.document_intelligence.structured_extraction import CandidateChunkResponse

    def visit(node):
        if isinstance(node, dict):
            assert "default" not in node
            assert not any(token in node.get("pattern", "") for token in ("(?=", "(?!", "(?<=", "(?<!"))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    for model in (ExtractionEditorWireResponse, CandidateChunkResponse):
        visit(_strict_json_schema(model))

from customs_assistant.core.llm_providers import (
    OpenAIProvider,
    StructuredResponseError,
)


class _Extraction(BaseModel):
    invoice_number: str
    total: str | None


@pytest.mark.asyncio
async def test_factory_wrapper_forwards_structured_output(monkeypatch) -> None:
    """The runtime factory must preserve the inner provider's typed contract."""
    from customs_assistant.core import llm_providers
    from customs_assistant.core.config import LLMProvider, ModelConfig

    calls = []

    class Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return _response()

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setenv("CUSTOMS_USE_MOCK_LLM", "false")
    monkeypatch.setattr(llm_providers, "_clients", {})
    monkeypatch.setattr(llm_providers, "OpenAIProvider", lambda **kwargs: provider)
    wrapped = llm_providers.get_llm_provider(
        config=ModelConfig(provider=LLMProvider.OPENAI, model="gpt-6-luna")
    )
    result = await wrapped.generate_structured(
        "synthetic invoice", response_model=_Extraction, reasoning_effort="low"
    )
    assert result.parsed.invoice_number == "INV-1"
    assert len(calls) == 1
    assert calls[0]["reasoning"] == {"effort": "low"}


@pytest.mark.asyncio
@pytest.mark.parametrize("status,text", [("incomplete", ""), ("completed", "")])
async def test_legacy_responses_reject_empty_or_incomplete_output(status, text) -> None:
    calls = []

    class Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            response = _response(status=status)
            response.output_text = text
            return response

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=Responses())
    provider.model = "gpt-5-mini"
    with pytest.raises(StructuredResponseError):
        await provider._generate_responses([], 2000, True, None)
    assert calls[0]["text"]["format"] == {"type": "json_object"}


def _response(*, status: str = "completed", refusal: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id="resp_test",
        model="gpt-6-luna-2026-01-01",
        status=status,
        incomplete_details=SimpleNamespace(reason="max_output_tokens") if status == "incomplete" else None,
        output_text='{"invoice_number":"INV-1","total":null}',
        output=[SimpleNamespace(content=[SimpleNamespace(type="refusal", refusal=refusal)])]
        if refusal
        else [],
        usage=SimpleNamespace(input_tokens=23, output_tokens=7, total_tokens=30),
    )


@pytest.mark.asyncio
async def test_luna_structured_request_uses_responses_strict_schema_and_reports_usage(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    class _Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return _response()

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setattr("customs_assistant.core.llm_providers._record_provider_usage", lambda *a: None)

    result = await provider.generate_structured(
        "extract this",
        response_model=_Extraction,
        system="Use evidence only",
        images=["YWJj"],
    )

    assert result.status == "completed"
    assert result.model == "gpt-6-luna-2026-01-01"
    assert result.usage.input_tokens == 23
    assert result.usage.output_tokens == 7
    assert result.parsed == _Extraction(invoice_number="INV-1", total=None)
    assert len(calls) == 1
    request = calls[0]
    assert request["model"] == "gpt-6-luna"
    assert request["reasoning"] == {"effort": "medium"}
    assert request["store"] is False
    assert request["max_output_tokens"] > 0
    assert request["text"]["format"]["type"] == "json_schema"
    assert request["text"]["format"]["strict"] is True
    assert request["text"]["format"]["schema"]["additionalProperties"] is False
    assert request["input"][0]["role"] == "system"
    assert request["input"][1]["content"][1]["type"] == "input_image"
    assert "temperature" not in request


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["incomplete", "failed"])
async def test_luna_incomplete_response_is_explicit_failure(status: str, monkeypatch) -> None:
    class _Responses:
        async def create(self, **kwargs):
            return _response(status=status)

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setattr("customs_assistant.core.llm_providers._record_provider_usage", lambda *a: None)

    with pytest.raises(StructuredResponseError) as error:
        await provider.generate_structured("extract", response_model=_Extraction)
    assert error.value.status == status
    if status == "incomplete":
        assert error.value.incomplete_reason == "max_output_tokens"


@pytest.mark.asyncio
async def test_luna_refusal_is_explicit_failure(monkeypatch) -> None:
    class _Responses:
        async def create(self, **kwargs):
            return _response(refusal="cannot process")

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setattr("customs_assistant.core.llm_providers._record_provider_usage", lambda *a: None)

    with pytest.raises(StructuredResponseError) as error:
        await provider.generate_structured("extract", response_model=_Extraction)
    assert error.value.status == "refused"


@pytest.mark.asyncio
async def test_luna_invalid_json_is_explicit_failure(monkeypatch) -> None:
    class _Responses:
        async def create(self, **kwargs):
            response = _response()
            response.output_text = "not json"
            return response

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setattr("customs_assistant.core.llm_providers._record_provider_usage", lambda *a: None)

    with pytest.raises(StructuredResponseError) as error:
        await provider.generate_structured("extract", response_model=_Extraction)
    assert error.value.status == "invalid"


@pytest.mark.asyncio
async def test_luna_timeout_is_explicit_failure(monkeypatch) -> None:
    class APITimeoutError(Exception):
        pass

    class _Responses:
        async def create(self, **kwargs):
            raise APITimeoutError("private transport detail")

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"

    with pytest.raises(StructuredResponseError) as error:
        await provider.generate_structured("extract", response_model=_Extraction)
    assert error.value.status == "timeout"


@pytest.mark.asyncio
async def test_luna_structured_request_uses_configured_timeout(monkeypatch) -> None:
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=SimpleNamespace(create=None))
    provider.model = "gpt-6-luna"
    observed: dict[str, int] = {}

    def _bounded_timeout(coro, *, seconds: int):
        observed["seconds"] = seconds
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(
        "customs_assistant.core.llm_providers.get_config",
        lambda: SimpleNamespace(llm_timeout_seconds=17),
    )
    monkeypatch.setattr("customs_assistant.core.llm_providers.with_timeout", _bounded_timeout)

    with pytest.raises(StructuredResponseError) as error:
        await provider.generate_structured("extract", response_model=_Extraction)

    assert error.value.status == "timeout"
    assert observed["seconds"] == 17


@pytest.mark.asyncio
async def test_gpt6_luna_generate_routes_to_responses_without_tools(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    class _Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return _response()

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setattr("customs_assistant.core.llm_providers._record_provider_usage", lambda *a: None)

    result = await provider.generate("hello")

    assert result == '{"invoice_number":"INV-1","total":null}'
    assert calls[0]["model"] == "gpt-6-luna"


@pytest.mark.asyncio
async def test_gpt6_luna_generate_with_image_uses_responses(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    class _Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return _response()

    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=_Responses())
    provider.model = "gpt-6-luna"
    monkeypatch.setattr("customs_assistant.core.llm_providers._record_provider_usage", lambda *a: None)

    await provider.generate_with_image("read the source", "YWJj")

    content = calls[0]["input"][0]["content"]
    assert content[0]["type"] == "input_text"
    assert content[1]["type"] == "input_image"
    assert calls[0]["store"] is False


def test_document_extraction_task_and_luna_profile_resolve_separately(monkeypatch) -> None:
    from customs_assistant.core import llm_providers
    from customs_assistant.core.config import CustomsConfig, LLMProvider as ConfigProvider, ModelConfig
    from customs_assistant.core.extraction_profiles import MISTRAL_LUNA_V1_EXTRACTION_PROFILE
    from customs_assistant.core.config import reset_config, set_config

    config = CustomsConfig(
        global_llm=ModelConfig(provider=ConfigProvider.GOOGLE, model="global-model"),
        document_extraction=ModelConfig(provider=ConfigProvider.OPENAI, model="document-model"),
    )
    set_config(config)
    monkeypatch.setattr(llm_providers, "get_llm_provider", lambda *, config: config)
    try:
        assert llm_providers.get_document_extraction_provider() == config.document_extraction
        luna = llm_providers.get_document_extraction_provider(MISTRAL_LUNA_V1_EXTRACTION_PROFILE)
        assert luna.provider is ConfigProvider.OPENAI
        assert luna.model == "gpt-6-luna"
    finally:
        reset_config()


@pytest.mark.asyncio
async def test_short_luna_classifier_call_preserves_answer_budget():
    calls = []
    class Responses:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return _response()
    provider = OpenAIProvider.__new__(OpenAIProvider)
    provider.client = SimpleNamespace(responses=Responses())
    provider.model = "gpt-6-luna"
    await provider._generate_luna([], 50, False, None)
    assert calls[0]["reasoning"] == {"effort": "none"}
    assert calls[0]["max_output_tokens"] == 50
