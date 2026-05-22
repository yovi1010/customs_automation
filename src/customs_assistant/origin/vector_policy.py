"""Production policy for optional origin vector retrieval.

This module is a decision contract, not vector-index build tooling. The
runtime remains exact rules plus SQLite FTS by default, with vectors allowed
only as an optional sidecar declared by the regulatory content manifest.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from customs_assistant.core.config import EmbeddingProvider

if TYPE_CHECKING:
    from collections.abc import Iterable


class OriginVectorRuntimeMode(StrEnum):
    """Supported production runtime modes for origin retrieval."""

    FTS_ONLY = "fts_only"
    OPTIONAL_SIDECAR = "optional_sidecar"


class OriginVectorRebuildTrigger(StrEnum):
    """Events that require rebuilding an optional origin vector sidecar."""

    ORIGIN_CONTENT_CHANGED = "origin_content_changed"
    CHUNKING_POLICY_CHANGED = "chunking_policy_changed"
    EMBEDDING_PROVIDER_CHANGED = "embedding_provider_changed"
    EMBEDDING_MODEL_CHANGED = "embedding_model_changed"
    VECTOR_SCHEMA_CHANGED = "vector_schema_changed"


class OriginVectorFallbackBehavior(StrEnum):
    """Runtime behavior when optional vectors cannot be used."""

    EXACT_AND_FTS = "exact_and_fts"


class OriginVectorPolicy(BaseModel):
    """Immutable production decision for origin vector indexing.

    Args:
        decision_id: Stable identifier for this production decision.
        default_runtime_mode: Retrieval mode that production must boot with.
        vector_sidecar_required: Whether a vector sidecar is a startup/runtime
            requirement.
        allowed_runtime_modes: Runtime modes permitted by the decision.
        allowed_embedding_providers: Embedding providers permitted for optional
            sidecar generation and query embeddings.
        default_embedding_provider: Production default embedding provider.
        fallback_behavior: Retrieval behavior when the sidecar is unavailable.
        rebuild_triggers: Inputs whose change invalidates the vector sidecar.
        cost_contract: Production cost expectations.
        privacy_contract: Production privacy expectations.
        manifest_contract: Manifest fields that advertise a sidecar.
    """

    model_config = ConfigDict(frozen=True)

    decision_id: str = Field(
        default="SPR-029-origin-fts-default-optional-vector-sidecar"
    )
    default_runtime_mode: OriginVectorRuntimeMode = OriginVectorRuntimeMode.FTS_ONLY
    vector_sidecar_required: bool = False
    allowed_runtime_modes: tuple[OriginVectorRuntimeMode, ...] = (
        OriginVectorRuntimeMode.FTS_ONLY,
        OriginVectorRuntimeMode.OPTIONAL_SIDECAR,
    )
    allowed_embedding_providers: tuple[EmbeddingProvider, ...] = (
        EmbeddingProvider.DISABLED,
        EmbeddingProvider.OPENAI,
        EmbeddingProvider.OLLAMA,
    )
    default_embedding_provider: EmbeddingProvider = EmbeddingProvider.DISABLED
    fallback_behavior: OriginVectorFallbackBehavior = (
        OriginVectorFallbackBehavior.EXACT_AND_FTS
    )
    rebuild_triggers: tuple[OriginVectorRebuildTrigger, ...] = (
        OriginVectorRebuildTrigger.ORIGIN_CONTENT_CHANGED,
        OriginVectorRebuildTrigger.CHUNKING_POLICY_CHANGED,
        OriginVectorRebuildTrigger.EMBEDDING_PROVIDER_CHANGED,
        OriginVectorRebuildTrigger.EMBEDDING_MODEL_CHANGED,
        OriginVectorRebuildTrigger.VECTOR_SCHEMA_CHANGED,
    )
    cost_contract: str = (
        "FTS-only has no embedding cost. OpenAI sidecars add one-time build "
        "and per-query embedding API cost. Ollama sidecars avoid API spend but "
        "require local compute and model operations."
    )
    privacy_contract: str = (
        "FTS-only keeps retrieval local. OpenAI sidecars send indexed treaty "
        "chunks during build and user retrieval prompts at query time. Ollama "
        "sidecars keep embeddings local when the Ollama host is controlled."
    )
    manifest_contract: tuple[str, ...] = (
        "origin_vector_index_path",
        "origin_vector_index_checksum",
        "origin_vector_index_version",
    )


DEFAULT_ORIGIN_VECTOR_POLICY = OriginVectorPolicy()


def get_origin_vector_policy() -> OriginVectorPolicy:
    """Return the immutable production origin-vector policy.

    Returns:
        Origin vector policy contract.
    """

    return DEFAULT_ORIGIN_VECTOR_POLICY


def origin_vectors_are_required() -> bool:
    """Return whether production requires a vector sidecar.

    Returns:
        ``False`` because exact rules and SQLite FTS are the production default.
    """

    return DEFAULT_ORIGIN_VECTOR_POLICY.vector_sidecar_required


def should_attempt_origin_vectors(
    manifest_vector_index_path: str | None,
    embedding_provider: EmbeddingProvider,
) -> bool:
    """Decide whether runtime may attempt optional vector retrieval.

    Args:
        manifest_vector_index_path: Manifest-declared vector index path, if any.
        embedding_provider: Configured embedding provider.

    Returns:
        ``True`` only when a sidecar is declared and embeddings are enabled.
    """

    return bool(manifest_vector_index_path) and embedding_provider in {
        EmbeddingProvider.OPENAI,
        EmbeddingProvider.OLLAMA,
    }


def origin_vector_rebuild_required(
    changed_inputs: Iterable[OriginVectorRebuildTrigger],
) -> bool:
    """Return whether changed inputs invalidate the optional vector sidecar.

    Args:
        changed_inputs: Trigger events observed since the sidecar was built.

    Returns:
        ``True`` when any known rebuild trigger changed.
    """

    configured_triggers = set(DEFAULT_ORIGIN_VECTOR_POLICY.rebuild_triggers)
    return any(changed_input in configured_triggers for changed_input in changed_inputs)


def origin_vector_fallback_message(
    *,
    manifest_vector_index_path: str | None,
    index_exists: bool,
    embedding_provider: EmbeddingProvider,
) -> str | None:
    """Return the runtime diagnostic for vector fallback, if fallback applies.

    Args:
        manifest_vector_index_path: Manifest-declared vector index path, if any.
        index_exists: Whether the declared sidecar exists at runtime.
        embedding_provider: Configured embedding provider.

    Returns:
        Diagnostic text when runtime must use exact rules and FTS only, or
        ``None`` when vectors can be attempted.
    """

    if not manifest_vector_index_path:
        return (
            "Origin vector retrieval disabled for this corpus; exact rules and "
            "FTS treaty text were used."
        )
    if not index_exists:
        return (
            "Origin vector index configured but unavailable; exact rules and "
            "FTS treaty text were used."
        )
    if embedding_provider == EmbeddingProvider.DISABLED:
        return (
            "Origin vector index present but embeddings are disabled; exact "
            "rules and FTS treaty text were used."
        )
    return None
