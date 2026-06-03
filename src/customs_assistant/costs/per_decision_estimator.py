"""Per-decision cost estimation and safe cache keys."""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar, Token
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, TypeAlias

from pydantic import BaseModel, Field

from customs_assistant.observability import record_metric_count, record_metric_tag

if TYPE_CHECKING:
    from customs_assistant.core.config import ModelConfig

CacheValue: TypeAlias = object

CLASSIFICATION_CACHE_TTL = timedelta(days=7)
RETRIEVAL_CACHE_TTL = timedelta(days=7)


class DecisionCostDomain(StrEnum):
    """Decision domains with cost models."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TRIAGE = "triage"
    OCR_ITEM_EXTRACTION = "ocr_item_extraction"
    ECJ_SEARCH = "ecj_search"


class TokenUsageEstimate(BaseModel):
    """Token usage estimate for one decision.

    Args:
        input_tokens: Prompt/input token estimate.
        output_tokens: Completion/output token estimate.
    """

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)

    @property
    def total_tokens(self) -> int:
        """Return total tokens.

        Returns:
            Input and output tokens combined.
        """

        return self.input_tokens + self.output_tokens


class ModelCostRate(BaseModel):
    """Model price in USD per one million tokens.

    Args:
        provider: LLM provider name.
        model_id: Model identifier or glob-like family key.
        input_usd_per_1m: Input-token price.
        output_usd_per_1m: Output-token price.
    """

    provider: str
    model_id: str
    input_usd_per_1m: float = Field(ge=0)
    output_usd_per_1m: float = Field(ge=0)


class DecisionCostEstimate(BaseModel):
    """Cost estimate for one decision.

    Args:
        domain: Decision domain.
        provider: Provider name.
        model_id: Model identifier.
        usage: Estimated token usage.
        rate: Applied cost rate.
        estimated_cost_usd: Estimated USD cost.
    """

    domain: DecisionCostDomain
    provider: str
    model_id: str
    usage: TokenUsageEstimate
    rate: ModelCostRate
    estimated_cost_usd: float = Field(ge=0)


class ActualUsageRecord(BaseModel):
    """Actual usage returned by an LLM provider.

    Args:
        decision_id: Decision identifier if known.
        domain: Decision domain if known.
        session_id: Chat session identifier when safe.
        bundle_id: Batch bundle/declaration identifier when safe.
        provider: Provider name.
        model_id: Model identifier.
        input_tokens: Actual input tokens.
        output_tokens: Actual output tokens.
        total_tokens: Actual total tokens.
        recorded_at: UTC timestamp.
    """

    decision_id: str | None = None
    domain: DecisionCostDomain | None = None
    session_id: str | None = None
    bundle_id: str | None = None
    provider: str
    model_id: str
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ClassificationCacheKey(BaseModel):
    """Hash-only classification cache key.

    Args:
        input_hash: Hash of all decision-changing item fields.
        taric_version: TARIC version that makes the result valid.
        language: UI language used for user-facing result text.
    """

    input_hash: str
    taric_version: str
    language: str = "en"

    @property
    def cache_key(self) -> str:
        """Return concrete cache key.

        Returns:
            Namespaced key string.
        """

        return f"classification:{self.taric_version}:{self.language}:{self.input_hash}"


class RetrievalCacheKey(BaseModel):
    """Hash-only BTI/ECJ retrieval cache key.

    Args:
        retrieval_type: Retrieval family, either ``bti`` or ``ecj``.
        code: TARIC/CN code used for lookup.
        description_hash: Hash of the description text.
        importer_hash: Hash of importer EORI when retrieval is importer-sensitive.
        taric_version: TARIC version used for version-sensitive retrieval.
        language: UI language used for user-facing summaries/ranking.
    """

    retrieval_type: str
    code: str
    description_hash: str
    importer_hash: str | None = None
    taric_version: str
    language: str = "en"

    @property
    def cache_key(self) -> str:
        """Return concrete cache key.

        Returns:
            Namespaced key string.
        """

        importer_segment = self.importer_hash or "anonymous"
        return (
            f"{self.retrieval_type}:{self.taric_version}:{self.language}:"
            f"{self.code}:{self.description_hash}:{importer_segment}"
        )


class ActualUsageContext(BaseModel):
    """Decision context attached to actual LLM token usage.

    Args:
        decision_id: Decision identifier when known.
        domain: Decision domain when known.
        session_id: Chat session identifier when safe.
        bundle_id: Batch bundle/declaration identifier when safe.
    """

    decision_id: str | None = None
    domain: DecisionCostDomain | None = None
    session_id: str | None = None
    bundle_id: str | None = None


_usage_context: ContextVar[ActualUsageContext | None] = ContextVar(
    "customs_actual_usage_context",
    default=None,
)


class CacheEntry(BaseModel):
    """One in-memory cache entry.

    Args:
        value: Cached value. Callers decide the concrete typed object.
        created_at: UTC creation time.
        expires_at: UTC expiry time.
    """

    value: CacheValue
    created_at: datetime
    expires_at: datetime

    def is_expired(self, now: datetime | None = None) -> bool:
        """Return whether the entry has expired.

        Args:
            now: Optional UTC timestamp for deterministic tests.

        Returns:
            True when the entry is expired.
        """

        return (now or datetime.now(UTC)) >= self.expires_at


class PerDecisionCostEstimator:
    """Estimate LLM and retrieval cost by domain/provider/model."""

    def __init__(self, rates: list[ModelCostRate] | None = None) -> None:
        """Initialize the estimator.

        Args:
            rates: Optional model cost rates.
        """

        self._rates = rates or _default_rates()

    def estimate(
        self,
        domain: DecisionCostDomain | str,
        model_config: ModelConfig,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> DecisionCostEstimate:
        """Estimate one decision cost.

        Args:
            domain: Decision domain.
            model_config: Provider and model configuration.
            input_tokens: Optional input token override.
            output_tokens: Optional output token override.

        Returns:
            Cost estimate using configured or default domain token estimates.
        """

        resolved_domain = DecisionCostDomain(domain)
        default_usage = _default_usage(resolved_domain)
        usage = TokenUsageEstimate(
            input_tokens=input_tokens if input_tokens is not None else default_usage.input_tokens,
            output_tokens=output_tokens if output_tokens is not None else default_usage.output_tokens,
        )
        provider = model_config.provider.value
        rate = self.rate_for(provider, model_config.model)
        input_cost = (usage.input_tokens / 1_000_000) * rate.input_usd_per_1m
        output_cost = (usage.output_tokens / 1_000_000) * rate.output_usd_per_1m
        return DecisionCostEstimate(
            domain=resolved_domain,
            provider=provider,
            model_id=model_config.model,
            usage=usage,
            rate=rate,
            estimated_cost_usd=round(input_cost + output_cost, 8),
        )

    def rate_for(self, provider: str, model_id: str) -> ModelCostRate:
        """Return the closest configured model rate.

        Args:
            provider: Provider name.
            model_id: Model identifier.

        Returns:
            Matching rate or a zero-cost fallback.
        """

        provider_key = provider.lower()
        model_key = model_id.lower()
        for rate in self._rates:
            if rate.provider == provider_key and rate.model_id == model_key:
                return rate
        for rate in self._rates:
            if rate.provider == provider_key and rate.model_id in model_key:
                return rate
        return ModelCostRate(
            provider=provider_key,
            model_id=model_id,
            input_usd_per_1m=0.0,
            output_usd_per_1m=0.0,
        )


class UsageRecorder:
    """In-memory actual token usage recorder."""

    def __init__(self) -> None:
        """Initialize an empty recorder."""

        self._records: list[ActualUsageRecord] = []

    def record(self, record: ActualUsageRecord) -> ActualUsageRecord:
        """Record actual usage and emit count metrics.

        Args:
            record: Actual usage record.

        Returns:
            The recorded usage.
        """

        self._records.append(record)
        record_metric_count("cost.actual.input_tokens", record.input_tokens)
        record_metric_count("cost.actual.output_tokens", record.output_tokens)
        record_metric_count("cost.actual.total_tokens", record.total_tokens)
        record_metric_tag("cost.actual.provider", record.provider)
        if record.domain is not None:
            record_metric_tag("cost.actual.domain", record.domain.value)
        return record

    def records(self) -> tuple[ActualUsageRecord, ...]:
        """Return recorded usage.

        Returns:
            Immutable snapshot of records.
        """

        return tuple(self._records)

    def reset(self) -> None:
        """Clear recorded usage.

        Returns:
            None.
        """

        self._records.clear()


class DecisionCache:
    """Safe in-memory cache for repeat classification and retrieval decisions."""

    def __init__(self) -> None:
        """Initialize empty caches."""

        self._classification: dict[str, CacheEntry] = {}
        self._retrieval: dict[str, CacheEntry] = {}

    def get_classification(
        self,
        key: ClassificationCacheKey,
        *,
        now: datetime | None = None,
    ) -> CacheValue | None:
        """Return a cached classification result when valid.

        Args:
            key: Hash-only classification key.
            now: Optional UTC timestamp for tests.

        Returns:
            Cached value or None.
        """

        return self._get(
            self._classification,
            key.cache_key,
            hit_metric="classification.cache.hit",
            miss_metric="classification.cache.miss",
            now=now,
        )

    def set_classification(
        self,
        key: ClassificationCacheKey,
        value: CacheValue,
        *,
        now: datetime | None = None,
    ) -> None:
        """Store a classification result for seven days.

        Args:
            key: Hash-only classification key.
            value: Typed classification result.
            now: Optional UTC timestamp for tests.

        Returns:
            None.
        """

        self._set(self._classification, key.cache_key, value, CLASSIFICATION_CACHE_TTL, now=now)

    def get_retrieval(
        self,
        key: RetrievalCacheKey,
        *,
        now: datetime | None = None,
    ) -> CacheValue | None:
        """Return cached BTI/ECJ retrieval output when valid.

        Args:
            key: Hash-only retrieval key.
            now: Optional UTC timestamp for tests.

        Returns:
            Cached value or None.
        """

        return self._get(
            self._retrieval,
            key.cache_key,
            hit_metric=f"{key.retrieval_type}.cache.hit",
            miss_metric=f"{key.retrieval_type}.cache.miss",
            now=now,
        )

    def set_retrieval(
        self,
        key: RetrievalCacheKey,
        value: CacheValue,
        *,
        now: datetime | None = None,
    ) -> None:
        """Store BTI/ECJ retrieval output.

        Args:
            key: Hash-only retrieval key.
            value: Typed retrieval output.
            now: Optional UTC timestamp for tests.

        Returns:
            None.
        """

        self._set(self._retrieval, key.cache_key, value, RETRIEVAL_CACHE_TTL, now=now)

    def should_cache_ocr(self) -> bool:
        """Return whether raw OCR should be cached.

        Returns:
            Always false until an explicit PII policy is introduced.
        """

        return False

    def clear(self) -> None:
        """Clear all cache entries.

        Returns:
            None.
        """

        self._classification.clear()
        self._retrieval.clear()

    def _get(
        self,
        store: dict[str, CacheEntry],
        key: str,
        *,
        hit_metric: str,
        miss_metric: str,
        now: datetime | None,
    ) -> CacheValue | None:
        entry = store.get(key)
        if entry is None:
            record_metric_count(miss_metric, 1)
            return None
        if entry.is_expired(now):
            store.pop(key, None)
            record_metric_count(miss_metric, 1)
            return None
        record_metric_count(hit_metric, 1)
        return entry.value

    def _set(
        self,
        store: dict[str, CacheEntry],
        key: str,
        value: CacheValue,
        ttl: timedelta,
        *,
        now: datetime | None,
    ) -> None:
        created_at = now or datetime.now(UTC)
        store[key] = CacheEntry(
            value=value,
            created_at=created_at,
            expires_at=created_at + ttl,
        )


def classification_cache_key(
    *,
    description: str,
    material: str | None,
    intended_use: str | None,
    chapter_hint: str | None,
    taric_version: str,
    country_of_origin: str | None = None,
    additional_context: str | None = None,
    image_fingerprint: str | None = None,
    importer_eori: str | None = None,
    language: str | None = None,
) -> ClassificationCacheKey:
    """Build a hash-only classification cache key.

    Args:
        description: Product description. Only its hash is stored.
        material: Product material. Only its hash is stored.
        intended_use: Intended use. Only its hash is stored.
        chapter_hint: Chapter hint. Only its hash is stored.
        taric_version: TARIC content version.
        country_of_origin: Origin country used for warnings/enrichment.
        additional_context: Supporting document context. Only its hash is stored.
        image_fingerprint: Product image fingerprint, never image bytes.
        importer_eori: Importer EORI. Only its hash is stored.
        language: UI language for localized result text.

    Returns:
        Hash-only cache key.
    """

    payload = {
        "description": _normalize_text(description),
        "material": _normalize_text(material or ""),
        "intended_use": _normalize_text(intended_use or ""),
        "chapter_hint": _normalize_text(chapter_hint or ""),
        "country_of_origin": _normalize_text(country_of_origin or ""),
        "additional_context": _normalize_text(additional_context or ""),
        "image_fingerprint": image_fingerprint or "",
        "importer_eori_hash": _hash_text(importer_eori) if importer_eori else "",
        "language": _normalize_text(language or "en"),
    }
    return ClassificationCacheKey(
        input_hash=_hash_payload(payload),
        taric_version=taric_version,
        language=_normalize_text(language or "en") or "en",
    )


def retrieval_cache_key(
    *,
    retrieval_type: str,
    code: str,
    description: str,
    taric_version: str,
    importer_eori: str | None = None,
    language: str | None = None,
) -> RetrievalCacheKey:
    """Build a hash-only BTI/ECJ retrieval cache key.

    Args:
        retrieval_type: Retrieval family, usually ``bti`` or ``ecj``.
        code: TARIC/CN code.
        description: Product description. Only its hash is stored.
        taric_version: TARIC content version.
        importer_eori: Optional importer EORI for importer-sensitive BTI lookups.
        language: UI language for localized summaries/ranking.

    Returns:
        Hash-only retrieval cache key.
    """

    safe_type = retrieval_type.strip().lower()
    if safe_type not in {"bti", "ecj"}:
        raise ValueError("retrieval_type must be 'bti' or 'ecj'")
    return RetrievalCacheKey(
        retrieval_type=safe_type,
        code="".join(character for character in code if character.isalnum()),
        description_hash=_hash_payload({"description": _normalize_text(description)}),
        importer_hash=_hash_text(importer_eori) if importer_eori else None,
        taric_version=taric_version,
        language=_normalize_text(language or "en") or "en",
    )


def record_actual_usage(
    *,
    provider: str,
    model_id: str,
    input_tokens: int | None,
    output_tokens: int | None,
    total_tokens: int | None = None,
    decision_id: str | None = None,
    domain: DecisionCostDomain | str | None = None,
    session_id: str | None = None,
    bundle_id: str | None = None,
) -> ActualUsageRecord:
    """Record actual provider usage when token counts are available.

    Args:
        provider: Provider name.
        model_id: Model identifier.
        input_tokens: Actual input tokens.
        output_tokens: Actual output tokens.
        total_tokens: Actual total tokens when provided.
        decision_id: Decision identifier if known.
        domain: Decision domain if known.
        session_id: Chat session identifier when safe.
        bundle_id: Batch bundle/declaration identifier when safe.

    Returns:
        Recorded usage model.
    """

    resolved_input = input_tokens or 0
    resolved_output = output_tokens or 0
    resolved_total = total_tokens if total_tokens is not None else resolved_input + resolved_output
    context = _usage_context.get()
    resolved_domain = DecisionCostDomain(domain) if domain is not None else context.domain if context else None
    return usage_recorder.record(
        ActualUsageRecord(
            decision_id=decision_id or (context.decision_id if context else None),
            domain=resolved_domain,
            session_id=session_id or (context.session_id if context else None),
            bundle_id=bundle_id or (context.bundle_id if context else None),
            provider=provider,
            model_id=model_id,
            input_tokens=resolved_input,
            output_tokens=resolved_output,
            total_tokens=resolved_total,
        )
    )


def set_actual_usage_context(context: ActualUsageContext | None) -> Token[ActualUsageContext | None]:
    """Set the current actual-usage context.

    Args:
        context: Usage context or None.

    Returns:
        Context token for ``reset_actual_usage_context``.
    """

    return _usage_context.set(context)


def reset_actual_usage_context(token: Token[ActualUsageContext | None]) -> None:
    """Reset the actual-usage context.

    Args:
        token: Token returned by ``set_actual_usage_context``.

    Returns:
        None.
    """

    _usage_context.reset(token)


def _default_usage(domain: DecisionCostDomain) -> TokenUsageEstimate:
    defaults: dict[DecisionCostDomain, TokenUsageEstimate] = {
        DecisionCostDomain.CLASSIFICATION: TokenUsageEstimate(input_tokens=8_000, output_tokens=1_500),
        DecisionCostDomain.ORIGIN: TokenUsageEstimate(input_tokens=6_000, output_tokens=1_500),
        DecisionCostDomain.VALUATION: TokenUsageEstimate(input_tokens=7_500, output_tokens=1_200),
        DecisionCostDomain.TRIAGE: TokenUsageEstimate(input_tokens=2_500, output_tokens=500),
        DecisionCostDomain.OCR_ITEM_EXTRACTION: TokenUsageEstimate(input_tokens=10_000, output_tokens=2_000),
        DecisionCostDomain.ECJ_SEARCH: TokenUsageEstimate(input_tokens=4_000, output_tokens=1_000),
    }
    return defaults[domain]


def _default_rates() -> list[ModelCostRate]:
    return [
        ModelCostRate(provider="openai", model_id="gpt-5-mini", input_usd_per_1m=0.25, output_usd_per_1m=2.0),
        ModelCostRate(provider="openai", model_id="gpt-4.1", input_usd_per_1m=2.0, output_usd_per_1m=8.0),
        ModelCostRate(provider="anthropic", model_id="claude", input_usd_per_1m=3.0, output_usd_per_1m=15.0),
        ModelCostRate(provider="google", model_id="gemini", input_usd_per_1m=0.35, output_usd_per_1m=1.05),
        ModelCostRate(provider="deepseek", model_id="deepseek", input_usd_per_1m=0.14, output_usd_per_1m=0.28),
        ModelCostRate(provider="mock", model_id="mock", input_usd_per_1m=0.0, output_usd_per_1m=0.0),
        ModelCostRate(provider="ollama", model_id="ollama", input_usd_per_1m=0.0, output_usd_per_1m=0.0),
    ]


def _normalize_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _hash_text(value: str | None) -> str:
    return hashlib.sha256(_normalize_text(value or "").encode("utf-8")).hexdigest()[:24]


def _hash_payload(payload: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:24]


default_cost_estimator = PerDecisionCostEstimator()
usage_recorder = UsageRecorder()
decision_cache = DecisionCache()
