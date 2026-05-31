"""
Multi-provider LLM abstraction layer.
Supports OpenAI, DeepSeek, Anthropic, Google Gemini, and NVIDIA NIM.
"""

import asyncio
import json
import logging
import os
import threading
import time
from abc import ABC, abstractmethod

import httpx

from customs_assistant.core.config import ModelConfig, get_config
from customs_assistant.core.models import LLMProvider
from customs_assistant.core.utils import retry_async, with_timeout
from customs_assistant.costs import record_actual_usage
from customs_assistant.observability import TelemetryStatus, emit_event, metrics_registry

logger = logging.getLogger(__name__)

_clients_lock = threading.Lock()
_clients: dict[tuple[LLMProvider, str], "BaseLLMProvider"] = {}
_search_clients: dict[str, "GoogleProviderWithSearch"] = {}


class BaseLLMProvider(ABC):
    """Abstract base class for LLM providers."""

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Generate a response from the LLM."""
        pass

    @abstractmethod
    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Generate a response with an image input."""
        pass

    async def generate_json(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> dict:
        """Generate a JSON response from the LLM and parse it.

        Wraps ``generate()`` with ``json_mode=True``, then parses the
        result with ``json.loads``.  If the response is not valid JSON
        a ``ValueError`` is raised with the raw text for debugging.
        """
        raw = await self.generate(
            prompt=prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
        )
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.error("generate_json: LLM returned invalid JSON: %s", raw[:500])
            raise ValueError(
                f"LLM returned invalid JSON: {exc}. Raw response: {raw[:200]}"
            ) from exc

    async def close(self) -> None:
        """Clean up resources."""
        return None

    @staticmethod
    async def _call_with_retry(
        coro_func,
        *args,
    ) -> str:
        """Run an async LLM call with retry and timeout.

        Args:
            coro_func: An async callable (e.g. a provider's internal API call).
            *args: Positional args forwarded to *coro_func*.

        Returns:
            The string response from the LLM.

        Raises:
            asyncio.TimeoutError: If the call exceeds the configured timeout.
            The last exception: If all retries are exhausted.
        """
        timeout = get_config().llm_timeout_seconds
        started_at = time.perf_counter()
        bound_provider = getattr(coro_func, "__self__", None)
        provider_name = bound_provider.__class__.__name__ if bound_provider is not None else "unknown"
        model_id = str(getattr(bound_provider, "model", "") or "unknown")
        status = TelemetryStatus.SUCCESS
        try:
            return await with_timeout(
                retry_async(coro_func, *args, max_retries=3, base_delay=1.0),
                seconds=timeout,
            )
        except Exception:
            status = TelemetryStatus.FAILURE
            raise
        finally:
            duration_ms = (time.perf_counter() - started_at) * 1000
            metrics_registry.observe_duration("llm.call.duration", duration_ms)
            emit_event(
                "llm.call.completed",
                status=status,
                duration_ms=duration_ms,
                metadata={
                    "domain": "llm",
                    "model_provider": provider_name,
                    "model_id": model_id,
                    "duration_ms": duration_ms,
                },
            )


class OpenAIProvider(BaseLLMProvider):
    """OpenAI API provider (GPT-4o, GPT-5-mini, etc.)."""

    def __init__(self, model: str = "gpt-5-mini"):
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        self.model = model

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        if "gpt-5" in self.model.lower() or tools:
            return await self._call_with_retry(self._generate_responses, messages, max_tokens, json_mode, tools)

        return await self._call_with_retry(self._generate_chat, messages, temperature, max_tokens, json_mode, tools)

    async def _generate_responses(
        self,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool,
        tools: list | None,
    ) -> str:
        kwargs: dict = {
            "model": self.model,
            "input": messages,
            "max_output_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
        if json_mode:
            pass
        response = await self.client.responses.create(**kwargs)
        _record_provider_usage("openai", self.model, getattr(response, "usage", None))
        return response.output_text

    async def _generate_chat(
        self,
        messages: list[dict],
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        tools: list | None,
    ) -> str:
        kwargs: dict = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": max_tokens,
        }
        if "gpt-5" not in self.model.lower() and "o1" not in self.model.lower():
            kwargs["temperature"] = temperature
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
        response = await self.client.chat.completions.create(**kwargs)
        _record_provider_usage("openai", self.model, getattr(response, "usage", None))
        return response.choices[0].message.content

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}}
            ]
        })

        kwargs = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": 4096,
        }

        # GPT-5 reasoning models don't support temperature
        if "gpt-5" not in self.model.lower():
            kwargs["temperature"] = temperature

        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        response = await self.client.chat.completions.create(**kwargs)
        _record_provider_usage("openai", self.model, getattr(response, "usage", None))
        return response.choices[0].message.content

    async def close(self):
        await self.client.close()


class DeepSeekProvider(BaseLLMProvider):
    """DeepSeek API provider via its OpenAI-compatible chat endpoint."""

    def __init__(self, model: str = "deepseek-v4-flash"):
        from openai import AsyncOpenAI

        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            raise ValueError("DEEPSEEK_API_KEY is required to use the DeepSeek provider.")

        base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model
        self.base_url = base_url

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        messages: list[dict[str, object]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return await self._call_with_retry(
            self._generate_chat,
            messages,
            temperature,
            max_tokens,
            json_mode,
            tools,
        )

    async def _generate_chat(
        self,
        messages: list[dict[str, object]],
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        tools: list | None,
    ) -> str:
        kwargs: dict[str, object] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
        response = await self.client.chat.completions.create(**kwargs)
        _record_provider_usage("deepseek", self.model, getattr(response, "usage", None))
        return response.choices[0].message.content

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        raise ValueError(
            "DeepSeek text models do not support image inputs in this repository. "
            "Use a text-only workflow or switch the task to a vision-capable provider."
        )

    async def close(self):
        await self.client.close()


class NvidiaProvider(BaseLLMProvider):
    """NVIDIA NIM / Integrate API provider for hosted Gemma models.

    Args:
        model: NVIDIA model identifier, for example ``google/gemma-4-31b-it``.
        api_key: Optional API key override. Defaults to configuration.
        base_url: Optional Integrate API base URL override.
        http_client: Optional preconfigured HTTP client, mainly for tests.
        enable_thinking: Optional Gemma chat-template reasoning toggle.

    Raises:
        ValueError: If no NVIDIA API key is configured.
    """

    def __init__(
        self,
        model: str = "google/gemma-4-31b-it",
        api_key: str | None = None,
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        enable_thinking: bool | None = None,
    ) -> None:
        settings = get_config()
        resolved_api_key = api_key or settings.nvidia_api_key
        if not resolved_api_key:
            raise ValueError(
                "NVIDIA_API_KEY is required to use the NVIDIA provider. "
                "Set NVIDIA_API_KEY in .env before selecting provider=nvidia."
            )

        self.api_key = resolved_api_key
        self.base_url = (base_url or settings.nvidia_base_url).rstrip("/")
        self.client = http_client or httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        self.enable_thinking = (
            settings.nvidia_enable_thinking if enable_thinking is None else enable_thinking
        )
        self.model = model
        self.status_poll_interval_seconds = settings.nvidia_status_poll_interval_seconds
        self.status_max_polls = settings.nvidia_status_max_polls
        self.top_p = settings.nvidia_top_p

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Generate text using NVIDIA's chat completions endpoint.

        Args:
            prompt: User prompt text.
            system: Optional system instruction, folded into the user message
                because the Gemma endpoint documents user/assistant roles.
            temperature: Sampling temperature.
            max_tokens: Maximum output token count.
            json_mode: Whether to add a strict JSON-only instruction.
            tools: Tool definitions. NVIDIA tool support is not wired here.

        Returns:
            Generated assistant text.
        """

        if tools:
            logger.warning("Tools passed to NvidiaProvider but not yet implemented")

        messages = [
            {
                "role": "user",
                "content": self._build_user_text(prompt, system, json_mode),
            }
        ]
        return await self._call_with_retry(
            self._generate_chat,
            messages,
            temperature,
            max_tokens,
        )

    async def _generate_chat(
        self,
        messages: list[dict[str, object]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        payload: dict[str, object] = {
            "messages": messages,
            "model": self.model,
            "chat_template_kwargs": {"enable_thinking": self.enable_thinking},
            "max_tokens": max_tokens,
            "stream": False,
            "temperature": temperature,
            "top_p": self.top_p,
        }
        response = await self.client.post(
            f"{self.base_url}/chat/completions",
            json=payload,
            headers=self._headers(),
        )
        if response.status_code == 202:
            request_id = self._extract_request_id(response)
            if request_id is None:
                raise ValueError("NVIDIA returned 202 without an nvcf-reqid/requestId.")
            response = await self._poll_status(request_id)

        response.raise_for_status()
        raw_payload = response.json()
        if not isinstance(raw_payload, dict):
            raise ValueError("NVIDIA response was not a JSON object.")
        _record_provider_usage("nvidia", self.model, raw_payload.get("usage"))
        return self._extract_message_text(raw_payload)

    async def _poll_status(self, request_id: str) -> httpx.Response:
        for _attempt in range(self.status_max_polls):
            await asyncio.sleep(self.status_poll_interval_seconds)
            response = await self.client.get(
                f"{self.base_url}/status/{request_id}",
                headers=self._headers(),
            )
            if response.status_code != 202:
                return response
        raise TimeoutError(f"NVIDIA request {request_id} did not complete before polling timed out.")

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Generate a response using text plus a base64 JPEG image.

        Args:
            prompt: User prompt text.
            image_base64: Base64-encoded JPEG image.
            system: Optional system instruction folded into the text part.
            temperature: Sampling temperature.
            json_mode: Whether to add a strict JSON-only instruction.

        Returns:
            Generated assistant text.
        """

        content: list[dict[str, object]] = [
            {"type": "text", "text": self._build_user_text(prompt, system, json_mode)},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"},
            },
        ]
        messages = [{"role": "user", "content": content}]
        return await self._call_with_retry(
            self._generate_chat,
            messages,
            temperature,
            4096,
        )

    async def close(self) -> None:
        """Close the underlying HTTP client.

        Returns:
            None.
        """

        await self.client.aclose()

    def _headers(self) -> dict[str, str]:
        return {
            "accept": "application/json",
            "authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
        }

    @staticmethod
    def _build_user_text(prompt: str, system: str | None, json_mode: bool) -> str:
        instructions: list[str] = []
        if system:
            instructions.append(f"System instructions:\n{system}")
        if json_mode:
            instructions.append(
                "Output format:\nReturn only valid JSON. Do not include markdown fences or prose outside the JSON object."
            )
        if not instructions:
            return prompt
        return "\n\n".join([*instructions, f"User request:\n{prompt}"])

    @staticmethod
    def _extract_request_id(response: httpx.Response) -> str | None:
        request_id = response.headers.get("nvcf-reqid")
        if request_id:
            return request_id
        try:
            payload = response.json()
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        for key in ("requestId", "request_id", "id"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def _extract_message_text(payload: dict[str, object]) -> str:
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            first_choice = choices[0]
            if isinstance(first_choice, dict):
                message = first_choice.get("message")
                if isinstance(message, dict):
                    content = message.get("content")
                    if isinstance(content, str):
                        return content
                    if isinstance(content, list):
                        text_parts: list[str] = []
                        for part in content:
                            if isinstance(part, dict):
                                text = part.get("text")
                                if isinstance(text, str):
                                    text_parts.append(text)
                            elif isinstance(part, str):
                                text_parts.append(part)
                        if text_parts:
                            return "\n".join(text_parts)
                text = first_choice.get("text")
                if isinstance(text, str):
                    return text

        output_text = payload.get("output_text")
        if isinstance(output_text, str):
            return output_text

        raise ValueError("Could not extract assistant message text from NVIDIA response.")


class AnthropicProvider(BaseLLMProvider):
    """Anthropic API provider (Claude)."""

    def __init__(self, model: str = "claude-sonnet-4-20250514"):
        from anthropic import AsyncAnthropic
        self.client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
        self.model = model

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        if tools:
            logger.warning("Tools passed to AnthropicProvider but not yet implemented")
        return await self._call_with_retry(self._generate_anthropic, prompt, system, temperature, max_tokens, json_mode)

    async def _generate_anthropic(
        self,
        prompt: str,
        system: str | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> str:
        kwargs: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        response = await self.client.messages.create(**kwargs)
        _record_provider_usage("anthropic", self.model, getattr(response, "usage", None))
        return response.content[0].text

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image_base64}},
            {"type": "text", "text": prompt}
        ]

        kwargs = {
            "model": self.model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": [{"role": "user", "content": content}],
        }
        if system:
            kwargs["system"] = system

        response = await self.client.messages.create(**kwargs)
        _record_provider_usage("anthropic", self.model, getattr(response, "usage", None))
        return response.content[0].text

    async def close(self):
        await self.client.close()


class GoogleProvider(BaseLLMProvider):
    """Google Gemini API provider."""

    def __init__(self, model: str = "gemini-2.0-flash"):
        from google import genai
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        self.client = genai.Client(api_key=api_key)
        self.model = model

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        return await self._call_with_retry(self._generate_google, prompt, system, temperature, max_tokens, json_mode, tools)

    async def _generate_google(
        self,
        prompt: str,
        system: str | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        tools: list | None,
    ) -> str:
        from google.genai import types

        config_kwargs: dict = {
            "temperature": temperature,
            "max_output_tokens": max_tokens,
        }
        if system:
            config_kwargs["system_instruction"] = system
        if json_mode:
            config_kwargs["response_mime_type"] = "application/json"
        if tools:
            config_kwargs["tools"] = tools

        config = types.GenerateContentConfig(**config_kwargs)

        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=prompt,
            config=config,
        )
        _record_provider_usage("google", self.model, getattr(response, "usage_metadata", None))
        return response.text

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        import base64

        from google.genai import types

        config_kwargs = {
            "temperature": temperature,
            "max_output_tokens": 4096,
        }
        if system:
            config_kwargs["system_instruction"] = system
        if json_mode:
            config_kwargs["response_mime_type"] = "application/json"

        config = types.GenerateContentConfig(**config_kwargs)

        # Decode base64 to bytes for Gemini
        image_bytes = base64.b64decode(image_base64)

        contents = [
            types.Part.from_text(text=prompt),
            types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
        ]

        # google-genai uses sync API; run in thread for proper async
        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=contents,
            config=config,
        )
        _record_provider_usage("google", self.model, getattr(response, "usage_metadata", None))
        return response.text


class GoogleProviderWithSearch(GoogleProvider):
    """Google Gemini with Search and URL Context tools enabled."""

    async def generate_with_search(
        self,
        prompt: str,
        urls: list[str] | None = None,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> tuple[str, list[dict]]:
        """Generate with Google Search and optional URL context.

        Returns:
            Tuple of (response_text, sources_used)
        """
        from google.genai import types

        tools = [types.Tool(google_search=types.GoogleSearch())]
        if urls:
            tools.append(types.Tool(url_context=types.UrlContext()))
            # Include URLs in prompt
            prompt = f"Reference these URLs if relevant: {', '.join(urls)}\n\n{prompt}"

        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=4096,
            tools=tools,
        )
        if system:
            config.system_instruction = system

        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=prompt,
            config=config,
        )
        _record_provider_usage("google", self.model, getattr(response, "usage_metadata", None))

        # Extract sources from grounding metadata
        sources = []
        if response.candidates and response.candidates[0].grounding_metadata:
            for chunk in response.candidates[0].grounding_metadata.grounding_chunks:
                if chunk.web:
                    sources.append({
                        "title": chunk.web.title,
                        "url": chunk.web.uri,
                    })

        return response.text, sources


def get_llm_provider(
    config: ModelConfig | None = None,
    provider: LLMProvider | None = None,
    model: str | None = None,
) -> BaseLLMProvider:
    """
    Factory function to get the configured LLM provider.

    Priority order:
    1. Explicit config parameter (ModelConfig object)
    2. Explicit provider/model parameters
    3. Environment variables (including CUSTOMS_USE_MOCK_LLM for testing)
    4. Defaults from config.py

    For testing without API costs, set CUSTOMS_USE_MOCK_LLM=true
    """

    # Check for mock provider via environment variable (highest priority)
    if os.getenv("CUSTOMS_USE_MOCK_LLM", "").lower() in ("true", "1", "yes"):
        from customs_assistant.core.mock_llm_provider import get_mock_instance
        return get_mock_instance()

    # Use explicit config if provided
    if config:
        provider = config.provider
        model = config.model
    else:
        provider = provider or LLMProvider(os.getenv("CUSTOMS_LLM_PROVIDER", "openai"))
        model = model or os.getenv("CUSTOMS_LLM_MODEL", "gpt-5-mini")

    provider = LLMProvider(str(provider))
    cache_key = (provider, model)
    with _clients_lock:
        if cache_key in _clients:
            return _clients[cache_key]

        match provider:
            case LLMProvider.OPENAI:
                client = OpenAIProvider(model=model)
            case LLMProvider.DEEPSEEK:
                client = DeepSeekProvider(model=model)
            case LLMProvider.ANTHROPIC:
                client = AnthropicProvider(model=model)
            case LLMProvider.GOOGLE:
                client = GoogleProvider(model=model)
            case LLMProvider.NVIDIA:
                client = NvidiaProvider(model=model)
            case LLMProvider.MOCK:
                from customs_assistant.core.mock_llm_provider import MockLLMProvider
                client = MockLLMProvider(model=model)
            case LLMProvider.OLLAMA:
                from customs_assistant.core.ollama_provider import OllamaProvider
                client = OllamaProvider(model=model)
            case _:
                raise ValueError(f"Unknown provider: {provider}")

        _clients[cache_key] = client
        return client


def get_search_provider(config: ModelConfig | None = None) -> GoogleProviderWithSearch:
    """
    Get Google provider with search capabilities for ECJ lookups.

    Args:
        config: Optional ModelConfig. If not provided, uses environment variable
                or default "gemini-2.0-flash"
    """
    if config:
        model = config.model
    else:
        model = os.getenv("CUSTOMS_SEARCH_MODEL", "gemini-2.0-flash")

    with _clients_lock:
        if model in _search_clients:
            return _search_clients[model]

        client = GoogleProviderWithSearch(model=model)
        _search_clients[model] = client
        return client


async def shutdown():
    """Close all cached LLM providers."""
    with _clients_lock:
        for client in _clients.values():
            await client.close()
        for client in _search_clients.values():
            await client.close()
        _clients.clear()
        _search_clients.clear()


def _record_provider_usage(provider: str, model_id: str, usage: object | None) -> None:
    """Record token usage returned by provider SDK responses.

    Args:
        provider: Provider name.
        model_id: Model identifier.
        usage: Provider-specific usage object or mapping.

    Returns:
        None.
    """

    if usage is None:
        return
    input_tokens = _usage_int(usage, ("input_tokens", "prompt_tokens", "prompt_token_count"))
    output_tokens = _usage_int(usage, ("output_tokens", "completion_tokens", "candidates_token_count"))
    total_tokens = _usage_int(usage, ("total_tokens", "total_token_count"))
    if input_tokens is None and output_tokens is None and total_tokens is None:
        return
    record_actual_usage(
        provider=provider,
        model_id=model_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
    )


def _usage_int(usage: object, names: tuple[str, ...]) -> int | None:
    """Read an integer token count from a provider usage object.

    Args:
        usage: Provider-specific usage object or mapping.
        names: Candidate field names.

    Returns:
        Integer token count if present.
    """

    for name in names:
        if isinstance(usage, dict):
            value = usage.get(name)
        else:
            value = getattr(usage, name, None)
        if value is None:
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None
