"""Tests for NVIDIA NIM provider wiring."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import httpx
import pytest

from customs_assistant.core.config import LLMProvider as ConfigLLMProvider
from customs_assistant.core.config import ModelConfig, get_config, reset_config
from customs_assistant.core.llm_providers import NvidiaProvider, get_llm_provider, shutdown

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def nvidia_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure a local NVIDIA test environment."""

    asyncio.run(shutdown())
    reset_config()
    monkeypatch.delenv("CUSTOMS_USE_MOCK_LLM", raising=False)
    monkeypatch.setenv("NVIDIA_API_KEY", "test-nvidia-key")
    monkeypatch.setenv("CUSTOMS_NVIDIA_BASE_URL", "https://nvidia.test/v1")
    yield
    asyncio.run(shutdown())
    reset_config()


@pytest.mark.asyncio
async def test_get_llm_provider_returns_nvidia_provider(nvidia_env: None) -> None:
    """Factory returns a NVIDIA provider and resolves profile aliases."""

    provider = get_llm_provider(
        config=ModelConfig(
            provider=ConfigLLMProvider.NVIDIA,
            model="qwen3-coder",
            temperature=0.0,
        )
    )

    assert isinstance(getattr(provider, "_inner", provider), NvidiaProvider)
    assert provider.profile_selector == "qwen3-coder"
    assert provider.model == "qwen/qwen3-coder-480b-a35b-instruct"

    await shutdown()


@pytest.mark.asyncio
async def test_nvidia_provider_posts_chat_completion_payload(nvidia_env: None) -> None:
    """NVIDIA provider sends the Gemma chat-template payload."""

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"provider":"nvidia","ok":true}'}}
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = NvidiaProvider(
        model="google/gemma-4-31b-it",
        base_url="https://nvidia.test/v1",
        http_client=client,
        enable_thinking=True,
    )

    response = await provider.generate(
        prompt="Classify this item.",
        system="You are a customs classifier.",
        temperature=0.0,
        max_tokens=123,
        json_mode=True,
    )

    assert response == '{"provider":"nvidia","ok":true}'
    assert len(requests) == 1
    request = requests[0]
    payload = json.loads(request.content.decode())

    assert str(request.url) == "https://nvidia.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer test-nvidia-key"
    assert payload["model"] == "google/gemma-4-31b-it"
    assert payload["max_tokens"] == 123
    assert payload["stream"] is False
    assert payload["temperature"] == 0.0
    assert payload["top_p"] == 0.95
    assert payload["chat_template_kwargs"] == {"enable_thinking": True}
    assert "response_format" not in payload
    assert payload["messages"][0]["role"] == "user"
    assert "System instructions" in payload["messages"][0]["content"]
    assert "Return only valid JSON" in payload["messages"][0]["content"]

    await provider.close()


@pytest.mark.asyncio
async def test_nvidia_provider_uses_model_profile_defaults(nvidia_env: None) -> None:
    """NVIDIA model profiles set model-specific defaults without Gemma extras."""

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = NvidiaProvider(
        model="mistral-large-3",
        base_url="https://nvidia.test/v1",
        http_client=client,
    )

    response = await provider.generate(
        prompt="Classify this item.",
        system="You are a customs classifier.",
        json_mode=True,
    )

    assert response == "ok"
    payload = json.loads(requests[0].content.decode())
    assert payload["model"] == "mistralai/mistral-large-3-675b-instruct-2512"
    assert payload["max_tokens"] == 2048
    assert payload["temperature"] == 0.15
    assert payload["top_p"] == 1.0
    assert payload["frequency_penalty"] == 0.0
    assert payload["presence_penalty"] == 0.0
    assert "chat_template_kwargs" not in payload
    assert payload["messages"] == [
        {
            "role": "system",
            "content": (
                "You are a customs classifier.\n\n"
                "Output format:\n"
                "Return only valid JSON. Do not include markdown fences or prose outside the JSON object."
            ),
        },
        {"role": "user", "content": "Classify this item."},
    ]

    await provider.close()


@pytest.mark.asyncio
async def test_nvidia_provider_collects_streaming_response(nvidia_env: None) -> None:
    """Streaming profiles are consumed internally and returned as text."""

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"delta":{"content":"hel"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"lo"}}],"usage":{"total_tokens":2}}\n\n'
                "data: [DONE]\n\n"
            ),
            headers={"content-type": "text/event-stream"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = NvidiaProvider(
        model="glm-5.1",
        base_url="https://nvidia.test/v1",
        http_client=client,
    )

    response = await provider.generate(prompt="Hello")

    assert response == "hello"
    request = requests[0]
    payload = json.loads(request.content.decode())
    assert request.headers["accept"] == "text/event-stream"
    assert payload["model"] == "z-ai/glm-5.1"
    assert payload["stream"] is True
    assert payload["max_tokens"] == 16384
    assert payload["temperature"] == 1.0
    assert payload["top_p"] == 1.0

    await provider.close()


@pytest.mark.asyncio
async def test_nvidia_provider_polls_accepted_requests(nvidia_env: None) -> None:
    """NVIDIA provider polls status when the inference request returns 202."""

    urls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                202,
                headers={"nvcf-reqid": "11111111-2222-3333-4444-555555555555"},
                json={"status": "pending"},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "done"}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = NvidiaProvider(
        model="google/gemma-4-31b-it",
        base_url="https://nvidia.test/v1",
        http_client=client,
    )
    provider.status_poll_interval_seconds = 0

    response = await provider.generate(prompt="Hello")

    assert response == "done"
    assert urls == [
        "https://nvidia.test/v1/chat/completions",
        "https://nvidia.test/v1/status/11111111-2222-3333-4444-555555555555",
    ]

    await provider.close()


def test_nvidia_task_config_defaults_to_selected_profile(nvidia_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Task configs use the NVIDIA profile selector when the copied default model remains."""

    monkeypatch.setenv("CUSTOMS_CLASSIFICATION_PROVIDER", "nvidia")
    monkeypatch.setenv("CUSTOMS_CLASSIFICATION_MODEL", "gpt-5-mini")
    monkeypatch.setenv("CUSTOMS_NVIDIA_MODEL_PROFILE", "glm-5.1")
    reset_config()

    config = get_config()

    assert config.classification.provider == ConfigLLMProvider.NVIDIA
    assert config.classification.model == "glm-5.1"
