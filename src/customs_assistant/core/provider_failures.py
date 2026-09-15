"""Content-free classification of external provider exceptions."""

from typing import Literal

from pydantic import BaseModel, Field


class ProviderFailureMetadata(BaseModel):
    """Safe provider identity and HTTP failure metadata, without response text."""

    provider: Literal["google", "openai", "anthropic", "mistral", "http"]
    http_status: int = Field(ge=400, le=599)
    category: Literal["rate_limited", "spending_cap_exceeded", "authentication_failed", "provider_unavailable", "request_rejected"]
    retryable: bool


def provider_failure_metadata(error: Exception) -> ProviderFailureMetadata | None:
    """Extract only allowlisted status metadata from known provider exceptions."""
    module = type(error).__module__
    provider = next((name for prefix, name in (
        ("google.genai", "google"), ("openai", "openai"), ("anthropic", "anthropic"),
        ("mistralai", "mistral"), ("httpx", "http"),
    ) if module == prefix or module.startswith(prefix + ".")), None)
    if provider is None:
        return None
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    if not isinstance(status, int) or not 400 <= status <= 599:
        return None
    # Inspect a specific billing signal, but never retain the response payload.
    if status == 429 and "has exceeded its monthly spending cap" in str(error).casefold():
        return ProviderFailureMetadata(provider=provider, http_status=status,
                                       category="spending_cap_exceeded", retryable=False)
    category = "rate_limited" if status == 429 else (
        "authentication_failed" if status in {401, 403} else (
            "provider_unavailable" if status >= 500 else "request_rejected"
        )
    )
    return ProviderFailureMetadata(provider=provider, http_status=status, category=category,
                                   retryable=status == 429 or status >= 500)
