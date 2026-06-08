"""
BTI Search Engine
Search for relevant Binding Tariff Information decisions.
"""

import hashlib
import logging
import re
from datetime import date, timedelta

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.core.models import BTIDecision

logger = logging.getLogger(__name__)


BTI_SOURCE_CORPUS = "ebti-daily-publications"
BTI_RETRIEVAL_ALGORITHM_VERSION = "bti-relevance-v2"
WEAK_PRODUCT_TERMS = {
    "permanent",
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

    def __init__(self, db_path: str = "data/bti.duckdb", read_only: bool = True):
        """
        Initialize BTI search engine.

        Args:
            db_path: Path to BTI DuckDB database
            read_only: Open database in read-only mode
        """
        self.db = BTIDatabase(db_path, read_only=read_only)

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
                query += " AND STATUS = 'VALID'"

            if effective_min_date:
                query += " AND DATE_OF_ISSUE >= ?"
                params.append(effective_min_date)

            query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
            params.append(limit)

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
                            logger.error(f"Error mapping BTI row {row}: {e}")
                    return bti_list

            except Exception as e:
                logger.warning(f"Error querying BTI table: {e}")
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
        """Search BTI decisions by product similarity before code selection.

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

        terms = self._extract_search_terms(description, material, intended_use)
        if not terms:
            return []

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
            query += " AND STATUS = 'VALID'"
        if effective_min_date:
            query += " AND DATE_OF_ISSUE >= ?"
            params.append(effective_min_date)

        query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
        params.append(max(limit * 5, limit))

        try:
            rows = self.db.conn.execute(query, params).fetchall()
        except Exception as e:
            logger.warning(f"Error querying BTI product similarity table: {e}")
            return []

        decisions = [
            decision
            for decision in (self._row_to_decision(row, importer_eori=importer_eori) for row in rows)
            if self._decision_has_relevant_product_match(
                decision,
                terms=terms,
                chapter_hints=chapter_hints or [],
            )
        ]
        ranked = sorted(
            decisions,
            key=lambda decision: self._product_similarity_score(
                decision,
                terms=terms,
                chapter_hints=chapter_hints or [],
                country=country,
                language=language,
            ),
            reverse=True,
        )
        unique: list[BTIDecision] = []
        seen_refs: set[str] = set()
        for decision in ranked:
            ref_key = decision.bti_reference or f"{decision.nomenclature_code}:{decision.description_of_goods}"
            if ref_key in seen_refs:
                continue
            unique.append(decision)
            seen_refs.add(ref_key)
            if len(unique) >= limit:
                break

        logger.info(
            "Found %s pre-classification BTI candidate(s) for product search",
            len(unique),
        )
        return unique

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
            query += " AND STATUS = 'VALID'"

        if effective_min_date:
            query += " AND DATE_OF_ISSUE >= ?"
            params.append(effective_min_date)

        query += " ORDER BY DATE_OF_ISSUE DESC LIMIT ?"
        params.append(limit)

        try:
            results = self.db.conn.execute(query, params).fetchall()
        except Exception as e:
            logger.warning(f"Error querying BTI table (might not exist): {e}")
            return []

        logger.info(f"Found {len(results)} BTI decisions for keywords: {keywords}")

        bti_list = []
        for row in results:
            try:
                bti_list.append(self._row_to_decision(row))
            except Exception as e:
                logger.error(f"Error mapping BTI row {row}: {e}")

        return bti_list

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
                logger.error(f"Error mapping BTI result {result}: {e}")
                return None
        except Exception as e:
            logger.warning(f"Error querying BTI table: {e}")
            return None

    def close(self):
        """Close the underlying database connection."""
        self.db.close()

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
