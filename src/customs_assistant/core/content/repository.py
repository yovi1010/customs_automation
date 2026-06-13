"""Read-only repository for the regulatory content SQLite bundle."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from customs_assistant.core.content.models import (
    AgreementArticle,
    AgreementCoverage,
    ContentManifest,
    ContentMetadataValue,
    ContentOriginRule,
    ExplanatoryNote,
    NomenclatureContext,
    OriginContentChunk,
    OriginCoreRules,
    TaricMeasureRecord,
)

_INVALID_JSON_VALUE = object()


class ContentBundleNotFoundError(RuntimeError):
    """Raised when the configured regulatory content bundle is unavailable."""


class ContentRepository:
    """Read-only access to the versioned regulatory content bundle.

    Args:
        db_path: Path to ``content.db``.
        manifest_path: Optional path to ``manifest.json``.

    Raises:
        ContentBundleNotFoundError: If the SQLite bundle does not exist.
    """

    def __init__(self, db_path: str | Path, manifest_path: str | Path | None = None):
        self.db_path = Path(db_path)
        if not self.db_path.exists():
            raise ContentBundleNotFoundError(
                f"Regulatory content bundle not found at {self.db_path}. "
                "Run `python setup_data.py` to build it."
            )
        self.manifest_path = (
            Path(manifest_path)
            if manifest_path is not None
            else self.db_path.with_name("manifest.json")
        )
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._table_cache: dict[str, bool] = {}

    @property
    def conn(self) -> sqlite3.Connection:
        """Return the lazily opened SQLite connection.

        Returns:
            Thread-shareable SQLite connection.
        """

        if self._conn is None:
            with self._lock:
                if self._conn is None:
                    uri = f"file:{self.db_path.as_posix()}?mode=ro"
                    self._conn = sqlite3.connect(
                        uri, uri=True, check_same_thread=False
                    )
                    self._conn.row_factory = sqlite3.Row
        return self._conn

    def get_manifest(self) -> ContentManifest:
        """Return the content bundle manifest.

        Returns:
            Content manifest from ``manifest.json`` or the SQLite manifest table.
        """

        if self.manifest_path.exists():
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return ContentManifest.model_validate(payload)

        row = self.conn.execute("SELECT * FROM content_manifest LIMIT 1").fetchone()
        if row is None:
            return ContentManifest(
                corpus_version="unknown",
                build_timestamp=datetime.fromtimestamp(0),
                schema_version="unknown",
                db_path=str(self.db_path),
            )
        columns = set(row.keys())
        return ContentManifest(
            corpus_version=row["corpus_version"],
            build_timestamp=datetime.fromisoformat(row["build_timestamp"]),
            source_checksums=json.loads(row["source_checksums"] or "{}"),
            schema_version=row["schema_version"],
            db_path=str(self.db_path),
            content_db_schema_version=(
                row["content_db_schema_version"]
                if "content_db_schema_version" in columns
                else row["schema_version"]
            ),
            origin_chunk_count=(
                int(row["origin_chunk_count"])
                if "origin_chunk_count" in columns and row["origin_chunk_count"] is not None
                else 0
            ),
            origin_fts_count=(
                int(row["origin_fts_count"])
                if "origin_fts_count" in columns and row["origin_fts_count"] is not None
                else 0
            ),
            origin_vector_index_path=(
                row["origin_vector_index_path"]
                if "origin_vector_index_path" in columns
                else None
            ),
            origin_vector_index_checksum=(
                row["origin_vector_index_checksum"]
                if "origin_vector_index_checksum" in columns
                else None
            ),
            origin_vector_index_version=(
                row["origin_vector_index_version"]
                if "origin_vector_index_version" in columns
                else None
            ),
        )

    def get_nomenclature_context(self, code: str) -> NomenclatureContext | None:
        """Return nomenclature context for the nearest matching code.

        Args:
            code: HS, CN, or TARIC code.

        Returns:
            Matching nomenclature context, or ``None``.
        """

        normalized = self._normalize_code(code)
        candidates = [normalized[:length] for length in (10, 8, 6, 4, 2) if len(normalized) >= length]
        with self._lock:
            for candidate in candidates:
                row = self.conn.execute(
                    "SELECT code, level, parent_code, description, valid_from, "
                    "valid_to, declarable FROM nomenclature_nodes WHERE code = ?",
                    (candidate,),
                ).fetchone()
                if row is not None:
                    return NomenclatureContext(
                        code=row["code"],
                        level=row["level"],
                        parent_code=row["parent_code"],
                        description=row["description"] or "",
                        valid_from=row["valid_from"],
                        valid_to=row["valid_to"],
                        declarable=bool(row["declarable"]),
                    )
        return None

    def get_nomenclature_children(
        self,
        code: str,
        limit: int = 20,
    ) -> list[NomenclatureContext]:
        """Return child or descendant nomenclature nodes under a code.

        Args:
            code: HS, CN, or TARIC code used as the parent or prefix.
            limit: Maximum number of nodes to return.

        Returns:
            Matching child or descendant nomenclature contexts.
        """

        normalized = self._normalize_code(code)
        if not normalized:
            return []
        row_limit = max(1, min(limit, 100))
        with self._lock:
            rows = self.conn.execute(
                "SELECT code, level, parent_code, description, valid_from, "
                "valid_to, declarable FROM nomenclature_nodes "
                "WHERE parent_code = ? ORDER BY code LIMIT ?",
                (normalized, row_limit),
            ).fetchall()
            if not rows:
                rows = self.conn.execute(
                    "SELECT code, level, parent_code, description, valid_from, "
                    "valid_to, declarable FROM nomenclature_nodes "
                    "WHERE code LIKE ? AND code != ? "
                    "ORDER BY length(code), code LIMIT ?",
                    (f"{normalized}%", normalized, row_limit),
                ).fetchall()
        return [
            NomenclatureContext(
                code=row["code"],
                level=row["level"],
                parent_code=row["parent_code"],
                description=row["description"] or "",
                valid_from=row["valid_from"],
                valid_to=row["valid_to"],
                declarable=bool(row["declarable"]),
            )
            for row in rows
        ]

    def get_explanatory_notes(
        self,
        code: str,
        note_type: str | None = None,
    ) -> list[ExplanatoryNote]:
        """Return explanatory notes that cover a code.

        Args:
            code: HS, CN, or TARIC code.
            note_type: Optional note family filter.

        Returns:
            List of explanatory notes.
        """

        normalized = self._normalize_code(code)
        clauses = ["(code_start = ? OR ? LIKE code_start || '%' OR code_start LIKE ? || '%')"]
        params: list[str] = [normalized, normalized, normalized]
        if note_type:
            clauses.append("note_type = ?")
            params.append(note_type)
        rows = self.conn.execute(
            "SELECT note_type, code_start, code_end, text, source_document_id, "
            f"citation_anchor FROM explanatory_notes WHERE {' AND '.join(clauses)} "
            "ORDER BY note_type, code_start LIMIT 20",
            tuple(params),
        ).fetchall()
        return [
            ExplanatoryNote(
                note_type=row["note_type"],
                code_start=row["code_start"],
                code_end=row["code_end"],
                text=row["text"],
                source_document_id=row["source_document_id"],
                citation_anchor=row["citation_anchor"],
            )
            for row in rows
        ]

    def get_origin_rules(
        self,
        agreement_slug: str,
        hs_code: str,
    ) -> list[ContentOriginRule]:
        """Return product-specific origin rules for an agreement and HS code.

        Args:
            agreement_slug: Canonical agreement slug.
            hs_code: HS, CN, or TARIC code.

        Returns:
            Matching product-specific rules, with ``ex`` rules prioritized.
        """

        rows = self.conn.execute(
            "SELECT agreement_slug, hs_range, rule_text, is_ex_rule, valid_from, "
            "valid_to, source_document_id, source_citation "
            "FROM origin_psr_rules WHERE agreement_slug = ?",
            (agreement_slug,),
        ).fetchall()
        ex_rules: list[ContentOriginRule] = []
        general_rules: list[ContentOriginRule] = []
        for row in rows:
            if not self._code_matches(hs_code, row["hs_range"]):
                continue
            rule = ContentOriginRule(
                agreement_slug=row["agreement_slug"],
                hs_range=row["hs_range"],
                rule_text=row["rule_text"],
                is_ex_rule=bool(row["is_ex_rule"]),
                valid_from=row["valid_from"],
                valid_to=row["valid_to"],
                source_document_id=row["source_document_id"],
                source_citation=row["source_citation"],
            )
            if rule.is_ex_rule:
                ex_rules.append(rule)
            else:
                general_rules.append(rule)

        if ex_rules:
            return (ex_rules + general_rules)[:10]
        return general_rules[:10]

    def get_taric_measures(
        self,
        code: str,
        origin_country: str | None = None,
        reference_date: date | str | None = None,
        additional_code: str | None = None,
    ) -> list[TaricMeasureRecord]:
        """Return regulatory measures linked to a TARIC or CN code.

        Args:
            code: TARIC, CN, or HS code.
            origin_country: Optional origin country filter.
            reference_date: Optional date used to filter measure validity.
            additional_code: Optional declaration additional code to match.

        Returns:
            Matching regulatory measures ordered by code specificity.
        """

        normalized = self._normalize_code(code)
        if not normalized:
            return []

        clauses = ["(code = ? OR ? LIKE code || '%' OR code LIKE ? || '%')"]
        params: list[str] = [normalized, normalized, normalized]
        normalized_origin = self._normalize_area_code(origin_country)
        normalized_additional_code = self._normalize_additional_code(additional_code)
        resolved_reference_date = self._coerce_date(reference_date)

        rows = self.conn.execute(
            "SELECT id, measure_type, code, origin_country, additional_code, valid_from, "
            "valid_to, duty_expression, quota_metadata, restriction_metadata "
            f"FROM taric_measures WHERE {' AND '.join(clauses)} "
            "ORDER BY length(code) DESC, measure_type, id",
            tuple(params),
        ).fetchall()

        measures: list[TaricMeasureRecord] = []
        seen: set[tuple[str, str, str | None, str | None, str | None, str | None, str | None]] = set()
        for row in rows:
            metadata = self._load_measure_metadata(row["quota_metadata"], row["restriction_metadata"])
            measure = TaricMeasureRecord(
                code=row["code"] or "",
                goods_description=self._coerce_text(metadata.get("goods_nomenclature_description")),
                goods_level=self._coerce_text(metadata.get("goods_nomenclature_level")),
                goods_parent_code=self._coerce_text(metadata.get("goods_nomenclature_parent_code")),
                declarable=self._coerce_optional_bool(metadata.get("goods_nomenclature_declarable")),
                measure_type=row["measure_type"] or "",
                measure_type_id=self._coerce_int(metadata.get("measure_type_id")),
                origin_country=row["origin_country"],
                additional_code=row["additional_code"],
                valid_from=row["valid_from"],
                valid_to=row["valid_to"],
                duty_expression=row["duty_expression"],
                regulation_oj_ref=self._coerce_text(metadata.get("regulation_oj_ref")),
                description=self._coerce_text(metadata.get("description")),
                manufacturer_required=self._coerce_bool(metadata.get("manufacturer_required")),
                quota_order_number=self._coerce_text(metadata.get("quota_order_number")),
                document_code=self._coerce_text(metadata.get("document_code")),
                document_type_code=self._coerce_text(metadata.get("document_type_code")),
                licence_required=self._coerce_bool(metadata.get("licence_required")),
                geographical_area_id=self._coerce_text(
                    metadata.get("geographical_area_id") or row["origin_country"]
                ),
                geographical_area_description=self._coerce_text(metadata.get("geographical_area_description")),
                additional_code_description=self._coerce_text(metadata.get("additional_code_description")),
                regulation_id=self._coerce_text(metadata.get("regulation_id")),
                regulation_url=self._coerce_text(metadata.get("regulation_url")),
                source_document_id=self._coerce_int(metadata.get("source_document_id")),
                metadata=metadata,
            )
            if not self._measure_valid_on(measure, resolved_reference_date):
                continue
            if not self._measure_applies_to_origin(measure, normalized_origin):
                continue
            if not self._measure_matches_additional_code(
                measure,
                normalized_additional_code,
            ):
                continue
            key = (
                measure.code,
                measure.measure_type,
                measure.regulation_oj_ref,
                measure.origin_country,
                measure.additional_code,
                measure.quota_order_number,
                measure.document_code,
            )
            if key in seen:
                continue
            seen.add(key)
            measures.append(measure)
        return measures

    def get_agreement_articles(
        self,
        agreement_slug: str,
        query: str | None = None,
    ) -> list[AgreementArticle]:
        """Return agreement articles, optionally filtered by a plain text query.

        Args:
            agreement_slug: Canonical agreement slug.
            query: Optional search text.

        Returns:
            Matching agreement articles.
        """

        params: list[str] = [agreement_slug]
        where = "aa.agreement_slug = ?"
        if query:
            terms = [term for term in re.split(r"\W+", query.lower()) if len(term) > 3]
            for term in terms[:5]:
                where += " AND (lower(aa.title) LIKE ? OR lower(aa.text) LIKE ?)"
                like = f"%{term}%"
                params.extend([like, like])

        rows = self.conn.execute(
            "SELECT aa.agreement_slug, aa.article_number, aa.title, aa.text, "
            "aa.source_document_id, sd.url_or_path, aa.citation_anchor "
            "FROM agreement_articles aa "
            "LEFT JOIN source_documents sd ON sd.id = aa.source_document_id "
            f"WHERE {where} "
            "ORDER BY aa.article_number LIMIT 12",
            tuple(params),
        ).fetchall()
        return [
            AgreementArticle(
                agreement_slug=row["agreement_slug"],
                article_number=row["article_number"],
                title=row["title"],
                text=row["text"],
                source_document_id=row["source_document_id"],
                source_url_or_path=row["url_or_path"],
                citation_anchor=row["citation_anchor"],
            )
            for row in rows
        ]

    def resolve_agreement_alias(self, alias: str) -> str | None:
        """Resolve a user-facing agreement alias to a canonical slug.

        Args:
            alias: Agreement name, country, acronym, or slug.

        Returns:
            Canonical agreement slug, or ``None`` when unknown.
        """

        normalized = self._normalize_alias(alias)
        if not normalized:
            return None
        if self._table_exists("agreement_aliases"):
            row = self.conn.execute(
                "SELECT agreement_slug FROM agreement_aliases WHERE alias = ?",
                (normalized,),
            ).fetchone()
            if row is not None:
                return str(row["agreement_slug"])
        if not self._table_exists("trade_agreements"):
            return None
        row = self.conn.execute(
            "SELECT slug FROM trade_agreements WHERE lower(slug) = ?",
            (normalized,),
        ).fetchone()
        return str(row["slug"]) if row is not None else None

    def get_origin_chunk(self, chunk_id: str) -> OriginContentChunk | None:
        """Return one origin content chunk by stable ID.

        Args:
            chunk_id: Stable chunk identifier.

        Returns:
            Matching origin content chunk, or ``None``.
        """

        if not self._table_exists("origin_content_chunks"):
            return None
        row = self.conn.execute(
            "SELECT occ.chunk_id, occ.agreement_slug, occ.content_type, occ.title, "
            "occ.text, occ.source_document_id, sd.url_or_path, occ.citation_anchor, "
            "occ.checksum, occ.metadata "
            "FROM origin_content_chunks occ "
            "LEFT JOIN source_documents sd ON sd.id = occ.source_document_id "
            "WHERE occ.chunk_id = ?",
            (chunk_id,),
        ).fetchone()
        return self._origin_chunk_from_row(row) if row is not None else None

    def search_origin_chunks(
        self,
        query: str,
        agreement_slug: str | None = None,
        content_types: list[str] | None = None,
        limit: int = 8,
    ) -> list[OriginContentChunk]:
        """Search origin treaty chunks with SQLite FTS and LIKE fallback.

        Args:
            query: User query or retrieval text.
            agreement_slug: Optional canonical agreement slug filter.
            content_types: Optional chunk content-type filter.
            limit: Maximum number of chunks.

        Returns:
            Ranked origin content chunks. Exact and FTS retrieval are deterministic
            and do not require a vector index.
        """

        fts_query = self._build_fts_query(query)
        if not fts_query:
            return []
        if not self._table_exists("origin_content_chunks"):
            return []

        try:
            return self._search_origin_chunks_fts(
                fts_query=fts_query,
                agreement_slug=agreement_slug,
                content_types=content_types,
                limit=limit,
            )
        except sqlite3.Error:
            return self._search_origin_chunks_like(
                query=query,
                agreement_slug=agreement_slug,
                content_types=content_types,
                limit=limit,
            )

    def get_agreement_coverage(self, agreement_slug: str) -> AgreementCoverage:
        """Return coverage status for an agreement.

        Args:
            agreement_slug: Canonical agreement slug.

        Returns:
            Coverage status and missing categories.
        """

        agreement = self.conn.execute(
            "SELECT coverage_status FROM trade_agreements WHERE slug = ?",
            (agreement_slug,),
        ).fetchone()
        if agreement is None:
            return AgreementCoverage(
                agreement_slug=agreement_slug,
                status="missing",
                missing_categories=["agreement_metadata", "articles", "psr_rules", "core_rules"],
            )

        missing: list[str] = []
        checks = {
            "articles": (
                "SELECT COUNT(*) FROM agreement_articles WHERE agreement_slug = ?"
            ),
            "psr_rules": (
                "SELECT COUNT(*) FROM origin_psr_rules WHERE agreement_slug = ?"
            ),
            "core_rules": (
                "SELECT COUNT(*) FROM origin_core_rules WHERE agreement_slug = ?"
            ),
        }
        for category, sql in checks.items():
            count = self.conn.execute(sql, (agreement_slug,)).fetchone()[0]
            if count == 0:
                missing.append(category)

        declared = agreement["coverage_status"] or "partial"
        if declared == "metadata-only" or len(missing) == len(checks):
            status: Literal["full", "partial", "metadata-only", "missing"] = "metadata-only"
        elif missing:
            status = "partial"
        else:
            status = "full"
        return AgreementCoverage(
            agreement_slug=agreement_slug,
            status=status,
            missing_categories=missing,
        )

    def get_origin_core_rules(self, agreement_slug: str) -> OriginCoreRules:
        """Return core origin rules for an agreement.

        Args:
            agreement_slug: Canonical agreement slug.

        Returns:
            Core origin rules. Empty fields are ``None`` when not loaded.
        """

        rows = self.conn.execute(
            "SELECT rule_type, text FROM origin_core_rules WHERE agreement_slug = ?",
            (agreement_slug,),
        ).fetchall()
        values = {row["rule_type"]: row["text"] for row in rows}
        return OriginCoreRules(
            agreement_slug=agreement_slug,
            insufficient_operations=values.get("insufficient_operations"),
            cumulation=values.get("cumulation"),
            proof_requirements=values.get("proof_requirements"),
            direct_transport=values.get("direct_transport"),
        )

    def _search_origin_chunks_fts(
        self,
        fts_query: str,
        agreement_slug: str | None,
        content_types: list[str] | None,
        limit: int,
    ) -> list[OriginContentChunk]:
        if not self._table_exists("origin_content_chunks_fts"):
            raise sqlite3.OperationalError("origin_content_chunks_fts is unavailable")
        clauses = ["origin_content_chunks_fts MATCH ?"]
        params: list[object] = [fts_query]
        if agreement_slug:
            clauses.append("fts.agreement_slug = ?")
            params.append(agreement_slug)
        if content_types:
            placeholders = ",".join("?" for _ in content_types)
            clauses.append(f"fts.content_type IN ({placeholders})")
            params.extend(content_types)
        params.append(max(1, limit))
        rows = self.conn.execute(
            "SELECT occ.chunk_id, occ.agreement_slug, occ.content_type, occ.title, "
            "occ.text, occ.source_document_id, sd.url_or_path, occ.citation_anchor, "
            "occ.checksum, occ.metadata, -bm25(origin_content_chunks_fts) AS score "
            "FROM origin_content_chunks_fts fts "
            "JOIN origin_content_chunks occ ON occ.chunk_id = fts.chunk_id "
            "LEFT JOIN source_documents sd ON sd.id = occ.source_document_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY score DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [self._origin_chunk_from_row(row) for row in rows]

    def _search_origin_chunks_like(
        self,
        query: str,
        agreement_slug: str | None,
        content_types: list[str] | None,
        limit: int,
    ) -> list[OriginContentChunk]:
        terms = [term for term in re.split(r"\W+", query.lower()) if len(term) > 2]
        if not terms:
            return []
        clauses = []
        params: list[object] = []
        for term in terms[:6]:
            clauses.append("(lower(occ.title) LIKE ? OR lower(occ.text) LIKE ?)")
            like = f"%{term}%"
            params.extend([like, like])
        if agreement_slug:
            clauses.append("occ.agreement_slug = ?")
            params.append(agreement_slug)
        if content_types:
            placeholders = ",".join("?" for _ in content_types)
            clauses.append(f"occ.content_type IN ({placeholders})")
            params.extend(content_types)
        params.append(max(1, limit))
        rows = self.conn.execute(
            "SELECT occ.chunk_id, occ.agreement_slug, occ.content_type, occ.title, "
            "occ.text, occ.source_document_id, sd.url_or_path, occ.citation_anchor, "
            "occ.checksum, occ.metadata, NULL AS score "
            "FROM origin_content_chunks occ "
            "LEFT JOIN source_documents sd ON sd.id = occ.source_document_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY occ.agreement_slug, occ.content_type, occ.chunk_id LIMIT ?",
            tuple(params),
        ).fetchall()
        return [self._origin_chunk_from_row(row) for row in rows]

    def _origin_chunk_from_row(self, row: sqlite3.Row) -> OriginContentChunk:
        metadata = self._load_json_metadata(row["metadata"])
        row_keys = row.keys()
        score = row["score"] if "score" in row_keys else None
        return OriginContentChunk(
            chunk_id=row["chunk_id"],
            agreement_slug=row["agreement_slug"],
            content_type=row["content_type"],
            title=row["title"],
            text=row["text"],
            source_document_id=row["source_document_id"],
            source_url_or_path=row["url_or_path"],
            citation_anchor=row["citation_anchor"],
            checksum=row["checksum"],
            score=float(score) if score is not None else None,
            metadata=metadata,
        )

    def _table_exists(self, table_name: str) -> bool:
        with self._lock:
            cached = self._table_cache.get(table_name)
            if cached is not None:
                return cached
            row = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
                (table_name,),
            ).fetchone()
            exists = row is not None
            self._table_cache[table_name] = exists
            return exists

    @staticmethod
    def _normalize_code(code: str) -> str:
        return re.sub(r"\D", "", code or "")

    @staticmethod
    def _normalize_alias(value: str) -> str:
        return re.sub(r"\s+", " ", str(value or "").strip().lower())

    @staticmethod
    def _build_fts_query(query: str) -> str:
        terms = [
            term.lower()
            for term in re.split(r"\W+", query or "")
            if len(term) > 2
        ]
        return " OR ".join(f"{term}*" for term in terms[:8])

    @staticmethod
    def _load_json_metadata(value: str | None) -> dict[str, ContentMetadataValue]:
        if not value:
            return {}
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return {}
        if not isinstance(decoded, dict):
            return {}
        normalized: dict[str, ContentMetadataValue] = {}
        for key, item in decoded.items():
            normalized_item = ContentRepository._normalize_json_value(item)
            if normalized_item is _INVALID_JSON_VALUE:
                continue
            normalized[str(key)] = normalized_item
        return normalized

    @staticmethod
    def _normalize_area_code(value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper().replace(" ", "_")
        if normalized in {"", "ALL", "ERGA_OMNES", "ERGAOMNES", "1011"}:
            return None
        return normalized

    @staticmethod
    def _normalize_additional_code(value: str | None) -> str | None:
        if value is None:
            return None
        normalized = re.sub(r"\s+", "", value.strip().upper())
        return normalized or None

    @classmethod
    def _coerce_date(cls, value: date | str | None) -> date | None:
        if value is None:
            return None
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        text = str(value).strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None

    @classmethod
    def _measure_valid_on(
        cls,
        measure: TaricMeasureRecord,
        reference_date: date | None,
    ) -> bool:
        if reference_date is None:
            return True
        if measure.valid_from and reference_date < measure.valid_from:
            return False
        return not (measure.valid_to and reference_date > measure.valid_to)

    @classmethod
    def _measure_applies_to_origin(
        cls,
        measure: TaricMeasureRecord,
        origin_country: str | None,
    ) -> bool:
        if origin_country is None:
            return True

        excluded = cls._metadata_area_codes(measure.metadata.get("excluded_countries"))
        if origin_country in excluded:
            return False

        scope = cls._normalize_area_code(
            measure.origin_country or cls._coerce_text(measure.metadata.get("geographical_area_id"))
        )
        if scope is None:
            return True
        if scope == origin_country:
            return True

        members = cls._metadata_area_codes(measure.metadata.get("geographical_area_members"))
        return origin_country in members

    @classmethod
    def _measure_matches_additional_code(
        cls,
        measure: TaricMeasureRecord,
        additional_code: str | None,
    ) -> bool:
        if additional_code is None:
            return True
        measure_code = cls._normalize_additional_code(measure.additional_code)
        return measure_code is None or measure_code == additional_code

    @classmethod
    def _metadata_area_codes(cls, value: object) -> set[str]:
        if isinstance(value, list):
            return {
                normalized
                for item in value
                if (normalized := cls._normalize_area_code(str(item))) is not None
            }
        if isinstance(value, str):
            return {
                normalized
                for item in re.split(r"[,\s;]+", value)
                if (normalized := cls._normalize_area_code(item)) is not None
            }
        return set()

    @staticmethod
    def _coerce_int(value: object) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _coerce_text(value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _coerce_bool(value: object) -> bool:
        if isinstance(value, bool):
            return value
        if value is None:
            return False
        if isinstance(value, (int, float)):
            return value != 0
        return str(value).strip().lower() in {"1", "true", "yes", "y"}

    @staticmethod
    def _coerce_optional_bool(value: object) -> bool | None:
        if value is None or value == "":
            return None
        return ContentRepository._coerce_bool(value)

    @staticmethod
    def _load_measure_metadata(
        quota_metadata: str | None,
        restriction_metadata: str | None,
    ) -> dict[str, ContentMetadataValue]:
        payload = quota_metadata or restriction_metadata
        if not payload:
            return {}
        try:
            decoded = json.loads(payload)
        except json.JSONDecodeError:
            return {}
        if not isinstance(decoded, dict):
            return {}
        normalized: dict[str, ContentMetadataValue] = {}
        for key, value in decoded.items():
            json_value = ContentRepository._normalize_json_value(value)
            if json_value is not _INVALID_JSON_VALUE:
                normalized[str(key)] = json_value
        return normalized

    @staticmethod
    def _normalize_json_value(value: object) -> ContentMetadataValue | object:
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        if isinstance(value, list):
            normalized_list: list[ContentMetadataValue] = []
            for item in value:
                normalized_item = ContentRepository._normalize_json_value(item)
                if normalized_item is _INVALID_JSON_VALUE:
                    continue
                normalized_list.append(normalized_item)
            return normalized_list
        if isinstance(value, dict):
            normalized_dict: dict[str, ContentMetadataValue] = {}
            for key, item in value.items():
                normalized_item = ContentRepository._normalize_json_value(item)
                if normalized_item is _INVALID_JSON_VALUE:
                    continue
                normalized_dict[str(key)] = normalized_item
            return normalized_dict
        return _INVALID_JSON_VALUE

    def _code_matches(self, hs_code: str, db_code: str) -> bool:
        hs_norm = self._normalize_code(hs_code)
        db_norm = re.sub(r"[^0-9\-]", "", (db_code or "").split("(")[0])
        if "chapter" in (db_code or "").lower() and db_norm and len(db_norm) == 1:
            db_norm = db_norm.zfill(2)
        if not hs_norm or not db_norm:
            return False
        if "-" in db_norm:
            parts = db_norm.split("-")
            if len(parts) == 2 and parts[0] and parts[1]:
                start = parts[0].ljust(len(hs_norm), "0")
                end = parts[1].ljust(len(hs_norm), "9")
                return start <= hs_norm <= end
        return hs_norm.startswith(db_norm) or db_norm.startswith(hs_norm)
