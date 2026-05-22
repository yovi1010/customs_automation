"""Tests for regulatory content bundle validation."""

import hashlib
import json
import sqlite3
from pathlib import Path

from customs_assistant.core.content.validation import validate_content_bundle

REQUIRED_TABLES = [
    "content_manifest",
    "source_documents",
    "nomenclature_nodes",
    "explanatory_notes",
    "taric_measures",
    "trade_agreements",
    "agreement_aliases",
    "agreement_articles",
    "origin_psr_rules",
    "origin_core_rules",
    "origin_content_chunks",
    "origin_content_chunks_fts",
]


def _create_minimal_bundle(tmp_path: Path) -> tuple[Path, Path, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    source = data_dir / "source.json"
    source.write_text('{"source": true}', encoding="utf-8")
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()

    db_path = tmp_path / "content.db"
    conn = sqlite3.connect(db_path)
    try:
        for table in REQUIRED_TABLES:
            conn.execute(f"CREATE TABLE {table} (value TEXT)")
            conn.execute(f"INSERT INTO {table} VALUES ('ok')")
        conn.commit()
    finally:
        conn.close()

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "corpus_version": "test",
                "schema_version": "1",
                "build_timestamp": "2026-05-19T00:00:00+00:00",
                "source_checksums": {"source.json": checksum},
            }
        ),
        encoding="utf-8",
    )
    return db_path, manifest_path, data_dir


def test_validate_content_bundle_passes_for_counts_and_checksums(tmp_path: Path) -> None:
    """Valid bundles pass table-count and checksum checks."""
    db_path, manifest_path, data_dir = _create_minimal_bundle(tmp_path)

    diagnostics = validate_content_bundle(db_path, manifest_path, data_dir=data_dir)

    assert diagnostics.ok is True
    assert diagnostics.corpus_version == "test"
    assert {check.table for check in diagnostics.table_checks} == set(REQUIRED_TABLES)
    assert diagnostics.source_checksum_checks[0].ok is True


def test_validate_content_bundle_flags_missing_table_and_source(tmp_path: Path) -> None:
    """Missing required content and missing sources fail validation."""
    db_path, manifest_path, data_dir = _create_minimal_bundle(tmp_path)
    (data_dir / "source.json").unlink()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM taric_measures")
        conn.commit()
    finally:
        conn.close()

    diagnostics = validate_content_bundle(db_path, manifest_path, data_dir=data_dir)

    assert diagnostics.ok is False
    assert any(check.table == "taric_measures" and not check.ok for check in diagnostics.table_checks)
    assert diagnostics.source_checksum_checks[0].exists is False
    assert diagnostics.blocking_issue_count >= 2


def test_validate_content_bundle_flags_manifest_and_vector_mismatches(tmp_path: Path) -> None:
    """Manifest row-count and optional vector-index mismatches fail validation."""
    db_path, manifest_path, data_dir = _create_minimal_bundle(tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["origin_chunk_count"] = 99
    manifest["origin_fts_count"] = 1
    manifest["origin_vector_index_path"] = "missing-chroma"
    manifest["row_counts"] = {"taric_measures": 99}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    diagnostics = validate_content_bundle(db_path, manifest_path, data_dir=data_dir)

    assert diagnostics.ok is False
    assert diagnostics.manifest_row_counts["taric_measures"] == 99
    assert diagnostics.vector_index_check.exists is False
    assert any("origin_chunk_count" in error for error in diagnostics.errors)
    assert any("row_counts.taric_measures" in error for error in diagnostics.errors)
    assert any("vector index" in error for error in diagnostics.errors)
