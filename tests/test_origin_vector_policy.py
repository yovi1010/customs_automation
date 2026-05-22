"""Tests for the origin vector-index production decision contract."""

from __future__ import annotations

from pydantic import ValidationError

from customs_assistant.core.config import EmbeddingProvider
from customs_assistant.origin.vector_policy import (
    OriginVectorRebuildTrigger,
    OriginVectorRuntimeMode,
    get_origin_vector_policy,
    origin_vector_fallback_message,
    origin_vector_rebuild_required,
    origin_vectors_are_required,
    should_attempt_origin_vectors,
)


def test_origin_vector_policy_defaults_to_fts_only_optional_sidecar() -> None:
    """Production defaults to local FTS with vectors as optional sidecars."""

    policy = get_origin_vector_policy()

    assert policy.default_runtime_mode == OriginVectorRuntimeMode.FTS_ONLY
    assert policy.vector_sidecar_required is False
    assert origin_vectors_are_required() is False
    assert policy.default_embedding_provider == EmbeddingProvider.DISABLED
    assert EmbeddingProvider.OPENAI in policy.allowed_embedding_providers
    assert EmbeddingProvider.OLLAMA in policy.allowed_embedding_providers
    assert policy.manifest_contract == (
        "origin_vector_index_path",
        "origin_vector_index_checksum",
        "origin_vector_index_version",
    )


def test_origin_vector_policy_is_immutable() -> None:
    """The production decision is a stable read-only contract."""

    policy = get_origin_vector_policy()

    try:
        policy.vector_sidecar_required = True
    except ValidationError:
        pass
    else:  # pragma: no cover - defensive branch for pydantic behavior changes.
        raise AssertionError("Origin vector policy must be immutable")


def test_should_attempt_origin_vectors_requires_manifest_and_provider() -> None:
    """Runtime attempts vectors only when a sidecar and provider are configured."""

    assert (
        should_attempt_origin_vectors(
            "origin-chroma",
            EmbeddingProvider.OPENAI,
        )
        is True
    )
    assert (
        should_attempt_origin_vectors(
            "origin-chroma",
            EmbeddingProvider.OLLAMA,
        )
        is True
    )
    assert (
        should_attempt_origin_vectors(
            "origin-chroma",
            EmbeddingProvider.DISABLED,
        )
        is False
    )
    assert should_attempt_origin_vectors(None, EmbeddingProvider.OPENAI) is False


def test_origin_vector_rebuild_triggers_cover_content_and_embedding_changes() -> None:
    """Content, chunking, provider, model, and schema changes require rebuilds."""

    assert (
        origin_vector_rebuild_required(
            [
                OriginVectorRebuildTrigger.ORIGIN_CONTENT_CHANGED,
                OriginVectorRebuildTrigger.EMBEDDING_MODEL_CHANGED,
            ]
        )
        is True
    )
    assert origin_vector_rebuild_required([]) is False


def test_origin_vector_fallback_messages_encode_runtime_behavior() -> None:
    """Fallback diagnostics keep exact rules and FTS as the runtime baseline."""

    assert (
        origin_vector_fallback_message(
            manifest_vector_index_path=None,
            index_exists=False,
            embedding_provider=EmbeddingProvider.DISABLED,
        )
        == (
            "Origin vector retrieval disabled for this corpus; exact rules and "
            "FTS treaty text were used."
        )
    )
    assert (
        origin_vector_fallback_message(
            manifest_vector_index_path="origin-chroma",
            index_exists=False,
            embedding_provider=EmbeddingProvider.OPENAI,
        )
        == (
            "Origin vector index configured but unavailable; exact rules and "
            "FTS treaty text were used."
        )
    )
    assert (
        origin_vector_fallback_message(
            manifest_vector_index_path="origin-chroma",
            index_exists=True,
            embedding_provider=EmbeddingProvider.DISABLED,
        )
        == (
            "Origin vector index present but embeddings are disabled; exact "
            "rules and FTS treaty text were used."
        )
    )
    assert (
        origin_vector_fallback_message(
            manifest_vector_index_path="origin-chroma",
            index_exists=True,
            embedding_provider=EmbeddingProvider.OLLAMA,
        )
        is None
    )
