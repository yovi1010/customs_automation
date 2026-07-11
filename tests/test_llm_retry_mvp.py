"""Tests for MVP-105: LLM retry & timeout.

Validates that ``retry_async`` retries on transient errors, gives up on
non-retryable errors, and that ``with_timeout`` enforces a wall-clock limit.
"""

import asyncio

import pytest

from customs_assistant.core.llm_providers import (
    AnthropicProvider,
    GoogleProvider,
    OpenAIProvider,
    _google_vertex_credentials_configured,
)
from customs_assistant.core.utils import _is_retryable, retry_async, with_timeout


@pytest.mark.parametrize(
    ("provider_factory", "environment_keys", "expected_key"),
    [
        (OpenAIProvider, ("OPENAI_API_KEY",), "OPENAI_API_KEY"),
        (AnthropicProvider, ("ANTHROPIC_API_KEY",), "ANTHROPIC_API_KEY"),
        (
            GoogleProvider,
            (
                "GOOGLE_API_KEY",
                "GEMINI_API_KEY",
                "GOOGLE_GENAI_USE_VERTEXAI",
                "GOOGLE_CLOUD_PROJECT",
                "GOOGLE_CLOUD_LOCATION",
            ),
            "GOOGLE_API_KEY",
        ),
    ],
)
def test_requested_provider_without_key_fails_during_configuration(
    monkeypatch: pytest.MonkeyPatch,
    provider_factory: type,
    environment_keys: tuple[str, ...],
    expected_key: str,
) -> None:
    """Explicit live providers fail before any packet or API operation starts."""

    for key in environment_keys:
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(ValueError, match=expected_key):
        provider_factory()


def test_google_vertex_adc_configuration_is_valid_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit Vertex project/location configuration permits the ADC credential path."""

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "synthetic-test-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "europe-west1")

    assert _google_vertex_credentials_configured() is True


class FakeRateLimitError(Exception):
    """Simulates an OpenAI-style RateLimitError."""

    def __init__(self, message: str = "Rate limit exceeded", status_code: int = 429):
        super().__init__(message)
        self.status_code = status_code


class FakeAPIStatusError(Exception):
    """Simulates an OpenAI-style APIStatusError with configurable status_code."""

    def __init__(self, status_code: int):
        super().__init__(f"Server error {status_code}")
        self.status_code = status_code


class FakeTimeoutError(Exception):
    """Simulates an httpx.TimeoutException (not a builtin)."""

    pass


# ---------------------------------------------------------------------------
# retry_async – transient errors are retried
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_429_retried_three_times_then_succeeds() -> None:
    """A 429 on the first two attempts should succeed on the third."""
    call_count = 0

    async def flaky_generate(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise FakeRateLimitError()
        return "ok"

    result = await retry_async(flaky_generate, max_retries=3, base_delay=0.01)
    assert result == "ok"
    assert call_count == 3


@pytest.mark.asyncio
async def test_5xx_retried_then_succeeds() -> None:
    """A 502 on the first attempt should succeed on the second."""
    call_count = 0

    async def flaky_generate(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise FakeAPIStatusError(status_code=502)
        return "ok"

    result = await retry_async(flaky_generate, max_retries=3, base_delay=0.01)
    assert result == "ok"
    assert call_count == 2


@pytest.mark.asyncio
async def test_non_retryable_error_raises_immediately() -> None:
    """A ValueError should not be retried."""

    async def bad_generate(*args, **kwargs):
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        await retry_async(bad_generate, max_retries=3, base_delay=0.01)


@pytest.mark.asyncio
async def test_exhausted_retries_raises_last_error() -> None:
    """After max_retries attempts, the last transient error should be raised."""

    async def always_429(*args, **kwargs):
        raise FakeRateLimitError()

    with pytest.raises(FakeRateLimitError):
        await retry_async(always_429, max_retries=3, base_delay=0.01)


# ---------------------------------------------------------------------------
# _is_retryable
# ---------------------------------------------------------------------------


def test_is_retryable_rate_limit() -> None:
    assert _is_retryable(FakeRateLimitError(), set()) is True


def test_is_retryable_5xx() -> None:
    for code in (500, 502, 503, 504):
        assert _is_retryable(FakeAPIStatusError(status_code=code), set()) is True


def test_is_retryable_4xx_not_retryable() -> None:
    assert _is_retryable(FakeAPIStatusError(status_code=400), set()) is False


def test_is_retryable_connection_error() -> None:
    assert _is_retryable(ConnectionError("refused"), set()) is True


def test_is_retryable_custom_type_in_extra() -> None:
    assert _is_retryable(ValueError("oops"), {ValueError}) is True


def test_is_retryable_value_error_default() -> None:
    """ValueError is NOT retryable by default (not in the transient list)."""
    assert _is_retryable(ValueError("oops"), set()) is False


def test_is_retryable_timeout_string() -> None:
    """A generic exception whose message contains 'timeout' is retryable."""
    assert _is_retryable(RuntimeError("connection timeout"), set()) is True


# ---------------------------------------------------------------------------
# with_timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_timeout_after_30s() -> None:
    """A coroutine that sleeps longer than the timeout should be cancelled."""

    async def slow_generate(*args, **kwargs):
        await asyncio.sleep(60)
        return "should not reach"

    with pytest.raises(asyncio.TimeoutError):
        await with_timeout(slow_generate(), seconds=1)


@pytest.mark.asyncio
async def test_with_timeout_completes_within_limit() -> None:
    """A fast coroutine should return normally."""

    async def fast_generate(*args, **kwargs):
        await asyncio.sleep(0.01)
        return "done"

    result = await with_timeout(fast_generate(), seconds=5)
    assert result == "done"
