"""Build an optional Chroma vector sidecar for BTI product retrieval."""

from __future__ import annotations

import argparse
import asyncio
import gc
import hashlib
import json
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
from pydantic import BaseModel

from customs_assistant.core.config import EmbeddingProvider, get_config
from customs_assistant.core.embedding_providers import (
    EmbeddingProviderError,
    get_embedding_provider,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

logger = logging.getLogger(__name__)

BTI_VECTOR_COLLECTION = "bti_decisions"
BTI_VECTOR_INDEX_MANIFEST = "bti_vector_index_manifest.json"
BTI_VECTOR_INDEX_VERSION = "bti-chroma-v1"

ChromaMetadataValue = str | int | float | bool


class BTIVectorRecord(BaseModel):
    """BTI decision row prepared for vector indexing.

    Args:
        bti_reference: Official BTI reference.
        issuing_country: Issuing customs authority country.
        nomenclature_code: HS/CN/TARIC code from the BTI.
        description_of_goods: Product description to embed.
        classification_justification: Legal/classification justification text.
        keywords: Optional BTI keywords.
        start_date: Start date of validity.
        end_date: End date of validity.
        status: Source status, expected to be active for indexed rows.
        language: BTI language.
        date_of_issue: Date of issue.
        source_file: Source CSV path captured in DuckDB.
        checksum: Full SHA-256 checksum over retrieval text.
    """

    bti_reference: str
    issuing_country: str
    nomenclature_code: str
    description_of_goods: str
    classification_justification: str
    keywords: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    status: str | None = None
    language: str | None = None
    date_of_issue: str | None = None
    source_file: str | None = None
    checksum: str

    def document_id(self) -> str:
        """Return a stable Chroma document ID.

        Returns:
            BTI reference or a checksum-backed fallback ID.
        """

        return self.bti_reference or f"bti:{self.checksum[:16]}"

    def embedding_text(self) -> str:
        """Render stable text used for BTI embeddings.

        Returns:
            Text combining product, legal, and code context.
        """

        parts = [
            f"BTI reference: {self.bti_reference}",
            f"Issuing country: {self.issuing_country}",
            f"Nomenclature code: {self.nomenclature_code}",
        ]
        if self.language:
            parts.append(f"Language: {self.language}")
        if self.keywords:
            parts.append(f"Keywords: {self.keywords}")
        if self.description_of_goods:
            parts.append(f"Goods: {self.description_of_goods}")
        if self.classification_justification:
            parts.append(f"Justification: {self.classification_justification}")
        return "\n".join(parts)

    def chroma_metadata(self) -> dict[str, ChromaMetadataValue]:
        """Return scalar Chroma metadata for filtering and provenance.

        Returns:
            Chroma-compatible metadata payload.
        """

        metadata: dict[str, ChromaMetadataValue] = {
            "bti_reference": self.bti_reference,
            "issuing_country": self.issuing_country,
            "nomenclature_code": self.nomenclature_code,
            "status": self.status or "",
            "checksum": self.checksum,
        }
        if self.language:
            metadata["language"] = self.language
        if self.start_date:
            metadata["start_date"] = self.start_date
        if self.end_date:
            metadata["end_date"] = self.end_date
        if self.date_of_issue:
            metadata["date_of_issue"] = self.date_of_issue
        if self.source_file:
            metadata["source_file"] = self.source_file
        return metadata


class BTIVectorIndexBuildResult(BaseModel):
    """Summary of a completed BTI vector-index build.

    Args:
        bti_db_path: Source DuckDB BTI database path.
        index_path: Chroma persistent index directory.
        collection_name: Chroma collection name.
        record_count: Number of active BTIs indexed.
        record_manifest_checksum: Digest over ordered BTI references/checksums.
        index_checksum: Deterministic digest over the sidecar files.
        vector_index_version: Version label written to the sidecar manifest.
        embedding_provider: Embedding provider used to generate vectors.
        embedding_model: Embedding model used by the provider.
    """

    bti_db_path: str
    index_path: str
    collection_name: str
    record_count: int
    record_manifest_checksum: str
    index_checksum: str
    vector_index_version: str
    embedding_provider: str
    embedding_model: str


async def build_bti_vector_index(
    bti_db_path: str | Path,
    output_dir: str | Path | None = None,
    *,
    batch_size: int = 64,
    collection_name: str | None = None,
    vector_index_version: str | None = None,
    replace: bool = False,
    embedding_provider: EmbeddingProvider | str | None = None,
    embedding_model: str | None = None,
    ollama_base_url: str | None = None,
) -> BTIVectorIndexBuildResult:
    """Build a Chroma BTI index from active local EBTI rows.

    Args:
        bti_db_path: Source DuckDB database containing the ``bti`` table.
        output_dir: Directory where the persistent Chroma index is written.
        batch_size: Number of BTIs embedded per provider call.
        collection_name: Chroma collection name. Defaults to configuration.
        vector_index_version: Version label written to the sidecar manifest.
        replace: Whether to replace an existing non-empty index directory.
        embedding_provider: Optional embedding provider override.
        embedding_model: Optional embedding model override.
        ollama_base_url: Optional Ollama host override.

    Returns:
        Build result including record and index checksums.

    Raises:
        EmbeddingProviderError: If embeddings are disabled or unavailable.
        FileNotFoundError: If the BTI DuckDB file is missing.
        RuntimeError: If Chroma is unavailable.
        ValueError: If arguments or source rows are invalid.
    """

    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    config = get_config()
    resolved_db_path = Path(bti_db_path)
    if not resolved_db_path.exists():
        raise FileNotFoundError(f"BTI DuckDB not found: {resolved_db_path}")

    resolved_index_path = Path(output_dir or config.bti_vector_index_path)
    records = _load_active_bti_records(resolved_db_path)
    if not records:
        raise ValueError("No active BTI rows are available to index")

    provider = get_embedding_provider(
        provider=embedding_provider,
        model=embedding_model,
        ollama_base_url=ollama_base_url,
    )
    _prepare_index_dir(resolved_index_path, replace=replace)

    try:
        import chromadb
    except ImportError as exc:
        raise RuntimeError("chromadb is required to build the BTI vector index") from exc

    active_collection_name = collection_name or config.bti_vector_collection_name or BTI_VECTOR_COLLECTION
    client = chromadb.PersistentClient(path=str(resolved_index_path))
    collection = client.get_or_create_collection(
        active_collection_name,
        metadata={"hnsw:space": "cosine"},
    )
    for batch in _batched(records, batch_size):
        texts = [record.embedding_text() for record in batch]
        embeddings = await provider.embed_texts(texts)
        if len(embeddings) != len(batch):
            raise EmbeddingProviderError(
                "Embedding provider returned a different number of vectors than inputs"
            )
        collection.upsert(
            ids=[record.document_id() for record in batch],
            embeddings=embeddings,
            documents=[record.embedding_text() for record in batch],
            metadatas=[record.chroma_metadata() for record in batch],
        )

    record_manifest_checksum = _record_manifest_checksum(records)
    version = vector_index_version or BTI_VECTOR_INDEX_VERSION
    _write_index_manifest(
        resolved_index_path,
        bti_db_path=resolved_db_path,
        collection_name=active_collection_name,
        records=records,
        record_manifest_checksum=record_manifest_checksum,
        vector_index_version=version,
        embedding_provider=provider.provider.value,
        embedding_model=provider.model,
    )
    del collection
    del client
    gc.collect()

    index_checksum = _sha256_tree(resolved_index_path)
    return BTIVectorIndexBuildResult(
        bti_db_path=str(resolved_db_path),
        index_path=str(resolved_index_path),
        collection_name=active_collection_name,
        record_count=len(records),
        record_manifest_checksum=record_manifest_checksum,
        index_checksum=index_checksum,
        vector_index_version=version,
        embedding_provider=provider.provider.value,
        embedding_model=provider.model,
    )


def _load_active_bti_records(db_path: Path) -> list[BTIVectorRecord]:
    """Load active BTI rows from DuckDB for indexing.

    Args:
        db_path: Source DuckDB path.

    Returns:
        Active BTI vector records ordered by reference.

    Raises:
        duckdb.Error: If the source table cannot be queried.
    """

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT
                BTI_REFERENCE,
                ISSUING_COUNTRY,
                NOMENCLATURE_CODE,
                DESCRIPTION_OF_GOODS,
                CLASSIFICATION_JUSTIFICATION,
                KEYWORDS,
                START_DATE_OF_VALIDITY,
                END_DATE_OF_VALIDITY,
                STATUS,
                LANGUAGE,
                DATE_OF_ISSUE,
                source_file
            FROM bti
            WHERE UPPER(TRIM(COALESCE(STATUS, ''))) = 'VALID'
            ORDER BY BTI_REFERENCE
            """
        ).fetchall()
    finally:
        conn.close()

    records: list[BTIVectorRecord] = []
    for row in rows:
        text = "\n".join(str(value or "") for value in row[:6])
        checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
        records.append(
            BTIVectorRecord(
                bti_reference=str(row[0] or ""),
                issuing_country=str(row[1] or ""),
                nomenclature_code=str(row[2] or ""),
                description_of_goods=str(row[3] or ""),
                classification_justification=str(row[4] or ""),
                keywords=str(row[5]) if row[5] else None,
                start_date=str(row[6]) if row[6] else None,
                end_date=str(row[7]) if row[7] else None,
                status=str(row[8]) if row[8] else None,
                language=str(row[9]) if row[9] else None,
                date_of_issue=str(row[10]) if row[10] else None,
                source_file=str(row[11]) if row[11] else None,
                checksum=checksum,
            )
        )
    return records


def _prepare_index_dir(path: Path, *, replace: bool) -> None:
    """Prepare a Chroma output directory.

    Args:
        path: Directory to create.
        replace: Whether to remove an existing non-empty directory.

    Raises:
        ValueError: If the directory exists and replace is false.
    """

    if path.exists() and any(path.iterdir()):
        if not replace:
            raise ValueError(f"BTI vector index directory is not empty: {path}")
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def _batched(records: Sequence[BTIVectorRecord], batch_size: int) -> Iterator[list[BTIVectorRecord]]:
    """Yield records in fixed-size batches.

    Args:
        records: Records to split.
        batch_size: Maximum batch size.

    Yields:
        Batches of records.
    """

    for start in range(0, len(records), batch_size):
        yield list(records[start : start + batch_size])


def _record_manifest_checksum(records: Sequence[BTIVectorRecord]) -> str:
    """Return a digest over ordered BTI record IDs and checksums.

    Args:
        records: Indexed records.

    Returns:
        SHA-256 digest.
    """

    payload = "\n".join(f"{record.document_id()}:{record.checksum}" for record in records)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_index_manifest(
    index_path: Path,
    *,
    bti_db_path: Path,
    collection_name: str,
    records: Sequence[BTIVectorRecord],
    record_manifest_checksum: str,
    vector_index_version: str,
    embedding_provider: str,
    embedding_model: str,
) -> None:
    """Write BTI vector sidecar metadata.

    Args:
        index_path: Chroma index directory.
        bti_db_path: Source DuckDB path.
        collection_name: Chroma collection name.
        records: Indexed records.
        record_manifest_checksum: Digest of record IDs/checksums.
        vector_index_version: Version label.
        embedding_provider: Provider name.
        embedding_model: Embedding model.
    """

    manifest = {
        "bti_db_path": str(bti_db_path),
        "build_timestamp": datetime.now(UTC).isoformat(),
        "collection_name": collection_name,
        "embedding_model": embedding_model,
        "embedding_provider": embedding_provider,
        "record_count": len(records),
        "record_manifest_checksum": record_manifest_checksum,
        "vector_index_version": vector_index_version,
    }
    (index_path / BTI_VECTOR_INDEX_MANIFEST).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _sha256_tree(root: Path) -> str:
    """Return a deterministic digest over all files in a directory tree.

    Args:
        root: Directory to hash.

    Returns:
        SHA-256 digest over relative paths and file bytes.
    """

    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def main() -> int:
    """Run the BTI vector-index builder CLI.

    Returns:
        Process exit code.
    """

    config = get_config()
    parser = argparse.ArgumentParser(description="Build optional Chroma BTI vector index")
    parser.add_argument("--db-path", default=str(Path(config.data_path) / "bti.duckdb"))
    parser.add_argument("--output-dir", default=config.bti_vector_index_path)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--collection-name", default=config.bti_vector_collection_name)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()

    result = asyncio.run(
        build_bti_vector_index(
            args.db_path,
            args.output_dir,
            batch_size=args.batch_size,
            collection_name=args.collection_name,
            replace=args.replace,
        )
    )
    logger.info(
        "Built BTI vector index with %s active records at %s",
        result.record_count,
        result.index_path,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
