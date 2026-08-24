"""Tests for DeepSeek provider wiring."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

from customs_assistant.core.config import LLMProvider as ConfigLLMProvider
from customs_assistant.core.config import ModelConfig
from customs_assistant.core.llm_providers import DeepSeekProvider, get_llm_provider, shutdown


class _FakeAsyncOpenAI:
    init_calls: list[dict[str, object]] = []
    last_chat_kwargs: dict[str, object] | None = None

    def __init__(self, *, api_key: str, base_url: str):
        self.__class__.init_calls.append({"api_key": api_key, "base_url": base_url})
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create_completion)
        )

    async def _create_completion(self, **kwargs):
        self.__class__.last_chat_kwargs = kwargs
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"provider":"deepseek","ok":true}')
                )
            ]
        )

    async def close(self):
        return None


@pytest.fixture
def fake_openai(monkeypatch):
    """Replace the OpenAI SDK with a local fake client."""

    asyncio.run(shutdown())
    _FakeAsyncOpenAI.init_calls = []
    _FakeAsyncOpenAI.last_chat_kwargs = None
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "openai",
        SimpleNamespace(AsyncOpenAI=_FakeAsyncOpenAI),
    )
    yield
    asyncio.run(shutdown())


@pytest.mark.asyncio
async def test_get_llm_provider_returns_deepseek_provider(fake_openai, monkeypatch):
    """Factory returns a DeepSeek provider with the expected base URL."""

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)

    provider = get_llm_provider(
        config=ModelConfig(
            provider=ConfigLLMProvider.DEEPSEEK,
            model="deepseek-v4-flash",
            temperature=0.0,
        )
    )

    assert isinstance(getattr(provider, "_inner", provider), DeepSeekProvider)
    assert _FakeAsyncOpenAI.init_calls == [
        {
            "api_key": "test-deepseek-key",
            "base_url": "https://api.deepseek.com",
        }
    ]

    await shutdown()


@pytest.mark.asyncio
async def test_deepseek_provider_uses_json_mode_and_tools(fake_openai, monkeypatch):
    """DeepSeek provider forwards JSON mode and tool definitions."""

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://example.deepseek.test")

    provider = DeepSeekProvider(model="deepseek-v4-flash")
    response = await provider.generate(
        prompt="Return JSON only.",
        system="You are a structured output assistant.",
        temperature=0.0,
        max_tokens=321,
        json_mode=True,
        tools=[{"type": "function", "function": {"name": "ping"}}],
    )

    assert response == '{"provider":"deepseek","ok":true}'
    assert _FakeAsyncOpenAI.init_calls == [
        {
            "api_key": "test-deepseek-key",
            "base_url": "https://example.deepseek.test",
        }
    ]
    assert _FakeAsyncOpenAI.last_chat_kwargs == {
        "model": "deepseek-v4-flash",
        "messages": [
            {"role": "system", "content": "You are a structured output assistant."},
            {"role": "user", "content": "Return JSON only."},
        ],
        "max_tokens": 321,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "tools": [{"type": "function", "function": {"name": "ping"}}],
    }

    await provider.close()


@pytest.mark.asyncio
async def test_deepseek_provider_rejects_image_inputs(fake_openai, monkeypatch):
    """DeepSeek provider should fail clearly on image requests."""

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")

    provider = DeepSeekProvider(model="deepseek-v4-flash")
    with pytest.raises(ValueError, match="do not support image inputs"):
        await provider.generate_with_image(
            prompt="Classify this product image.",
            image_base64="abc123",
            json_mode=True,
        )

    await provider.close()
