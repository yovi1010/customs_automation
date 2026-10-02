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
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from pydantic import BaseModel, ValidationError

import httpx

if TYPE_CHECKING:
    from openai import AsyncOpenAI

from customs_assistant.core.config import (
    LLMProvider as ConfigLLMProvider,
    ModelConfig,
    NvidiaJsonModeStrategy,
    NvidiaModelProfile,
    NvidiaSystemPromptStrategy,
    get_config,
    resolve_nvidia_model_profile,
)
from customs_assistant.core.extraction_profiles import ExtractionDeploymentProfile
from customs_assistant.core.log_safety import (
    CONTENT_SAFE_LOG_RECORD_MARKER,
    safe_debug_text,
    safe_llm_response_log,
)
from customs_assistant.core.models import LLMProvider
from customs_assistant.core.utils import retry_async, with_timeout
from customs_assistant.costs import record_actual_usage
from customs_assistant.observability import TelemetryStatus, emit_event, metrics_registry

logger = logging.getLogger(__name__)

_clients_lock = threading.Lock()
_clients: dict[tuple[LLMProvider, str], "BaseLLMProvider"] = {}
_search_clients: dict[str, "GoogleProviderWithSearch"] = {}
_logged_mock_provider: "BaseLLMProvider | None" = None
_DEFAULT_TEMPERATURE = 0.1
_DEFAULT_MAX_TOKENS = 4096
_LLM_PROMPT_LOG_CHARS = 8000
StructuredModelT = TypeVar("StructuredModelT", bound=BaseModel)


@dataclass(frozen=True)
class StructuredTokenUsage:
    """Token usage reported by one structured response request."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class StructuredLLMResponse:
    """Validated structured response and provider metadata."""

    parsed: BaseModel
    status: str
    model: str
    response_id: str | None
    usage: StructuredTokenUsage


class StructuredResponseError(RuntimeError):
    """A structured response was refused, incomplete, or invalid."""

    def __init__(
        self,
        message: str,
        *,
        status: str,
        model: str,
        response_id: str | None = None,
        usage: StructuredTokenUsage | None = None,
        incomplete_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.model = model
        self.response_id = response_id
        self.usage = usage or StructuredTokenUsage()
        self.incomplete_reason = incomplete_reason


def _log_llm_trace(
    *,
    phase: str,
    source_id: str,
    prompt: str = "",
    system: str | None = None,
    response: str = "",
    json_mode: bool = False,
    has_image: bool = False,
) -> None:
    """Write one LLM request or response trace through content-safe sinks."""

    parts = [
        f"llm.{phase}",
        f"source_id={source_id}",
        f"json_mode={json_mode}",
        f"has_image={has_image}",
    ]
    if phase == "request":
        if system:
            parts.append(
                "system="
                + safe_debug_text(
                    system,
                    kind="llm_prompt",
                    source_id=f"{source_id}:system",
                    max_chars=_LLM_PROMPT_LOG_CHARS,
                )
            )
        parts.append(
            "prompt="
            + safe_debug_text(
                prompt,
                kind="llm_prompt",
                source_id=source_id,
                max_chars=_LLM_PROMPT_LOG_CHARS,
            )
        )
    else:
        parts.append(
            "response="
            + safe_llm_response_log(response, source_id=source_id)
        )
    logger.debug(
        " ".join(parts),
        extra={CONTENT_SAFE_LOG_RECORD_MARKER: True},
    )


@dataclass(frozen=True)
class _NvidiaGenerationOptions:
    """Resolved generation options for a single NVIDIA request."""

    temperature: float
    max_tokens: int
    top_p: float | None
    frequency_penalty: float | None
    presence_penalty: float | None
    stream: bool
    json_mode_strategy: NvidiaJsonModeStrategy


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
            logger.error(
                "generate_json: LLM returned invalid JSON: %s",
                safe_llm_response_log(raw, source_id="generate_json"),
            )
            raise ValueError(
                f"LLM returned invalid JSON: {exc}. Response content was redacted; "
                f"{safe_llm_response_log(raw, source_id='generate_json')}"
            ) from exc

    async def generate_structured(
        self,
        prompt: str,
        *,
        response_model: type[StructuredModelT],
        system: str | None = None,
        images: list[str] | None = None,
        max_tokens: int = 4096,
        reasoning_effort: str = "medium",
    ) -> StructuredLLMResponse:
        """Generate and validate a typed response when supported by the provider.

        Existing providers remain source-compatible; providers without strict
        structured output support fail explicitly instead of accepting loose JSON.
        """

        raise NotImplementedError(f"{self.__class__.__name__} does not support strict structured output")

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
        from customs_assistant.observability.journey import failure_metadata
        from uuid import uuid4
        details = {"provider": provider_name, "model": model_id,
                   "timeout_seconds": timeout, "call_id": uuid4().hex}
        attempts = 0
        failure = {}

        async def observed_attempt():
            nonlocal attempts
            attempts += 1
            attempt_started = time.perf_counter()
            emit_event("llm.attempt.started", status=TelemetryStatus.STARTED,
                       safe_details={**details, "attempt": attempts})
            try:
                result = await coro_func(*args)
            except BaseException as exc:
                emit_event("llm.attempt.failed", status=TelemetryStatus.FAILURE,
                           duration_ms=(time.perf_counter() - attempt_started) * 1000,
                           metadata={"provider_request_id": getattr(exc, "request_id", None)},
                           safe_details={**details, "attempt": attempts, **failure_metadata(exc)})
                raise
            emit_event("llm.attempt.completed", status=TelemetryStatus.SUCCESS,
                       duration_ms=(time.perf_counter() - attempt_started) * 1000,
                       safe_details={**details, "attempt": attempts})
            return result

        try:
            return await with_timeout(
                retry_async(observed_attempt, max_retries=3, base_delay=1.0),
                seconds=timeout,
            )
        except BaseException as exc:
            status = TelemetryStatus.FAILURE
            failure = failure_metadata(exc)
            raise
        finally:
            duration_ms = (time.perf_counter() - started_at) * 1000
            metrics_registry.observe_duration("llm.call.duration", duration_ms)
            emit_event(
                "llm.call.completed",
                status=status,
                duration_ms=duration_ms,
                safe_details={**details, "attempt": attempts, **failure},
                metadata={
                    "domain": "llm",
                    "model_provider": provider_name,
                    "model_id": model_id,
                    "duration_ms": duration_ms,
                },
            )


class _LoggingLLMProvider(BaseLLMProvider):
    """Wrap a provider so every generate call emits a prompt/response trace."""

    def __init__(self, inner: BaseLLMProvider) -> None:
        self._inner = inner
        self.model = str(getattr(inner, "model", "") or "unknown")

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)

    def _source_id(self) -> str:
        return f"{self._inner.__class__.__name__}:{self.model}"

    async def generate_structured(
        self, prompt: str, *, response_model: type[StructuredModelT],
        system: str | None = None, images: list[str] | None = None,
        max_tokens: int = 4096, reasoning_effort: str = "medium",
    ) -> StructuredLLMResponse:
        """Forward typed requests without logging document payloads."""
        return await self._inner.generate_structured(
            prompt, response_model=response_model, system=system, images=images,
            max_tokens=max_tokens, reasoning_effort=reasoning_effort,
        )

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        if "gpt-6-luna" in self.model.lower():
            return await self._inner.generate(
                prompt,
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                tools=tools,
            )
        source_id = self._source_id()
        _log_llm_trace(
            phase="request",
            source_id=source_id,
            prompt=prompt,
            system=system,
            json_mode=json_mode,
        )
        result = await self._inner.generate(
            prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            tools=tools,
        )
        _log_llm_trace(phase="response", source_id=source_id, response=result)
        return result

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        if "gpt-6-luna" in self.model.lower():
            return await self._inner.generate_with_image(
                prompt,
                image_base64,
                system=system,
                temperature=temperature,
                json_mode=json_mode,
            )
        source_id = self._source_id()
        _log_llm_trace(
            phase="request",
            source_id=source_id,
            prompt=prompt,
            system=system,
            json_mode=json_mode,
            has_image=True,
        )
        result = await self._inner.generate_with_image(
            prompt,
            image_base64,
            system=system,
            temperature=temperature,
            json_mode=json_mode,
        )
        _log_llm_trace(phase="response", source_id=source_id, response=result)
        return result

    async def close(self) -> None:
        await self._inner.close()


def _wrap_logging_provider(client: BaseLLMProvider) -> BaseLLMProvider:
    if isinstance(client, _LoggingLLMProvider):
        return client
    return _LoggingLLMProvider(client)


class OpenAIProvider(BaseLLMProvider):
    """OpenAI API provider (GPT-4o, GPT-5-mini, etc.)."""

    def __init__(self, model: str = "gpt-5-mini") -> None:
        from openai import AsyncOpenAI
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required when provider=openai.")
        self._client_factory = lambda: AsyncOpenAI(api_key=api_key)
        self._loop_clients: dict[asyncio.AbstractEventLoop, AsyncOpenAI] = {}
        self._client_lock = threading.Lock()
        self._injected_client = None
        self.model = model

    @property
    def client(self) -> "AsyncOpenAI":
        """Keep HTTP connections on the event loop that created them."""
        if self._injected_client is not None:
            return self._injected_client
        loop = asyncio.get_running_loop()
        with self._client_lock:
            if loop not in self._loop_clients:
                self._loop_clients[loop] = self._client_factory()
            return self._loop_clients[loop]

    @client.setter
    def client(self, value: "AsyncOpenAI") -> None:
        """Allow explicit transport injection, including offline test clients."""
        self._injected_client = value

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

        if "gpt-6-luna" in self.model.lower():
            return await self._call_with_retry(self._generate_luna, messages, max_tokens, json_mode, tools)
        if "gpt-5" in self.model.lower() or tools:
            return await self._call_with_retry(self._generate_responses, messages, max_tokens, json_mode, tools)

        return await self._call_with_retry(self._generate_chat, messages, temperature, max_tokens, json_mode, tools)

    async def _generate_luna(
        self,
        messages: list[dict],
        max_tokens: int,
        json_mode: bool,
        tools: list | None,
    ) -> str:
        """Use the Responses API for Luna while preserving the string interface."""

        kwargs: dict = {
            "model": self.model,
            "input": messages,
            "max_output_tokens": max_tokens,
            "reasoning": {"effort": "none" if max_tokens < 256 else "low" if max_tokens < 2048 else "medium"},
            "store": False,
        }
        if json_mode:
            kwargs["text"] = {"format": {"type": "json_object"}}
        if tools:
            kwargs["tools"] = tools
        response = await self.client.responses.create(**kwargs)
        _record_provider_usage("openai", self.model, getattr(response, "usage", None))
        status = str(getattr(response, "status", "completed") or "completed")
        if _openai_refusal(response):
            raise StructuredResponseError(
                "OpenAI Luna refused the response.",
                status="refused",
                model=str(getattr(response, "model", self.model) or self.model),
                response_id=getattr(response, "id", None),
                usage=_structured_usage(getattr(response, "usage", None)),
            )
        if status != "completed":
            reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            raise StructuredResponseError(
                "OpenAI Luna response did not complete.",
                status=status,
                model=str(getattr(response, "model", self.model) or self.model),
                response_id=getattr(response, "id", None),
                usage=_structured_usage(getattr(response, "usage", None)),
                incomplete_reason=reason,
            )
        text = str(getattr(response, "output_text", "") or "")
        if not text.strip():
            raise StructuredResponseError(
                "OpenAI returned empty output.", status="empty", model=self.model,
                response_id=getattr(response, "id", None),
                usage=_structured_usage(getattr(response, "usage", None)),
            )
        return text

    async def generate_structured(
        self,
        prompt: str,
        *,
        response_model: type[StructuredModelT],
        system: str | None = None,
        images: list[str] | None = None,
        max_tokens: int = 4096,
        reasoning_effort: str = "medium",
    ) -> StructuredLLMResponse:
        """Generate a strict schema-constrained response with the Responses API."""

        if "gpt-6-luna" not in self.model.lower():
            raise NotImplementedError("strict structured output is currently configured for gpt-6-luna")
        user_content: str | list[dict[str, object]] = prompt
        if images:
            user_content = [{"type": "input_text", "text": prompt}]
            user_content.extend(
                {
                    "type": "input_image",
                    "image_url": _openai_image_url(image),
                }
                for image in images
            )
        input_messages: list[dict[str, object]] = []
        if system:
            input_messages.append({"role": "system", "content": system})
        input_messages.append({"role": "user", "content": user_content})
        schema = _strict_json_schema(response_model)
        schema_name = "".join(character.lower() if character.isalnum() else "_" for character in response_model.__name__).strip("_")
        kwargs: dict[str, object] = {
            "model": self.model,
            "input": input_messages,
            "max_output_tokens": max_tokens,
            "reasoning": {"effort": reasoning_effort},
            "store": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "schema": schema,
                    "strict": True,
                }
            },
        }
        try:
            response = await self._call_with_retry(self._create_structured_response, kwargs)
        except Exception as exc:
            status = "timeout" if "timeout" in type(exc).__name__.casefold() else "failed"
            raise StructuredResponseError(
                "OpenAI Luna structured response request failed.", status=status, model=self.model
            ) from exc

        response_model_name = str(getattr(response, "model", self.model) or self.model)
        response_id = getattr(response, "id", None)
        usage = getattr(response, "usage", None)
        typed_usage = _structured_usage(usage)
        _record_provider_usage("openai", response_model_name, usage)
        status = str(getattr(response, "status", "completed") or "completed")
        refusal = _openai_refusal(response)
        if refusal:
            raise StructuredResponseError(
                "OpenAI Luna refused the structured response.",
                status="refused",
                model=response_model_name,
                response_id=response_id,
                usage=typed_usage,
            )
        if status != "completed":
            incomplete_reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            raise StructuredResponseError(
                "OpenAI Luna structured response did not complete.",
                status=status,
                model=response_model_name,
                response_id=response_id,
                usage=typed_usage,
                incomplete_reason=incomplete_reason,
            )
        output_text = str(getattr(response, "output_text", "") or "")
        try:
            parsed = response_model.model_validate_json(output_text)
        except (ValidationError, ValueError) as exc:
            raise StructuredResponseError(
                "OpenAI Luna returned an invalid structured response.",
                status="invalid",
                model=response_model_name,
                response_id=response_id,
                usage=typed_usage,
            ) from exc
        return StructuredLLMResponse(
            parsed=parsed,
            status="completed",
            model=response_model_name,
            response_id=response_id,
            usage=typed_usage,
        )

    async def _create_structured_response(self, request_kwargs: dict[str, object]) -> object:
        """Create a Responses request for the shared retry and timeout wrapper."""

        return await self.client.responses.create(**request_kwargs)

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
            kwargs["text"] = {"format": {"type": "json_object"}}
        kwargs["store"] = False
        response = await self.client.responses.create(**kwargs)
        _record_provider_usage("openai", self.model, getattr(response, "usage", None))
        status = str(getattr(response, "status", "completed") or "completed")
        text = str(getattr(response, "output_text", "") or "")
        if _openai_refusal(response):
            status = "refused"
        elif status == "completed" and not text.strip():
            status = "empty"
        if status != "completed":
            raise StructuredResponseError(
                "OpenAI response did not produce usable output.", status=status,
                model=self.model, response_id=getattr(response, "id", None),
                usage=_structured_usage(getattr(response, "usage", None)),
                incomplete_reason=getattr(getattr(response, "incomplete_details", None), "reason", None),
            )
        return text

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
        if "gpt-6-luna" in self.model.lower():
            messages: list[dict] = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {"type": "input_image", "image_url": _openai_image_url(image_base64)},
                    ],
                }
            )
            return await self._call_with_retry(
                self._generate_luna,
                messages,
                4096,
                json_mode,
                None,
            )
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

    async def close(self) -> None:
        """Close only the current event loop's OpenAI transport."""
        if self._injected_client is not None:
            await self._injected_client.close()
            return
        with self._client_lock:
            client = self._loop_clients.pop(asyncio.get_running_loop(), None)
        if client is not None:
            await client.close()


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
    """NVIDIA NIM / Integrate API provider backed by model profiles.

    Args:
        model: NVIDIA model selector. This can be a full model ID such as
            ``qwen/qwen3-coder-480b-a35b-instruct`` or a local profile alias
            such as ``qwen3-coder``.
        api_key: Optional API key override. Defaults to configuration.
        base_url: Optional Integrate API base URL override.
        http_client: Optional preconfigured HTTP client, mainly for tests.
        enable_thinking: Optional Gemma chat-template reasoning toggle.

    Raises:
        ValueError: If no NVIDIA API key is configured.
    """

    _JSON_MODE_INSTRUCTION = (
        "Output format:\n"
        "Return only valid JSON. Do not include markdown fences or prose outside the JSON object."
    )

    def __init__(
        self,
        model: str = "gemma-4-31b",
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

        self.profile: NvidiaModelProfile = resolve_nvidia_model_profile(model, settings)
        if enable_thinking is not None and self.profile.model_id == "google/gemma-4-31b-it":
            self.profile = self.profile.model_copy(
                update={"chat_template_kwargs": {"enable_thinking": enable_thinking}}
            )

        self.api_key = resolved_api_key
        self.base_url = (base_url or settings.nvidia_base_url).rstrip("/")
        self.client = http_client or httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        self.model = self.profile.model_id
        self.profile_selector = model
        self.force_profile_parameters = settings.nvidia_force_profile_parameters
        self.status_poll_interval_seconds = settings.nvidia_status_poll_interval_seconds
        self.status_max_polls = settings.nvidia_status_max_polls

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
            system: Optional system instruction.
            temperature: Sampling temperature. Profile defaults apply when
                this remains the base provider default, or when forced by env.
            max_tokens: Maximum output token count. Profile defaults apply
                when this remains the base provider default, or when forced by env.
            json_mode: Whether to request valid JSON output.
            tools: Optional OpenAI-compatible tool definitions.

        Returns:
            Generated assistant text.
        """

        return await self._call_with_retry(
            self._generate_chat,
            self._build_messages(prompt, system, json_mode),
            self._resolve_generation_options(temperature, max_tokens),
            json_mode,
            tools,
        )

    async def _generate_chat(
        self,
        messages: list[dict[str, object]],
        options: _NvidiaGenerationOptions,
        json_mode: bool,
        tools: list | None,
    ) -> str:
        payload = self._request_payload(messages, options, json_mode, tools)
        if options.stream:
            return await self._generate_chat_stream(payload)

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

    async def _generate_chat_stream(self, payload: dict[str, object]) -> str:
        async with self.client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
            headers=self._headers(accept="text/event-stream"),
        ) as response:
            if response.status_code == 202:
                body = await response.aread()
                accepted = httpx.Response(
                    response.status_code,
                    headers=response.headers,
                    content=body,
                    request=response.request,
                )
                request_id = self._extract_request_id(accepted)
                if request_id is None:
                    raise ValueError("NVIDIA returned 202 without an nvcf-reqid/requestId.")
                polled_response = await self._poll_status(request_id)
                polled_response.raise_for_status()
                raw_payload = polled_response.json()
                if not isinstance(raw_payload, dict):
                    raise ValueError("NVIDIA response was not a JSON object.")
                _record_provider_usage("nvidia", self.model, raw_payload.get("usage"))
                return self._extract_message_text(raw_payload)

            response.raise_for_status()
            text_parts: list[str] = []
            async for line in response.aiter_lines():
                delta = self._extract_stream_delta(line)
                if delta is not None:
                    text_parts.append(delta)

        if not text_parts:
            raise ValueError("Could not extract streamed assistant message text from NVIDIA response.")
        return "".join(text_parts)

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
            system: Optional system instruction.
            temperature: Sampling temperature.
            json_mode: Whether to request valid JSON output.

        Returns:
            Generated assistant text.
        """

        return await self._call_with_retry(
            self._generate_chat,
            self._build_image_messages(prompt, image_base64, system, json_mode),
            self._resolve_generation_options(temperature, _DEFAULT_MAX_TOKENS),
            json_mode,
            None,
        )

    async def close(self) -> None:
        """Close the underlying HTTP client.

        Returns:
            None.
        """

        await self.client.aclose()

    def _resolve_generation_options(
        self,
        temperature: float,
        max_tokens: int,
    ) -> _NvidiaGenerationOptions:
        profile_temperature = self.profile.temperature
        if profile_temperature is not None and (
            self.force_profile_parameters or temperature == _DEFAULT_TEMPERATURE
        ):
            temperature = profile_temperature

        profile_max_tokens = self.profile.max_tokens
        if profile_max_tokens is not None and (
            self.force_profile_parameters or max_tokens == _DEFAULT_MAX_TOKENS
        ):
            max_tokens = profile_max_tokens

        return _NvidiaGenerationOptions(
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=self.profile.top_p,
            frequency_penalty=self.profile.frequency_penalty,
            presence_penalty=self.profile.presence_penalty,
            stream=self.profile.stream,
            json_mode_strategy=self.profile.json_mode_strategy,
        )

    def _request_payload(
        self,
        messages: list[dict[str, object]],
        options: _NvidiaGenerationOptions,
        json_mode: bool,
        tools: list | None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "messages": messages,
            "model": self.model,
            "max_tokens": options.max_tokens,
            "stream": options.stream,
            "temperature": options.temperature,
        }
        if options.top_p is not None:
            payload["top_p"] = options.top_p
        if options.frequency_penalty is not None:
            payload["frequency_penalty"] = options.frequency_penalty
        if options.presence_penalty is not None:
            payload["presence_penalty"] = options.presence_penalty
        if self.profile.chat_template_kwargs:
            payload["chat_template_kwargs"] = self.profile.chat_template_kwargs
        if json_mode and options.json_mode_strategy in {
            NvidiaJsonModeStrategy.RESPONSE_FORMAT,
            NvidiaJsonModeStrategy.BOTH,
        }:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = tools
        return payload

    def _headers(self, accept: str = "application/json") -> dict[str, str]:
        return {
            "accept": accept,
            "authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
        }

    def _build_messages(
        self,
        prompt: str,
        system: str | None,
        json_mode: bool,
    ) -> list[dict[str, object]]:
        if self.profile.system_prompt_strategy == NvidiaSystemPromptStrategy.FOLD_INTO_USER:
            return [
                {
                    "role": "user",
                    "content": self._build_user_text(prompt, system, self._json_instruction(json_mode)),
                }
            ]

        messages: list[dict[str, object]] = []
        system_text = self._build_system_text(system, json_mode)
        if system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": prompt})
        return messages

    def _build_image_messages(
        self,
        prompt: str,
        image_base64: str,
        system: str | None,
        json_mode: bool,
    ) -> list[dict[str, object]]:
        text = prompt
        messages: list[dict[str, object]] = []
        if self.profile.system_prompt_strategy == NvidiaSystemPromptStrategy.FOLD_INTO_USER:
            text = self._build_user_text(prompt, system, self._json_instruction(json_mode))
        else:
            system_text = self._build_system_text(system, json_mode)
            if system_text:
                messages.append({"role": "system", "content": system_text})

        content: list[dict[str, object]] = [
            {"type": "text", "text": text},
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"},
            },
        ]
        messages.append({"role": "user", "content": content})
        return messages

    def _build_system_text(self, system: str | None, json_mode: bool) -> str | None:
        parts: list[str] = []
        if system:
            parts.append(system)
        json_instruction = self._json_instruction(json_mode)
        if json_instruction:
            parts.append(json_instruction)
        if not parts:
            return None
        return "\n\n".join(parts)

    def _json_instruction(self, json_mode: bool) -> str | None:
        if not json_mode:
            return None
        if self.profile.json_mode_strategy in {
            NvidiaJsonModeStrategy.PROMPT,
            NvidiaJsonModeStrategy.BOTH,
        }:
            return self._JSON_MODE_INSTRUCTION
        return None

    @staticmethod
    def _build_user_text(
        prompt: str,
        system: str | None,
        json_instruction: str | None,
    ) -> str:
        instructions: list[str] = []
        if system:
            instructions.append(f"System instructions:\n{system}")
        if json_instruction:
            instructions.append(json_instruction)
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

    def _extract_stream_delta(self, line: str) -> str | None:
        if not line:
            return None
        chunk = line.removeprefix("data:").strip()
        if not chunk or chunk == "[DONE]":
            return None
        try:
            payload = json.loads(chunk)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        _record_provider_usage("nvidia", self.model, payload.get("usage"))
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        first_choice = choices[0]
        if not isinstance(first_choice, dict):
            return None
        delta = first_choice.get("delta")
        if isinstance(delta, dict):
            content = delta.get("content")
            if isinstance(content, str):
                return content
        message = first_choice.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                return content
        text = first_choice.get("text")
        if isinstance(text, str):
            return text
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
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is required when provider=anthropic.")
        self.client = AsyncAnthropic(api_key=api_key)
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


def _google_vertex_credentials_configured() -> bool:
    """Return whether Google Gen AI is explicitly configured for Vertex/ADC."""

    use_vertex = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").casefold() in {"1", "true", "yes"}
    return bool(
        use_vertex
        and os.getenv("GOOGLE_CLOUD_PROJECT")
        and os.getenv("GOOGLE_CLOUD_LOCATION")
    )


class GoogleProvider(BaseLLMProvider):
    """Google Gemini API provider."""

    def __init__(self, model: str = "gemini-3.1-flash-lite"):
        from google import genai
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        if not api_key and not _google_vertex_credentials_configured():
            raise ValueError("GOOGLE_API_KEY or GEMINI_API_KEY is required when provider=google.")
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

        global _logged_mock_provider
        if _logged_mock_provider is None:
            _logged_mock_provider = _wrap_logging_provider(get_mock_instance())
        return _logged_mock_provider

    # Use explicit config if provided
    if config:
        provider = config.provider
        model = config.model
    elif provider is None:
        global_config = get_config().global_llm
        provider = global_config.provider
        model = model or global_config.model
    else:
        if model is None:
            env_model = os.getenv("CUSTOMS_LLM_MODEL")
            if str(provider) == LLMProvider.NVIDIA.value and (env_model is None or env_model == "gpt-5-mini"):
                model = get_config().nvidia_model
            else:
                model = env_model or "gpt-5-mini"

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

        wrapped = _wrap_logging_provider(client)
        _clients[cache_key] = wrapped
        return wrapped


def get_document_extraction_provider(
    profile: ExtractionDeploymentProfile | None = None,
) -> BaseLLMProvider:
    """Resolve the BATCH extraction provider selected by task config/profile."""

    if profile is not None and profile.llm_provider and profile.llm_model:
        config = ModelConfig(
            provider=ConfigLLMProvider(profile.llm_provider),
            model=profile.llm_model,
            temperature=0.0,
        )
    else:
        config = get_config().document_extraction
    return get_llm_provider(config=config)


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


async def close_current_loop_openai_clients() -> None:
    """Release cached OpenAI transports before a worker's event loop closes."""
    with _clients_lock:
        providers = [client._inner if isinstance(client, _LoggingLLMProvider) else client
                     for client in _clients.values()]
    for provider in providers:
        if isinstance(provider, OpenAIProvider):
            await provider.close()


async def shutdown():
    """Close all cached LLM providers."""
    with _clients_lock:
        for client in _clients.values():
            await client.close()
        for client in _search_clients.values():
            await client.close()
        _clients.clear()
        _search_clients.clear()


def _openai_image_url(value: str) -> str:
    """Normalize a supplied image URL or base64 payload for Responses input."""

    if value.startswith(("https://", "http://", "data:")):
        return value
    return f"data:image/jpeg;base64,{value}"


def _openai_refusal(response: object) -> str | None:
    """Return a refusal marker without exposing its content in logs."""

    output = getattr(response, "output", None) or []
    for item in output:
        content_items = item.get("content", []) if isinstance(item, dict) else getattr(item, "content", [])
        for content in content_items or []:
            content_type = content.get("type") if isinstance(content, dict) else getattr(content, "type", None)
            if content_type == "refusal":
                refusal = content.get("refusal") if isinstance(content, dict) else getattr(content, "refusal", None)
                return str(refusal or "refusal")
    return None


def _structured_usage(usage: object | None) -> StructuredTokenUsage:
    """Normalize token counters from the OpenAI Responses usage object."""

    return StructuredTokenUsage(
        input_tokens=_usage_int(usage, ("input_tokens", "prompt_tokens")),
        output_tokens=_usage_int(usage, ("output_tokens", "completion_tokens")),
        total_tokens=_usage_int(usage, ("total_tokens",)),
    )


def _strict_json_schema(model: type[BaseModel]) -> dict[str, object]:
    """Build a strict-compatible JSON Schema from a Pydantic model."""

    schema = model.model_json_schema()

    def tighten(node: object) -> None:
        if isinstance(node, dict):
            # Pydantic emits defaults next to enum $refs. Responses strict
            # schemas reject those siblings; defaults are local parse behavior.
            node.pop("default", None)
            pattern = node.get("pattern")
            if isinstance(pattern, str) and any(token in pattern for token in ("(?=", "(?!", "(?<=", "(?<!")):
                # Decimal constraints may use Python-only regex lookarounds.
                # Pydantic still enforces the full constraint after decoding.
                node.pop("pattern")
            if node.get("type") == "object":
                properties = node.get("properties", {})
                if isinstance(properties, dict):
                    node["required"] = list(properties)
                node["additionalProperties"] = False
            for value in node.values():
                tighten(value)
        elif isinstance(node, list):
            for value in node:
                tighten(value)

    tighten(schema)
    return schema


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
