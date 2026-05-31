"""
Centralized configuration for Customs Assistant.
Define all models, providers, and settings here.
"""

import os
from enum import StrEnum

from dotenv import load_dotenv
from pydantic import BaseModel, Field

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


class ECJSearchMode(StrEnum):
    """ECJ search mode: local (embeddings) vs llm (web search)."""
    LOCAL = "local"  # Uses local embeddings - cheap, fast, offline
    LLM = "llm"      # Uses LLM web search - expensive, real-time


class EmbeddingProvider(StrEnum):
    """Supported embedding providers for local/vector indexes."""

    DISABLED = "disabled"
    OPENAI = "openai"
    OLLAMA = "ollama"


class ModelConfig(BaseModel):
    """Configuration for a specific task's LLM."""
    provider: LLMProvider
    model: str
    temperature: float = 0.1
    max_tokens: int = 4096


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

    # Classification task (TARIC code determination)
    classification: ModelConfig = Field(
        default_factory=lambda: ModelConfig(
            provider=LLMProvider(os.getenv("CUSTOMS_CLASSIFICATION_PROVIDER", "openai")),
            model=os.getenv("CUSTOMS_CLASSIFICATION_MODEL", "gpt-5-mini"),
            temperature=0.1,
            max_tokens=4096,
        )
    )

    # ECJ ruling search mode
    # LOCAL: uses local embeddings (cheap, fast, recommended)
    # LLM: uses LLM web search (expensive, real-time)
    ecj_search_mode: ECJSearchMode = Field(
        default=ECJSearchMode(os.getenv("CUSTOMS_ECJ_MODE", "local"))
    )

    # ECJ LLM search config (only used when ecj_search_mode=LLM)
    # Google: uses native search grounding
    # OpenAI/Anthropic: uses manual URL fetching (fallback)
    ecj_search: ModelConfig = Field(
        default_factory=lambda: ModelConfig(
            provider=LLMProvider(os.getenv("CUSTOMS_ECJ_PROVIDER", "openai")),
            model=os.getenv("CUSTOMS_ECJ_MODEL", "gpt-5-mini"),
            temperature=0.2,
            max_tokens=4096,
        )
    )

    # Origin determination
    origin: ModelConfig = Field(
        default_factory=lambda: ModelConfig(
            provider=LLMProvider(os.getenv("CUSTOMS_ORIGIN_PROVIDER", "openai")),
            model=os.getenv("CUSTOMS_ORIGIN_MODEL", "gpt-5-mini"),
            temperature=0.1,
            max_tokens=3072,
        )
    )

    # Valuation (invoice extraction)
    valuation: ModelConfig = Field(
        default_factory=lambda: ModelConfig(
            provider=LLMProvider(os.getenv("CUSTOMS_VALUATION_PROVIDER", "openai")),
            model=os.getenv("CUSTOMS_VALUATION_MODEL", "gpt-5-mini"),
            temperature=0.0,
            max_tokens=8192,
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
    log_level: str = Field(default=os.getenv("CUSTOMS_LOG_LEVEL", "INFO"))
    log_dir: str = Field(default=os.getenv("CUSTOMS_LOG_DIR", "logs"))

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

    # NVIDIA NIM / Integrate API settings for hosted Gemma and other NIM models.
    nvidia_api_key: str | None = Field(
        default_factory=lambda: os.getenv("NVIDIA_API_KEY") or os.getenv("NVIDIA_NIM_API_KEY")
    )
    nvidia_base_url: str = Field(
        default_factory=lambda: os.getenv("CUSTOMS_NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")
    )
    nvidia_enable_thinking: bool = Field(
        default_factory=lambda: os.getenv("CUSTOMS_NVIDIA_ENABLE_THINKING", "true").lower() == "true"
    )
    nvidia_top_p: float = Field(
        default_factory=lambda: float(os.getenv("CUSTOMS_NVIDIA_TOP_P", "0.95"))
    )
    nvidia_status_poll_interval_seconds: float = Field(
        default_factory=lambda: float(os.getenv("CUSTOMS_NVIDIA_STATUS_POLL_INTERVAL_SECONDS", "1.0"))
    )
    nvidia_status_max_polls: int = Field(
        default_factory=lambda: int(os.getenv("CUSTOMS_NVIDIA_STATUS_MAX_POLLS", "30"))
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
    schema_extraction_enabled: bool = Field(
        default=os.getenv("CUSTOMS_SCHEMA_EXTRACTION_ENABLED", "true").lower()
        == "true"
    )
    schema_agent_repair_enabled: bool = Field(
        default=os.getenv("CUSTOMS_SCHEMA_AGENT_REPAIR_ENABLED", "true").lower()
        == "true"
    )
    schema_agent_max_chars: int = Field(
        default=int(os.getenv("CUSTOMS_SCHEMA_AGENT_MAX_CHARS", "12000"))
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

    # File upload validation
    max_file_size_mb: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_FILE_SIZE_MB", "25"))
    )
    max_session_size_mb: int = Field(
        default=int(os.getenv("CUSTOMS_MAX_SESSION_SIZE_MB", "100"))
    )

    # Feature flags
    feature_xml_export: bool = Field(
        default=os.getenv("CUSTOMS_FEATURE_XML_EXPORT", "false").lower() == "true"
    )

    # ECB Exchange Rates
    ecb: ECBConfig = Field(default_factory=ECBConfig)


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


def get_ecb_config() -> ECBConfig:
    """Get ECB configuration."""
    return get_config().ecb


def get_settings() -> CustomsConfig:
    """Get the full settings object (alias for get_config)."""
    return get_config()
