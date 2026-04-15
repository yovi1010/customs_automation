"""
Tests for ORIG-001: Hybrid Article Storage — Core in SQLite, Extended in ChromaDB.

Covers:
- CoreArticleStore schema creation
- Seeding from rules_data (idempotency)
- Retrieval by agreement slug and article type
- Text content correctness (legal language, cumulation type variants)
- OriginEngine._build_context always injects core articles from SQLite
"""

import sqlite3
import threading
from typing import Optional
from unittest.mock import MagicMock

import pytest

from customs_assistant.origin.core_article_store import (
    CoreArticleStore,
    ARTICLE_TYPE_CUMULATION,
    ARTICLE_TYPE_INSUFFICIENT_OPERATIONS,
)
from customs_assistant.origin.rules_data import AGREEMENT_RULES


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_store() -> CoreArticleStore:
    """Create a CoreArticleStore backed by a fresh in-memory SQLite database."""
    db = sqlite3.connect(":memory:", check_same_thread=False)
    lock = threading.RLock()
    return CoreArticleStore(db, lock)


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

class TestCoreArticleStoreSchema:
    def test_table_created_on_init(self):
        store = make_store()
        cursor = store._db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='core_articles'"
        )
        assert cursor.fetchone() is not None

    def test_primary_key_is_agreement_and_type(self):
        store = make_store()
        store.seed_from_rules_data()
        # Inserting a duplicate should silently replace, not raise
        store._db.execute(
            "INSERT OR REPLACE INTO core_articles (agreement_slug, article_type, text) "
            "VALUES (?, ?, ?)",
            ("pem_2023", ARTICLE_TYPE_CUMULATION, "updated text"),
        )
        store._db.commit()
        cursor = store._db.execute(
            "SELECT text FROM core_articles "
            "WHERE agreement_slug='pem_2023' AND article_type=?",
            (ARTICLE_TYPE_CUMULATION,),
        )
        assert cursor.fetchone()[0] == "updated text"


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------

class TestSeeding:
    def test_seed_returns_two_rows_per_agreement(self):
        store = make_store()
        n = store.seed_from_rules_data()
        assert n == 2 * len(AGREEMENT_RULES)

    def test_is_seeded_false_before_seed(self):
        store = make_store()
        assert store.is_seeded() is False

    def test_is_seeded_true_after_seed(self):
        store = make_store()
        store.seed_from_rules_data()
        assert store.is_seeded() is True

    def test_seed_is_idempotent(self):
        store = make_store()
        store.seed_from_rules_data()
        store.seed_from_rules_data()  # second call must not raise or duplicate
        cursor = store._db.execute("SELECT COUNT(*) FROM core_articles")
        assert cursor.fetchone()[0] == 2 * len(AGREEMENT_RULES)

    def test_all_agreements_seeded(self):
        store = make_store()
        store.seed_from_rules_data()
        for slug in AGREEMENT_RULES:
            articles = store.get_core_articles(slug)
            assert ARTICLE_TYPE_INSUFFICIENT_OPERATIONS in articles, (
                f"Missing insufficient_operations for {slug}"
            )
            assert ARTICLE_TYPE_CUMULATION in articles, (
                f"Missing cumulation for {slug}"
            )


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

class TestRetrieval:
    def test_get_core_articles_returns_both_types(self):
        store = make_store()
        store.seed_from_rules_data()
        articles = store.get_core_articles("pem_2023")
        assert set(articles.keys()) == {
            ARTICLE_TYPE_INSUFFICIENT_OPERATIONS,
            ARTICLE_TYPE_CUMULATION,
        }

    def test_get_core_articles_unknown_agreement_returns_empty(self):
        store = make_store()
        store.seed_from_rules_data()
        assert store.get_core_articles("nonexistent_agreement") == {}

    def test_get_article_returns_text(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("uk_eu", ARTICLE_TYPE_INSUFFICIENT_OPERATIONS)
        assert text is not None
        assert len(text) > 50

    def test_get_article_unknown_returns_none(self):
        store = make_store()
        store.seed_from_rules_data()
        assert store.get_article("pem_2023", "nonexistent_type") is None


# ---------------------------------------------------------------------------
# Text content — Insufficient Operations
# ---------------------------------------------------------------------------

class TestInsufficientOperationsText:
    def test_contains_legal_language(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("uk_eu", ARTICLE_TYPE_INSUFFICIENT_OPERATIONS)
        assert text is not None
        assert "shall not" in text.lower() or "not be considered" in text.lower()

    def test_contains_header_with_agreement_name(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("pem_2023", ARTICLE_TYPE_INSUFFICIENT_OPERATIONS)
        assert "INSUFFICIENT OPERATIONS" in text
        assert "PEM" in text or "Pan-Euro" in text

    def test_operations_numbered(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("ceta", ARTICLE_TYPE_INSUFFICIENT_OPERATIONS)
        # Standard operations include packaging — check it appears
        assert "packaging" in text.lower() or "packing" in text.lower()
        # Should start numbered list
        assert "1." in text

    def test_all_agreements_have_packaging_operation(self):
        """Packaging operations must be present for every agreement (WCO Kyoto)."""
        store = make_store()
        store.seed_from_rules_data()
        for slug in AGREEMENT_RULES:
            text = store.get_article(slug, ARTICLE_TYPE_INSUFFICIENT_OPERATIONS)
            assert text is not None
            assert "packaging" in text.lower() or "packing" in text.lower(), (
                f"Packaging operation missing for {slug}"
            )


# ---------------------------------------------------------------------------
# Text content — Cumulation
# ---------------------------------------------------------------------------

class TestCumulationText:
    def test_diagonal_cumulation_text(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("pem_2023", ARTICLE_TYPE_CUMULATION)
        assert "DIAGONAL" in text
        assert "Pan-Euro-Mediterranean" in text or "PEM" in text or "zone" in text.lower()

    def test_bilateral_cumulation_text(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("uk_eu", ARTICLE_TYPE_CUMULATION)
        assert "BILATERAL" in text
        assert "United Kingdom" in text or "EU" in text

    def test_full_cumulation_text(self):
        store = make_store()
        store.seed_from_rules_data()
        text = store.get_article("gsp_standard", ARTICLE_TYPE_CUMULATION)
        assert "FULL" in text

    def test_supplier_declaration_mentioned_when_required(self):
        store = make_store()
        store.seed_from_rules_data()
        # PEM requires supplier declarations
        text = store.get_article("pem_2023", ARTICLE_TYPE_CUMULATION)
        assert "supplier declaration" in text.lower()

    def test_cumulation_header_present(self):
        store = make_store()
        store.seed_from_rules_data()
        for slug in AGREEMENT_RULES:
            text = store.get_article(slug, ARTICLE_TYPE_CUMULATION)
            assert "CUMULATION PROVISIONS" in text, (
                f"Header missing for {slug}"
            )


# ---------------------------------------------------------------------------
# OriginEngine integration — _build_context always injects core articles
# ---------------------------------------------------------------------------

class TestBuildContextIntegration:
    """
    Verify that OriginEngine._build_context injects core articles from SQLite.
    The LLM provider is mocked out so no network calls occur.
    """

    @pytest.fixture()
    def engine(self, monkeypatch):
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_llm_provider",
            lambda config=None: MagicMock(),
        )
        monkeypatch.setattr(
            "customs_assistant.origin.engine.get_origin_config",
            lambda: MagicMock(provider=MagicMock(value="mock"), model="mock-model"),
        )
        from customs_assistant.origin.engine import OriginEngine
        eng = OriginEngine(db_path=":memory:")
        # Force core_store initialisation and seeding
        _ = eng.core_store
        return eng

    def test_build_context_includes_insufficient_operations(self, engine):
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=None,
            hs_code="8703",
            agreement="pem_2023",
        )
        assert "INSUFFICIENT OPERATIONS" in ctx

    def test_build_context_includes_cumulation_provisions(self, engine):
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=None,
            hs_code="8703",
            agreement="pem_2023",
        )
        assert "CUMULATION PROVISIONS" in ctx

    def test_build_context_core_articles_appear_before_psr(self, engine):
        from customs_assistant.core.models import HSRuleSource
        rule = HSRuleSource(
            agreement="PEM Convention",
            hs_range="8703",
            rule_text="CTH; or MaxNOM 45%",
        )
        ctx = engine._build_context(
            hs_rules=[rule],
            articles=[],
            agreement_rules=None,
            hs_code="8703",
            agreement="pem_2023",
        )
        insuff_pos = ctx.index("INSUFFICIENT OPERATIONS")
        psr_pos = ctx.index("Product-Specific Rules")
        assert insuff_pos < psr_pos, (
            "Core articles (insufficient operations) must appear before PSR section"
        )

    def test_build_context_no_agreement_skips_core_articles(self, engine):
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=None,
            hs_code="8703",
            agreement=None,
        )
        assert "INSUFFICIENT OPERATIONS" not in ctx
        assert "CUMULATION PROVISIONS" not in ctx

    def test_build_context_all_agreements_injectable(self, engine):
        """Core articles must be injectable for every known agreement slug."""
        for slug in AGREEMENT_RULES:
            ctx = engine._build_context(
                hs_rules=[],
                articles=[],
                agreement_rules=None,
                hs_code="6205",
                agreement=slug,
            )
            assert "INSUFFICIENT OPERATIONS" in ctx, (
                f"Missing insufficient_operations in context for {slug}"
            )
            assert "CUMULATION PROVISIONS" in ctx, (
                f"Missing cumulation in context for {slug}"
            )

    def test_build_context_fallback_when_no_rules(self, engine):
        """Without agreement or rules, context falls back to the default message."""
        ctx = engine._build_context(
            hs_rules=[],
            articles=[],
            agreement_rules=None,
            hs_code=None,
            agreement=None,
        )
        assert ctx == "No specific rules found in database."
