"""Validation helpers for the regulatory content runtime bundle."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, Field

DEFAULT_MINIMUM_TABLE_COUNTS: dict[str, int] = {
    "content_manifest": 1,
    "source_documents": 1,
    "nomenclature_nodes": 1,
    "explanatory_notes": 1,
    "taric_measures": 1,
    "trade_agreements": 1,
    "agreement_aliases": 1,
    "agreement_articles": 1,
    "origin_psr_rules": 1,
    "origin_core_rules": 1,
    "origin_content_chunks": 1,
    "origin_content_chunks_fts": 1,
}


class TableCountCheck(BaseModel):
    """Table-count validation result.

    Args:
        table: SQLite table name.
        count: Number of rows found, if the table was readable.
        minimum: Minimum expected row count.
        ok: Whether the table met the minimum count.
        error: Optional read error.
    """

    table: str
    count: int | None = None
    minimum: int
    ok: bool
    error: str | None = None


class SourceChecksumCheck(BaseModel):
    """Manifest checksum validation result.

    Args:
        source_key: Source key from the manifest.
        expected_sha256: Expected SHA-256 from the manifest.
        actual_sha256: Actual SHA-256 calculated from disk.
        exists: Whether the source file exists in the provided data directory.
        ok: Whether the checksum is present and matches.
    """

    source_key: str
    expected_sha256: str
    actual_sha256: str | None = None
    exists: bool
    ok: bool


class ContentBundleDiagnostics(BaseModel):
    """Diagnostic report for the regulatory content runtime bundle.

    Args:
        db_path: Validated SQLite bundle path.
        manifest_path: Validated manifest path.
        corpus_version: Corpus version from the manifest, if readable.
        schema_version: Schema version from the manifest, if readable.
        content_db_schema_version: Runtime content DB schema version.
        build_timestamp: Build timestamp from the manifest, if readable.
        origin_chunk_count: Origin chunk count reported by the manifest.
        origin_fts_count: Origin FTS count reported by the manifest.
        origin_vector_index_path: Optional vector index path from the manifest.
        table_checks: Per-table count checks.
        source_checksum_checks: Per-source checksum checks.
        errors: Validation errors that should fail CI/startup checks.
    """

    db_path: str
    manifest_path: str
    corpus_version: str | None = None
    schema_version: str | None = None
    content_db_schema_version: str | None = None
    build_timestamp: str | None = None
    origin_chunk_count: int | None = None
    origin_fts_count: int | None = None
    origin_vector_index_path: str | None = None
    table_checks: list[TableCountCheck] = Field(default_factory=list)
    source_checksum_checks: list[SourceChecksumCheck] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Return whether all checks passed.

        Returns:
            True when no errors, table failures, or checksum failures exist.
        """

        return (
            not self.errors
            and all(check.ok for check in self.table_checks)
            and all(check.ok for check in self.source_checksum_checks)
        )


def validate_content_bundle(
    db_path: str | Path,
    manifest_path: str | Path,
    data_dir: str | Path | None = None,
    minimum_table_counts: Mapping[str, int] | None = None,
) -> ContentBundleDiagnostics:
    """Validate the SQLite content bundle and manifest.

    Args:
        db_path: Path to ``content.db``.
        manifest_path: Path to ``manifest.json``.
        data_dir: Optional source-data root used to re-check manifest checksums.
        minimum_table_counts: Optional per-table minimum row counts.

    Returns:
        Content-bundle diagnostics suitable for CI artifacts.
    """

    resolved_db_path = Path(db_path)
    resolved_manifest_path = Path(manifest_path)
    table_minimums = dict(minimum_table_counts or DEFAULT_MINIMUM_TABLE_COUNTS)
    diagnostics = ContentBundleDiagnostics(
        db_path=str(resolved_db_path),
        manifest_path=str(resolved_manifest_path),
    )

    manifest_payload = _read_manifest_payload(resolved_manifest_path, diagnostics)
    if manifest_payload is not None:
        diagnostics.corpus_version = _optional_text(manifest_payload.get("corpus_version"))
        diagnostics.schema_version = _optional_text(manifest_payload.get("schema_version"))
        diagnostics.content_db_schema_version = _optional_text(
            manifest_payload.get("content_db_schema_version")
        )
        diagnostics.build_timestamp = _optional_text(manifest_payload.get("build_timestamp"))
        diagnostics.origin_chunk_count = _optional_int(manifest_payload.get("origin_chunk_count"))
        diagnostics.origin_fts_count = _optional_int(manifest_payload.get("origin_fts_count"))
        diagnostics.origin_vector_index_path = _optional_text(
            manifest_payload.get("origin_vector_index_path")
        )
        if data_dir is not None:
            diagnostics.source_checksum_checks = _validate_source_checksums(
                Path(data_dir),
                manifest_payload,
            )

    diagnostics.table_checks = _validate_table_counts(resolved_db_path, table_minimums)
    diagnostics.errors.extend(
        check.error or f"{check.table} has {check.count}; expected at least {check.minimum}"
        for check in diagnostics.table_checks
        if not check.ok
    )
    diagnostics.errors.extend(
        f"Checksum mismatch or missing source: {check.source_key}"
        for check in diagnostics.source_checksum_checks
        if not check.ok
    )
    return diagnostics


def _read_manifest_payload(
    manifest_path: Path,
    diagnostics: ContentBundleDiagnostics,
) -> dict[str, object] | None:
    if not manifest_path.exists():
        diagnostics.errors.append(f"Manifest not found: {manifest_path}")
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        diagnostics.errors.append(f"Manifest is not valid JSON: {exc}")
        return None
    if not isinstance(payload, dict):
        diagnostics.errors.append("Manifest root must be a JSON object")
        return None
    return payload


def _validate_table_counts(
    db_path: Path,
    minimums: Mapping[str, int],
) -> list[TableCountCheck]:
    if not db_path.exists():
        return [
            TableCountCheck(
                table=table,
                minimum=minimum,
                ok=False,
                error=f"Database not found: {db_path}",
            )
            for table, minimum in minimums.items()
        ]

    conn = sqlite3.connect(db_path)
    try:
        checks: list[TableCountCheck] = []
        for table, minimum in minimums.items():
            try:
                count = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                checks.append(
                    TableCountCheck(
                        table=table,
                        count=count,
                        minimum=minimum,
                        ok=count >= minimum,
                    )
                )
            except sqlite3.Error as exc:
                checks.append(
                    TableCountCheck(
                        table=table,
                        minimum=minimum,
                        ok=False,
                        error=f"Cannot read table {table}: {exc}",
                    )
                )
        return checks
    finally:
        conn.close()


def _validate_source_checksums(
    data_dir: Path,
    manifest_payload: Mapping[str, object],
) -> list[SourceChecksumCheck]:
    checksums = manifest_payload.get("source_checksums")
    if not isinstance(checksums, Mapping):
        return []

    checks: list[SourceChecksumCheck] = []
    for source_key, expected_value in checksums.items():
        if not isinstance(source_key, str) or not isinstance(expected_value, str):
            continue
        source_path = Path(source_key)
        if not source_path.is_absolute():
            source_path = data_dir / source_key
        exists = source_path.exists()
        actual = _sha256(source_path) if exists else None
        checks.append(
            SourceChecksumCheck(
                source_key=source_key,
                expected_sha256=expected_value,
                actual_sha256=actual,
                exists=exists,
                ok=exists and actual == expected_value,
            )
        )
    return checks


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
