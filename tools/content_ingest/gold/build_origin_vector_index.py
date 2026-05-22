"""Build the optional Chroma index for origin treaty content chunks."""

from __future__ import annotations

import argparse
import asyncio
import gc
import hashlib
import json
import shutil
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.config import EmbeddingProvider, get_config  # noqa: E402
from customs_assistant.core.embedding_providers import (  # noqa: E402
    EmbeddingProviderError,
    get_embedding_provider,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

ORIGIN_VECTOR_COLLECTION = "origin_content_chunks"
ORIGIN_VECTOR_INDEX_MANIFEST = "origin_vector_index_manifest.json"
ORIGIN_VECTOR_INDEX_VERSION = "origin-chroma-v1"

ChromaMetadataValue = str | int | float | bool


class OriginVectorChunk(BaseModel):
    """Origin content chunk prepared for Chroma indexing.

    Args:
        chunk_id: Stable chunk identifier from ``content.db``.
        agreement_slug: Canonical agreement slug.
        content_type: Chunk family such as article or core_rule.
        title: Optional title for search context.
        text: Chunk text to embed and store as the Chroma document.
        source_document_id: Optional source document row ID.
        citation_anchor: Optional source citation anchor.
        checksum: Full SHA-256 checksum of the chunk text.
    """

    chunk_id: str
    agreement_slug: str
    content_type: str
    title: str | None = None
    text: str
    source_document_id: int | None = None
    citation_anchor: str | None = None
    checksum: str

    def embedding_text(self) -> str:
        """Render stable text used for embedding.

        Returns:
            Text combining retrieval metadata and chunk body.
        """

        parts = [
            f"Agreement: {self.agreement_slug}",
            f"Content type: {self.content_type}",
        ]
        if self.title:
            parts.append(f"Title: {self.title}")
        if self.citation_anchor:
            parts.append(f"Citation: {self.citation_anchor}")
        parts.append(self.text)
        return "\n".join(parts)

    def chroma_metadata(self) -> dict[str, ChromaMetadataValue]:
        """Return metadata values accepted by Chroma.

        Returns:
            Scalar metadata for filtering and provenance.
        """

        metadata: dict[str, ChromaMetadataValue] = {
            "agreement_slug": self.agreement_slug,
            "content_type": self.content_type,
            "checksum": self.checksum,
        }
        if self.title:
            metadata["title"] = self.title
        if self.citation_anchor:
            metadata["citation_anchor"] = self.citation_anchor
        if self.source_document_id is not None:
            metadata["source_document_id"] = self.source_document_id
        return metadata


class OriginVectorIndexBuildResult(BaseModel):
    """Summary of a completed origin vector-index build.

    Args:
        content_db_path: Source ``content.db`` path.
        index_path: Chroma persistent index directory.
        manifest_path: Updated manifest path, if manifest updates were enabled.
        collection_name: Chroma collection name.
        chunk_count: Number of indexed origin chunks.
        chunk_manifest_checksum: Digest over ordered chunk IDs and checksums.
        index_checksum: Deterministic digest over files in the index directory.
        vector_index_version: Version label written to manifests.
        manifest_vector_index_path: Path value written to the content manifest.
        embedding_provider: Embedding provider used to generate the index.
        embedding_model: Embedding model used by the configured provider.
    """

    content_db_path: str
    index_path: str
    manifest_path: str | None
    collection_name: str
    chunk_count: int
    chunk_manifest_checksum: str
    index_checksum: str
    vector_index_version: str
    manifest_vector_index_path: str | None
    embedding_provider: str
    embedding_model: str


async def build_origin_vector_index(
    content_db_path: str | Path,
    output_dir: str | Path,
    manifest_path: str | Path | None = None,
    batch_size: int = 64,
    collection_name: str = ORIGIN_VECTOR_COLLECTION,
    vector_index_version: str | None = None,
    manifest_vector_index_path: str | Path | None = None,
    update_manifest: bool = True,
    replace: bool = False,
    embedding_provider: EmbeddingProvider | str | None = None,
    embedding_model: str | None = None,
    ollama_base_url: str | None = None,
) -> OriginVectorIndexBuildResult:
    """Build a Chroma origin index from ``content.db`` chunks.

    Args:
        content_db_path: Source regulatory content SQLite database.
        output_dir: Directory where the persistent Chroma index should be stored.
        manifest_path: Optional content manifest to update. Defaults to the
            ``manifest.json`` next to ``content.db``.
        batch_size: Number of chunks embedded per provider call.
        collection_name: Chroma collection name to create.
        vector_index_version: Version label to write to manifests.
        manifest_vector_index_path: Optional path value to write to the content
            manifest. Defaults to a path relative to ``manifest_path`` when
            possible.
        update_manifest: Whether to update ``manifest.json`` and the SQLite
            ``content_manifest`` row.
        replace: Whether to replace an existing non-empty output directory.
        embedding_provider: Optional provider override: ``openai`` or ``ollama``.
        embedding_model: Optional embedding model override.
        ollama_base_url: Optional Ollama host override.

    Returns:
        Build result including index checksum and manifest path.

    Raises:
        EmbeddingProviderError: If embeddings are disabled or unavailable.
        FileNotFoundError: If ``content_db_path`` or requested manifest is missing.
        RuntimeError: If Chroma is unavailable.
        ValueError: If chunk data or arguments are invalid.
    """

    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    resolved_db_path = Path(content_db_path)
    if not resolved_db_path.exists():
        raise FileNotFoundError(f"content.db not found: {resolved_db_path}")

    resolved_manifest_path = (
        Path(manifest_path) if manifest_path is not None else resolved_db_path.with_name("manifest.json")
    )
    resolved_index_path = Path(output_dir)
    chunks = _load_origin_chunks(resolved_db_path)
    if not chunks:
        raise ValueError("No origin_content_chunks rows are available to index")

    provider = get_embedding_provider(
        provider=embedding_provider,
        model=embedding_model,
        ollama_base_url=ollama_base_url,
    )
    _prepare_index_dir(resolved_index_path, replace=replace)

    try:
        import chromadb
    except ImportError as exc:
        raise RuntimeError("chromadb is required to build the origin vector index") from exc

    client = chromadb.PersistentClient(path=str(resolved_index_path))
    collection = client.get_or_create_collection(
        collection_name,
        metadata={"hnsw:space": "cosine"},
    )
    for batch in _batched(chunks, batch_size):
        texts = [chunk.embedding_text() for chunk in batch]
        embeddings = await provider.embed_texts(texts)
        if len(embeddings) != len(batch):
            raise EmbeddingProviderError(
                "Embedding provider returned a different number of vectors than inputs"
            )
        collection.upsert(
            ids=[chunk.chunk_id for chunk in batch],
            embeddings=embeddings,
            documents=[chunk.text for chunk in batch],
            metadatas=[chunk.chroma_metadata() for chunk in batch],
        )

    chunk_manifest_checksum = _chunk_manifest_checksum(chunks)
    version = vector_index_version or ORIGIN_VECTOR_INDEX_VERSION
    _write_index_manifest(
        resolved_index_path,
        content_db_path=resolved_db_path,
        collection_name=collection_name,
        chunks=chunks,
        chunk_manifest_checksum=chunk_manifest_checksum,
        vector_index_version=version,
        embedding_provider=provider.provider.value,
        embedding_model=provider.model,
    )
    del collection
    del client
    gc.collect()

    index_checksum = _sha256_tree(resolved_index_path)
    manifest_index_path = (
        str(manifest_vector_index_path)
        if manifest_vector_index_path is not None
        else _path_for_manifest(resolved_index_path, resolved_manifest_path)
    )
    if update_manifest:
        if not resolved_manifest_path.exists():
            raise FileNotFoundError(f"manifest.json not found: {resolved_manifest_path}")
        _update_manifest_json(
            resolved_manifest_path,
            origin_vector_index_path=manifest_index_path,
            origin_vector_index_checksum=index_checksum,
            origin_vector_index_version=version,
        )
        _update_content_db_manifest(
            resolved_db_path,
            origin_vector_index_path=manifest_index_path,
            origin_vector_index_checksum=index_checksum,
            origin_vector_index_version=version,
        )

    return OriginVectorIndexBuildResult(
        content_db_path=str(resolved_db_path),
        index_path=str(resolved_index_path),
        manifest_path=str(resolved_manifest_path) if update_manifest else None,
        collection_name=collection_name,
        chunk_count=len(chunks),
        chunk_manifest_checksum=chunk_manifest_checksum,
        index_checksum=index_checksum,
        vector_index_version=version,
        manifest_vector_index_path=manifest_index_path if update_manifest else None,
        embedding_provider=provider.provider.value,
        embedding_model=provider.model,
    )


def main() -> int:
    """Run the vector-index builder CLI.

    Returns:
        Process exit code.
    """

    config = get_config()
    default_content_dir = Path(config.regulatory_content_dir)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--content-db",
        default=str(default_content_dir / "content.db"),
        help="Path to the source content.db",
    )
    parser.add_argument(
        "--manifest",
        default=str(default_content_dir / "manifest.json"),
        help="Path to the content manifest to update",
    )
    parser.add_argument(
        "--output-dir",
        default=str(default_content_dir / "origin-chroma"),
        help="Directory where the Chroma origin index should be written",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=64,
        help="Number of chunks to embed per provider call",
    )
    parser.add_argument(
        "--collection-name",
        default=ORIGIN_VECTOR_COLLECTION,
        help="Chroma collection name",
    )
    parser.add_argument(
        "--index-version",
        default=ORIGIN_VECTOR_INDEX_VERSION,
        help="Vector-index version label to write to the manifest",
    )
    parser.add_argument(
        "--manifest-vector-index-path",
        help="Path value to store in manifest.json; defaults to a relative path",
    )
    parser.add_argument(
        "--no-manifest-update",
        action="store_true",
        help="Build the index without updating manifest.json or content_manifest",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing non-empty output directory",
    )
    parser.add_argument(
        "--embedding-provider",
        choices=[EmbeddingProvider.OPENAI.value, EmbeddingProvider.OLLAMA.value],
        help=(
            "Embedding provider for this build. Defaults to "
            "CUSTOMS_EMBEDDING_PROVIDER."
        ),
    )
    parser.add_argument(
        "--embedding-model",
        help="Embedding model for this build. Defaults to CUSTOMS_EMBEDDING_MODEL.",
    )
    parser.add_argument(
        "--ollama-base-url",
        help="Ollama base URL for this build. Defaults to CUSTOMS_OLLAMA_BASE_URL.",
    )
    args = parser.parse_args()

    result = asyncio.run(
        build_origin_vector_index(
            content_db_path=args.content_db,
            output_dir=args.output_dir,
            manifest_path=args.manifest,
            batch_size=args.batch_size,
            collection_name=args.collection_name,
            vector_index_version=args.index_version,
            manifest_vector_index_path=args.manifest_vector_index_path,
            update_manifest=not args.no_manifest_update,
            replace=args.replace,
            embedding_provider=args.embedding_provider,
            embedding_model=args.embedding_model,
            ollama_base_url=args.ollama_base_url,
        )
    )
    print(json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True))
    return 0


def _load_origin_chunks(content_db_path: Path) -> list[OriginVectorChunk]:
    conn = sqlite3.connect(content_db_path)
    conn.row_factory = sqlite3.Row
    try:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name = 'origin_content_chunks'"
        ).fetchone()
        if table is None:
            raise ValueError("content.db does not contain origin_content_chunks")
        rows = conn.execute(
            "SELECT chunk_id, agreement_slug, content_type, title, text, "
            "source_document_id, citation_anchor, checksum "
            "FROM origin_content_chunks "
            "WHERE text IS NOT NULL AND trim(text) != '' "
            "ORDER BY agreement_slug, content_type, chunk_id"
        ).fetchall()
    finally:
        conn.close()

    return [
        OriginVectorChunk(
            chunk_id=str(row["chunk_id"]),
            agreement_slug=str(row["agreement_slug"]),
            content_type=str(row["content_type"]),
            title=_optional_text(row["title"]),
            text=str(row["text"]),
            source_document_id=_optional_int(row["source_document_id"]),
            citation_anchor=_optional_text(row["citation_anchor"]),
            checksum=str(row["checksum"]),
        )
        for row in rows
    ]


def _prepare_index_dir(index_path: Path, replace: bool) -> None:
    if index_path.exists() and not index_path.is_dir():
        raise ValueError(f"Output path exists and is not a directory: {index_path}")
    if index_path.exists() and any(index_path.iterdir()):
        if not replace:
            raise ValueError(
                f"Output directory is not empty: {index_path}. Use --replace to rebuild it."
            )
        _assert_safe_replace_path(index_path)
        shutil.rmtree(index_path)
    index_path.mkdir(parents=True, exist_ok=True)


def _assert_safe_replace_path(index_path: Path) -> None:
    resolved = index_path.resolve()
    if len(resolved.parts) < 3:
        raise ValueError(f"Refusing to replace unsafe output directory: {resolved}")


def _batched(
    chunks: Sequence[OriginVectorChunk],
    batch_size: int,
) -> Iterator[list[OriginVectorChunk]]:
    for start in range(0, len(chunks), batch_size):
        yield list(chunks[start : start + batch_size])


def _write_index_manifest(
    index_path: Path,
    content_db_path: Path,
    collection_name: str,
    chunks: Sequence[OriginVectorChunk],
    chunk_manifest_checksum: str,
    vector_index_version: str,
    embedding_provider: str,
    embedding_model: str,
) -> None:
    payload = {
        "build_timestamp": datetime.now(UTC).isoformat(),
        "chunk_count": len(chunks),
        "chunk_manifest_checksum": chunk_manifest_checksum,
        "collection_name": collection_name,
        "content_db_path": str(content_db_path),
        "embedding_provider": embedding_provider,
        "embedding_model": embedding_model,
        "id_strategy": "content.db chunk_id with full text checksum metadata",
        "vector_index_version": vector_index_version,
    }
    (index_path / ORIGIN_VECTOR_INDEX_MANIFEST).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _update_manifest_json(
    manifest_path: Path,
    origin_vector_index_path: str,
    origin_vector_index_checksum: str,
    origin_vector_index_version: str,
) -> None:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("manifest.json root must be an object")
    payload["origin_vector_index_path"] = origin_vector_index_path
    payload["origin_vector_index_checksum"] = origin_vector_index_checksum
    payload["origin_vector_index_version"] = origin_vector_index_version
    manifest_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _update_content_db_manifest(
    content_db_path: Path,
    origin_vector_index_path: str,
    origin_vector_index_checksum: str,
    origin_vector_index_version: str,
) -> None:
    conn = sqlite3.connect(content_db_path)
    try:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'content_manifest'"
        ).fetchone()
        if table is None:
            return
        columns = {
            str(row[1])
            for row in conn.execute("PRAGMA table_info(content_manifest)").fetchall()
        }
        values_by_column = {
            "origin_vector_index_path": origin_vector_index_path,
            "origin_vector_index_checksum": origin_vector_index_checksum,
            "origin_vector_index_version": origin_vector_index_version,
        }
        assignments = [
            f"{column} = ?"
            for column in values_by_column
            if column in columns
        ]
        if not assignments:
            return
        values = [
            values_by_column[column]
            for column in values_by_column
            if column in columns
        ]
        conn.execute(f"UPDATE content_manifest SET {', '.join(assignments)}", tuple(values))
        conn.commit()
    finally:
        conn.close()


def _path_for_manifest(index_path: Path, manifest_path: Path) -> str:
    try:
        return index_path.resolve().relative_to(manifest_path.parent.resolve()).as_posix()
    except ValueError:
        return str(index_path)


def _chunk_manifest_checksum(chunks: Sequence[OriginVectorChunk]) -> str:
    digest = hashlib.sha256()
    for chunk in chunks:
        digest.update(chunk.chunk_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(chunk.checksum.encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _sha256_tree(path: Path) -> str:
    if path.is_file():
        return _sha256(path)
    digest = hashlib.sha256()
    for child in sorted(item for item in path.rglob("*") if item.is_file()):
        relative = child.relative_to(path).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256(child).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    raise SystemExit(main())
