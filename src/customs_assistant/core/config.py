"""
Centralized configuration for Customs Assistant.
Define all models, providers, and settings here.
"""

import os
from enum import StrEnum
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

from customs_assistant.core.extraction_profiles import (
    ExtractionDeploymentProfile,
    resolve_extraction_profile,
)

load_dotenv()


class LLMProvider(StrEnum):
    """Supported LLM providers."""
    OPENAI = "openai"
    DEEPSEEK = "deepseek"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    NVIDIA = "nvidia"
    MOCK = "mock"  # For testing without API costs
    OLLAMA = "ollama"  # Local models via Ollama (free, requires local setup)


class DeploymentEnvironment(StrEnum):
    """Supported application deployment environments."""

    DEVELOPMENT = "dev"
    DEMO = "demo"
    BETA = "beta"
    PRODUCTION = "prod"


DEVELOPMENT_SESSION_SECRET = "customs-assistant-dev-secret"
_DEPLOYMENT_ENVIRONMENT_ALIASES = {
    "dev": DeploymentEnvironment.DEVELOPMENT,
    "development": DeploymentEnvironment.DEVELOPMENT,
    "local": DeploymentEnvironment.DEVELOPMENT,
    "demo": DeploymentEnvironment.DEMO,
    "beta": DeploymentEnvironment.BETA,
    "prod": DeploymentEnvironment.PRODUCTION,
    "production": DeploymentEnvironment.PRODUCTION,
}


def resolve_deployment_environment(value: str | DeploymentEnvironment | None = None) -> DeploymentEnvironment:
    """Resolve a configured deployment environment without permissive fallbacks.

    Args:
        value: Explicit environment value. When omitted, ``CUSTOMS_ENV`` is
            read and defaults to development.

    Returns:
        Canonical deployment environment.

    Raises:
        ValueError: If the configured value is not recognized.
    """

    if isinstance(value, DeploymentEnvironment):
        return value
    raw = value if value is not None else os.getenv("CUSTOMS_ENV", "dev")
    normalized = raw.strip().casefold()
    try:
        return _DEPLOYMENT_ENVIRONMENT_ALIASES[normalized]
    except KeyError as exc:
        raise ValueError("CUSTOMS_ENV must be one of dev, demo, beta, or prod") from exc


def validate_session_secret(
    environment: str | DeploymentEnvironment | None = None,
    session_secret: str | None = None,
) -> str:
    """Validate the session secret for the resolved deployment environment.

    Args:
        environment: Explicit environment or ``CUSTOMS_ENV`` when omitted.
        session_secret: Explicit secret or ``SESSION_SECRET`` when omitted.

    Returns:
        Accepted session secret, or the development fallback in development.

    Raises:
        ValueError: If a protected environment has a missing, blank, or known
            development fallback secret.
    """

    resolved_environment = resolve_deployment_environment(environment)
    configured_secret = session_secret if session_secret is not None else os.getenv("SESSION_SECRET")
    normalized_secret = configured_secret.strip() if configured_secret is not None else ""
    if resolved_environment is DeploymentEnvironment.DEVELOPMENT:
        return normalized_secret or DEVELOPMENT_SESSION_SECRET
    if not normalized_secret or normalized_secret == DEVELOPMENT_SESSION_SECRET:
        raise ValueError(
            "SESSION_SECRET must be set to a non-development value in protected environments"
        )
    return normalized_secret


def llm_provider_credentials_configured(
    provider: LLMProvider,
    *,
    nvidia_api_key: str | None = None,
) -> bool:
    """Return whether a remote LLM provider has non-network credentials.

    This helper intentionally checks configuration only. It never constructs a
    provider client or performs a billable/network request.

    Args:
        provider: Provider selected by an enabled LLM task.
        nvidia_api_key: Optional already-resolved NVIDIA credential.

    Returns:
        True when the provider has the configuration needed to attempt calls.
    """

    if provider is LLMProvider.OPENAI:
        return _nonblank_env("OPENAI_API_KEY")
    if provider is LLMProvider.DEEPSEEK:
        return _nonblank_env("DEEPSEEK_API_KEY")
    if provider is LLMProvider.ANTHROPIC:
        return _nonblank_env("ANTHROPIC_API_KEY")
    if provider is LLMProvider.GOOGLE:
        api_key_configured = _nonblank_env("GOOGLE_API_KEY", "GEMINI_API_KEY")
        vertex_configured = (
            os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().casefold()
            in {"1", "true", "yes"}
            and _nonblank_env("GOOGLE_CLOUD_PROJECT")
            and _nonblank_env("GOOGLE_CLOUD_LOCATION")
        )
        return api_key_configured or vertex_configured
    if provider is LLMProvider.NVIDIA:
        return bool(
            (nvidia_api_key or "").strip()
            or _nonblank_env("NVIDIA_API_KEY", "NVIDIA_NIM_API_KEY")
        )
    return False


def _nonblank_env(*names: str) -> bool:
    """Return whether any named environment value contains non-whitespace text."""

    return any((os.getenv(name) or "").strip() for name in names)


class ECJSearchMode(StrEnum):
    """ECJ search mode: local (embeddings) vs llm (web search)."""
    LOCAL = "local"  # Uses local embeddings - cheap, fast, offline
    LLM = "llm"      # Uses LLM web search - expensive, real-time


class LogContentMode(StrEnum):
    """How much document/prompt content may be emitted to logs."""

    DEFAULT = "default"
    SAFE_DEBUG = "safe_debug"
    LOCAL_FORENSIC_DEBUG = "local_forensic_debug"


class EmbeddingProvider(StrEnum):
    """Supported embedding providers for local/vector indexes."""

    DISABLED = "disabled"
    OPENAI = "openai"
    OLLAMA = "ollama"


class NvidiaSystemPromptStrategy(StrEnum):
    """How the NVIDIA provider should include system instructions."""

    MESSAGE = "message"
    FOLD_INTO_USER = "fold_into_user"


class NvidiaJsonModeStrategy(StrEnum):
    """How the NVIDIA provider should request structured JSON output."""

    PROMPT = "prompt"
    RESPONSE_FORMAT = "response_format"
    BOTH = "both"
    OFF = "off"


class NvidiaModelProfile(BaseModel):
    """Configuration profile for a NVIDIA-hosted model.

    Attributes:
        model_id: NVIDIA model identifier sent to the chat completions API.
        temperature: Optional default sampling temperature for this model.
        max_tokens: Optional default output token cap for this model.
        top_p: Optional nucleus sampling value for this model.
        frequency_penalty: Optional frequency penalty forwarded to NVIDIA.
        presence_penalty: Optional presence penalty forwarded to NVIDIA.
        stream: Whether to use Server-Sent Events and collect the final text.
        system_prompt_strategy: Whether to send system instructions as a
            system message or fold them into the user content.
        json_mode_strategy: How to satisfy ``json_mode=True`` requests.
        chat_template_kwargs: Optional model-specific chat template settings.
    """

    model_id: str
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    stream: bool = False
    system_prompt_strategy: NvidiaSystemPromptStrategy = NvidiaSystemPromptStrategy.MESSAGE
    json_mode_strategy: NvidiaJsonModeStrategy = NvidiaJsonModeStrategy.PROMPT
    chat_template_kwargs: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


def _nvidia_profile(**kwargs: object) -> NvidiaModelProfile:
    """Create a NVIDIA model profile from literal configuration values.

    Args:
        **kwargs: Field values accepted by ``NvidiaModelProfile``.

    Returns:
        A validated NVIDIA model profile.
    """

    return NvidiaModelProfile.model_validate(kwargs)


_NVIDIA_GEMMA_PROFILE = _nvidia_profile(
    model_id="google/gemma-4-31b-it",
    temperature=0.1,
    max_tokens=4096,
    top_p=0.95,
    system_prompt_strategy=NvidiaSystemPromptStrategy.FOLD_INTO_USER,
    chat_template_kwargs={"enable_thinking": True},
)
_NVIDIA_MISTRAL_LARGE_3_PROFILE = _nvidia_profile(
    model_id="mistralai/mistral-large-3-675b-instruct-2512",
    temperature=0.15,
    max_tokens=2048,
    top_p=1.0,
    frequency_penalty=0.0,
    presence_penalty=0.0,
)
_NVIDIA_QWEN3_CODER_PROFILE = _nvidia_profile(
    model_id="qwen/qwen3-coder-480b-a35b-instruct",
    temperature=0.7,
    max_tokens=4096,
    top_p=0.8,
)
_NVIDIA_GLM_51_PROFILE = _nvidia_profile(
    model_id="z-ai/glm-5.1",
    temperature=1.0,
    max_tokens=16384,
    top_p=1.0,
    stream=True,
)
NVIDIA_MODEL_PROFILES: dict[str, NvidiaModelProfile] = {
    **dict.fromkeys(("gemma-4-31b", "google/gemma-4-31b-it"), _NVIDIA_GEMMA_PROFILE),
    **dict.fromkeys(
        (
            "mistral-large-3",
            "mistral-large-3-675b-instruct-2512",
            "mistralai/mistral-large-3-675b-instruct-2512",
        ),
        _NVIDIA_MISTRAL_LARGE_3_PROFILE,
    ),
    **dict.fromkeys(
        (
            "qwen3-coder",
            "qwen3-coder-480b-a35b-instruct",
            "qwen/qwen3-coder-480b-a35b-instruct",
        ),
        _NVIDIA_QWEN3_CODER_PROFILE,
    ),
    **dict.fromkeys(("glm-5.1", "z-ai/glm-5.1"), _NVIDIA_GLM_51_PROFILE),
}


class ModelConfig(BaseModel):
    """Configuration for a specific task's LLM."""
    provider: LLMProvider
    model: str
    temperature: float = 0.1
    max_tokens: int = 4096


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean environment variable.

    Args:
        name: Environment variable name.
        default: Value to return when the variable is unset.

    Returns:
        Parsed boolean value.
    """

    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def _env_optional_bool(name: str) -> bool | None:
    """Read an optional boolean environment variable.

    Args:
        name: Environment variable name.

    Returns:
        Parsed boolean value, or ``None`` when unset.
    """

    raw = os.getenv(name)
    if raw is None or raw == "":
        return None
    return raw.lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    """Read a float environment variable.

    Args:
        name: Environment variable name.
        default: Value to return when the variable is unset.

    Returns:
        Parsed float value.
    """

    return float(os.getenv(name, str(default)))


def _env_optional_float(name: str) -> float | None:
    """Read an optional float environment variable.

    Args:
        name: Environment variable name.

    Returns:
        Parsed float value, or ``None`` when unset.
    """

    raw = os.getenv(name)
    if raw is None or raw == "":
        return None
    return float(raw)


def _env_int(name: str, default: int) -> int:
    """Read an integer environment variable.

    Args:
        name: Environment variable name.
        default: Value to return when the variable is unset.

    Returns:
        Parsed integer value.
    """

    return int(os.getenv(name, str(default)))


def _env_log_content_mode() -> LogContentMode:
    """Read the configured log-content mode with a safe fallback.

    Local development defaults to forensic prompt logging so LLM traces are
    visible in the log file. Production stays fail-closed unless both forensic
    flags are set explicitly.
    """

    raw = os.getenv("CUSTOMS_LOG_CONTENT_MODE")
    if raw:
        try:
            return LogContentMode(raw.strip().lower())
        except ValueError:
            return LogContentMode.DEFAULT
    if resolve_deployment_environment() is DeploymentEnvironment.DEVELOPMENT:
        return LogContentMode.LOCAL_FORENSIC_DEBUG
    return LogContentMode.DEFAULT


def _env_optional_int(name: str) -> int | None:
    """Read an optional integer environment variable.

    Args:
        name: Environment variable name.

    Returns:
        Parsed integer value, or ``None`` when unset.
    """

    raw = os.getenv(name)
    if raw is None or raw == "":
        return None
    return int(raw)


def _default_nvidia_model_selector() -> str:
    """Return the configured NVIDIA model selector or the stable default alias.

    Returns:
        Model alias or model identifier used when a task selects provider
        ``nvidia`` without a task-specific model.
    """

    return (
        os.getenv("CUSTOMS_NVIDIA_MODEL")
        or os.getenv("CUSTOMS_NVIDIA_MODEL_PROFILE")
        or "gemma-4-31b"
    )


def _configured_nvidia_model_selector() -> str | None:
    """Return the explicitly configured global NVIDIA model selector.

    Returns:
        Configured model alias or concrete NVIDIA model ID, or ``None`` when
        no global NVIDIA selector is set.
    """

    return os.getenv("CUSTOMS_NVIDIA_MODEL") or os.getenv("CUSTOMS_NVIDIA_MODEL_PROFILE")


def _provider_from_env(prefix: str, default_provider: str) -> LLMProvider:
    """Resolve a task provider from task-specific or global configuration.

    Args:
        prefix: Task prefix such as ``CLASSIFICATION`` or ``VALUATION``.
        default_provider: Provider used when neither task nor global provider
            is configured.

    Returns:
        Resolved LLM provider.
    """

    return LLMProvider(
        os.getenv(f"CUSTOMS_{prefix}_PROVIDER")
        or os.getenv("CUSTOMS_LLM_PROVIDER")
        or default_provider
    )


def _task_model_from_env(prefix: str, provider: LLMProvider, default: str) -> str:
    """Resolve a task model with NVIDIA-aware defaults.

    Args:
        prefix: Task prefix such as ``CLASSIFICATION`` or ``VALUATION``.
        provider: Resolved provider for the task.
        default: Non-NVIDIA default model.

    Returns:
        Task model name, NVIDIA alias, or NVIDIA model identifier.
    """

    explicit_model = os.getenv(f"CUSTOMS_{prefix}_MODEL")
    if provider == LLMProvider.NVIDIA:
        global_nvidia_model = _configured_nvidia_model_selector()
        if global_nvidia_model:
            return global_nvidia_model
        if explicit_model:
            return explicit_model
        return _default_nvidia_model_selector()
    if explicit_model:
        return explicit_model
    global_model = os.getenv("CUSTOMS_LLM_MODEL")
    if global_model:
        return global_model
    return default


def _model_config_from_env(
    prefix: str,
    default_provider: str,
    default_model: str,
    temperature: float,
    max_tokens: int,
) -> ModelConfig:
    """Create a task ``ModelConfig`` from environment variables.

    Args:
        prefix: Task prefix used in ``CUSTOMS_<PREFIX>_*`` variables.
        default_provider: Provider used when no task provider is configured.
        default_model: Model used when no task model is configured.
        temperature: Default task temperature.
        max_tokens: Default task output token cap.

    Returns:
        Validated task model configuration.
    """

    provider = _provider_from_env(prefix, default_provider)
    return ModelConfig(
        provider=provider,
        model=_task_model_from_env(prefix, provider, default_model),
        temperature=_env_float(f"CUSTOMS_{prefix}_TEMPERATURE", temperature),
        max_tokens=_env_int(f"CUSTOMS_{prefix}_MAX_TOKENS", max_tokens),
    )


def _global_model_config_from_env() -> ModelConfig:
    """Resolve the model used by runtime call sites without a task config."""

    provider = LLMProvider(os.getenv("CUSTOMS_LLM_PROVIDER") or LLMProvider.OPENAI.value)
    configured_model = (os.getenv("CUSTOMS_LLM_MODEL") or "").strip()
    if provider is LLMProvider.NVIDIA and configured_model in {"", "gpt-5-mini"}:
        model = _default_nvidia_model_selector()
    else:
        model = configured_model or "gpt-5-mini"
    return ModelConfig(provider=provider, model=model)


def _document_extraction_model_config_from_env() -> ModelConfig:
    """Resolve the explicit BATCH document-extraction model configuration."""

    provider = LLMProvider(os.getenv("CUSTOMS_DOCUMENT_EXTRACTION_PROVIDER", "openai"))
    model = os.getenv("CUSTOMS_DOCUMENT_EXTRACTION_MODEL", "gpt-5-mini")
    return ModelConfig(
        provider=provider,
        model=model,
        temperature=_env_float("CUSTOMS_DOCUMENT_EXTRACTION_TEMPERATURE", 0.0),
        max_tokens=_env_int("CUSTOMS_DOCUMENT_EXTRACTION_MAX_TOKENS", 4096),
    )


class ECBConfig(BaseModel):
    """Configuration for ECB exchange rates."""
    api_url: str = Field(
        default=os.getenv(
            "CUSTOMS_ECB_API_URL",
            "https://data-api.ecb.europa.eu/service/data/EXR/D.{currency}.EUR.SP00.A"
        )
    )
    db_path: str = Field(default="rates.db")


class CustomsConfig(BaseModel):
    """
    Main configuration for Customs Assistant.

    Override via environment variables:
    - CUSTOMS_CLASSIFICATION_PROVIDER=openai
    - CUSTOMS_CLASSIFICATION_MODEL=gpt-5-mini
    - CUSTOMS_CLASSIFICATION_PROVIDER=deepseek
    - CUSTOMS_CLASSIFICATION_MODEL=deepseek-v4-flash
    - CUSTOMS_CLASSIFICATION_PROVIDER=nvidia
    - CUSTOMS_CLASSIFICATION_MODEL=google/gemma-4-31b-it
    - CUSTOMS_ECJ_PROVIDER=google
    - CUSTOMS_ECJ_MODEL=gemini-3-flash-preview
    - CUSTOMS_ORIGIN_PROVIDER=openai
    - CUSTOMS_ORIGIN_MODEL=gpt-5-mini
    """

    batch_job_repository_path: str = Field(
        default_factory=lambda: os.getenv(
            "CUSTOMS_BATCH_JOB_REPOSITORY_PATH",
            str(Path.home() / ".customs_automation" / "batch_jobs.sqlite"),
        ),
        description="Writable SQLite path for durable batch jobs and stage artifacts.",
    )
    batch_file_repository_path: str = Field(
        default_factory=lambda: os.getenv(
            "CUSTOMS_BATCH_FILE_REPOSITORY_PATH",
            str(Path("data") / "batch_files.db"),
        ),
        description="Writable SQLite path for owner-scoped raw batch documents.",
    )
    batch_retention_ttl_minutes: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_BATCH_RETENTION_TTL_MINUTES", 5760),
        ge=1,
        description="Shared inactivity TTL for raw batch sources and derived jobs.",
    )
    batch_retention_max_age_minutes: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_BATCH_RETENTION_MAX_AGE_MINUTES", 5760),
        ge=0,
        description="Absolute packet age from first upload; 0 disables the cap. Holds are preserved.",
    )
    journey_enabled: bool = Field(
        default_factory=lambda: os.getenv("CUSTOMS_JOURNEY_ENABLED", "false").lower() == "true",
    )
    journey_db_path: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_JOURNEY_DB_PATH", str(Path("data") / "journey.sqlite")),
    )
    journey_retention_days: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_JOURNEY_RETENTION_DAYS", 30), ge=1, le=365,
    )
    journey_app_revision: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_JOURNEY_APP_REVISION", "unversioned"),
    )
    active_misv_release_manifest_path: str | None = Field(
        default_factory=lambda: os.getenv("CUSTOMS_ACTIVE_MISV_RELEASE_MANIFEST") or None,
        description="Read-only manifest path for the explicitly active authoritative MISV release.",
    )

    global_llm: ModelConfig = Field(
        default_factory=_global_model_config_from_env,
        description="Model used by legacy/runtime LLM calls without a task-specific config.",
    )
    document_extraction: ModelConfig = Field(
        default_factory=_document_extraction_model_config_from_env,
        description="Model used by BATCH document extraction, editing, repair, and verification.",
    )

    batch_classification: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="BATCH_CLASSIFICATION", default_provider="openai",
            default_model="gpt-6-luna", temperature=0.1, max_tokens=8192,
        ),
        description="Explicit BATCH reasoning model; does not override chat classification.",
    )

    # Classification task (TARIC code determination)
    classification: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="CLASSIFICATION",
            default_provider="openai",
            default_model="gpt-5-mini",
            temperature=0.1,
            max_tokens=4096,
        )
    )

    classification_relevant_section_notes_max_chars: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_CLASSIFICATION_RELEVANT_SECTION_NOTES_MAX_CHARS",
            50000,
        ),
        ge=1000,
        description="Maximum characters for section notes relevant to detected chapters.",
    )
    classification_chapter_context_max_chars: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_CLASSIFICATION_CHAPTER_CONTEXT_MAX_CHARS",
            75000,
        ),
        ge=1000,
        description="Maximum characters for chapter-specific HS context.",
    )
    classification_legal_context_max_chars: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_CLASSIFICATION_LEGAL_CONTEXT_MAX_CHARS",
            150000,
        ),
        ge=1000,
        description="Maximum total classification legal-context characters.",
    )
    classification_heading_note_max_chars: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_CLASSIFICATION_HEADING_NOTE_MAX_CHARS",
            1200,
        ),
        ge=100,
        description="Maximum characters of explanatory notes rendered per 4-digit heading.",
    )
    classification_cn_notes_max_chars: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_CLASSIFICATION_CN_NOTES_MAX_CHARS",
            6000,
        ),
        ge=500,
        description="Maximum characters of heading-level CN explanatory notes added to the one-shot prompt.",
    )
    classification_deterministic_candidate_pipeline_enabled: bool = Field(
        default_factory=lambda: _env_bool(
            "CUSTOMS_CLASSIFICATION_DETERMINISTIC_CANDIDATE_PIPELINE_ENABLED",
            True,
        ),
        description="Enable deterministic official-candidate validation after LLM classification.",
    )
    classification_confidence_gate_enabled: bool = Field(
        default_factory=lambda: _env_bool(
            "CUSTOMS_CLASSIFICATION_CONFIDENCE_GATE_ENABLED",
            True,
        ),
        description="Cap classification confidence when deterministic validation leaves unresolved risk.",
    )
    classification_max_candidate_children: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_CLASSIFICATION_MAX_CANDIDATE_CHILDREN",
            50,
        ),
        ge=2,
        description="Maximum official child candidates considered by deterministic classification validation.",
    )
    classification_golden_corpus_path: str = Field(
        default_factory=lambda: os.getenv(
            "CUSTOMS_CLASSIFICATION_GOLDEN_CORPUS_PATH",
            "tests/fixtures/golden/classification_accuracy_v1.json",
        ),
        description="Path to fixture-backed classification golden corpus.",
    )

    # ECJ ruling search mode
    # LOCAL: uses local embeddings (cheap, fast, recommended)
    # LLM: uses LLM web search (expensive, real-time)
    ecj_search_mode: ECJSearchMode = Field(
        default=ECJSearchMode(os.getenv("CUSTOMS_ECJ_MODE", "local"))
    )

    ecj_min_confidence_score: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_ECJ_MIN_CONFIDENCE_SCORE", 0.8),
        ge=0.0,
        le=1.0,
        description="Minimum ECJ relevance score required for classification precedent display.",
    )

    # ECJ LLM search config (only used when ecj_search_mode=LLM)
    # Google: uses native search grounding
    # OpenAI/Anthropic: uses manual URL fetching (fallback)
    ecj_search: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="ECJ",
            default_provider="openai",
            default_model="gpt-5-mini",
            temperature=0.2,
            max_tokens=4096,
        )
    )

    # Origin determination
    origin: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="ORIGIN",
            default_provider="openai",
            default_model="gpt-5-mini",
            temperature=0.1,
            max_tokens=3072,
        )
    )

    # Valuation (invoice extraction)
    valuation: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="VALUATION",
            default_provider="openai",
            default_model="gpt-5-mini",
            temperature=0.0,
            max_tokens=8192,
        )
    )

    # Document triage (page/document family classification)
    triage: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="TRIAGE",
            default_provider="openai",
            default_model="gpt-5-mini",
            temperature=0.0,
            max_tokens=1200,
        )
    )

    # Optional semantic packet reviewer. This is disabled by default so packet
    # validation remains deterministic unless an integration explicitly opts in.
    semantic_packet_reviewer_enabled: bool = Field(
        default_factory=lambda: _env_bool(
            "CUSTOMS_SEMANTIC_PACKET_REVIEWER_ENABLED",
            False,
        )
    )
    semantic_packet_reviewer: ModelConfig = Field(
        default_factory=lambda: _model_config_from_env(
            prefix="SEMANTIC_PACKET_REVIEWER",
            default_provider="openai",
            default_model="gpt-5-mini",
            temperature=0.0,
            max_tokens=2048,
        )
    )

    # Data paths
    data_path: str = Field(
        default=os.getenv(
            "CUSTOMS_DATA_PATH",
            os.path.join(os.path.dirname(__file__), "..", "data")
        )
    )

    @property
    def regulatory_content_dir(self) -> str:
        """Directory containing the versioned regulatory content bundle.

        Returns:
            Absolute or configured directory path for regulatory content.
        """

        return os.getenv(
            "CUSTOMS_REGULATORY_CONTENT_DIR",
            os.path.join(self.data_path, "regulatory_content"),
        )

    @property
    def regulatory_content_db_path(self) -> str:
        """Path to the canonical regulatory content SQLite runtime bundle.

        Returns:
            Configured or default ``content.db`` path.
        """

        return os.getenv(
            "CUSTOMS_REGULATORY_CONTENT_DB",
            os.path.join(self.regulatory_content_dir, "content.db"),
        )

    @property
    def regulatory_content_manifest_path(self) -> str:
        """Path to the regulatory content manifest file.

        Returns:
            Configured or default ``manifest.json`` path.
        """

        return os.getenv(
            "CUSTOMS_REGULATORY_CONTENT_MANIFEST",
            os.path.join(self.regulatory_content_dir, "manifest.json"),
        )

    @property
    def product_master_db_path(self) -> str:
        """Path to the product master and decision history database.

        Returns:
            Configured or default SQLite database path.
        """

        return os.getenv(
            "CUSTOMS_PRODUCT_MASTER_DB",
            os.path.join(self.data_path, "product_master.db"),
        )

    @property
    def bti_vector_index_path(self) -> str:
        """Path to the optional BTI Chroma vector sidecar.

        Returns:
            Configured or default BTI vector index directory.
        """

        return os.getenv(
            "CUSTOMS_BTI_VECTOR_INDEX_PATH",
            os.path.join(self.data_path, "bti_vector_index"),
        )

    bti_vector_collection_name: str = Field(
        default=os.getenv("CUSTOMS_BTI_VECTOR_COLLECTION_NAME", "bti_decisions")
    )
    bti_vector_retrieval_enabled: bool = Field(
        default_factory=lambda: _env_bool("CUSTOMS_BTI_VECTOR_RETRIEVAL_ENABLED", True)
    )

    # Optional embeddings for local vector indexes. Exact SQLite and FTS
    # retrieval remain mandatory and must work when this is disabled.
    embedding_provider: EmbeddingProvider = Field(
        default=EmbeddingProvider(os.getenv("CUSTOMS_EMBEDDING_PROVIDER", "disabled"))
    )
    embedding_model: str = Field(
        default=os.getenv("CUSTOMS_EMBEDDING_MODEL", "text-embedding-3-small")
    )
    ollama_base_url: str = Field(
        default=os.getenv("CUSTOMS_OLLAMA_BASE_URL", "http://localhost:11434")
    )

    # Logging
    log_level: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_LOG_LEVEL", "INFO")
    )
    log_dir: str = Field(default_factory=lambda: os.getenv("CUSTOMS_LOG_DIR", ""))
    log_max_bytes: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_LOG_MAX_BYTES", 5 * 1024 * 1024),
        ge=1024,
    )
    log_backup_count: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_LOG_BACKUP_COUNT", 5),
        ge=1,
        le=100,
    )
    log_content_mode: LogContentMode = Field(default_factory=_env_log_content_mode)
    local_forensic_debug_enabled: bool = Field(
        default_factory=lambda: _env_bool(
            "CUSTOMS_LOCAL_FORENSIC_DEBUG",
            resolve_deployment_environment() is DeploymentEnvironment.DEVELOPMENT,
        )
    )
    safe_debug_snippet_chars: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_SAFE_DEBUG_SNIPPET_CHARS", 160),
        ge=40,
        le=1000,
    )

    # Observability
    observability_enabled: bool = Field(
        default=os.getenv("CUSTOMS_OBSERVABILITY_ENABLED", "true").lower() == "true"
    )
    observability_service_name: str = Field(
        default=os.getenv("CUSTOMS_OBSERVABILITY_SERVICE_NAME", "customs-assistant")
    )
    observability_log_level: str = Field(
        default=os.getenv("CUSTOMS_OBSERVABILITY_LOG_LEVEL", "INFO")
    )
    observability_remote_endpoint: str | None = Field(
        default=os.getenv("CUSTOMS_OBSERVABILITY_REMOTE_ENDPOINT") or None
    )
    observability_health_stale_seconds: int = Field(
        default=int(os.getenv("CUSTOMS_OBSERVABILITY_HEALTH_STALE_SECONDS", "300"))
    )
    observability_queue_depth_warning_threshold: int = Field(
        default=int(os.getenv("CUSTOMS_OBSERVABILITY_QUEUE_DEPTH_WARNING_THRESHOLD", "25"))
    )
    observability_error_rate_warning_threshold: float = Field(
        default=float(os.getenv("CUSTOMS_OBSERVABILITY_ERROR_RATE_WARNING_THRESHOLD", "0.1"))
    )
    observability_stuck_step_seconds: int = Field(
        default=int(os.getenv("CUSTOMS_OBSERVABILITY_STUCK_STEP_SECONDS", "900"))
    )

    # Rate limiting for batch processing
    # Default 30 RPM (Paid Tier)
    # Increase for paid API tiers (e.g., 60 for standard paid, 300+ for high-volume)
    batch_requests_per_minute: int = Field(
        default=int(os.getenv("CUSTOMS_BATCH_RPM", "30"))
    )

    # Chunking settings
    chunk_max_chars: int = Field(default=int(os.getenv("CUSTOMS_CHUNK_MAX_CHARS", "30000")))
    chunk_overlap_pages: int = Field(default=int(os.getenv("CUSTOMS_CHUNK_OVERLAP_PAGES", "1")))
    chunk_dedup_similarity: float = Field(default=float(os.getenv("CUSTOMS_CHUNK_DEDUP_SIMILARITY", "0.9")))
    chunking_enabled: bool = Field(default=os.getenv("CUSTOMS_CHUNKING_ENABLED", "false").lower() == "true")
    document_default_locale: str = Field(
        default=os.getenv("CUSTOMS_DOCUMENT_DEFAULT_LOCALE", "en")
    )

    # NVIDIA NIM / Integrate API settings. Select a profile with
    # CUSTOMS_NVIDIA_MODEL_PROFILE or a concrete model with CUSTOMS_NVIDIA_MODEL.
    nvidia_api_key: str | None = Field(
        default_factory=lambda: os.getenv("NVIDIA_API_KEY") or os.getenv("NVIDIA_NIM_API_KEY")
    )
    nvidia_base_url: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")
    )
    nvidia_model: str = Field(default_factory=_default_nvidia_model_selector)
    nvidia_enable_thinking: bool = Field(
        default_factory=lambda: _env_bool("CUSTOMS_NVIDIA_ENABLE_THINKING", True)
    )
    nvidia_temperature: float | None = Field(
        default_factory=lambda: _env_optional_float("CUSTOMS_NVIDIA_TEMPERATURE")
    )
    nvidia_max_tokens: int | None = Field(
        default_factory=lambda: _env_optional_int("CUSTOMS_NVIDIA_MAX_TOKENS")
    )
    nvidia_top_p: float | None = Field(
        default_factory=lambda: _env_optional_float("CUSTOMS_NVIDIA_TOP_P")
    )
    nvidia_frequency_penalty: float | None = Field(
        default_factory=lambda: _env_optional_float("CUSTOMS_NVIDIA_FREQUENCY_PENALTY")
    )
    nvidia_presence_penalty: float | None = Field(
        default_factory=lambda: _env_optional_float("CUSTOMS_NVIDIA_PRESENCE_PENALTY")
    )
    nvidia_stream: bool | None = Field(
        default_factory=lambda: _env_optional_bool("CUSTOMS_NVIDIA_STREAM")
    )
    nvidia_force_profile_parameters: bool = Field(
        default_factory=lambda: _env_bool("CUSTOMS_NVIDIA_FORCE_PROFILE_PARAMETERS", False)
    )
    nvidia_json_mode_strategy: NvidiaJsonModeStrategy | None = Field(
        default_factory=lambda: (
            NvidiaJsonModeStrategy(os.getenv("CUSTOMS_NVIDIA_JSON_MODE_STRATEGY"))
            if os.getenv("CUSTOMS_NVIDIA_JSON_MODE_STRATEGY")
            else None
        )
    )
    nvidia_status_poll_interval_seconds: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_NVIDIA_STATUS_POLL_INTERVAL_SECONDS", 1.0)
    )
    nvidia_status_max_polls: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_NVIDIA_STATUS_MAX_POLLS", 30)
    )

    document_language_confidence_threshold: float = Field(
        default=float(os.getenv("CUSTOMS_DOCUMENT_LANGUAGE_CONFIDENCE_THRESHOLD", "0.62"))
    )
    document_family_ambiguity_margin: float = Field(
        default=float(os.getenv("CUSTOMS_DOCUMENT_FAMILY_AMBIGUITY_MARGIN", "1.5"))
    )
    # Triage threshold introduced in CA-P1-019. Provenance: initial fixed
    # production guardrail; replace with empirical calibration once enough
    # reviewer-labeled triage outcomes are available.
    triage_confidence_threshold: float = Field(
        default=float(os.getenv("CUSTOMS_TRIAGE_CONFIDENCE_THRESHOLD", "0.68"))
    )
    # Triage ambiguity margin introduced in CA-P1-019. Provenance: prior
    # document_family_ambiguity_margin default retained as the fallback.
    triage_ambiguity_margin: float = Field(
        default=float(
            os.getenv(
                "CUSTOMS_TRIAGE_AMBIGUITY_MARGIN",
                os.getenv("CUSTOMS_DOCUMENT_FAMILY_AMBIGUITY_MARGIN", "1.5"),
            )
        )
    )
    # Triage LLM confidence haircut introduced in CA-P1-019. Provenance:
    # conservative fixed calibration pending an empirical calibration table.
    triage_llm_confidence_haircut: float = Field(
        default=float(os.getenv("CUSTOMS_TRIAGE_LLM_CONFIDENCE_HAIRCUT", "0.8"))
    )
    # Triage LLM input cap introduced in CA-P1-019. Provenance: previous
    # hardcoded 6000-character prompt slice moved into configuration.
    triage_max_llm_chars: int = Field(
        default=int(os.getenv("CUSTOMS_TRIAGE_MAX_LLM_CHARS", "6000"))
    )
    reconciler_parallel_enabled: bool = Field(
        default=os.getenv("CUSTOMS_RECONCILER_PARALLEL_ENABLED", "true").lower()
        == "true"
    )
    reconciler_parallel_min_documents: int = Field(
        default=int(os.getenv("CUSTOMS_RECONCILER_PARALLEL_MIN_DOCUMENTS", "2"))
    )
    reconciler_max_workers: int = Field(
        default=int(os.getenv("CUSTOMS_RECONCILER_MAX_WORKERS", "4"))
    )
    document_object_agent_enabled: bool = Field(
        default=os.getenv("CUSTOMS_DOCUMENT_OBJECT_AGENT_ENABLED", "true").lower()
        == "true"
    )
    document_object_agent_max_chars: int = Field(
        default=int(os.getenv("CUSTOMS_DOCUMENT_OBJECT_AGENT_MAX_CHARS", "12000"))
    )
    document_extraction_max_concurrency: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_DOCUMENT_EXTRACTION_MAX_CONCURRENCY", 3), ge=1, le=8,
    )
    document_extraction_timeout_seconds: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_DOCUMENT_EXTRACTION_TIMEOUT_SECONDS", 180), ge=15, le=600,
    )
    schema_extraction_enabled: bool = Field(
        default=os.getenv("CUSTOMS_SCHEMA_EXTRACTION_ENABLED", "true").lower()
        == "true"
    )
    extraction_profile: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_EXTRACTION_PROFILE", "legacy"),
        description="Name of the immutable extraction deployment profile used for authoritative runs.",
    )
    extraction_shadow_enabled: bool = Field(
        default_factory=lambda: _env_bool("CUSTOMS_EXTRACTION_SHADOW_ENABLED", False),
        description="Run the candidate profile only for isolated, non-authoritative comparison.",
    )
    extraction_shadow_sample_percent: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_EXTRACTION_SHADOW_SAMPLE_PERCENT", 10),
        ge=0,
        le=100,
    )
    extraction_shadow_store_path: str = Field(
        default_factory=lambda: os.getenv(
            "CUSTOMS_EXTRACTION_SHADOW_STORE_PATH",
            str(Path.home() / ".customs_automation" / "extraction_shadow.sqlite"),
        ),
        description="Separate redacted shadow trace/report store; never packet state.",
    )
    extraction_maximum_latency_p95_ms: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_EXTRACTION_MAXIMUM_LATENCY_P95_MS", 15_000),
        ge=1,
    )
    extraction_maximum_latency_increase_ratio: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_EXTRACTION_MAXIMUM_LATENCY_INCREASE_RATIO", 0.20),
        ge=0.0,
    )
    extraction_maximum_cost_increase_ratio: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_EXTRACTION_MAXIMUM_COST_INCREASE_RATIO", 0.25),
        ge=0.0,
    )
    approved_extraction_handoff_enabled: bool = Field(
        default_factory=lambda: _env_bool("CUSTOMS_APPROVED_EXTRACTION_HANDOFF_ENABLED", True),
        description="Allow only approved reviewed snapshots to enter downstream declaration domains.",
    )
    approved_extraction_handoff_version: str = Field(
        default_factory=lambda: os.getenv(
            "CUSTOMS_APPROVED_EXTRACTION_HANDOFF_VERSION",
            "approved_snapshot_handoff.v1",
        ),
        min_length=1,
    )
    schema_agent_repair_enabled: bool = Field(
        default=os.getenv("CUSTOMS_SCHEMA_AGENT_REPAIR_ENABLED", "true").lower()
        == "true"
    )
    schema_agent_repair_max_attempts: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_SCHEMA_AGENT_REPAIR_MAX_ATTEMPTS", 1),
        ge=0,
        le=1,
        description=(
            "Maximum targeted schema extraction repair attempts; 0 disables "
            "repair and the current policy permits one attempt only."
        ),
    )
    schema_agent_max_chars: int = Field(
        default=int(os.getenv("CUSTOMS_SCHEMA_AGENT_MAX_CHARS", "12000"))
    )
    schema_agent_verify_material_fields: bool = Field(
        default_factory=lambda: _env_bool(
            "CUSTOMS_SCHEMA_AGENT_VERIFY_MATERIAL_FIELDS",
            True,
        ),
        description="Verify suspicious deterministic material fields with the schema verifier.",
    )
    schema_agent_always_verify_high_impact_fields: bool = Field(
        default_factory=lambda: _env_bool(
            "CUSTOMS_MATERIAL_FIELD_VERIFIER_ALWAYS_CHECK_HIGH_IMPACT",
            _env_bool("CUSTOMS_SCHEMA_AGENT_ALWAYS_VERIFY_HIGH_IMPACT_FIELDS", False),
        ),
        description=(
            "Explicitly verify high-confidence high-impact invoice and line-item "
            "fields when material verification is enabled."
        ),
    )
    schema_agent_verification_confidence_threshold: float = Field(
        default_factory=lambda: _env_float(
            "CUSTOMS_SCHEMA_AGENT_VERIFICATION_CONFIDENCE_THRESHOLD",
            0.82,
        ),
        ge=0.0,
        le=1.0,
        description="Material deterministic field confidence below this value triggers verification.",
    )

    # OCR provider fallback routing. The default preserves the current Mistral
    # OCR path and keeps fallback disabled unless explicitly configured.
    ocr_primary_provider: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_OCR_PRIMARY_PROVIDER", "mistral")
    )
    ocr_fallback_enabled: bool = Field(
        default_factory=lambda: _env_bool("CUSTOMS_OCR_FALLBACK_ENABLED", False)
    )
    ocr_fallback_provider: str | None = Field(
        default_factory=lambda: os.getenv("CUSTOMS_OCR_FALLBACK_PROVIDER") or None
    )
    ocr_fallback_confidence_threshold: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_OCR_FALLBACK_CONFIDENCE_THRESHOLD", 0.75),
        ge=0.0,
        le=1.0,
    )
    origin_preference_max_concurrency: int = Field(
        default_factory=lambda: _env_int(
            "CUSTOMS_ORIGIN_PREFERENCE_MAX_CONCURRENCY",
            5,
        ),
        ge=1,
        le=32,
        description="Maximum concurrent declaration origin preference lookups.",
    )
    triage_page_max_concurrency: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_TRIAGE_PAGE_MAX_CONCURRENCY", 4),
        ge=1,
        le=16,
        description="Maximum concurrent per-page document triage LLM/classifier calls.",
    )
    ocr_queue_max_concurrency: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_OCR_QUEUE_MAX_CONCURRENCY", 3),
        ge=1,
        le=16,
    )
    ocr_queue_max_depth: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_OCR_QUEUE_MAX_DEPTH", 12),
        ge=1,
        le=1000,
    )
    ocr_file_timeout_seconds: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_OCR_FILE_TIMEOUT_SECONDS", 120.0),
        gt=0.0,
    )
    ocr_file_retry_attempts: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_OCR_FILE_RETRY_ATTEMPTS", 2),
        ge=1,
        le=5,
    )
    ocr_file_retry_backoff_seconds: float = Field(
        default_factory=lambda: _env_float(
            "CUSTOMS_OCR_FILE_RETRY_BACKOFF_SECONDS",
            0.5,
        ),
        ge=0.0,
        le=30.0,
    )
    ocr_provider_config_version: str = Field(
        default_factory=lambda: os.getenv(
            "CUSTOMS_OCR_PROVIDER_CONFIG_VERSION",
            "batch-preview-v3:mistral-ocr-v1-block-html:parser-v2",
        ),
        min_length=1,
    )
    ocr_safe_supporting_confidence_threshold: float = Field(
        default_factory=lambda: _env_float(
            "CUSTOMS_OCR_SAFE_SUPPORTING_CONFIDENCE_THRESHOLD",
            0.9,
        ),
        ge=0.0,
        le=1.0,
    )

    # Mistral API Key (for OCR)
    mistral_api_key: str | None = Field(
        default=os.getenv("MISTRAL_API_KEY")
    )

    # Quantity mismatch threshold for Method B/C (UCC compliance)
    # If query and record quantities differ by more than this percentage, a warning is emitted.
    quantity_mismatch_threshold_pct: float = Field(
        default=float(os.getenv("CUSTOMS_QUANTITY_MISMATCH_THRESHOLD", "20"))
    )

    # Method B/C time window (days from invoice date for historical matching)
    # Different EU customs authorities interpret "at or about the same time" differently.
    method_b_c_days: int = Field(
        default=int(os.getenv("CUSTOMS_METHOD_BC_DAYS", "90"))
    )

    # LLM timeout (seconds per call)
    llm_timeout_seconds: int = Field(
        default=int(os.getenv("CUSTOMS_LLM_TIMEOUT_SECONDS", "30"))
    )

    # TARIC dataset version ( stamped into every result for audit)
    taric_version: str = Field(
        default=os.getenv("CUSTOMS_TARIC_VERSION", "2026-01-01")
    )
    taric_soap_timeout_seconds: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_TARIC_SOAP_TIMEOUT_SECONDS", 15.0)
    )
    taric_soap_retry_attempts: int = Field(
        default_factory=lambda: _env_int("CUSTOMS_TARIC_SOAP_RETRY_ATTEMPTS", 3)
    )
    taric_soap_retry_backoff_seconds: float = Field(
        default_factory=lambda: _env_float("CUSTOMS_TARIC_SOAP_RETRY_BACKOFF_SECONDS", 1.0)
    )

    # File upload validation
    max_file_size_mb: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_FILE_SIZE_MB", "25"))
    )
    max_session_size_mb: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_SESSION_SIZE_MB", "100"))
    )
    max_pdf_pages: int = Field(default=int(os.getenv("CUSTOMS_MAX_PDF_PAGES", "200")))
    max_archive_expanded_mb: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_ARCHIVE_EXPANDED_MB", "200"))
    )
    max_archive_members: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_ARCHIVE_MEMBERS", "2000"))
    )
    max_archive_compression_ratio: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_ARCHIVE_COMPRESSION_RATIO", "100"))
    )

    # Feature flags
    feature_xml_export: bool = Field(
        default=os.getenv("CUSTOMS_FEATURE_XML_EXPORT", "false").lower() == "true"
    )

    @field_validator("extraction_profile")
    @classmethod
    def _validate_extraction_profile(cls, value: str) -> str:
        """Reject unknown profile names instead of silently selecting legacy."""

        resolve_extraction_profile(value)
        return value

    @property
    def active_extraction_profile(self) -> ExtractionDeploymentProfile:
        """Return the immutable profile selected for new authoritative runs."""

        return resolve_extraction_profile(self.extraction_profile)

    # ECB Exchange Rates
    ecb: ECBConfig = Field(default_factory=ECBConfig)


def resolve_nvidia_model_profile(
    model: str | None,
    settings: CustomsConfig,
) -> NvidiaModelProfile:
    """Resolve a NVIDIA model selector into an executable model profile.

    Args:
        model: Model alias or concrete NVIDIA model ID requested by a task.
        settings: Loaded application settings containing NVIDIA overrides.

    Returns:
        Model profile with environment overrides applied.
    """

    selector = (model or "").strip() or settings.nvidia_model
    profile = NVIDIA_MODEL_PROFILES.get(selector.casefold())
    if profile is None:
        profile = NvidiaModelProfile(model_id=selector)

    updates: dict[str, object] = {}
    if settings.nvidia_temperature is not None:
        updates["temperature"] = settings.nvidia_temperature
    if settings.nvidia_max_tokens is not None:
        updates["max_tokens"] = settings.nvidia_max_tokens
    if settings.nvidia_top_p is not None:
        updates["top_p"] = settings.nvidia_top_p
    if settings.nvidia_frequency_penalty is not None:
        updates["frequency_penalty"] = settings.nvidia_frequency_penalty
    if settings.nvidia_presence_penalty is not None:
        updates["presence_penalty"] = settings.nvidia_presence_penalty
    if settings.nvidia_stream is not None:
        updates["stream"] = settings.nvidia_stream
    if settings.nvidia_json_mode_strategy is not None:
        updates["json_mode_strategy"] = settings.nvidia_json_mode_strategy

    resolved = profile.model_copy(update=updates)
    if resolved.model_id == "google/gemma-4-31b-it":
        return resolved.model_copy(
            update={"chat_template_kwargs": {"enable_thinking": settings.nvidia_enable_thinking}}
        )
    return resolved


# Global config instance
_config: CustomsConfig | None = None


def get_config() -> CustomsConfig:
    """Get the global configuration instance."""
    global _config
    if _config is None:
        _config = CustomsConfig()
    return _config


def set_config(config: CustomsConfig):
    """Set a custom configuration (useful for testing)."""
    global _config
    _config = config


def reset_config():
    """Reset to default configuration."""
    global _config
    _config = None


# Convenience accessors
def get_classification_config() -> ModelConfig:
    """Get classification model config."""
    return get_config().classification


def get_ecj_config() -> ModelConfig:
    """Get ECJ search model config."""
    return get_config().ecj_search


def get_origin_config() -> ModelConfig:
    """Get origin determination model config."""
    return get_config().origin


def get_valuation_config() -> ModelConfig:
    """Get valuation model config."""
    return get_config().valuation


def get_triage_config() -> ModelConfig:
    """Get document-triage model config.

    Task-specific ``CUSTOMS_TRIAGE_*`` overrides win; otherwise the accessor
    falls back to the general ``CUSTOMS_LLM_*`` model configuration.
    """
    return get_config().triage


def extraction_stage_model_config(config: ModelConfig, profile: ExtractionDeploymentProfile) -> ModelConfig:
    """Bind a document-stage model to its profile while retaining stage limits."""
    if profile.llm_model is None:
        return config.model_copy(deep=True)
    return config.model_copy(update={"provider": LLMProvider(profile.llm_provider), "model": profile.llm_model})


def get_ecb_config() -> ECBConfig:
    """Get ECB configuration."""
    return get_config().ecb


def get_settings() -> CustomsConfig:
    """Get the full settings object (alias for get_config)."""
    return get_config()
