"""
BTI Search Engine
Search for relevant Binding Tariff Information decisions.
"""

import asyncio
import hashlib
import logging
import re
from datetime import date, timedelta
from pathlib import Path

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_vector_index import BTI_VECTOR_COLLECTION
from customs_assistant.core.config import EmbeddingProvider, get_config
from customs_assistant.core.embedding_providers import (
    EmbeddingProviderError,
    get_embedding_provider,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    BTIDecision,
    BTIEvidenceTier,
    BTIRetrievalChannel,
    BTIRetrievalResult,
)

logger = logging.getLogger(__name__)


BTI_SOURCE_CORPUS = "ebti-daily-publications"
BTI_RETRIEVAL_ALGORITHM_VERSION = "bti-relevance-v2"
STRONG_SEMANTIC_EVIDENCE_THRESHOLD = 0.98
WARNING_SEMANTIC_EVIDENCE_THRESHOLD = 0.94
STRONG_LEXICAL_OVERLAP_THRESHOLD = 0.75
WARNING_LEXICAL_OVERLAP_THRESHOLD = 0.5
WEAK_PRODUCT_TERMS = {
    "permanent",
}
EXPLICIT_FACT_CONFLICT_TERMS = {
    "label",
    "labels",
    "leaflet",
    "manual",
    "package",
    "packaging",
    "insert",
    "retail",
}
_STOPWORDS = {
    "and",
    "are",
    "for",
    "from",
    "goods",
    "into",
    "not",
    "product",
    "the",
    "use",
    "used",
    "with",
}
_ACTIVE_STATUS_VALUE = "valid"
_INACTIVE_STATUS_VALUES = {
    "cancelled",
    "canceled",
    "expired",
    "invalid",
    "invalidated",
    "not valid",
    "outdated",
    "revoked",
}
_PRODUCT_SYNONYMS = {
    "accumulator": "battery",
    "accumulators": "battery",
    "battery": "battery",
    "batteries": "battery",
    "cell": "battery",
    "cells": "battery",
    "cycle": "bike",
    "cycles": "bike",
    "e-bike": "bike",
    "ebike": "bike",
    "li-ion": "lithium",
    "lithium-ion": "lithium",
    "module": "pack",
    "modules": "pack",
    "pack": "pack",
    "packs": "pack",
    "rechargeable": "battery",
}


def normalize_bti_nomenclature_code(value: str | None) -> str:
    """Normalize an eBTI nomenclature code to its visible HS/CN/TARIC digits.

    Args:
        value: Raw eBTI nomenclature code, possibly with ``*`` placeholders.

    Returns:
        The visible code, capped at the 10-digit TARIC nomenclature length.

    Raises:
        None.
    """

    text = str(value or "").strip().replace(" ", "").replace(".", "")
    if not text:
        return ""

    masked_match = re.match(r"^(\d{4,10})\*+", text)
    if masked_match:
        return masked_match.group(1)

    digits = "".join(character for character in text if character.isdigit())
    return digits[:10]


def extract_bti_search_terms(
    description: str,
    material: str | None,
    intended_use: str | None,
) -> list[str]:
    """Extract normalized BTI product search terms.

    Args:
        description: Product description.
        material: Optional material text.
        intended_use: Optional intended-use text.

    Returns:
        Search terms in priority order.

    Raises:
        None.
    """

    return BTISearchEngine._extract_search_terms(description, material, intended_use)


def matched_terms_for_bti_decision(
    decision: BTIDecision,
    terms: list[str],
) -> list[str]:
    """Return query terms found in a BTI decision.

    Args:
        decision: BTI decision to inspect.
        terms: Query terms extracted from the product.

    Returns:
        Matched terms in input order.

    Raises:
        None.
    """

    return BTISearchEngine.matched_terms_for_decision(decision, terms)


def match_quality_for_bti_decision(
    decision: BTIDecision,
    *,
    terms: list[str],
    chapter_hints: list[str],
) -> str:
    """Return the retrieval match quality for a BTI candidate.

    Args:
        decision: BTI decision to inspect.
        terms: Query terms extracted from the product.
        chapter_hints: Chapter hints from legal context retrieval.

    Returns:
        ``strong``, ``weak``, ``chapter_hint``, or ``unknown``.

    Raises:
        None.
    """

    return BTISearchEngine.match_quality_for_decision(
        decision,
        terms=terms,
        chapter_hints=chapter_hints,
    )


class BTISearchEngine:
    """Search engine for BTI decisions."""

    def __init__(
        self,
        db_path: str = "data/bti.duckdb",
        read_only: bool = True,
        *,
        vector_index_path: str | None = None,
        vector_collection_name: str | None = None,
        vector_retrieval_enabled: bool | None = None,
    ):
        """
        Initialize BTI search engine.

        Args:
            db_path: Path to BTI DuckDB database
            read_only: Open database in read-only mode
            vector_index_path: Optional Chroma BTI vector sidecar path.
            vector_collection_name: Optional Chroma collection name override.
            vector_retrieval_enabled: Optional runtime vector retrieval override.
        """
        self.db = BTIDatabase(db_path, read_only=read_only)
        config = get_config()
        self.vector_index_path = Path(vector_index_path or config.bti_vector_index_path)
        self.vector_collection_name = (
            vector_collection_name
            or config.bti_vector_collection_name
            or BTI_VECTOR_COLLECTION
        )
        self.vector_retrieval_enabled = (
            config.bti_vector_retrieval_enabled
            if vector_retrieval_enabled is None
            else vector_retrieval_enabled
        )
        self.vector_diagnostics: list[dict[str, str]] = []

    def _record_vector_diagnostic(self, code: str, message: str) -> None:
        """Record a structured vector-retrieval diagnostic for audit metadata."""

        self.vector_diagnostics.append({"code": code, "message": message})

    def search_by_code(
        self,
        hs_code: str,
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: str | None = "auto",
        importer_eori: str | None = None,
    ) -> list[BTIDecision]:
        """
        Search BTI decisions by HS/TARIC code.

        Args:
            hs_code: HS or TARIC code (4-10 digits)
            limit: Maximum number of results
            only_valid: Only return valid (non-expired) decisions
            min_issue_date: Minimum date of issue (YYYY-MM-DD).
                           Defaults to 5 years ago if not specified.
                           Pass None to disable date filtering (historical research).
            importer_eori: Optional importer EORI used to identify own binding BTIs.

        Returns:
            List of matching BTI decisions
        """
        # Normalize code (remove spaces, dots)
        clean_code = hs_code.replace(" ", "").replace(".", "")

        # Define search candidates (exact, 8-digit CN, 6-digit HS)
        candidates = [clean_code]
        if len(clean_code) > 8:
            candidates.append(clean_code[:8])
        if len(clean_code) > 6:
            candidates.append(clean_code[:6])

        # Ensure uniqueness while preserving order
        candidates = list(dict.fromkeys(candidates))

        # Resolve min_issue_date: "auto" -> 5 years ago, None -> no filter, string -> use as-is
        effective_min_date = self._resolve_min_date(min_issue_date)

        for code in candidates:
            # Build query
            query = """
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
                    PLACE_OF_ISSUE,
                    DATE_OF_ISSUE,
                    NAME_AND_ADDRESS
                FROM bti
                WHERE NOMENCLATURE_CODE LIKE ?
            """

            params = [f"{code}%"]

            if only_valid:
                query += self._active_status_where_clause()

            if effective_min_date:
                query += " AND DATE_OF_ISSUE >= ?"
                params.append(effective_min_date)

            query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
            params.append(max(limit * 5, limit) if only_valid else limit)

            try:
                results = self.db.conn.execute(query, params).fetchall()

                if results:
                    logger.info(f"Found {len(results)} BTI decisions for code search: {code} (Original: {hs_code})")
                    bti_list: list[BTIDecision] = []
                    for row in results:
                        try:
                            bti_list.append(
                                self._row_to_decision(
                                    row,
                                    importer_eori=importer_eori,
                                )
                            )
                        except Exception as e:
                            log_safe_event(
                                logger,
                                logging.ERROR,
                                "bti.row_mapping_failed",
                                content=row,
                                error=e,
                            )
                    if only_valid:
                        bti_list = self.filter_active_decisions(bti_list)
                    if bti_list:
                        return bti_list[:limit]

            except Exception as e:
                log_safe_event(logger, logging.WARNING, "bti.table_query_failed", error=e)
                return []

        logger.info(f"No BTI decisions found for code: {hs_code} (tried {candidates})")
        return []

    def search_by_product(
        self,
        description: str,
        *,
        material: str | None = None,
        intended_use: str | None = None,
        chapter_hints: list[str] | None = None,
        country: str | None = None,
        language: str | None = None,
        importer_eori: str | None = None,
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: str | None = "auto",
    ) -> list[BTIDecision]:
        """Search active BTI decisions by product similarity before code selection.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            chapter_hints: Optional HS chapter hints from the context engine.
            country: Optional country context used as a weak ranking boost.
            language: Optional preferred BTI language used as a weak ranking boost.
            importer_eori: Optional importer EORI for own-BTI binding checks.
            limit: Maximum number of BTI decisions returned.
            only_valid: Whether to restrict to currently valid BTIs.
            min_issue_date: Minimum issue date, ``"auto"`` for the default window.

        Returns:
            Ranked BTI decisions across multiple candidate codes.
        """

        return [
            candidate.decision
            for candidate in self.search_by_product_candidates(
                description,
                material=material,
                intended_use=intended_use,
                chapter_hints=chapter_hints,
                country=country,
                language=language,
                importer_eori=importer_eori,
                limit=limit,
                only_valid=only_valid,
                min_issue_date=min_issue_date,
            )
        ]

    def search_by_product_candidates(
        self,
        description: str,
        *,
        material: str | None = None,
        intended_use: str | None = None,
        chapter_hints: list[str] | None = None,
        country: str | None = None,
        language: str | None = None,
        importer_eori: str | None = None,
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: str | None = "auto",
    ) -> list[BTIRetrievalResult]:
        """Search BTI decisions with internal hybrid retrieval metadata.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            chapter_hints: Optional HS chapter hints from the context engine.
            country: Optional country context used as a weak ranking boost.
            language: Optional preferred BTI language used as a weak ranking boost.
            importer_eori: Optional importer EORI for own-BTI binding checks.
            limit: Maximum number of retrieval candidates returned.
            only_valid: Whether to restrict to currently valid BTIs.
            min_issue_date: Minimum issue date, ``"auto"`` for the default window.

        Returns:
            Gated BTI candidates with audit-only retrieval metadata.
        """

        terms = self._extract_search_terms(description, material, intended_use)
        if not terms:
            return []

        keyword_candidates = self._search_by_product_keyword_candidates(
            description,
            material=material,
            intended_use=intended_use,
            terms=terms,
            chapter_hints=chapter_hints or [],
            country=country,
            language=language,
            importer_eori=importer_eori,
            limit=limit,
            only_valid=only_valid,
            min_issue_date=min_issue_date,
        )
        vector_candidates = self._search_vector_candidates_sync(
            description,
            material=material,
            intended_use=intended_use,
            importer_eori=importer_eori,
            limit=max(limit * 3, limit),
            only_valid=only_valid,
        )
        merged = self._merge_retrieval_candidates(
            keyword_candidates,
            vector_candidates,
            terms=terms,
            chapter_hints=chapter_hints or [],
            country=country,
            language=language,
            limit=limit,
        )

        logger.info(
            "Found %s pre-classification BTI candidate(s) for hybrid product search",
            len(merged),
        )
        return merged

    async def search_by_product_candidates_async(
        self,
        description: str,
        *,
        material: str | None = None,
        intended_use: str | None = None,
        chapter_hints: list[str] | None = None,
        country: str | None = None,
        language: str | None = None,
        importer_eori: str | None = None,
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: str | None = "auto",
    ) -> list[BTIRetrievalResult]:
        """Search BTI decisions from async callers without loop fallbacks.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            chapter_hints: Optional HS chapter hints from the context engine.
            country: Optional country context used as a weak ranking boost.
            language: Optional preferred BTI language used as a weak ranking boost.
            importer_eori: Optional importer EORI for own-BTI binding checks.
            limit: Maximum number of retrieval candidates returned.
            only_valid: Whether to restrict to currently valid BTIs.
            min_issue_date: Minimum issue date, ``"auto"`` for the default window.

        Returns:
            Gated BTI candidates with audit-only retrieval metadata.

        Raises:
            None. Vector retrieval failures are recorded as diagnostics and
            treated as keyword-only retrieval.
        """

        terms = self._extract_search_terms(description, material, intended_use)
        if not terms:
            return []

        keyword_candidates = await asyncio.to_thread(
            self._search_by_product_keyword_candidates,
            description,
            material=material,
            intended_use=intended_use,
            terms=terms,
            chapter_hints=chapter_hints or [],
            country=country,
            language=language,
            importer_eori=importer_eori,
            limit=limit,
            only_valid=only_valid,
            min_issue_date=min_issue_date,
        )
        vector_candidates = await self._search_vector_candidates_async_guarded(
            description,
            material=material,
            intended_use=intended_use,
            importer_eori=importer_eori,
            limit=max(limit * 3, limit),
            only_valid=only_valid,
        )
        merged = self._merge_retrieval_candidates(
            keyword_candidates,
            vector_candidates,
            terms=terms,
            chapter_hints=chapter_hints or [],
            country=country,
            language=language,
            limit=limit,
        )

        logger.info(
            "Found %s pre-classification BTI candidate(s) for async hybrid product search",
            len(merged),
        )
        return merged

    def _search_by_product_keyword_candidates(
        self,
        description: str,
        *,
        material: str | None,
        intended_use: str | None,
        terms: list[str],
        chapter_hints: list[str],
        country: str | None,
        language: str | None,
        importer_eori: str | None,
        limit: int,
        only_valid: bool,
        min_issue_date: str | None,
    ) -> list[BTIRetrievalResult]:
        """Run deterministic keyword BTI retrieval.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            terms: Extracted keyword terms.
            chapter_hints: Candidate HS chapters for a weak boost.
            country: Optional country boost.
            language: Optional language boost.
            importer_eori: Optional importer EORI.
            limit: Maximum number of keyword candidates to retain before merge.
            only_valid: Whether to restrict to active source rows.
            min_issue_date: Minimum issue date filter.

        Returns:
            Keyword candidates with internal ranking metadata.
        """

        effective_min_date = self._resolve_min_date(min_issue_date)
        text_conditions = " OR ".join(
            [
                "(LOWER(DESCRIPTION_OF_GOODS) LIKE ? "
                "OR LOWER(KEYWORDS) LIKE ? "
                "OR LOWER(CLASSIFICATION_JUSTIFICATION) LIKE ?)"
                for _ in terms
            ]
        )
        params: list[str | int] = []
        for term in terms:
            pattern = f"%{term.lower()}%"
            params.extend([pattern, pattern, pattern])

        query = f"""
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
                PLACE_OF_ISSUE,
                DATE_OF_ISSUE,
                NAME_AND_ADDRESS
            FROM bti
            WHERE ({text_conditions})
        """

        if only_valid:
            query += self._active_status_where_clause()
        if effective_min_date:
            query += " AND DATE_OF_ISSUE >= ?"
            params.append(effective_min_date)

        query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
        params.append(max(limit * 5, limit))

        try:
            rows = self.db.conn.execute(query, params).fetchall()
        except Exception as e:
            log_safe_event(
                logger,
                logging.WARNING,
                "bti.product_similarity_query_failed",
                error=e,
            )
            return []

        decisions = [self._row_to_decision(row, importer_eori=importer_eori) for row in rows]
        if only_valid:
            decisions = self.filter_active_decisions(decisions)
        decisions = [
            decision
            for decision in decisions
            if self._decision_has_relevant_product_match(
                decision,
                terms=terms,
                chapter_hints=chapter_hints or [],
            )
        ]
        candidates = [
            self._decision_to_retrieval_result(
                decision,
                channel="keyword",
                terms=terms,
                keyword_score=float(
                    self._product_similarity_score(
                        decision,
                        terms=terms,
                        chapter_hints=chapter_hints,
                        country=country,
                        language=language,
                    )
                ),
            )
            for decision in decisions
        ]
        ranked = sorted(
            candidates,
            key=lambda candidate: candidate.keyword_score or 0.0,
            reverse=True,
        )
        unique: list[BTIRetrievalResult] = []
        seen_refs: set[str] = set()
        for candidate in ranked:
            decision = candidate.decision
            ref_key = self._decision_key(decision)
            if ref_key in seen_refs:
                continue
            unique.append(candidate)
            seen_refs.add(ref_key)
            if len(unique) >= max(limit * 3, limit):
                break

        return unique

    def _vector_retrieval_available(self) -> bool:
        """Return whether vector retrieval is configured and available.

        Args:
            None.

        Returns:
            ``True`` when vector retrieval can be attempted.

        Raises:
            None.
        """

        if not self.vector_retrieval_enabled:
            return False
        if get_config().embedding_provider == EmbeddingProvider.DISABLED:
            return False
        if not self.vector_index_path.exists():
            self._record_vector_diagnostic(
                "missing_vector_index",
                f"BTI vector index configured but missing: {self.vector_index_path}",
            )
            return False
        return True

    def _search_vector_candidates_sync(
        self,
        description: str,
        *,
        material: str | None,
        intended_use: str | None,
        importer_eori: str | None,
        limit: int,
        only_valid: bool,
    ) -> list[BTIRetrievalResult]:
        """Run optional vector retrieval from sync callers.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            importer_eori: Optional importer EORI.
            limit: Maximum vector candidates to request.
            only_valid: Whether inactive BTIs should be discarded.

        Returns:
            Vector candidates or an empty list when the sidecar is unavailable.
        """

        if not self._vector_retrieval_available():
            return []

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            self._record_vector_diagnostic(
                "active_event_loop_skip",
                "BTI vector retrieval skipped inside an active event loop; use keyword retrieval.",
            )
            return []

        try:
            return asyncio.run(
                self._search_vector_candidates(
                    description,
                    material=material,
                    intended_use=intended_use,
                    importer_eori=importer_eori,
                    limit=limit,
                    only_valid=only_valid,
                )
            )
        except (RuntimeError, ValueError, OSError) as exc:
            self._record_vector_diagnostic(
                "vector_runtime_error",
                "BTI vector retrieval unavailable; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.vector_retrieval_unavailable", error=exc)
            return []
        except Exception as exc:
            self._record_vector_diagnostic(
                "unexpected_vector_error",
                "Unexpected BTI vector retrieval error; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.vector_retrieval_failed", error=exc)
            return []

    async def _search_vector_candidates_async_guarded(
        self,
        description: str,
        *,
        material: str | None,
        intended_use: str | None,
        importer_eori: str | None,
        limit: int,
        only_valid: bool,
    ) -> list[BTIRetrievalResult]:
        """Run optional vector retrieval for async callers.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            importer_eori: Optional importer EORI.
            limit: Maximum vector candidates to request.
            only_valid: Whether inactive BTIs should be discarded.

        Returns:
            Vector candidates or an empty list when unavailable.

        Raises:
            None.
        """

        if not self._vector_retrieval_available():
            return []
        try:
            return await self._search_vector_candidates(
                description,
                material=material,
                intended_use=intended_use,
                importer_eori=importer_eori,
                limit=limit,
                only_valid=only_valid,
            )
        except (RuntimeError, ValueError, OSError) as exc:
            self._record_vector_diagnostic(
                "vector_runtime_error",
                "BTI vector retrieval unavailable; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.vector_retrieval_unavailable", error=exc)
            return []
        except Exception as exc:
            self._record_vector_diagnostic(
                "unexpected_vector_error",
                "Unexpected BTI vector retrieval error; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.vector_retrieval_failed", error=exc)
            return []

    async def _search_vector_candidates(
        self,
        description: str,
        *,
        material: str | None,
        intended_use: str | None,
        importer_eori: str | None,
        limit: int,
        only_valid: bool,
    ) -> list[BTIRetrievalResult]:
        """Run optional Chroma vector BTI retrieval.

        Args:
            description: User-supplied product description.
            material: Optional material details.
            intended_use: Optional intended-use details.
            importer_eori: Optional importer EORI.
            limit: Maximum vector candidates.
            only_valid: Whether inactive BTIs should be discarded.

        Returns:
            Vector retrieval candidates.
        """

        query_text = self._embedding_query_text(description, material, intended_use)
        if not query_text:
            return []

        try:
            embedding = (await get_embedding_provider().embed_texts([query_text]))[0]
        except EmbeddingProviderError as exc:
            self._record_vector_diagnostic(
                "embedding_provider_error",
                "BTI embedding provider unavailable; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.embedding_provider_unavailable", error=exc)
            return []
        except (RuntimeError, ValueError, OSError) as exc:
            self._record_vector_diagnostic(
                "embedding_runtime_error",
                "BTI embedding request failed; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.embedding_request_failed", error=exc)
            return []
        except Exception as exc:
            self._record_vector_diagnostic(
                "unexpected_embedding_error",
                "Unexpected BTI embedding error; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.embedding_unexpected_error", error=exc)
            return []

        try:
            import chromadb

            client = chromadb.PersistentClient(path=str(self.vector_index_path))
            collection = client.get_collection(self.vector_collection_name)
            result = collection.query(
                query_embeddings=[embedding],
                n_results=limit,
            )
        except (ImportError, RuntimeError, ValueError, OSError) as exc:
            self._record_vector_diagnostic(
                "chroma_unavailable",
                "BTI Chroma vector sidecar unavailable; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.chroma_sidecar_unavailable", error=exc)
            return []
        except Exception as exc:
            self._record_vector_diagnostic(
                "unexpected_chroma_error",
                "Unexpected BTI Chroma vector error; using keyword retrieval.",
            )
            log_safe_event(logger, logging.WARNING, "bti.chroma_vector_failed", error=exc)
            return []

        terms = self._extract_search_terms(description, material, intended_use)
        ids = result.get("ids", [[]])[0] if isinstance(result, dict) else []
        distances = result.get("distances", [[]])[0] if isinstance(result, dict) else []
        metadatas = result.get("metadatas", [[]])[0] if isinstance(result, dict) else []
        candidates: list[BTIRetrievalResult] = []
        for index, raw_id in enumerate(ids):
            reference = str(raw_id) if raw_id is not None else ""
            if not reference and index < len(metadatas) and isinstance(metadatas[index], dict):
                raw_ref = metadatas[index].get("bti_reference")
                reference = str(raw_ref) if raw_ref is not None else ""
            if not reference:
                continue
            decision = self.get_by_reference(reference, importer_eori=importer_eori)
            if decision is None:
                continue
            if only_valid and not self.is_active_decision(decision):
                continue
            distance = distances[index] if index < len(distances) else None
            semantic_score = self._semantic_score_from_distance(distance)
            candidates.append(
                self._decision_to_retrieval_result(
                    decision,
                    channel="vector",
                    terms=terms,
                    semantic_score=semantic_score,
                )
            )
        return candidates

    def _merge_retrieval_candidates(
        self,
        keyword_candidates: list[BTIRetrievalResult],
        vector_candidates: list[BTIRetrievalResult],
        *,
        terms: list[str],
        chapter_hints: list[str],
        country: str | None,
        language: str | None,
        limit: int,
    ) -> list[BTIRetrievalResult]:
        """Merge keyword and vector BTI candidates by BTI reference.

        Args:
            keyword_candidates: Candidates from deterministic keyword retrieval.
            vector_candidates: Candidates from optional vector retrieval.
            terms: Query terms for deterministic product gates.
            chapter_hints: HS chapter hints used for ordering.
            country: Optional country boost.
            language: Optional language boost.
            limit: Maximum candidates returned after gating.

        Returns:
            Gated, deduplicated retrieval candidates.
        """

        merged_by_key: dict[str, BTIRetrievalResult] = {}
        for candidate in [*keyword_candidates, *vector_candidates]:
            key = self._decision_key(candidate.decision)
            existing = merged_by_key.get(key)
            if existing is None:
                merged_by_key[key] = candidate
                continue
            existing.retrieval_channels = sorted(
                {*existing.retrieval_channels, *candidate.retrieval_channels}
            )
            if candidate.keyword_score is not None:
                existing.keyword_score = max(existing.keyword_score or 0.0, candidate.keyword_score)
            if candidate.semantic_score is not None:
                existing.semantic_score = max(existing.semantic_score or 0.0, candidate.semantic_score)
                existing.retrieval_metadata["semantic_score"] = existing.semantic_score
            existing.matched_terms = sorted({*existing.matched_terms, *candidate.matched_terms})
            existing.evidence_tier = self._stronger_evidence_tier(
                existing.evidence_tier,
                candidate.evidence_tier,
            )
            existing.retrieval_metadata["retrieval_channels"] = list(existing.retrieval_channels)

        assessed = [
            self._assess_retrieval_candidate(
                candidate,
                terms=terms,
                chapter_hints=chapter_hints,
            )
            for candidate in merged_by_key.values()
        ]
        gated = [
            candidate
            for candidate in assessed
            if candidate.gate_outcome != "rejected"
        ]
        ranked = sorted(
            gated,
            key=lambda candidate: (
                self._evidence_tier_rank(candidate.evidence_tier),
                candidate.product_overlap_score,
                1 if "keyword" in candidate.retrieval_channels else 0,
                candidate.keyword_score or 0.0,
                candidate.semantic_score or 0.0,
                self._product_similarity_score(
                    candidate.decision,
                    terms=terms,
                    chapter_hints=chapter_hints,
                    country=country,
                    language=language,
                ),
            ),
            reverse=True,
        )
        return ranked[:limit]

    def _decision_to_retrieval_result(
        self,
        decision: BTIDecision,
        *,
        channel: BTIRetrievalChannel,
        terms: list[str],
        keyword_score: float | None = None,
        semantic_score: float | None = None,
    ) -> BTIRetrievalResult:
        """Convert a BTI decision to an internal retrieval candidate.

        Args:
            decision: BTI decision.
            channel: Retrieval channel that produced the decision.
            terms: Query terms.
            keyword_score: Internal keyword score.
            semantic_score: Internal semantic score.

        Returns:
            Retrieval candidate with deterministic overlap metadata.
        """

        matched_terms = self._raw_matched_terms(terms, decision)
        overlap_terms, overlap_score = self._product_overlap_terms(terms, decision)
        return BTIRetrievalResult(
            decision=decision,
            retrieval_channels=[channel],
            keyword_score=keyword_score,
            semantic_score=semantic_score,
            matched_terms=matched_terms,
            product_overlap_terms=overlap_terms,
            product_overlap_score=overlap_score,
            retrieval_metadata={
                "retrieval_channels": [channel],
                **({"keyword_score": keyword_score} if keyword_score is not None else {}),
                **({"semantic_score": semantic_score} if semantic_score is not None else {}),
            },
        )

    def _assess_retrieval_candidate(
        self,
        candidate: BTIRetrievalResult,
        *,
        terms: list[str],
        chapter_hints: list[str],
    ) -> BTIRetrievalResult:
        """Apply deterministic BTI product-comparability gates.

        Args:
            candidate: Retrieval candidate to assess.
            terms: Query terms from the user product.

        Returns:
            Candidate with gate outcome and reason populated.
        """

        decision = candidate.decision
        overlap_terms, overlap_score = self._product_overlap_terms(terms, decision)
        candidate.product_overlap_terms = overlap_terms
        candidate.product_overlap_score = overlap_score
        explicit_conflict = self._explicit_fact_conflict(candidate)

        code = self._code_digits(decision.nomenclature_code)
        if not self.is_active_decision(decision):
            candidate.gate_outcome = "rejected"
            candidate.evidence_tier = "rejected"
            candidate.relevance_reason = "Rejected because the BTI is not active."
            candidate.retrieval_metadata["evidence_tier"] = candidate.evidence_tier
            return candidate
        if len(code) < 6:
            candidate.gate_outcome = "rejected"
            candidate.evidence_tier = "rejected"
            candidate.relevance_reason = "Rejected because the BTI has no usable candidate code."
            candidate.retrieval_metadata["evidence_tier"] = candidate.evidence_tier
            return candidate
        lexical_warning = len(overlap_terms) >= 2 or overlap_score >= WARNING_LEXICAL_OVERLAP_THRESHOLD
        strong_lexical = (
            (len(overlap_terms) >= 3 or overlap_score >= STRONG_LEXICAL_OVERLAP_THRESHOLD)
            and not explicit_conflict
        )
        strong_semantic = self._strong_semantic_same_chapter_candidate(
            candidate,
            chapter_hints=chapter_hints,
            explicit_conflict=explicit_conflict,
        )
        warning_semantic = self._warning_semantic_candidate(
            candidate,
            chapter_hints=chapter_hints,
        )
        if not (lexical_warning or strong_semantic or warning_semantic):
            candidate.gate_outcome = "rejected"
            candidate.evidence_tier = "rejected"
            candidate.relevance_reason = "Rejected because product comparability was not deterministically supported."
            candidate.retrieval_metadata["evidence_tier"] = candidate.evidence_tier
            return candidate

        if strong_lexical:
            candidate.gate_outcome = "warning_grade"
            candidate.evidence_tier = "strong_lexical"
            candidate.relevance_reason = (
                "Active BTI for comparable goods/material/use based on strong lexical product overlap: "
                f"{', '.join(overlap_terms[:6])}."
            )
        elif strong_semantic:
            candidate.gate_outcome = "warning_grade_semantic"
            candidate.evidence_tier = "strong_semantic"
            candidate.relevance_reason = (
                "Active same-heading BTI retained as strong semantic comparable evidence; "
                "lexical product overlap was weak and the precedent must be distinguished."
            )
        elif lexical_warning:
            candidate.gate_outcome = "warning_grade"
            candidate.evidence_tier = "warning_lexical"
            candidate.relevance_reason = (
                "Active BTI for comparable goods/material/use based on matched product terms: "
                f"{', '.join(overlap_terms[:6])}."
            )
        else:
            candidate.gate_outcome = "warning_grade_semantic"
            candidate.evidence_tier = "warning_semantic"
            candidate.relevance_reason = (
                "Active same-chapter BTI retained as semantic comparable-evidence only; "
                "lexical product overlap was weak and the precedent must be distinguished."
            )
        candidate.retrieval_metadata["gate_outcome"] = candidate.gate_outcome
        candidate.retrieval_metadata["relevance_reason"] = candidate.relevance_reason
        candidate.retrieval_metadata["evidence_tier"] = candidate.evidence_tier
        candidate.retrieval_metadata["semantic_evidence_tier"] = candidate.evidence_tier
        return candidate

    def _strong_semantic_same_chapter_candidate(
        self,
        candidate: BTIRetrievalResult,
        *,
        chapter_hints: list[str],
        explicit_conflict: bool = False,
    ) -> bool:
        """Return whether a vector-only BTI is strong enough for warning display."""

        if explicit_conflict:
            return False
        if "vector" not in candidate.retrieval_channels:
            return False
        if candidate.semantic_score is None or candidate.semantic_score < STRONG_SEMANTIC_EVIDENCE_THRESHOLD:
            return False
        return self._semantic_candidate_compatible(candidate, chapter_hints=chapter_hints)

    def _warning_semantic_candidate(
        self,
        candidate: BTIRetrievalResult,
        *,
        chapter_hints: list[str],
    ) -> bool:
        """Return whether semantic BTI evidence is useful but review-only."""

        if "vector" not in candidate.retrieval_channels:
            return False
        if candidate.semantic_score is None or candidate.semantic_score < WARNING_SEMANTIC_EVIDENCE_THRESHOLD:
            return False
        return self._semantic_candidate_compatible(candidate, chapter_hints=chapter_hints)

    def _semantic_candidate_compatible(
        self,
        candidate: BTIRetrievalResult,
        *,
        chapter_hints: list[str],
    ) -> bool:
        """Return whether a semantic BTI candidate is code-compatible with hints."""

        code = self._code_digits(candidate.decision.nomenclature_code)
        if len(code) < 2:
            return False
        for hint in chapter_hints:
            hint_digits = self._code_digits(hint)
            if not hint_digits:
                continue
            if len(hint_digits) >= 4 and len(code) >= 4 and code[:4] == hint_digits[:4]:
                return True
            if len(hint_digits) >= 2 and code[:2] == hint_digits[:2]:
                return True
        return False

    @classmethod
    def _explicit_fact_conflict(cls, candidate: BTIRetrievalResult) -> bool:
        """Return whether candidate text contains known false-positive conflict terms."""

        terms = cls._canonical_product_terms(cls._decision_search_text(candidate.decision))
        return bool(terms & EXPLICIT_FACT_CONFLICT_TERMS)

    @staticmethod
    def _evidence_tier_rank(tier: BTIEvidenceTier | str | None) -> int:
        """Return ranking weight for a typed BTI evidence tier."""

        return {
            "strong_lexical": 5,
            "strong_semantic": 4,
            "warning_lexical": 2,
            "warning_semantic": 1,
            "rejected": 0,
        }.get(str(tier or "rejected"), 0)

    @classmethod
    def _stronger_evidence_tier(
        cls,
        left: BTIEvidenceTier | str | None,
        right: BTIEvidenceTier | str | None,
    ) -> BTIEvidenceTier:
        """Return the stronger of two BTI evidence tiers."""

        left_value = str(left or "rejected")
        right_value = str(right or "rejected")
        stronger = (
            left_value
            if cls._evidence_tier_rank(left_value) >= cls._evidence_tier_rank(right_value)
            else right_value
        )
        if stronger == "strong_lexical":
            return "strong_lexical"
        if stronger == "warning_lexical":
            return "warning_lexical"
        if stronger == "strong_semantic":
            return "strong_semantic"
        if stronger == "warning_semantic":
            return "warning_semantic"
        return "rejected"

    @staticmethod
    def _embedding_query_text(
        description: str,
        material: str | None,
        intended_use: str | None,
    ) -> str:
        parts = []
        if description:
            parts.append(f"Goods: {description}")
        if material:
            parts.append(f"Material: {material}")
        if intended_use:
            parts.append(f"Intended use: {intended_use}")
        return "\n".join(parts)

    @staticmethod
    def _semantic_score_from_distance(distance: object) -> float | None:
        try:
            value = float(distance)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return max(0.0, min(1.0, 1.0 - value))

    @staticmethod
    def _decision_key(decision: BTIDecision) -> str:
        return decision.bti_reference or f"{decision.nomenclature_code}:{decision.description_of_goods}"

    @classmethod
    def _raw_matched_terms(cls, terms: list[str], decision: BTIDecision) -> list[str]:
        searchable = cls._decision_search_text(decision).lower()
        return sorted({term for term in terms if term.lower() in searchable})

    @classmethod
    def _product_overlap_terms(
        cls,
        terms: list[str],
        decision: BTIDecision,
    ) -> tuple[list[str], float]:
        query_terms = cls._canonical_product_terms(" ".join(terms))
        if not query_terms:
            return [], 0.0
        source_terms = cls._canonical_product_terms(cls._decision_search_text(decision))
        overlap_terms = sorted(query_terms & source_terms)
        denominator = max(1, min(len(query_terms), 4))
        return overlap_terms, min(1.0, len(overlap_terms) / denominator)

    @staticmethod
    def _decision_search_text(decision: BTIDecision) -> str:
        return " ".join(
            part
            for part in (
                decision.description_of_goods,
                decision.keywords or "",
                decision.classification_justification,
            )
            if part
        )

    @classmethod
    def _canonical_product_terms(cls, text: str) -> set[str]:
        terms: set[str] = set()
        for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]{2,}", text.lower()):
            parts = [raw]
            if "-" in raw:
                parts.extend(part for part in raw.split("-") if len(part) >= 3)
            for token in parts:
                normalized = cls._canonical_product_token(token)
                if normalized and normalized not in _STOPWORDS:
                    terms.add(normalized)
        return terms

    @staticmethod
    def _canonical_product_token(token: str) -> str:
        normalized = token.strip("-").lower()
        if normalized.endswith("s") and len(normalized) > 4:
            normalized = normalized[:-1]
        return _PRODUCT_SYNONYMS.get(normalized, normalized)

    def corpus_version(self) -> str:
        """Return a compact BTI corpus version for lineage.

        Args:
            None.

        Returns:
            Stable corpus version string based on local BTI table metadata.
        """

        try:
            stats = self.db.conn.execute(
                """
                SELECT
                    COUNT(*),
                    COALESCE(MAX(DATE_OF_ISSUE), ''),
                    COALESCE(MAX(source_file), '')
                FROM bti
                """
            ).fetchone()
        except Exception:
            return f"{BTI_SOURCE_CORPUS}:unavailable"

        payload = "|".join(str(value or "") for value in stats)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
        return f"{BTI_SOURCE_CORPUS}:{digest}"

    def _resolve_min_date(self, min_issue_date: str | None) -> str | None:
        """
        Resolve min_issue_date parameter to a date string.

        Args:
            min_issue_date: "auto" for default 5 years ago, None to disable, or YYYY-MM-DD string

        Returns:
            Date string in YYYY-MM-DD format, or None to disable filtering
        """
        if min_issue_date == "auto":
            # Default: 5 years ago
            default_date = date.today() - timedelta(days=5 * 365)
            return default_date.strftime("%Y-%m-%d")
        elif min_issue_date is None:
            # Explicitly disabled - return None to skip date filter
            return None
        else:
            # Use provided date string
            return min_issue_date

    def search_by_keywords(
        self,
        keywords: list[str],
        hs_prefix: str | None = None,
        limit: int = 10,
        only_valid: bool = True,
        min_issue_date: str | None = "auto"
    ) -> list[BTIDecision]:
        """
        Search BTI decisions by keywords in description or keywords field.

        Args:
            keywords: List of search terms
            hs_prefix: Optional HS code prefix to narrow search
            limit: Maximum number of results
            only_valid: Only return valid decisions
            min_issue_date: Minimum date of issue (YYYY-MM-DD).
                           Defaults to 5 years ago if not specified.
                           Pass None to disable date filtering (historical research).

        Returns:
            List of matching BTI decisions
        """
        if not keywords:
            return []

        # Resolve min_issue_date: "auto" -> 5 years ago, None -> no filter, string -> use as-is
        effective_min_date = self._resolve_min_date(min_issue_date)

        # Build parameterized keyword search (prevents SQL injection)
        keyword_conditions = " AND ".join([
            "(LOWER(DESCRIPTION_OF_GOODS) LIKE ? OR LOWER(KEYWORDS) LIKE ?)"
            for _ in keywords
        ])

        # Build params: each keyword needs 2 params (description + keywords field)
        params = []
        for kw in keywords:
            safe_kw = f"%{kw.lower()}%"
            params.extend([safe_kw, safe_kw])

        query = f"""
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
                    PLACE_OF_ISSUE,
                    DATE_OF_ISSUE,
                    NAME_AND_ADDRESS
                FROM bti
                WHERE {keyword_conditions}
        """

        if hs_prefix:
            clean_prefix = hs_prefix.replace(" ", "").replace(".", "")
            query += " AND NOMENCLATURE_CODE LIKE ?"
            params.append(f"{clean_prefix}%")

        if only_valid:
            query += self._active_status_where_clause()

        if effective_min_date:
            query += " AND DATE_OF_ISSUE >= ?"
            params.append(effective_min_date)

        query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
        params.append(limit)

        try:
            results = self.db.conn.execute(query, params).fetchall()
        except Exception as e:
            log_safe_event(logger, logging.WARNING, "bti.legacy_table_query_failed", error=e)
            return []

        logger.info(f"Found {len(results)} BTI decisions for keywords: {keywords}")

        bti_list = []
        for row in results:
            try:
                bti_list.append(self._row_to_decision(row))
            except Exception as e:
                log_safe_event(
                    logger,
                    logging.ERROR,
                    "bti.legacy_row_mapping_failed",
                    content=row,
                    error=e,
                )

        if only_valid:
            bti_list = self.filter_active_decisions(bti_list)

        return bti_list[:limit]

    def get_by_reference(
        self,
        bti_reference: str,
        importer_eori: str | None = None,
    ) -> BTIDecision | None:
        """
        Get specific BTI decision by reference number.

        Args:
            bti_reference: BTI reference (e.g., "DE-BTI-2023-001234")
            importer_eori: Optional importer EORI used to identify own binding BTIs.

        Returns:
            BTI decision or None if not found
        """
        try:
            result = self.db.conn.execute("""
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
                    PLACE_OF_ISSUE,
                    DATE_OF_ISSUE,
                    NAME_AND_ADDRESS
                FROM bti
                WHERE BTI_REFERENCE = ?
            """, [bti_reference]).fetchone()

            if not result:
                return None

            try:
                return self._row_to_decision(result, importer_eori=importer_eori)
            except Exception as e:
                log_safe_event(
                    logger,
                    logging.ERROR,
                    "bti.result_mapping_failed",
                    content=result,
                    error=e,
                )
                return None
        except Exception as e:
            log_safe_event(logger, logging.WARNING, "bti.table_query_failed", error=e)
            return None

    def close(self):
        """Close the underlying database connection."""
        self.db.close()

    @staticmethod
    def filter_active_decisions(decisions: list[BTIDecision]) -> list[BTIDecision]:
        """Return BTI decisions that are active for display.

        Args:
            decisions: BTI decisions loaded from the local EBTI database.

        Returns:
            Decisions with valid source status and a current validity window.

        Raises:
            None.
        """

        return [decision for decision in decisions if BTISearchEngine.is_active_decision(decision)]

    @staticmethod
    def filter_code_compatible_decisions(
        decisions: list[BTIDecision],
        hs_code: str,
        *,
        min_match_digits: int = 8,
    ) -> list[BTIDecision]:
        """Return BTIs compatible with the selected final classification code.

        Args:
            decisions: BTI decisions loaded from the local EBTI database.
            hs_code: Selected HS/CN/TARIC code.
            min_match_digits: Minimum BTI code specificity required for display.

        Returns:
            Decisions whose nomenclature code matches the selected code at the
            BTI's available specificity, normally CN 8 or TARIC 10.

        Raises:
            None.
        """

        target = BTISearchEngine._code_digits(hs_code)
        if len(target) < min_match_digits:
            return []

        compatible: list[BTIDecision] = []
        for decision in decisions:
            candidate = BTISearchEngine._code_digits(decision.nomenclature_code)
            comparison_length = min(len(target), len(candidate), 10)
            if comparison_length < min_match_digits:
                continue
            if target[:comparison_length] == candidate[:comparison_length]:
                compatible.append(decision)
        return compatible

    @staticmethod
    def is_active_decision(decision: BTIDecision) -> bool:
        """Return whether a BTI decision is currently active.

        Args:
            decision: BTI decision to evaluate.

        Returns:
            ``True`` when the decision should be displayed as active precedent.

        Raises:
            None.
        """

        status_text = (decision.status or "").strip().lower()
        if status_text in _INACTIVE_STATUS_VALUES:
            return False
        if status_text and status_text != _ACTIVE_STATUS_VALUE:
            return False
        if decision.binding_status == "expired":
            return False

        today = date.today()
        if decision.valid_from is not None and decision.valid_from > today:
            return False
        if decision.valid_to is not None and decision.valid_to < today:
            return False

        return (
            status_text == _ACTIVE_STATUS_VALUE
            or decision.binding_status in {"binding_on_user", "persuasive_only"}
            or decision.valid_from is not None
            or decision.valid_to is not None
        )

    @staticmethod
    def _extract_search_terms(
        description: str,
        material: str | None,
        intended_use: str | None,
    ) -> list[str]:
        text = " ".join(part for part in (description, material, intended_use) if part)
        tokens = [
            token.lower()
            for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]{2,}", text)
            if token.lower() not in _STOPWORDS
        ]
        unique: list[str] = []
        for token in tokens:
            if token not in unique:
                unique.append(token)
        return unique[:8]

    @staticmethod
    def _strong_search_terms(terms: list[str]) -> list[str]:
        strong_terms = [term for term in terms if term not in WEAK_PRODUCT_TERMS]
        return strong_terms or list(terms)

    @staticmethod
    def _term_variants(term: str) -> set[str]:
        variants = {term}
        if term.endswith("s") and len(term) > 3:
            variants.add(term[:-1])
        elif len(term) > 2:
            variants.add(f"{term}s")
        return variants

    @classmethod
    def _term_matches(cls, term: str, searchable: str) -> bool:
        return any(variant in searchable for variant in cls._term_variants(term))

    @classmethod
    def matched_terms_for_decision(
        cls,
        decision: BTIDecision,
        terms: list[str],
    ) -> list[str]:
        """Return query terms found in a BTI decision's searchable text.

        Args:
            decision: BTI decision to inspect.
            terms: Query terms extracted from the product.

        Returns:
            Matched query terms in input order.

        Raises:
            None.
        """

        searchable = cls._decision_searchable_text(decision)
        return [term for term in terms if cls._term_matches(term, searchable)]

    @classmethod
    def match_quality_for_decision(
        cls,
        decision: BTIDecision,
        *,
        terms: list[str],
        chapter_hints: list[str],
    ) -> str:
        """Return the retrieval match quality for a BTI candidate.

        Args:
            decision: BTI decision to inspect.
            terms: Query terms extracted from the product.
            chapter_hints: Chapter hints from legal context retrieval.

        Returns:
            ``strong``, ``weak``, ``chapter_hint``, or ``unknown``.

        Raises:
            None.
        """

        matched_terms = cls.matched_terms_for_decision(decision, terms)
        strong_terms = set(cls._strong_search_terms(terms))
        if any(term in strong_terms for term in matched_terms):
            return "strong"
        if cls._matches_chapter_hint(decision, chapter_hints):
            return "chapter_hint"
        if matched_terms:
            return "weak"
        return "unknown"

    @staticmethod
    def _code_digits(value: str | None) -> str:
        return "".join(character for character in str(value or "") if character.isdigit())

    @staticmethod
    def _active_status_where_clause() -> str:
        return " AND UPPER(TRIM(COALESCE(STATUS, ''))) = 'VALID'"

    @staticmethod
    def _row_to_decision(
        row: tuple,
        *,
        importer_eori: str | None = None,
    ) -> BTIDecision:
        holder_name = str(row[12]) if len(row) > 12 and row[12] else None
        holder_eori = BTISearchEngine._extract_eori(holder_name)
        normalized_importer = BTISearchEngine._normalize_eori(importer_eori)
        holder_match = (
            holder_eori == normalized_importer
            if holder_eori and normalized_importer
            else None
        )
        return BTIDecision(
            bti_reference=str(row[0]) if row[0] else "",
            issuing_country=str(row[1]) if row[1] else "",
            nomenclature_code=normalize_bti_nomenclature_code(str(row[2]) if row[2] else ""),
            description_of_goods=str(row[3]) if row[3] else "",
            classification_justification=str(row[4]) if row[4] else "",
            keywords=str(row[5]) if row[5] else None,
            start_date=str(row[6]) if row[6] else None,
            end_date=str(row[7]) if row[7] else None,
            status=str(row[8]) if row[8] else None,
            language=str(row[9]) if row[9] else None,
            place_of_issue=str(row[10]) if row[10] else None,
            date_of_issue=str(row[11]) if row[11] else None,
            holder_name=holder_name,
            holder_eori=holder_eori,
            holder_match=holder_match,
        )

    @staticmethod
    def _product_similarity_score(
        decision: BTIDecision,
        *,
        terms: list[str],
        chapter_hints: list[str],
        country: str | None,
        language: str | None,
    ) -> int:
        matched_terms = BTISearchEngine.matched_terms_for_decision(decision, terms)
        strong_terms = set(BTISearchEngine._strong_search_terms(terms))
        score = sum(4 if term in strong_terms else 1 for term in matched_terms)
        if BTISearchEngine._matches_chapter_hint(decision, chapter_hints):
            score += 2
        if language and decision.language and language.lower() == decision.language.lower():
            score += 1
        if country and decision.issuing_country and country.upper() == decision.issuing_country.upper():
            score += 1
        if decision.binding_status == "expired":
            score -= 2
        return score

    @staticmethod
    def _decision_searchable_text(decision: BTIDecision) -> str:
        return " ".join(
            part
            for part in (
                decision.description_of_goods,
                decision.keywords or "",
                decision.classification_justification,
            )
            if part
        ).lower()

    @classmethod
    def _matches_chapter_hint(
        cls,
        decision: BTIDecision,
        chapter_hints: list[str],
    ) -> bool:
        clean_code = normalize_bti_nomenclature_code(decision.nomenclature_code)
        for hint in chapter_hints:
            clean_hint = normalize_bti_nomenclature_code(hint).zfill(2)
            if clean_hint and clean_code.startswith(clean_hint):
                return True
        return False

    @classmethod
    def _decision_has_relevant_product_match(
        cls,
        decision: BTIDecision,
        *,
        terms: list[str],
        chapter_hints: list[str],
    ) -> bool:
        if not terms:
            return False
        matched_terms = cls.matched_terms_for_decision(decision, terms)
        strong_terms = set(cls._strong_search_terms(terms))
        if any(term in strong_terms for term in matched_terms):
            return True
        return cls._matches_chapter_hint(decision, chapter_hints) and bool(matched_terms)

    @staticmethod
    def _extract_eori(value: str | None) -> str | None:
        if not value:
            return None
        match = re.search(r"\b[A-Z]{2}[A-Z0-9]{8,15}\b", value.upper())
        return match.group(0) if match else None

    @staticmethod
    def _normalize_eori(value: str | None) -> str | None:
        if not value:
            return None
        normalized = re.sub(r"\s+", "", value).upper()
        return normalized or None
