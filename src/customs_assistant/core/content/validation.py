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


class VectorIndexCheck(BaseModel):
    """Optional origin vector-index validation result.

    Args:
        configured_path: Vector index path declared by the manifest.
        exists: Whether the configured path exists.
        expected_sha256: Optional expected checksum declared by the manifest.
        actual_sha256: Actual checksum for a file or deterministic directory digest.
        version: Optional vector index version declared by the manifest.
        ok: Whether the optional vector index is present and checksum-valid.
        error: Optional validation error.
    """

    configured_path: str | None = None
    exists: bool | None = None
    expected_sha256: str | None = None
    actual_sha256: str | None = None
    version: str | None = None
    ok: bool = True
    error: str | None = None


class AgreementCoverageDiagnostic(BaseModel):
    """Per-agreement production coverage diagnostic.

    Args:
        agreement_slug: Canonical agreement slug.
        display_name: Human-readable agreement name.
        status: Declared or inferred coverage status.
        article_count: Number of loaded agreement articles.
        psr_rule_count: Number of product-specific rule rows.
        core_rule_count: Number of core origin rule categories.
        chunk_count: Number of searchable origin chunks.
        source_count: Number of source documents referenced by the agreement.
        missing_categories: Missing categories that make coverage partial.
        filing_readiness_status: Whether filing-prep origin retrieval is source-ready.
        filing_missing_categories: Filing-prep categories absent from the corpus.
    """

    agreement_slug: str
    display_name: str = ""
    status: str = "missing"
    article_count: int = 0
    psr_rule_count: int = 0
    core_rule_count: int = 0
    chunk_count: int = 0
    source_count: int = 0
    missing_categories: list[str] = Field(default_factory=list)
    filing_readiness_status: str = "review_required"
    filing_missing_categories: list[str] = Field(default_factory=list)


class TaricMeasureCoverageDiagnostic(BaseModel):
    """Production TARIC measure coverage diagnostic.

    Args:
        total_measure_count: Number of loaded measure rows.
        code_count: Number of distinct goods codes.
        origin_country_count: Number of distinct origin/geographical scopes.
        add_cvd_count: Number of ADD/CVD exposure rows.
        quota_count: Number of quota exposure rows.
        licence_count: Number of rows requiring a licence.
        restriction_count: Number of restriction/prohibition rows.
        manufacturer_required_count: Number of rows requiring manufacturer review.
        proof_required_count: Number of rows requiring proof/certificate review.
        additional_code_count: Number of rows with TARIC additional codes.
        regulation_count: Number of rows with regulation IDs.
        oj_reference_count: Number of rows with OJ references.
        validity_start_count: Number of rows with validity start dates.
        source_metadata_count: Number of rows carrying source/fetch provenance.
    """

    total_measure_count: int = 0
    code_count: int = 0
    origin_country_count: int = 0
    add_cvd_count: int = 0
    quota_count: int = 0
    licence_count: int = 0
    restriction_count: int = 0
    manufacturer_required_count: int = 0
    proof_required_count: int = 0
    additional_code_count: int = 0
    regulation_count: int = 0
    oj_reference_count: int = 0
    validity_start_count: int = 0
    source_metadata_count: int = 0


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
        origin_vector_index_checksum: Optional vector index checksum from the manifest.
        origin_vector_index_version: Optional vector index version from the manifest.
        row_counts: SQLite row counts for validated runtime tables.
        manifest_row_counts: Runtime row counts captured in the manifest.
        agreement_coverage: Per-agreement origin coverage diagnostics.
        taric_measure_coverage: TARIC measure coverage diagnostics.
        vector_index_check: Optional vector index health check.
        blocking_issue_count: Number of blocking validation errors.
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
    origin_vector_index_checksum: str | None = None
    origin_vector_index_version: str | None = None
    row_counts: dict[str, int] = Field(default_factory=dict)
    manifest_row_counts: dict[str, int] = Field(default_factory=dict)
    agreement_coverage: list[AgreementCoverageDiagnostic] = Field(default_factory=list)
    taric_measure_coverage: TaricMeasureCoverageDiagnostic = Field(
        default_factory=TaricMeasureCoverageDiagnostic
    )
    vector_index_check: VectorIndexCheck = Field(default_factory=VectorIndexCheck)
    blocking_issue_count: int = 0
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
        diagnostics.origin_vector_index_checksum = _optional_text(
            manifest_payload.get("origin_vector_index_checksum")
        )
        diagnostics.origin_vector_index_version = _optional_text(
            manifest_payload.get("origin_vector_index_version")
        )
        diagnostics.manifest_row_counts = _manifest_row_counts(manifest_payload)
        diagnostics.vector_index_check = _validate_vector_index(
            diagnostics.origin_vector_index_path,
            diagnostics.origin_vector_index_checksum,
            diagnostics.origin_vector_index_version,
            resolved_manifest_path.parent,
        )
        if data_dir is not None:
            diagnostics.source_checksum_checks = _validate_source_checksums(
                Path(data_dir),
                manifest_payload,
            )

    diagnostics.table_checks = _validate_table_counts(resolved_db_path, table_minimums)
    diagnostics.row_counts = {
        check.table: check.count
        for check in diagnostics.table_checks
        if check.count is not None
    }
    diagnostics.agreement_coverage = _validate_agreement_coverage(resolved_db_path)
    diagnostics.taric_measure_coverage = _validate_taric_measure_coverage(resolved_db_path)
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
    if diagnostics.vector_index_check.error:
        diagnostics.errors.append(diagnostics.vector_index_check.error)
    diagnostics.errors.extend(_validate_manifest_count_consistency(diagnostics))
    diagnostics.blocking_issue_count = len(diagnostics.errors)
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


def _validate_vector_index(
    configured_path: str | None,
    expected_sha256: str | None,
    version: str | None,
    manifest_dir: Path,
) -> VectorIndexCheck:
    if not configured_path:
        return VectorIndexCheck(version=version)

    index_path = Path(configured_path)
    if not index_path.is_absolute():
        index_path = manifest_dir / index_path
    exists = index_path.exists()
    if not exists:
        return VectorIndexCheck(
            configured_path=configured_path,
            exists=False,
            expected_sha256=expected_sha256,
            version=version,
            ok=False,
            error=f"Origin vector index configured but missing: {index_path}",
        )

    actual = _sha256_tree(index_path)
    checksum_ok = expected_sha256 is None or actual == expected_sha256
    return VectorIndexCheck(
        configured_path=configured_path,
        exists=True,
        expected_sha256=expected_sha256,
        actual_sha256=actual,
        version=version,
        ok=checksum_ok,
        error=(
            f"Origin vector index checksum mismatch: {configured_path}"
            if not checksum_ok
            else None
        ),
    )


def _validate_agreement_coverage(db_path: Path) -> list[AgreementCoverageDiagnostic]:
    if not db_path.exists():
        return []

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if not _has_columns(conn, "trade_agreements", {"slug", "display_name"}):
            return []
        rows = conn.execute(
            "SELECT slug, display_name, coverage_status FROM trade_agreements ORDER BY slug"
        ).fetchall()
        diagnostics: list[AgreementCoverageDiagnostic] = []
        for row in rows:
            slug = str(row["slug"])
            article_count = _count_where(conn, "agreement_articles", "agreement_slug", slug)
            psr_count = _count_where(conn, "origin_psr_rules", "agreement_slug", slug)
            core_count = _count_where(conn, "origin_core_rules", "agreement_slug", slug)
            chunk_count = _count_where(conn, "origin_content_chunks", "agreement_slug", slug)
            source_count = _count_distinct_sources(conn, slug)
            filing_missing = _filing_missing_categories(
                conn,
                slug,
                article_count=article_count,
                psr_count=psr_count,
                chunk_count=chunk_count,
            )
            filing_status = "filing_ready" if not filing_missing else "review_required"
            missing = []
            if article_count == 0:
                missing.append("articles")
            if psr_count == 0:
                missing.append("psr_rules")
            if core_count == 0:
                missing.append("core_rules")
            if chunk_count == 0:
                missing.append("origin_content_chunks")
            declared_status = str(row["coverage_status"] or "")
            if declared_status:
                status = declared_status
            elif len(missing) == 4:
                status = "metadata-only"
            elif missing:
                status = "partial"
            else:
                status = "full"
            diagnostics.append(
                AgreementCoverageDiagnostic(
                    agreement_slug=slug,
                    display_name=str(row["display_name"] or slug),
                    status=status,
                    article_count=article_count,
                    psr_rule_count=psr_count,
                    core_rule_count=core_count,
                    chunk_count=chunk_count,
                    source_count=source_count,
                    missing_categories=missing,
                    filing_readiness_status=filing_status,
                    filing_missing_categories=filing_missing,
                )
            )
        return diagnostics
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _validate_taric_measure_coverage(db_path: Path) -> TaricMeasureCoverageDiagnostic:
    if not db_path.exists():
        return TaricMeasureCoverageDiagnostic()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        if not _has_columns(conn, "taric_measures", {"code", "quota_metadata", "restriction_metadata"}):
            return TaricMeasureCoverageDiagnostic()
        rows = conn.execute(
            "SELECT code, origin_country, additional_code, valid_from, "
            "quota_metadata, restriction_metadata FROM taric_measures"
        ).fetchall()
    except sqlite3.Error:
        return TaricMeasureCoverageDiagnostic()
    finally:
        conn.close()

    code_values: set[str] = set()
    origin_values: set[str] = set()
    coverage = TaricMeasureCoverageDiagnostic(total_measure_count=len(rows))
    for row in rows:
        code = _optional_text(row["code"])
        origin = _optional_text(row["origin_country"])
        if code:
            code_values.add(code)
        if origin:
            origin_values.add(origin)
        if _optional_text(row["additional_code"]):
            coverage.additional_code_count += 1
        if _optional_text(row["valid_from"]):
            coverage.validity_start_count += 1
        metadata = _metadata_payload(row["quota_metadata"]) or _metadata_payload(row["restriction_metadata"])
        if _metadata_bool(metadata, "add_cvd_exposure") or _metadata_text(metadata, "risk_category") == "add_cvd":
            coverage.add_cvd_count += 1
        if _metadata_bool(metadata, "quota_exposure") or _metadata_text(metadata, "risk_category") == "quota":
            coverage.quota_count += 1
        if _metadata_bool(metadata, "licence_required") or _metadata_text(metadata, "risk_category") == "licence":
            coverage.licence_count += 1
        if _metadata_text(metadata, "risk_category") == "restriction":
            coverage.restriction_count += 1
        if _metadata_bool(metadata, "manufacturer_required"):
            coverage.manufacturer_required_count += 1
        if _metadata_bool(metadata, "proof_required"):
            coverage.proof_required_count += 1
        if _metadata_text(metadata, "regulation_id"):
            coverage.regulation_count += 1
        if _metadata_text(metadata, "regulation_oj_ref"):
            coverage.oj_reference_count += 1
        if isinstance(metadata.get("source_metadata"), dict):
            coverage.source_metadata_count += 1

    coverage.code_count = len(code_values)
    coverage.origin_country_count = len(origin_values)
    return coverage


def _filing_missing_categories(
    conn: sqlite3.Connection,
    slug: str,
    *,
    article_count: int,
    psr_count: int,
    chunk_count: int,
) -> list[str]:
    missing: list[str] = []
    if article_count == 0:
        missing.append("articles")
    if psr_count == 0:
        missing.append("psr_rules")
    core_types = {
        str(row["rule_type"])
        for row in conn.execute(
            "SELECT DISTINCT rule_type FROM origin_core_rules WHERE agreement_slug = ?",
            (slug,),
        ).fetchall()
    }
    for rule_type in (
        "proof_requirements",
        "direct_transport",
        "cumulation",
        "insufficient_operations",
        "tolerance",
    ):
        if rule_type not in core_types:
            missing.append(rule_type)
    if chunk_count == 0:
        missing.append("origin_content_chunks")
    if not _has_record_keeping_or_verification_text(conn, slug):
        missing.append("record_keeping_verification")
    return missing


def _has_record_keeping_or_verification_text(
    conn: sqlite3.Connection,
    slug: str,
) -> bool:
    terms = (
        "%record%",
        "%verification%",
        "%verify%",
        "%preserve%",
        "%keeping%",
    )
    try:
        row = conn.execute(
            "SELECT 1 FROM origin_content_chunks "
            "WHERE agreement_slug = ? AND ("
            "lower(title) LIKE ? OR lower(text) LIKE ? OR "
            "lower(title) LIKE ? OR lower(text) LIKE ? OR "
            "lower(title) LIKE ? OR lower(text) LIKE ? OR "
            "lower(title) LIKE ? OR lower(text) LIKE ? OR "
            "lower(title) LIKE ? OR lower(text) LIKE ?) "
            "LIMIT 1",
            (
                slug,
                terms[0],
                terms[0],
                terms[1],
                terms[1],
                terms[2],
                terms[2],
                terms[3],
                terms[3],
                terms[4],
                terms[4],
            ),
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _validate_manifest_count_consistency(
    diagnostics: ContentBundleDiagnostics,
) -> list[str]:
    errors: list[str] = []
    chunk_rows = diagnostics.row_counts.get("origin_content_chunks")
    fts_rows = diagnostics.row_counts.get("origin_content_chunks_fts")
    if (
        diagnostics.origin_chunk_count is not None
        and chunk_rows is not None
        and diagnostics.origin_chunk_count != chunk_rows
    ):
        errors.append(
            "Manifest origin_chunk_count does not match origin_content_chunks row count"
        )
    if (
        diagnostics.origin_fts_count is not None
        and fts_rows is not None
        and diagnostics.origin_fts_count != fts_rows
    ):
        errors.append(
            "Manifest origin_fts_count does not match origin_content_chunks_fts row count"
        )
    if chunk_rows is not None and fts_rows is not None and chunk_rows != fts_rows:
        errors.append("Origin chunk and FTS row counts do not match")
    for table, manifest_count in sorted(diagnostics.manifest_row_counts.items()):
        actual_count = diagnostics.row_counts.get(table)
        if actual_count is None or manifest_count == actual_count:
            continue
        errors.append(f"Manifest row_counts.{table} does not match {table} row count")
    return errors


def _manifest_row_counts(manifest_payload: Mapping[str, object]) -> dict[str, int]:
    counts = manifest_payload.get("row_counts")
    if not isinstance(counts, Mapping):
        return {}

    normalized: dict[str, int] = {}
    for table, value in counts.items():
        if not isinstance(table, str):
            continue
        parsed = _optional_int(value)
        if parsed is not None:
            normalized[table] = parsed
    return normalized


def _has_columns(conn: sqlite3.Connection, table: str, required: set[str]) -> bool:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return False
    columns = {str(row[1]) for row in rows}
    return required.issubset(columns)


def _count_where(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    value: str,
) -> int:
    if not _has_columns(conn, table, {column}):
        return 0
    try:
        return int(
            conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} = ?",
                (value,),
            ).fetchone()[0]
        )
    except sqlite3.Error:
        return 0


def _count_distinct_sources(conn: sqlite3.Connection, agreement_slug: str) -> int:
    source_ids: set[int] = set()
    for table in ("agreement_articles", "origin_psr_rules", "origin_core_rules"):
        if not _has_columns(conn, table, {"agreement_slug", "source_document_id"}):
            continue
        try:
            rows = conn.execute(
                f"SELECT DISTINCT source_document_id FROM {table} "
                "WHERE agreement_slug = ? AND source_document_id IS NOT NULL",
                (agreement_slug,),
            ).fetchall()
        except sqlite3.Error:
            continue
        source_ids.update(int(row[0]) for row in rows if row[0] is not None)
    return len(source_ids)


def _metadata_payload(value: object) -> dict[str, object]:
    if not isinstance(value, str) or not value:
        return {}
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _metadata_text(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _metadata_bool(payload: Mapping[str, object], key: str) -> bool:
    value = payload.get(key)
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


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
    return str(value)


def _optional_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
