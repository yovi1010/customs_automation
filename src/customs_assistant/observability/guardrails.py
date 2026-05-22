"""Workflow cost, latency, cache, and fallback guardrails."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field, computed_field

from customs_assistant.core.config import LLMProvider, ModelConfig


class GuardrailWorkflow(StrEnum):
    """Workflow families that expose guardrail estimates."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    BATCH = "batch"
    DECLARATION = "declaration"
    CONTENT = "content"


class GuardrailSeverity(StrEnum):
    """Severity for guardrail warnings."""

    INFO = "info"
    WARNING = "warning"
    BLOCKED = "blocked"


class GuardrailCategory(StrEnum):
    """Guardrail warning categories."""

    COST = "cost"
    LATENCY = "latency"
    CACHE = "cache"
    FALLBACK = "fallback"
    RATE_LIMIT = "rate_limit"
    LIVE_LOOKUP = "live_lookup"


class LatencyStatus(StrEnum):
    """Latency budget status."""

    OK = "ok"
    SLOW = "slow"
    OVER_BUDGET = "over_budget"


class ModelTokenUsage(BaseModel):
    """Token estimate for one model-backed workflow step.

    Args:
        input_tokens: Estimated prompt/input tokens.
        output_tokens: Estimated completion/output tokens.
        model_id: Model identifier used for the estimate.
        provider: Provider label used for the estimate.
    """

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    model_id: str | None = None
    provider: str | None = None

    @computed_field
    @property
    def total_tokens(self) -> int:
        """Return the estimated total token count.

        Returns:
            Sum of input and output tokens.
        """

        return self.input_tokens + self.output_tokens


class ModelCostRate(BaseModel):
    """Configurable model cost rate in USD per one million tokens.

    Args:
        input_usd_per_1m: Input-token price estimate.
        output_usd_per_1m: Output-token price estimate.
        source: Human-readable source for the estimate.
    """

    input_usd_per_1m: float = Field(default=0.0, ge=0)
    output_usd_per_1m: float = Field(default=0.0, ge=0)
    source: str = "configured_estimate"


class WorkflowCostEstimate(BaseModel):
    """Estimated cost for one workflow step.

    Args:
        workflow: Workflow family.
        usage: Token usage estimate.
        rate: Cost rate used for the estimate.
        estimated_cost_usd: Estimated cost in USD.
    """

    workflow: GuardrailWorkflow
    usage: ModelTokenUsage
    rate: ModelCostRate
    estimated_cost_usd: float = Field(ge=0)


class LatencyBudget(BaseModel):
    """Latency target and warning thresholds.

    Args:
        target_ms: Desired latency in milliseconds.
        warning_ms: Threshold where the workflow is slow but not over budget.
    """

    target_ms: float = Field(ge=0)
    warning_ms: float = Field(ge=0)


class LatencyAssessment(BaseModel):
    """Latency assessment against a budget.

    Args:
        latency_ms: Observed or estimated latency.
        budget: Budget thresholds.
        status: Budget status.
    """

    latency_ms: float = Field(ge=0)
    budget: LatencyBudget
    status: LatencyStatus


class CacheReuseSnapshot(BaseModel):
    """Cache and local fallback status for one workflow.

    Args:
        cache_hits: Count of cache hits.
        cache_misses: Count of cache misses.
        local_fallback_available: Whether local retrieval/fallback can serve the workflow.
        local_fallback_used: Whether local fallback was used.
    """

    cache_hits: int = Field(default=0, ge=0)
    cache_misses: int = Field(default=0, ge=0)
    local_fallback_available: bool = False
    local_fallback_used: bool = False

    @computed_field
    @property
    def cache_hit_rate(self) -> float | None:
        """Return cache hit rate when cache activity exists.

        Returns:
            Cache hit rate between 0 and 1, or None when no cache activity exists.
        """

        total = self.cache_hits + self.cache_misses
        if total == 0:
            return None
        return round(self.cache_hits / total, 4)


class BatchRateLimitSnapshot(BaseModel):
    """Batch throughput and rate-limit visibility.

    Args:
        total_items: Total batch items.
        processed_items: Items processed so far.
        requests_per_minute: Configured request budget.
        requests_per_item: Expected requests per item.
    """

    total_items: int = Field(default=0, ge=0)
    processed_items: int = Field(default=0, ge=0)
    requests_per_minute: int = Field(default=30, ge=1)
    requests_per_item: float = Field(default=1.0, ge=0.0)

    @computed_field
    @property
    def remaining_items(self) -> int:
        """Return remaining batch items.

        Returns:
            Non-negative remaining item count.
        """

        return max(0, self.total_items - self.processed_items)

    @computed_field
    @property
    def estimated_remaining_seconds(self) -> float:
        """Estimate minimum remaining seconds under the request budget.

        Returns:
            Estimated seconds remaining from rate-limit budget alone.
        """

        if self.remaining_items == 0 or self.requests_per_item == 0:
            return 0.0
        remaining_requests = self.remaining_items * self.requests_per_item
        return round((remaining_requests / self.requests_per_minute) * 60.0, 3)


class GuardrailWarning(BaseModel):
    """Reviewer/operator-facing guardrail warning.

    Args:
        category: Warning category.
        severity: Warning severity.
        message: Human-readable warning message.
    """

    category: GuardrailCategory
    severity: GuardrailSeverity
    message: str = Field(min_length=1)


class WorkflowGuardrailSnapshot(BaseModel):
    """Aggregated workflow guardrail snapshot.

    Args:
        workflow: Workflow family.
        model_provider: Provider configured for the workflow.
        model_id: Model configured for the workflow.
        live_lookup_enabled: Whether live LLM/web lookups are enabled.
        cost_estimate: Optional model cost estimate.
        latency: Optional latency assessment.
        cache: Optional cache reuse snapshot.
        batch_rate_limit: Optional batch rate-limit snapshot.
        warnings: Guardrail warnings.
    """

    workflow: GuardrailWorkflow
    model_provider: str | None = None
    model_id: str | None = None
    live_lookup_enabled: bool = True
    cost_estimate: WorkflowCostEstimate | None = None
    latency: LatencyAssessment | None = None
    cache: CacheReuseSnapshot | None = None
    batch_rate_limit: BatchRateLimitSnapshot | None = None
    warnings: list[GuardrailWarning] = Field(default_factory=list)


DEFAULT_LATENCY_BUDGETS: dict[GuardrailWorkflow, LatencyBudget] = {
    GuardrailWorkflow.CLASSIFICATION: LatencyBudget(target_ms=10_000, warning_ms=20_000),
    GuardrailWorkflow.ORIGIN: LatencyBudget(target_ms=12_000, warning_ms=25_000),
    GuardrailWorkflow.VALUATION: LatencyBudget(target_ms=8_000, warning_ms=18_000),
    GuardrailWorkflow.BATCH: LatencyBudget(target_ms=60_000, warning_ms=180_000),
    GuardrailWorkflow.DECLARATION: LatencyBudget(target_ms=20_000, warning_ms=45_000),
    GuardrailWorkflow.CONTENT: LatencyBudget(target_ms=120_000, warning_ms=300_000),
}

DEFAULT_MODEL_COST_RATES: dict[str, ModelCostRate] = {
    "free_or_mock": ModelCostRate(input_usd_per_1m=0.0, output_usd_per_1m=0.0, source="local_or_mock"),
    "default_llm": ModelCostRate(input_usd_per_1m=1.0, output_usd_per_1m=4.0, source="conservative_default"),
}


def estimate_workflow_cost(
    workflow: GuardrailWorkflow | str,
    usage: ModelTokenUsage,
    *,
    rate: ModelCostRate | None = None,
) -> WorkflowCostEstimate:
    """Estimate model cost for one workflow step.

    Args:
        workflow: Workflow family.
        usage: Estimated token usage.
        rate: Optional explicit model cost rate.

    Returns:
        Cost estimate in USD.
    """

    resolved_workflow = GuardrailWorkflow(workflow)
    resolved_rate = rate or _default_rate_for_provider(usage.provider)
    input_cost = (usage.input_tokens / 1_000_000) * resolved_rate.input_usd_per_1m
    output_cost = (usage.output_tokens / 1_000_000) * resolved_rate.output_usd_per_1m
    return WorkflowCostEstimate(
        workflow=resolved_workflow,
        usage=usage,
        rate=resolved_rate,
        estimated_cost_usd=round(input_cost + output_cost, 8),
    )


def assess_latency(
    workflow: GuardrailWorkflow | str,
    latency_ms: float,
    *,
    budget: LatencyBudget | None = None,
) -> LatencyAssessment:
    """Assess workflow latency against a budget.

    Args:
        workflow: Workflow family.
        latency_ms: Observed or estimated latency.
        budget: Optional explicit latency budget.

    Returns:
        Latency assessment.
    """

    resolved_workflow = GuardrailWorkflow(workflow)
    resolved_budget = budget or DEFAULT_LATENCY_BUDGETS[resolved_workflow]
    if latency_ms > resolved_budget.warning_ms:
        status = LatencyStatus.OVER_BUDGET
    elif latency_ms > resolved_budget.target_ms:
        status = LatencyStatus.SLOW
    else:
        status = LatencyStatus.OK
    return LatencyAssessment(
        latency_ms=latency_ms,
        budget=resolved_budget,
        status=status,
    )


def build_workflow_guardrail_snapshot(
    workflow: GuardrailWorkflow | str,
    *,
    model_config: ModelConfig | None = None,
    token_usage: ModelTokenUsage | None = None,
    cost_rate: ModelCostRate | None = None,
    latency_ms: float | None = None,
    latency_budget: LatencyBudget | None = None,
    cache: CacheReuseSnapshot | None = None,
    batch_rate_limit: BatchRateLimitSnapshot | None = None,
    live_lookup_enabled: bool | None = None,
) -> WorkflowGuardrailSnapshot:
    """Build a guardrail snapshot for workflow monitoring.

    Args:
        workflow: Workflow family.
        model_config: Optional model configuration.
        token_usage: Optional token estimate.
        cost_rate: Optional cost rate override.
        latency_ms: Optional observed/estimated latency.
        latency_budget: Optional latency budget override.
        cache: Optional cache reuse status.
        batch_rate_limit: Optional batch rate-limit status.
        live_lookup_enabled: Optional explicit live lookup flag.

    Returns:
        Guardrail snapshot with warnings.
    """

    resolved_workflow = GuardrailWorkflow(workflow)
    provider = model_config.provider.value if model_config else token_usage.provider if token_usage else None
    model_id = model_config.model if model_config else token_usage.model_id if token_usage else None
    live_enabled = _resolve_live_lookup_enabled(model_config, live_lookup_enabled)
    usage = _usage_with_model(token_usage, model_config)
    cost_estimate = estimate_workflow_cost(resolved_workflow, usage, rate=cost_rate) if usage else None
    latency = assess_latency(resolved_workflow, latency_ms, budget=latency_budget) if latency_ms is not None else None
    warnings = _warnings(
        live_lookup_enabled=live_enabled,
        cost_estimate=cost_estimate,
        latency=latency,
        cache=cache,
        batch_rate_limit=batch_rate_limit,
    )
    return WorkflowGuardrailSnapshot(
        workflow=resolved_workflow,
        model_provider=provider,
        model_id=model_id,
        live_lookup_enabled=live_enabled,
        cost_estimate=cost_estimate,
        latency=latency,
        cache=cache,
        batch_rate_limit=batch_rate_limit,
        warnings=warnings,
    )


def _usage_with_model(
    usage: ModelTokenUsage | None,
    model_config: ModelConfig | None,
) -> ModelTokenUsage | None:
    if usage is None:
        return None
    if model_config is None:
        return usage
    return usage.model_copy(
        update={
            "provider": usage.provider or model_config.provider.value,
            "model_id": usage.model_id or model_config.model,
        }
    )


def _default_rate_for_provider(provider: str | None) -> ModelCostRate:
    if provider in {LLMProvider.MOCK.value, LLMProvider.OLLAMA.value}:
        return DEFAULT_MODEL_COST_RATES["free_or_mock"]
    return DEFAULT_MODEL_COST_RATES["default_llm"]


def _resolve_live_lookup_enabled(
    model_config: ModelConfig | None,
    explicit: bool | None,
) -> bool:
    if explicit is not None:
        return explicit
    if model_config is None:
        return True
    return model_config.provider not in {LLMProvider.MOCK, LLMProvider.OLLAMA}


def _warnings(
    *,
    live_lookup_enabled: bool,
    cost_estimate: WorkflowCostEstimate | None,
    latency: LatencyAssessment | None,
    cache: CacheReuseSnapshot | None,
    batch_rate_limit: BatchRateLimitSnapshot | None,
) -> list[GuardrailWarning]:
    warnings: list[GuardrailWarning] = []
    if not live_lookup_enabled:
        warnings.append(
            GuardrailWarning(
                category=GuardrailCategory.LIVE_LOOKUP,
                severity=GuardrailSeverity.WARNING,
                message="Live LLM or web lookup is disabled; results may rely on mock, local, cached, or stale context.",
            )
        )
    if cost_estimate is not None and cost_estimate.estimated_cost_usd >= 1.0:
        warnings.append(
            GuardrailWarning(
                category=GuardrailCategory.COST,
                severity=GuardrailSeverity.WARNING,
                message=f"Estimated workflow cost is ${cost_estimate.estimated_cost_usd:.2f}; consider cache reuse or batching.",
            )
        )
    if latency is not None and latency.status is not LatencyStatus.OK:
        warnings.append(
            GuardrailWarning(
                category=GuardrailCategory.LATENCY,
                severity=GuardrailSeverity.WARNING,
                message=f"Workflow latency is {latency.status.value} at {latency.latency_ms:.0f} ms.",
            )
        )
    if cache is not None:
        if cache.cache_hit_rate == 0.0:
            warnings.append(
                GuardrailWarning(
                    category=GuardrailCategory.CACHE,
                    severity=GuardrailSeverity.INFO,
                    message="No cache hits were recorded; repeated runs may be slower and more expensive.",
                )
            )
        if not cache.local_fallback_available:
            warnings.append(
                GuardrailWarning(
                    category=GuardrailCategory.FALLBACK,
                    severity=GuardrailSeverity.WARNING,
                    message="No local retrieval fallback is available for this workflow.",
                )
            )
    if batch_rate_limit is not None and batch_rate_limit.estimated_remaining_seconds >= 300:
        warnings.append(
            GuardrailWarning(
                category=GuardrailCategory.RATE_LIMIT,
                severity=GuardrailSeverity.INFO,
                message=(
                    "Batch rate limit may dominate runtime; estimated minimum remaining "
                    f"time is {batch_rate_limit.estimated_remaining_seconds:.0f} seconds."
                ),
            )
        )
    return warnings
