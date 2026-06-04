"""Build the SQLite regulatory content runtime bundle."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from customs_assistant.core.config import get_config
from customs_assistant.core.content.origin_treaties import (
    NormalizedOriginTreaty,
    discover_origin_treaty_files,
    load_origin_treaty_records,
)
from customs_assistant.core.content.taric_measures import (
    StructuredTaricMeasureRecord,
    build_measure_metadata,
    discover_structured_taric_measure_files,
    load_structured_taric_measure_records,
    measure_label,
    measure_metadata_kind,
    normalize_additional_code,
    normalize_country_code,
    normalize_measure_code,
)
from customs_assistant.origin.rules_data import AGREEMENT_RULES

SCHEMA_VERSION = "2"
ORIGIN_CHUNK_MAX_CHARS = 1800
ORIGIN_CHUNK_OVERLAP_CHARS = 180

CONTENT_ROW_COUNT_TABLES = (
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
)

DEFAULT_AGREEMENT_ALIASES: dict[str, tuple[str, ...]] = {
    "pem_2023": (
        "pem",
        "pem convention",
        "pem 2023",
        "pan-euro-med",
        "pan-euro",
        "euro-mediterranean",
    ),
    "pem_original": ("pem original", "original pem", "pem original rules"),
    "uk_eu": (
        "gb",
        "uk",
        "united kingdom",
        "britain",
        "brexit",
        "tca",
        "uk-eu",
        "eu-uk",
    ),
    "ceta": ("ca", "ceta", "canada", "canadian", "eu-canada"),
    "eu_japan": ("jp", "japan", "japanese", "eu-japan", "jefta", "epa"),
    "eu_switzerland": ("ch", "li", "switzerland", "swiss", "norway", "iceland", "liechtenstein", "efta"),
    "evfta": ("vn", "evfta", "eu-vietnam", "vietnam", "eu-vn"),
    "eu_korea": ("kr", "eu-korea", "korea", "south korea", "korea fta", "eu-kr"),
    "eusfta": ("sg", "eusfta", "eu-singapore", "singapore", "eu-sg"),
    "eu_turkey": ("tr", "eu-turkey", "turkey", "customs union", "atr"),
    "gsp_standard": (
        "gsp",
        "gsp standard",
        "standard gsp",
        "generalised scheme of preferences",
        "generalized scheme of preferences",
    ),
    "gsp_plus": ("gsp+", "gsp-plus", "gsp plus", "special incentive arrangement"),
    "gsp_eba": ("eba", "everything but arms", "ldc", "least developed countries"),
}


def build_content_bundle(
    output_dir: str | Path | None = None,
    legacy_data_dir: str | Path | None = None,
    corpus_version: str | None = None,
    origin_vector_index_path: str | Path | None = None,
    origin_vector_index_checksum: str | None = None,
    origin_vector_index_version: str | None = None,
) -> tuple[Path, Path]:
    """Build ``content.db`` and ``manifest.json``.

    Args:
        output_dir: Directory where the bundle should be written.
        legacy_data_dir: Optional directory containing legacy data files.
        corpus_version: Optional explicit corpus version.
        origin_vector_index_path: Optional Chroma vector-index path.
        origin_vector_index_checksum: Optional checksum for the vector index.
        origin_vector_index_version: Optional vector-index version label.

    Returns:
        Tuple of ``(content_db_path, manifest_path)``.
    """

    config = get_config()
    data_dir = Path(legacy_data_dir) if legacy_data_dir is not None else Path(config.data_path)
    target_dir = Path(output_dir) if output_dir is not None else Path(config.regulatory_content_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    db_path = target_dir / "content.db"
    manifest_path = target_dir / "manifest.json"
    staging_path = target_dir / "content.building.db"
    if staging_path.exists():
        staging_path.unlink()

    source_checksums = _collect_source_checksums(data_dir)
    built_at = datetime.now(UTC)
    manifest_payload = {
        "corpus_version": corpus_version or f"local-{built_at:%Y%m%d%H%M%S}",
        "build_timestamp": built_at.isoformat(),
        "source_checksums": source_checksums,
        "schema_version": SCHEMA_VERSION,
        "content_db_schema_version": SCHEMA_VERSION,
        "origin_chunk_count": 0,
        "origin_fts_count": 0,
        "origin_vector_index_path": (
            str(origin_vector_index_path) if origin_vector_index_path is not None else None
        ),
        "origin_vector_index_checksum": origin_vector_index_checksum,
        "origin_vector_index_version": origin_vector_index_version,
        "source_document_count": 0,
        "nomenclature_node_count": 0,
        "explanatory_note_count": 0,
        "taric_measure_count": 0,
        "trade_agreement_count": 0,
        "row_counts": {},
        "db_path": str(db_path),
    }

    conn = sqlite3.connect(staging_path)
    try:
        _create_schema(conn)
        _insert_manifest(conn, manifest_payload)
        _insert_source_documents(conn, data_dir, source_checksums)
        _ingest_legacy_origin(conn, data_dir)
        _ingest_origin_treaties(conn, data_dir)
        _ingest_hs_notes(conn, data_dir)
        _ingest_cn_notes(conn, data_dir)
        _ingest_taric_measures(conn, data_dir)
        _ingest_static_origin_rules(conn)
        _refresh_manifest_counts(conn, manifest_payload)
        _update_manifest(conn, manifest_payload)
        conn.commit()
    finally:
        conn.close()

    if db_path.exists():
        db_path.unlink()
    shutil.move(str(staging_path), db_path)
    manifest_path.write_text(
        json.dumps(manifest_payload, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return db_path, manifest_path


def _create_schema(conn: sqlite3.Connection) -> None:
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

        CREATE TABLE source_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_family TEXT NOT NULL,
            url_or_path TEXT NOT NULL,
            title TEXT NOT NULL,
            jurisdiction TEXT,
            language TEXT,
            publication_date TEXT,
            effective_from TEXT,
            effective_to TEXT,
            checksum TEXT
        );

        CREATE TABLE nomenclature_nodes (
            code TEXT PRIMARY KEY,
            level TEXT NOT NULL,
            parent_code TEXT,
            description TEXT,
            valid_from TEXT,
            valid_to TEXT,
            declarable INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE explanatory_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_type TEXT NOT NULL,
            code_start TEXT NOT NULL,
            code_end TEXT,
            text TEXT NOT NULL,
            source_document_id INTEGER,
            citation_anchor TEXT,
            FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
        );

        CREATE TABLE taric_measures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            measure_type TEXT,
            code TEXT,
            origin_country TEXT,
            additional_code TEXT,
            valid_from TEXT,
            valid_to TEXT,
            duty_expression TEXT,
            quota_metadata TEXT,
            restriction_metadata TEXT
        );

        CREATE TABLE trade_agreements (
            slug TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            parties TEXT,
            scheme_type TEXT,
            effective_from TEXT,
            effective_to TEXT,
            coverage_status TEXT NOT NULL
        );

        CREATE TABLE agreement_aliases (
            alias TEXT PRIMARY KEY,
            agreement_slug TEXT NOT NULL,
            source TEXT,
            FOREIGN KEY (agreement_slug) REFERENCES trade_agreements(slug)
        );

        CREATE TABLE agreement_articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agreement_slug TEXT NOT NULL,
            article_number TEXT NOT NULL,
            title TEXT,
            text TEXT NOT NULL,
            source_document_id INTEGER,
            citation_anchor TEXT,
            FOREIGN KEY (agreement_slug) REFERENCES trade_agreements(slug),
            FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
        );

        CREATE TABLE origin_psr_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agreement_slug TEXT NOT NULL,
            hs_range TEXT NOT NULL,
            description TEXT,
            rule_text TEXT NOT NULL,
            is_ex_rule INTEGER NOT NULL DEFAULT 0,
            valid_from TEXT,
            valid_to TEXT,
            source_document_id INTEGER,
            source_citation TEXT,
            FOREIGN KEY (agreement_slug) REFERENCES trade_agreements(slug),
            FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
        );

        CREATE TABLE origin_core_rules (
            agreement_slug TEXT NOT NULL,
            rule_type TEXT NOT NULL,
            text TEXT NOT NULL,
            source_document_id INTEGER,
            citation_anchor TEXT,
            PRIMARY KEY (agreement_slug, rule_type),
            FOREIGN KEY (agreement_slug) REFERENCES trade_agreements(slug),
            FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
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
            metadata TEXT,
            FOREIGN KEY (agreement_slug) REFERENCES trade_agreements(slug),
            FOREIGN KEY (source_document_id) REFERENCES source_documents(id)
        );

        CREATE VIRTUAL TABLE origin_content_chunks_fts USING fts5(
            chunk_id UNINDEXED,
            agreement_slug UNINDEXED,
            content_type UNINDEXED,
            title,
            text,
            citation_anchor UNINDEXED
        );

        CREATE INDEX idx_origin_psr_agreement ON origin_psr_rules(agreement_slug);
        CREATE INDEX idx_articles_agreement ON agreement_articles(agreement_slug);
        CREATE INDEX idx_origin_chunks_agreement ON origin_content_chunks(agreement_slug, content_type);
        CREATE INDEX idx_notes_type_code ON explanatory_notes(note_type, code_start, code_end);
        """
    )


def _insert_manifest(conn: sqlite3.Connection, payload: dict[str, object]) -> None:
    conn.execute(
        "INSERT INTO content_manifest "
        "(corpus_version, build_timestamp, source_checksums, schema_version, "
        "content_db_schema_version, origin_chunk_count, origin_fts_count, "
        "origin_vector_index_path, origin_vector_index_checksum, origin_vector_index_version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(payload["corpus_version"]),
            str(payload["build_timestamp"]),
            json.dumps(payload["source_checksums"], sort_keys=True),
            str(payload["schema_version"]),
            str(payload["content_db_schema_version"]),
            int(payload["origin_chunk_count"]),
            int(payload["origin_fts_count"]),
            payload["origin_vector_index_path"],
            payload["origin_vector_index_checksum"],
            payload["origin_vector_index_version"],
        ),
    )


def _update_manifest(conn: sqlite3.Connection, payload: dict[str, object]) -> None:
    conn.execute(
        "UPDATE content_manifest SET "
        "origin_chunk_count = ?, origin_fts_count = ?, "
        "origin_vector_index_path = ?, origin_vector_index_checksum = ?, "
        "origin_vector_index_version = ?",
        (
            int(payload["origin_chunk_count"]),
            int(payload["origin_fts_count"]),
            payload["origin_vector_index_path"],
            payload["origin_vector_index_checksum"],
            payload["origin_vector_index_version"],
        ),
    )


def _refresh_manifest_counts(
    conn: sqlite3.Connection,
    payload: dict[str, object],
) -> None:
    row_counts = {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in CONTENT_ROW_COUNT_TABLES
    }
    payload["row_counts"] = row_counts
    payload["source_document_count"] = row_counts["source_documents"]
    payload["nomenclature_node_count"] = row_counts["nomenclature_nodes"]
    payload["explanatory_note_count"] = row_counts["explanatory_notes"]
    payload["taric_measure_count"] = row_counts["taric_measures"]
    payload["trade_agreement_count"] = row_counts["trade_agreements"]
    payload["origin_chunk_count"] = row_counts["origin_content_chunks"]
    payload["origin_fts_count"] = row_counts["origin_content_chunks_fts"]


def _insert_source_documents(
    conn: sqlite3.Connection,
    data_dir: Path,
    checksums: dict[str, str],
) -> None:
    sources = [
        ("origin_rules", data_dir / "origin_rules" / "origin.db", "Legacy origin rules database"),
        ("hs_notes", data_dir / "hs_notes" / "customs_hierarchy.json", "HS explanatory notes hierarchy"),
        ("cn_notes", data_dir / "cn_notes" / "cn_notes_parsed.json", "CN explanatory notes"),
        (
            "taric_measures",
            data_dir / "taric_cache" / "processed_taric_level_10.json",
            "Local TARIC measure cache (processed level 10)",
        ),
    ]
    for source_family, path, title in sources:
        checksum = checksums.get(_checksum_key(data_dir, path))
        if checksum is None:
            continue
        conn.execute(
            "INSERT INTO source_documents "
            "(source_family, url_or_path, title, jurisdiction, language, checksum) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (source_family, str(path), title, "EU", "en", checksum),
        )
    for path in discover_structured_taric_measure_files(data_dir):
        checksum = checksums.get(_checksum_key(data_dir, path))
        if checksum is None:
            continue
        conn.execute(
            "INSERT INTO source_documents "
            "(source_family, url_or_path, title, jurisdiction, language, checksum) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "taric_official_measures",
                str(path),
                "Structured TARIC regulatory measure records",
                "EU",
                "en",
                checksum,
            ),
        )
    for path in discover_origin_treaty_files(data_dir):
        checksum = checksums.get(_checksum_key(data_dir, path))
        if checksum is None:
            continue
        conn.execute(
            "INSERT INTO source_documents "
            "(source_family, url_or_path, title, jurisdiction, language, checksum) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "origin_treaty_fixture",
                str(path),
                "Structured origin treaty fixture",
                "EU",
                "en",
                checksum,
            ),
        )


def _ingest_legacy_origin(conn: sqlite3.Connection, data_dir: Path) -> None:
    origin_db = data_dir / "origin_rules" / "origin.db"
    if not origin_db.exists():
        return

    source_id = _source_id(conn, str(origin_db))
    legacy = sqlite3.connect(origin_db)
    legacy.row_factory = sqlite3.Row
    try:
        for row in legacy.execute("SELECT slug, name, effective_date FROM agreements"):
            conn.execute(
                "INSERT OR IGNORE INTO trade_agreements "
                "(slug, display_name, parties, scheme_type, effective_from, coverage_status) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    row["slug"],
                    row["name"] or row["slug"],
                    "",
                    "preferential",
                    row["effective_date"],
                    "partial",
                ),
            )
            _insert_agreement_aliases(
                conn,
                row["slug"],
                [row["slug"], row["name"] or "", *DEFAULT_AGREEMENT_ALIASES.get(row["slug"], ())],
                source="legacy_origin",
            )

        for row in legacy.execute(
            "SELECT agreement_slug, article, subtitle, text FROM articles"
        ):
            cursor = conn.execute(
                "INSERT INTO agreement_articles "
                "(agreement_slug, article_number, title, text, source_document_id, citation_anchor) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    row["agreement_slug"],
                    row["article"] or "",
                    row["subtitle"] or "",
                    row["text"] or "",
                    source_id,
                    row["article"] or "",
                ),
            )
            _insert_origin_chunks(
                conn,
                agreement_slug=row["agreement_slug"],
                content_type="article",
                title=" ".join(part for part in (row["article"], row["subtitle"]) if part),
                text=row["text"] or "",
                source_document_id=source_id,
                citation_anchor=row["article"] or f"article-{cursor.lastrowid}",
                metadata={
                    "article_number": row["article"] or "",
                    "article_id": cursor.lastrowid,
                },
            )

        hs_columns = {
            item["name"] for item in legacy.execute("PRAGMA table_info(hs_rules)")
        }
        is_ex_sql = "is_ex_rule" if "is_ex_rule" in hs_columns else "0"
        for row in legacy.execute(
            "SELECT agreement_slug, code, desc, rule, "
            f"{is_ex_sql} AS is_ex_rule FROM hs_rules"
        ):
            conn.execute(
                "INSERT INTO origin_psr_rules "
                "(agreement_slug, hs_range, description, rule_text, is_ex_rule, "
                "source_document_id, source_citation) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row["agreement_slug"],
                    row["code"] or "",
                    row["desc"] or "",
                    row["rule"] or "",
                    int(row["is_ex_rule"] or 0),
                    source_id,
                    f"{row['agreement_slug']} PSR {row['code']}",
                ),
            )

        tables = {
            item["name"]
            for item in legacy.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "core_articles" in tables:
            for row in legacy.execute(
                "SELECT agreement_slug, article_type, text FROM core_articles"
            ):
                conn.execute(
                    "INSERT OR REPLACE INTO origin_core_rules "
                    "(agreement_slug, rule_type, text, source_document_id, citation_anchor) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        row["agreement_slug"],
                        row["article_type"],
                        row["text"],
                        source_id,
                        row["article_type"],
                    ),
                )
                _insert_origin_chunks(
                    conn,
                    agreement_slug=row["agreement_slug"],
                    content_type="core_rule",
                    title=row["article_type"],
                    text=row["text"],
                    source_document_id=source_id,
                    citation_anchor=row["article_type"],
                    metadata={"rule_type": row["article_type"]},
                )
        if "agreement_aliases" in tables:
            for row in legacy.execute("SELECT alias, agreement_slug FROM agreement_aliases"):
                _insert_agreement_aliases(
                    conn,
                    row["agreement_slug"],
                    [row["alias"]],
                    source="legacy_origin",
                )
    finally:
        legacy.close()


def _ingest_hs_notes(conn: sqlite3.Connection, data_dir: Path) -> None:
    source_path = data_dir / "hs_notes" / "customs_hierarchy.json"
    if not source_path.exists():
        return

    source_id = _source_id(conn, str(source_path))
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    for section in payload:
        for chapter in section.get("chapters", []):
            chapter_code = _normalize_code(chapter.get("number", "")).zfill(2)
            if not chapter_code:
                continue
            _insert_nomenclature_node(
                conn,
                code=chapter_code,
                level="HS2",
                parent_code=None,
                description=chapter.get("title", ""),
                declarable=False,
            )
            _insert_note(
                conn,
                note_type="HS",
                code=chapter_code,
                text=chapter.get("legal_notes", ""),
                source_document_id=source_id,
                citation_anchor=f"HS chapter {chapter_code} legal notes",
            )
            _insert_note(
                conn,
                note_type="HS",
                code=chapter_code,
                text=chapter.get("explanatory_notes", ""),
                source_document_id=source_id,
                citation_anchor=f"HS chapter {chapter_code} explanatory notes",
            )

            for heading in chapter.get("headings", []):
                heading_code = _normalize_code(heading.get("code", ""))
                if not heading_code:
                    continue
                _insert_nomenclature_node(
                    conn,
                    code=heading_code,
                    level=f"HS{len(heading_code)}",
                    parent_code=chapter_code,
                    description=heading.get("description", ""),
                    declarable=False,
                )
                _insert_note(
                    conn,
                    note_type="HS",
                    code=heading_code,
                    text=heading.get("explanatory_notes", ""),
                    source_document_id=source_id,
                    citation_anchor=f"HS heading {heading_code}",
                )
                for subheading in heading.get("subheadings", []):
                    subheading_code = _normalize_code(subheading.get("code", ""))
                    if not subheading_code:
                        continue
                    _insert_nomenclature_node(
                        conn,
                        code=subheading_code,
                        level=f"HS{len(subheading_code)}",
                        parent_code=heading_code,
                        description=subheading.get("description", ""),
                        declarable=len(subheading_code) >= 6,
                    )
                    _insert_note(
                        conn,
                        note_type="HS",
                        code=subheading_code,
                        text=subheading.get("content", ""),
                        source_document_id=source_id,
                        citation_anchor=f"HS subheading {subheading_code}",
                    )


def _ingest_cn_notes(conn: sqlite3.Connection, data_dir: Path) -> None:
    source_path = data_dir / "cn_notes" / "cn_notes_parsed.json"
    if not source_path.exists():
        return

    source_id = _source_id(conn, str(source_path))
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    for key, entries in payload.items():
        code = _normalize_code(key)
        if not code:
            continue
        for entry in entries:
            note = entry.get("note", "")
            _insert_note(
                conn,
                note_type="CN",
                code=code,
                text=note,
                source_document_id=source_id,
                citation_anchor=f"CN note {entry.get('codes', key)}",
            )
            if len(code) >= 8:
                _insert_nomenclature_node(
                    conn,
                    code=code[:8],
                    level="CN8",
                    parent_code=code[:6] if len(code) >= 6 else None,
                    description=note[:240],
                    declarable=True,
                )


def _ingest_static_origin_rules(conn: sqlite3.Connection) -> None:
    for slug, rules in AGREEMENT_RULES.items():
        conn.execute(
            "INSERT OR IGNORE INTO trade_agreements "
            "(slug, display_name, parties, scheme_type, effective_from, coverage_status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                slug,
                rules.agreement_name,
                ", ".join(rules.cumulation.partner_countries),
                "preferential",
                None,
                "metadata-only",
            ),
        )
        _insert_agreement_aliases(
            conn,
            slug,
            [slug, rules.agreement_name, *DEFAULT_AGREEMENT_ALIASES.get(slug, ())],
            source="static_origin_rules",
        )
        should_seed_chunks = (
            int(
                conn.execute(
                    "SELECT COUNT(*) FROM origin_content_chunks WHERE agreement_slug = ?",
                    (slug,),
                ).fetchone()[0]
            )
            == 0
        )
        core_payloads = {
            "insufficient_operations": (
                "INSUFFICIENT OPERATIONS\n\n"
                + "\n".join(f"{idx}. {item}" for idx, item in enumerate(rules.insufficient_operations, 1))
            ),
            "cumulation": rules.cumulation.model_dump_json(),
            "proof_requirements": rules.proof_requirements.model_dump_json(),
        }
        for rule_type, text in core_payloads.items():
            conn.execute(
                "INSERT OR IGNORE INTO origin_core_rules "
                "(agreement_slug, rule_type, text, citation_anchor) VALUES (?, ?, ?, ?)",
                (slug, rule_type, text, rule_type),
            )
            if should_seed_chunks:
                _insert_origin_chunks(
                    conn,
                    agreement_slug=slug,
                    content_type="core_rule",
                    title=rule_type,
                    text=text,
                    source_document_id=None,
                    citation_anchor=rule_type,
                    metadata={"rule_type": rule_type, "source": "static_origin_rules"},
                )


def _ingest_origin_treaties(conn: sqlite3.Connection, data_dir: Path) -> None:
    for source_path in discover_origin_treaty_files(data_dir):
        fallback_source_id = _source_id(conn, str(source_path))
        for record in load_origin_treaty_records(source_path):
            source_id = _ensure_treaty_source_document(
                conn,
                record,
                fallback_source_id,
                source_path,
            )
            _insert_origin_treaty_record(conn, record, source_id)


def _ensure_treaty_source_document(
    conn: sqlite3.Connection,
    record: NormalizedOriginTreaty,
    fallback_source_id: int | None,
    fallback_path: Path,
) -> int | None:
    source = record.metadata.source
    if source is None or not source.url_or_path:
        return fallback_source_id

    existing = _source_id(conn, source.url_or_path)
    if existing is not None:
        return existing

    conn.execute(
        "INSERT INTO source_documents "
        "(source_family, url_or_path, title, jurisdiction, language, "
        "publication_date, effective_from, effective_to) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "origin_treaty",
            source.url_or_path,
            source.title or record.metadata.display_name,
            source.jurisdiction,
            source.language,
            source.publication_date,
            source.effective_from,
            source.effective_to,
        ),
    )
    source_id = _source_id(conn, source.url_or_path)
    return source_id if source_id is not None else _source_id(conn, str(fallback_path))


def _insert_origin_treaty_record(
    conn: sqlite3.Connection,
    record: NormalizedOriginTreaty,
    source_id: int | None,
) -> None:
    slug = record.metadata.slug
    conn.execute("DELETE FROM agreement_articles WHERE agreement_slug = ?", (slug,))
    conn.execute("DELETE FROM origin_psr_rules WHERE agreement_slug = ?", (slug,))
    conn.execute("DELETE FROM origin_core_rules WHERE agreement_slug = ?", (slug,))
    _delete_origin_chunks_for_agreement(conn, slug)
    conn.execute("DELETE FROM agreement_aliases WHERE agreement_slug = ?", (slug,))
    conn.execute(
        "INSERT INTO trade_agreements "
        "(slug, display_name, parties, scheme_type, effective_from, "
        "effective_to, coverage_status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(slug) DO UPDATE SET "
        "display_name = excluded.display_name, "
        "parties = excluded.parties, "
        "scheme_type = excluded.scheme_type, "
        "effective_from = excluded.effective_from, "
        "effective_to = excluded.effective_to, "
        "coverage_status = excluded.coverage_status",
        (
            slug,
            record.metadata.display_name,
            ", ".join(record.metadata.parties),
            record.metadata.scheme_type,
            record.metadata.effective_from,
            record.metadata.effective_to,
            record.coverage.status,
        ),
    )
    _insert_agreement_aliases(
        conn,
        slug,
        record.aliases or [slug, record.metadata.display_name],
        source="origin_treaty",
    )
    for article in record.articles:
        cursor = conn.execute(
            "INSERT INTO agreement_articles "
            "(agreement_slug, article_number, title, text, source_document_id, "
            "citation_anchor) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                slug,
                article.article_number,
                article.title,
                article.text,
                source_id,
                article.citation_anchor,
            ),
        )
        _insert_origin_chunks(
            conn,
            agreement_slug=slug,
            content_type="article",
            title=" ".join(part for part in (article.article_number, article.title) if part),
            text=article.text,
            source_document_id=source_id,
            citation_anchor=article.citation_anchor or article.article_number,
            metadata={
                "article_number": article.article_number,
                "article_id": cursor.lastrowid,
            },
        )
    for rule in record.psr_rules:
        conn.execute(
            "INSERT INTO origin_psr_rules "
            "(agreement_slug, hs_range, description, rule_text, is_ex_rule, "
            "valid_from, valid_to, source_document_id, source_citation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                slug,
                rule.hs_range,
                rule.description,
                rule.rule_text,
                int(rule.is_ex_rule),
                rule.valid_from,
                rule.valid_to,
                source_id,
                rule.source_citation,
            ),
        )
    for rule in record.core_rules:
        conn.execute(
            "INSERT OR REPLACE INTO origin_core_rules "
            "(agreement_slug, rule_type, text, source_document_id, citation_anchor) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                slug,
                rule.rule_type,
                rule.text,
                source_id,
                rule.citation_anchor,
            ),
        )
        _insert_origin_chunks(
            conn,
            agreement_slug=slug,
            content_type="core_rule",
            title=rule.title or rule.rule_type,
            text=rule.text,
            source_document_id=source_id,
            citation_anchor=rule.citation_anchor or rule.rule_type,
            metadata={"rule_type": rule.rule_type},
        )


def _ingest_taric_measures(conn: sqlite3.Connection, data_dir: Path) -> None:
    if _ingest_structured_taric_measures(conn, data_dir) > 0:
        return

    source_path = data_dir / "taric_cache" / "processed_taric_level_10.json"
    if not source_path.exists():
        return

    source_id = _source_id(conn, str(source_path))
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        return

    seen: set[tuple[str, int, str]] = set()
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        code = _normalize_code(str(entry.get("short_code", "")))
        description = str(entry.get("description", "")).strip()
        if len(code) < 8 or not description:
            continue

        oj_refs = _extract_oj_refs(description)
        for measure_type_id, legacy_measure_label, metadata_kind in _classify_taric_measure_types(description):
            key = (code, measure_type_id, description)
            if key in seen:
                continue
            seen.add(key)
            metadata = {
                "measure_type_id": measure_type_id,
                "description": description,
                "full_path": str(entry.get("full_path", "")),
                "source_node": str(entry.get("code", "")),
                "source_document_id": source_id,
                "regulation_oj_ref": oj_refs[0] if oj_refs else None,
                "quota_order_number": _extract_quota_order_number(description),
                "document_code": _extract_document_code(description),
                "document_description": _infer_document_description(description),
                "source_hint": str(entry.get("description", "")[:2]).strip() or None,
            }
            quota_metadata = metadata if metadata_kind == "quota" else None
            restriction_metadata = metadata if metadata_kind != "quota" else None
            conn.execute(
                "INSERT INTO taric_measures "
                "(measure_type, code, origin_country, additional_code, valid_from, valid_to, "
                "duty_expression, quota_metadata, restriction_metadata) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    legacy_measure_label,
                    code[:10],
                    None,
                    None,
                    None,
                    None,
                    None,
                    json.dumps(quota_metadata, sort_keys=True) if quota_metadata else None,
                    json.dumps(restriction_metadata, sort_keys=True) if restriction_metadata else None,
                ),
            )


def _ingest_structured_taric_measures(conn: sqlite3.Connection, data_dir: Path) -> int:
    inserted = 0
    seen: set[tuple[str, int, str | None, str | None, str | None]] = set()
    for source_path in discover_structured_taric_measure_files(data_dir):
        source_id = _source_id(conn, str(source_path))
        for record in load_structured_taric_measure_records(source_path):
            if _insert_structured_taric_measure(conn, record, source_id, seen):
                inserted += 1
    return inserted


def _insert_structured_taric_measure(
    conn: sqlite3.Connection,
    record: StructuredTaricMeasureRecord,
    source_document_id: int | None,
    seen: set[tuple[str, int, str | None, str | None, str | None]],
) -> bool:
    code = normalize_measure_code(record.goods_nomenclature_code)
    if len(code) < 8:
        return False

    additional_code = normalize_additional_code(record)
    origin_country = normalize_country_code(record.geographical_area_id)
    key = (
        code[:10],
        record.measure_type_id,
        origin_country,
        additional_code,
        record.quota_order_number,
    )
    if key in seen:
        return False
    seen.add(key)

    metadata = build_measure_metadata(record, source_document_id)
    metadata_kind = measure_metadata_kind(record)
    quota_metadata = metadata if metadata_kind == "quota" else None
    restriction_metadata = metadata if metadata_kind != "quota" else None
    conn.execute(
        "INSERT INTO taric_measures "
        "(measure_type, code, origin_country, additional_code, valid_from, valid_to, "
        "duty_expression, quota_metadata, restriction_metadata) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            measure_label(record),
            code[:10],
            origin_country,
            additional_code,
            record.valid_from,
            record.valid_to,
            record.duty_expression,
            json.dumps(quota_metadata, sort_keys=True) if quota_metadata else None,
            json.dumps(restriction_metadata, sort_keys=True) if restriction_metadata else None,
        ),
    )
    return True


def _source_id(conn: sqlite3.Connection, path: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM source_documents WHERE url_or_path = ?",
        (path,),
    ).fetchone()
    return int(row[0]) if row else None


def _insert_agreement_aliases(
    conn: sqlite3.Connection,
    agreement_slug: str,
    aliases: list[str] | tuple[str, ...],
    source: str,
) -> None:
    for alias in aliases:
        normalized = _normalize_alias(alias)
        if not normalized:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO agreement_aliases (alias, agreement_slug, source) "
            "VALUES (?, ?, ?)",
            (normalized, agreement_slug, source),
        )


def _delete_origin_chunks_for_agreement(
    conn: sqlite3.Connection,
    agreement_slug: str,
) -> None:
    chunk_ids = [
        row[0]
        for row in conn.execute(
            "SELECT chunk_id FROM origin_content_chunks WHERE agreement_slug = ?",
            (agreement_slug,),
        ).fetchall()
    ]
    conn.execute(
        "DELETE FROM origin_content_chunks WHERE agreement_slug = ?",
        (agreement_slug,),
    )
    if chunk_ids:
        placeholders = ",".join("?" for _ in chunk_ids)
        conn.execute(
            f"DELETE FROM origin_content_chunks_fts WHERE chunk_id IN ({placeholders})",
            tuple(chunk_ids),
        )


def _insert_origin_chunks(
    conn: sqlite3.Connection,
    agreement_slug: str,
    content_type: str,
    title: str | None,
    text: str,
    source_document_id: int | None,
    citation_anchor: str | None,
    metadata: dict[str, object],
) -> None:
    cleaned_text = _clean_content_text(text)
    if not cleaned_text:
        return

    for index, chunk_text in enumerate(_chunk_content(cleaned_text), start=1):
        checksum = hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()
        chunk_id = _origin_chunk_id(
            agreement_slug=agreement_slug,
            content_type=content_type,
            citation_anchor=citation_anchor or title or content_type,
            index=index,
            checksum=checksum,
        )
        chunk_metadata = dict(metadata)
        chunk_metadata["chunk_index"] = index
        conn.execute(
            "INSERT OR REPLACE INTO origin_content_chunks "
            "(chunk_id, agreement_slug, content_type, title, text, "
            "source_document_id, citation_anchor, checksum, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                chunk_id,
                agreement_slug,
                content_type,
                title,
                chunk_text,
                source_document_id,
                citation_anchor,
                checksum,
                json.dumps(chunk_metadata, sort_keys=True),
            ),
        )
        conn.execute(
            "DELETE FROM origin_content_chunks_fts WHERE chunk_id = ?",
            (chunk_id,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO origin_content_chunks_fts "
            "(chunk_id, agreement_slug, content_type, title, text, citation_anchor) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                chunk_id,
                agreement_slug,
                content_type,
                title or "",
                chunk_text,
                citation_anchor or "",
            ),
        )


def _origin_chunk_id(
    agreement_slug: str,
    content_type: str,
    citation_anchor: str,
    index: int,
    checksum: str,
) -> str:
    stable_anchor = re.sub(r"[^a-z0-9]+", "-", citation_anchor.lower()).strip("-")
    stable_anchor = stable_anchor[:60] or "chunk"
    return f"{agreement_slug}:{content_type}:{stable_anchor}:{index}:{checksum[:12]}"


def _chunk_content(text: str) -> list[str]:
    if len(text) <= ORIGIN_CHUNK_MAX_CHARS:
        return [text]

    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + ORIGIN_CHUNK_MAX_CHARS, len(text))
        if end < len(text):
            paragraph_break = text.rfind("\n\n", start, end)
            sentence_break = text.rfind(". ", start, end)
            split_at = max(paragraph_break, sentence_break)
            if split_at > start + ORIGIN_CHUNK_MAX_CHARS // 2:
                end = split_at + 1
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(end - ORIGIN_CHUNK_OVERLAP_CHARS, start + 1)
    return chunks


def _clean_content_text(value: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", str(value or "").replace("\xa0", " ")).strip()


def _normalize_alias(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _insert_nomenclature_node(
    conn: sqlite3.Connection,
    code: str,
    level: str,
    parent_code: str | None,
    description: str,
    declarable: bool,
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO nomenclature_nodes "
        "(code, level, parent_code, description, declarable) VALUES (?, ?, ?, ?, ?)",
        (code, level, parent_code, description, int(declarable)),
    )


def _insert_note(
    conn: sqlite3.Connection,
    note_type: str,
    code: str,
    text: str,
    source_document_id: int | None,
    citation_anchor: str,
) -> None:
    if not text:
        return
    conn.execute(
        "INSERT INTO explanatory_notes "
        "(note_type, code_start, text, source_document_id, citation_anchor) "
        "VALUES (?, ?, ?, ?, ?)",
        (note_type, code, text, source_document_id, citation_anchor),
    )


def _collect_source_checksums(data_dir: Path) -> dict[str, str]:
    checksums: dict[str, str] = {}
    paths = [
        data_dir / "origin_rules" / "origin.db",
        data_dir / "hs_notes" / "customs_hierarchy.json",
        data_dir / "cn_notes" / "cn_notes_parsed.json",
        data_dir / "taric_cache" / "processed_taric_level_10.json",
        *discover_structured_taric_measure_files(data_dir),
        *discover_origin_treaty_files(data_dir),
    ]
    for path in paths:
        if path.exists():
            checksums[_checksum_key(data_dir, path)] = _sha256(path)
    return checksums


def _checksum_key(data_dir: Path, path: Path) -> str:
    try:
        return path.relative_to(data_dir).as_posix()
    except ValueError:
        return path.name


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_code(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _classify_taric_measure_types(description: str) -> list[tuple[int, str, str]]:
    text = description.lower()
    matches: list[tuple[int, str, str]] = []

    if "anti-dumping duty" in text:
        matches.append((552, "Anti-dumping duty", "restriction"))
    if "countervailing duty" in text:
        matches.append((554, "Countervailing duty", "restriction"))
    if "tariff quota" in text or "tariff quotas" in text or "tariff-rate quota" in text:
        matches.append((122, "Tariff-rate quota", "quota"))

    restriction_tokens = (
        "import licence",
        "import license",
        "export licence",
        "export license",
        "subject to compliance",
        "subject to the conditions laid down",
        "subject to presentation",
        "import authorisation",
        "import authorization",
        "prohibition",
        "restriction",
    )
    if any(token in text for token in restriction_tokens):
        matches.append((277, "Prohibition/restriction", "restriction"))

    deduped: list[tuple[int, str, str]] = []
    seen_ids: set[int] = set()
    for match in matches:
        if match[0] in seen_ids:
            continue
        seen_ids.add(match[0])
        deduped.append(match)
    return deduped


def _extract_oj_refs(description: str) -> list[str]:
    return re.findall(r"OJ\s+[CL]\s+\d+[A-Z/0-9.,\-\s]*", description)


def _extract_quota_order_number(description: str) -> str | None:
    patterns = (
        r"\border\s+(?:number|no\.?)\s*[:#-]?\s*(\d{2}\.\d{4})",
        r"\bquota\s+(?:order\s+)?(?:number|no\.?)?\s*[:#-]?\s*(\d{2}\.\d{4})",
        r"\b(09\.\d{4})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, description, flags=re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _extract_document_code(description: str) -> str | None:
    match = re.search(r"\b([A-Z]\d{3})\b", description)
    return match.group(1) if match else None


def _infer_document_description(description: str) -> str | None:
    text = description.lower()
    if "import licence" in text or "import license" in text:
        return "Import licence"
    if "export licence" in text or "export license" in text:
        return "Export licence"
    if "certificate" in text:
        return "Certificate/proof document"
    if "presentation of" in text:
        return "Document presentation required"
    return None
