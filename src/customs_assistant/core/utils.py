import asyncio
import hashlib
import logging
from collections.abc import Callable, Collection, Coroutine
from typing import Any, TypeVar

from customs_assistant.core.log_safety import log_safe_event

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_RETRYABLE_EXCEPTIONS: tuple[type[Exception], ...] = ()

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


async def retry_async(
    coro_func: Callable[..., Coroutine[Any, Any, T]],
    *args: Any,
    max_retries: int = 3,
    base_delay: float = 1.0,
    retryable_exceptions: Collection[type[Exception]] = (),
    **kwargs: Any,
) -> T:
    """Retry an async function with exponential backoff.

    Args:
        coro_func: Async callable to invoke.
        *args: Positional arguments forwarded to *coro_func*.
        max_retries: Maximum number of attempts (including the first).
        base_delay: Starting backoff delay in seconds (doubles each retry).
        retryable_exceptions: Additional exception types that should trigger a
            retry.  The function also retries on built-in transient signals
            (429 / 5xx HTTP status codes, ``httpx.TimeoutException``, etc.).
        **kwargs: Keyword arguments forwarded to *coro_func*.

    Returns:
        The return value of *coro_func* on the first successful attempt.

    Raises:
        The last exception encountered after all retries are exhausted.
    """
    retryable_set = set(retryable_exceptions)
    last_exception: Exception | None = None

    for attempt in range(max_retries):
        try:
            return await coro_func(*args, **kwargs)
        except Exception as e:
            last_exception = e

            if _is_retryable(e, retryable_set) and attempt < max_retries - 1:
                delay = base_delay * (2**attempt)
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "core.retry_transient_error",
                    error=e,
                    metrics={
                        "attempt": attempt + 1,
                        "max_retries": max_retries,
                        "delay_seconds": delay,
                    },
                )
                await asyncio.sleep(delay)
            else:
                raise

    raise last_exception


def _is_retryable(
    exc: Exception,
    extra_types: set[type[Exception]],
) -> bool:
    """Determine whether an exception represents a transient failure.

    Checks for:
    - ``httpx.TimeoutException``
    - OpenAI ``RateLimitError`` and ``APIStatusError`` (429 / 5xx)
    - Anthropic ``RateLimitError`` and ``APIStatusError``
    - Google ``genai_errors`` where applicable
    - ``ConnectionError`` / ``OSError`` subclasses
    - Any type explicitly passed in *extra_types*
    """
    exc_type = type(exc)

    if _is_non_retryable_provider_limit(exc):
        return False

    if exc_type in extra_types or issubclass(exc_type, tuple(extra_types)):
        return True

    if issubclass(exc_type, (ConnectionError, OSError)):
        return True

    # Generic check: any exception with a status_code in the retryable range
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status in RETRYABLE_STATUS_CODES:
        return True

    exc_name = exc_type.__module__ + "." + exc_type.__qualname__

    # httpx TimeoutException
    if "httpx" in exc_name and "timeout" in exc_name.lower():
        return True

    # OpenAI errors
    if "openai" in exc_name:
        status = getattr(exc, "status_code", None)
        if "RateLimitError" in exc_name:
            return True
        if "APIStatusError" in exc_name and status in RETRYABLE_STATUS_CODES:
            return True

    # Anthropic errors
    if "anthropic" in exc_name:
        status = getattr(exc, "status_code", None)
        if "RateLimitError" in exc_name:
            return True
        if "APIStatusError" in exc_name and status in RETRYABLE_STATUS_CODES:
            return True

    # Fallback: inspect error message for known transient keywords
    error_str = str(exc).lower()
    return any(
        kw in error_str
        for kw in (
            "rate limit",
            "timeout",
            "429",
            "503",
            "502",
            "500",
            "temporarily",
            "overloaded",
            "capacity",
            "service unavailable",
        )
    )


def _is_non_retryable_provider_limit(exc: Exception) -> bool:
    """Return True for provider limit failures that retries cannot fix.

    Args:
        exc: Provider exception raised during an LLM call.

    Returns:
        True when the error clearly indicates billing or prepaid-credit
        exhaustion rather than a transient rate limit.
    """

    error_str = str(exc).lower()
    return any(
        marker in error_str
        for marker in (
            "prepayment credits are depleted",
            "has exceeded its monthly spending cap",
            "billing",
            "insufficient_quota",
            "quota_exceeded",
            "payment required",
        )
    )


async def with_timeout(coro: Coroutine[Any, Any, T], seconds: int) -> T:
    """Wrap a coroutine with an overall timeout.

    Args:
        coro: The awaitable to wrap.
        seconds: Maximum wall-clock time in seconds.

    Returns:
        The return value of *coro*.

    Raises:
        ``asyncio.TimeoutError`` if *coro* doesn't complete in time.
    """
    return await asyncio.wait_for(coro, timeout=seconds)


def compute_prompt_sha(prompt_text: str) -> str:
    """Compute a short SHA-256 fingerprint of a prompt string.

    Args:
        prompt_text: The full system prompt text.

    Returns:
        The first 12 hex characters of the SHA-256 digest.
    """
    return hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:12]
