"""
Core Article Store — deterministic SQLite storage for critical legal articles.

ORIG-001: Hybrid Article Storage
---------------------------------
Critical origin articles (insufficient_operations, cumulation) must be present
in LLM context for every query — RAG alone cannot guarantee retrieval.

This module owns the ``core_articles`` SQLite table and provides:
- Schema creation / migration
- Seeding from ``rules_data.py`` (idempotent INSERT OR REPLACE)
- Deterministic retrieval by (agreement_slug, article_type)

Situational articles (direct transport, territoriality, accounting segregation,
specific processing requirements) remain in ChromaDB and are retrieved via RAG.
"""

import sqlite3
import logging
import threading
from typing import Optional

from customs_assistant.origin.rules_data import AGREEMENT_RULES, CumulationType

logger = logging.getLogger(__name__)

# Article type constants -------------------------------------------------------
ARTICLE_TYPE_INSUFFICIENT_OPERATIONS = "insufficient_operations"
ARTICLE_TYPE_CUMULATION = "cumulation"

CORE_ARTICLE_TYPES: frozenset[str] = frozenset({
    ARTICLE_TYPE_INSUFFICIENT_OPERATIONS,
    ARTICLE_TYPE_CUMULATION,
})


class CoreArticleStore:
    """
    Deterministic storage for critical legal articles in SQLite.

    Table schema::

        core_articles(
            agreement_slug TEXT NOT NULL,
            article_type   TEXT NOT NULL,   -- 'insufficient_operations' | 'cumulation'
            text           TEXT NOT NULL,
            PRIMARY KEY (agreement_slug, article_type)
        )

    Usage::

        store = CoreArticleStore(db_connection, threading.RLock())
        store.seed_from_rules_data()          # one-time / idempotent
        articles = store.get_core_articles("pem_2023")
        # → {"insufficient_operations": "...", "cumulation": "..."}
    """

    def __init__(self, db: sqlite3.Connection, lock: threading.RLock) -> None:
        self._db = db
        self._lock = lock
        self._ensure_schema()

    # -------------------------------------------------------------------------
    # Schema
    # -------------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        """Create ``core_articles`` table if it does not already exist."""
        with self._lock:
            self._db.execute("""
                CREATE TABLE IF NOT EXISTS core_articles (
                    agreement_slug TEXT NOT NULL,
                    article_type   TEXT NOT NULL,
                    text           TEXT NOT NULL,
                    PRIMARY KEY (agreement_slug, article_type)
                )
            """)
            self._db.commit()
        logger.debug("core_articles schema ensured")

    # -------------------------------------------------------------------------
    # Seeding
    # -------------------------------------------------------------------------

    def seed_from_rules_data(self) -> int:
        """
        Populate ``core_articles`` from :data:`~.rules_data.AGREEMENT_RULES`.

        Stores one ``insufficient_operations`` row and one ``cumulation`` row
        for every known agreement.  Uses ``INSERT OR REPLACE`` so the method
        is safe to call multiple times (idempotent).

        Returns:
            Number of rows upserted.
        """
        rows_seeded = 0
        with self._lock:
            for slug, rules in AGREEMENT_RULES.items():
                insuff_text = self._format_insufficient_operations(
                    rules.agreement_name,
                    rules.insufficient_operations,
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO core_articles "
                    "(agreement_slug, article_type, text) VALUES (?, ?, ?)",
                    (slug, ARTICLE_TYPE_INSUFFICIENT_OPERATIONS, insuff_text),
                )
                rows_seeded += 1

                cum_text = self._format_cumulation(
                    rules.agreement_name,
                    rules.cumulation,
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO core_articles "
                    "(agreement_slug, article_type, text) VALUES (?, ?, ?)",
                    (slug, ARTICLE_TYPE_CUMULATION, cum_text),
                )
                rows_seeded += 1

            self._db.commit()

        logger.info("Seeded %d core articles into SQLite", rows_seeded)
        return rows_seeded

    # -------------------------------------------------------------------------
    # Retrieval
    # -------------------------------------------------------------------------

    def get_core_articles(self, agreement_slug: str) -> dict[str, str]:
        """
        Retrieve all core articles for an agreement.

        Args:
            agreement_slug: Agreement identifier (e.g. ``'pem_2023'``).

        Returns:
            Dict mapping ``article_type → text``.  Contains both
            ``'insufficient_operations'`` and ``'cumulation'`` keys when data
            has been seeded.  Returns an empty dict if the agreement is not
            found.
        """
        with self._lock:
            cursor = self._db.execute(
                "SELECT article_type, text "
                "FROM core_articles WHERE agreement_slug = ?",
                (agreement_slug,),
            )
            return {row[0]: row[1] for row in cursor.fetchall()}

    def get_article(
        self,
        agreement_slug: str,
        article_type: str,
    ) -> Optional[str]:
        """
        Retrieve a single core article by agreement and type.

        Returns ``None`` if not found.
        """
        with self._lock:
            cursor = self._db.execute(
                "SELECT text FROM core_articles "
                "WHERE agreement_slug = ? AND article_type = ?",
                (agreement_slug, article_type),
            )
            row = cursor.fetchone()
            return row[0] if row else None

    def is_seeded(self) -> bool:
        """Return ``True`` if the table has been populated with at least one row."""
        with self._lock:
            cursor = self._db.execute("SELECT COUNT(*) FROM core_articles")
            return cursor.fetchone()[0] > 0

    # -------------------------------------------------------------------------
    # Text formatters — convert structured rules_data into legal prose
    # -------------------------------------------------------------------------

    @staticmethod
    def _format_insufficient_operations(
        agreement_name: str,
        operations: list[str],
    ) -> str:
        """
        Render the insufficient-operations list as a legal article excerpt.

        The output mirrors the treaty language used in PEM, TCA, CETA, etc.
        """
        lines: list[str] = [
            f"INSUFFICIENT OPERATIONS — {agreement_name}",
            "",
            "The following operations, whether performed alone or in any combination, "
            "are considered insufficient to confer originating status and shall NOT be "
            "taken into account when determining whether a product has undergone "
            "sufficient working or processing:",
            "",
        ]
        for i, op in enumerate(operations, 1):
            lines.append(f"{i}. {op}")
        lines += [
            "",
            "A product that has undergone only one or a combination of the above "
            "operations shall not be considered as having acquired originating status, "
            "regardless of any change in tariff heading or other criterion.",
        ]
        return "\n".join(lines)

    @staticmethod
    def _format_cumulation(agreement_name: str, cum) -> str:
        """
        Render cumulation provisions as a legal article excerpt.

        Handles bilateral, diagonal, full, and no-cumulation cases.
        """
        lines: list[str] = [
            f"CUMULATION PROVISIONS — {agreement_name}",
            "",
            f"Cumulation Type: {cum.cumulation_type.value.upper()}",
            "",
        ]

        if cum.cumulation_type == CumulationType.BILATERAL:
            partners = " and ".join(cum.partner_countries)
            lines += [
                "BILATERAL CUMULATION:",
                f"Products originating in one Party may be used as materials in the "
                f"production of goods in the other Party and shall retain their "
                f"originating status. Materials originating in {partners} shall be "
                f"considered as originating in the Party where the last sufficient "
                f"working or processing took place.",
                "",
            ]
        elif cum.cumulation_type == CumulationType.DIAGONAL:
            partners_str = ", ".join(cum.partner_countries)
            zone_note = (
                f" within the {cum.diagonal_zone}" if cum.diagonal_zone else ""
            )
            lines += [
                "DIAGONAL CUMULATION:",
                f"Diagonal cumulation applies{zone_note}. Materials originating in any "
                f"of the following countries/parties may be incorporated in production "
                f"and shall count as originating in the processing country, provided "
                f"that the same rules of origin apply between all parties involved: "
                f"{partners_str}.",
                "",
            ]
        elif cum.cumulation_type == CumulationType.FULL:
            partners_str = ", ".join(cum.partner_countries)
            lines += [
                "FULL CUMULATION:",
                f"Full cumulation applies with: {partners_str}. Under full cumulation, "
                f"all working or processing carried out in any of the partner countries "
                f"shall be taken into account when determining whether a product "
                f"satisfies the relevant origin rule, even if such working or processing "
                f"does not result in the materials themselves acquiring originating status.",
                "",
            ]
        else:
            lines += ["No cumulation permitted under this agreement.", ""]

        if cum.diagonal_zone:
            lines.append(f"Zone: {cum.diagonal_zone}")

        if cum.requires_supplier_declaration:
            lines.append(
                "Supplier declarations or equivalent documentary evidence are required "
                "to substantiate cumulation claims for materials from partner countries."
            )

        if cum.notes:
            lines += ["", f"Additional provisions: {cum.notes}"]

        return "\n".join(lines)
