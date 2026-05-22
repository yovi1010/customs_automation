"""Tests for optional origin Chroma vector-index production support."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

from customs_assistant.core.content.repository import ContentRepository
from customs_assistant.core.content.validation import validate_content_bundle
from customs_assistant.origin.hybrid_retriever import OriginHybridRetriever
from tools.content_ingest.gold import build_origin_vector_index as builder

if TYPE_CHECKING:
    from collections.abc import Sequence


class FakeEmbeddingProvider:
    """Deterministic embedding provider for unit tests."""

    def __init__(
        self,
        provider: builder.EmbeddingProvider = builder.EmbeddingProvider.OPENAI,
        model: str = "fake-embedding-model",
    ) -> None:
        self.provider = provider
        self.model = model

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed texts without external API calls.

        Args:
            texts: Text values to embed.

        Returns:
            Deterministic two-dimensional vectors.
        """

        return [[float(len(text)), float(index + 1)] for index, text in enumerate(texts)]


class FakeCollection:
    """Minimal Chroma collection test double."""

    def __init__(self, index_path: Path) -> None:
        self.index_path = index_path
        self.ids: list[str] = []
        self.metadatas: list[dict[str, builder.ChromaMetadataValue]] = []

    def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, builder.ChromaMetadataValue]],
    ) -> None:
        """Record upsert payloads and write a deterministic index file.

        Args:
            ids: Chroma document IDs.
            embeddings: Embedding vectors.
            documents: Stored document text.
            metadatas: Chroma metadata payloads.
        """

        assert len(ids) == len(embeddings) == len(documents) == len(metadatas)
        self.ids.extend(ids)
        self.metadatas.extend(metadatas)
        payload = {"ids": self.ids, "metadatas": self.metadatas}
        (self.index_path / "fake_chroma_payload.json").write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


class FakeClient:
    """Minimal Chroma persistent client test double."""

    instances: list[FakeClient] = []

    def __init__(self, path: str) -> None:
        self.index_path = Path(path)
        self.collection = FakeCollection(self.index_path)
        self.collection_name: str | None = None
        FakeClient.instances.append(self)

    def get_or_create_collection(
        self,
        name: str,
        metadata: dict[str, str],
    ) -> FakeCollection:
        """Return the fake collection.

        Args:
            name: Requested collection name.
            metadata: Collection metadata.

        Returns:
            Fake collection instance.
        """

        assert metadata["hnsw:space"] == "cosine"
        self.collection_name = name
        return self.collection


@pytest.fixture(autouse=True)
def _reset_fake_client() -> None:
    FakeClient.instances.clear()


def _install_fake_chroma(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_module = ModuleType("chromadb")
    fake_module.PersistentClient = FakeClient
    monkeypatch.setitem(sys.modules, "chromadb", fake_module)


def _create_origin_content_db(tmp_path: Path) -> tuple[Path, Path]:
    db_path = tmp_path / "content.db"
    manifest_path = tmp_path / "manifest.json"
    first_text = "Proof of origin may be provided by an origin declaration."
    second_text = "Goods must satisfy direct transport and non-alteration rules."
    first_checksum = hashlib.sha256(first_text.encode("utf-8")).hexdigest()
    second_checksum = hashlib.sha256(second_text.encode("utf-8")).hexdigest()

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE content_manifest (
                corpus_version TEXT NOT NULL,
                build_timestamp TEXT NOT NULL,
                source_checksums TEXT NOT NULL,
                schema_version TEXT NOT NULL,
                content_db_schema_version TEXT,
                origin_chunk_count INTEGER NOT NULL DEFAULT 0,
                origin_fts_count INTEGER NOT NULL DEFAULT 0,
                origin_vector_index_path TEXT,
                origin_vector_index_checksum TEXT,
                origin_vector_index_version TEXT
            );
            CREATE TABLE origin_content_chunks (
                chunk_id TEXT PRIMARY KEY,
                agreement_slug TEXT NOT NULL,
                content_type TEXT NOT NULL,
                title TEXT,
                text TEXT NOT NULL,
                source_document_id INTEGER,
                citation_anchor TEXT,
                checksum TEXT NOT NULL,
                metadata TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO content_manifest "
            "(corpus_version, build_timestamp, source_checksums, schema_version, "
            "content_db_schema_version, origin_chunk_count, origin_fts_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "test-corpus",
                "2026-05-20T00:00:00+00:00",
                "{}",
                "2",
                "2",
                2,
                2,
            ),
        )
        conn.executemany(
            "INSERT INTO origin_content_chunks "
            "(chunk_id, agreement_slug, content_type, title, text, "
            "source_document_id, citation_anchor, checksum, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    f"fixture:article:proof:1:{first_checksum[:12]}",
                    "fixture",
                    "article",
                    "Proof",
                    first_text,
                    10,
                    "article-1",
                    first_checksum,
                    "{}",
                ),
                (
                    f"fixture:core_rule:transport:1:{second_checksum[:12]}",
                    "fixture",
                    "core_rule",
                    "Transport",
                    second_text,
                    11,
                    "direct-transport",
                    second_checksum,
                    "{}",
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    manifest_path.write_text(
        json.dumps(
            {
                "build_timestamp": "2026-05-20T00:00:00+00:00",
                "content_db_schema_version": "2",
                "corpus_version": "test-corpus",
                "db_path": str(db_path),
                "origin_chunk_count": 2,
                "origin_fts_count": 2,
                "schema_version": "2",
                "source_checksums": {},
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return db_path, manifest_path


@pytest.mark.asyncio
async def test_build_origin_vector_index_updates_manifest_and_checksum(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Vector builder indexes chunks and writes manifest checksum metadata."""

    db_path, manifest_path = _create_origin_content_db(tmp_path)
    index_path = tmp_path / "origin-chroma"
    _install_fake_chroma(monkeypatch)
    captured_provider_kwargs: dict[str, object] = {}

    def fake_get_embedding_provider(**kwargs: object) -> FakeEmbeddingProvider:
        captured_provider_kwargs.update(kwargs)
        return FakeEmbeddingProvider(
            provider=builder.EmbeddingProvider.OLLAMA,
            model="nomic-embed-text",
        )

    monkeypatch.setattr(
        builder,
        "get_embedding_provider",
        fake_get_embedding_provider,
    )

    result = await builder.build_origin_vector_index(
        content_db_path=db_path,
        output_dir=index_path,
        manifest_path=manifest_path,
        batch_size=1,
        vector_index_version="test-vector-v1",
        embedding_provider=builder.EmbeddingProvider.OLLAMA,
        embedding_model="nomic-embed-text",
        ollama_base_url="http://ollama.test:11434",
    )

    assert result.chunk_count == 2
    assert result.manifest_vector_index_path == "origin-chroma"
    assert result.embedding_provider == builder.EmbeddingProvider.OLLAMA.value
    assert result.embedding_model == "nomic-embed-text"
    assert result.index_checksum
    assert captured_provider_kwargs == {
        "provider": builder.EmbeddingProvider.OLLAMA,
        "model": "nomic-embed-text",
        "ollama_base_url": "http://ollama.test:11434",
    }
    assert FakeClient.instances[0].collection_name == builder.ORIGIN_VECTOR_COLLECTION
    assert FakeClient.instances[0].collection.ids == [
        row.chunk_id for row in builder._load_origin_chunks(db_path)
    ]
    assert all(
        "checksum" in metadata
        for metadata in FakeClient.instances[0].collection.metadatas
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["origin_vector_index_path"] == "origin-chroma"
    assert manifest["origin_vector_index_checksum"] == result.index_checksum
    assert manifest["origin_vector_index_version"] == "test-vector-v1"
    sidecar_manifest = json.loads(
        (index_path / builder.ORIGIN_VECTOR_INDEX_MANIFEST).read_text(encoding="utf-8")
    )
    assert sidecar_manifest["embedding_provider"] == builder.EmbeddingProvider.OLLAMA.value
    assert sidecar_manifest["embedding_model"] == "nomic-embed-text"

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT origin_vector_index_path, origin_vector_index_checksum, "
            "origin_vector_index_version FROM content_manifest"
        ).fetchone()
    finally:
        conn.close()
    assert row == ("origin-chroma", result.index_checksum, "test-vector-v1")

    diagnostics = validate_content_bundle(
        db_path,
        manifest_path,
        minimum_table_counts={
            "content_manifest": 1,
            "origin_content_chunks": 2,
        },
    )
    assert diagnostics.ok is True
    assert diagnostics.vector_index_check.ok is True
    assert diagnostics.vector_index_check.actual_sha256 == result.index_checksum


@pytest.mark.asyncio
async def test_hybrid_retriever_resolves_relative_vector_paths_from_manifest(
    tmp_path: Path,
) -> None:
    """Relative vector paths are resolved beside manifest.json and remain optional."""

    db_path = tmp_path / "content.db"
    db_path.touch()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "build_timestamp": "2026-05-20T00:00:00+00:00",
                "corpus_version": "test-corpus",
                "origin_vector_index_path": "origin-chroma",
                "schema_version": "2",
                "source_checksums": {},
            }
        ),
        encoding="utf-8",
    )
    retriever = OriginHybridRetriever(
        ContentRepository(db_path, manifest_path),
        agreement_names={"fixture": "Fixture"},
    )

    chunks = await retriever._query_vector_chunks("proof of origin", "fixture", 3)

    assert chunks == []
    assert retriever.diagnostics == [
        f"Origin vector index configured but missing: {tmp_path / 'origin-chroma'}"
    ]
