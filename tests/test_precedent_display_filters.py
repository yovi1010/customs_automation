"""Regression tests for ECJ and BTI precedent display filters."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest
from fasthtml.core import to_xml

from app.i18n import get_lang, set_lang
from app.pages.chat.fasthtml_routes import ClassificationState, get_bti_url
from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.config import ECJSearchMode
from customs_assistant.core.models import ECJRuling


class FakeLocalECJSearcher:
    """Fake local ECJ searcher with weak and strong candidates."""

    async def search(
        self,
        query: str,
        top_k: int = 5,
        min_similarity: float = 0.3,
        hs_code: str | None = None,
        hs_code_boost: float = 0.15,
    ) -> list[dict[str, object]]:
        """Return deterministic local ECJ rows."""

        return [
            {
                "celex": "62024CJ0001",
                "title": "Weak unrelated ruling under CN heading 0202",
                "date": "2024-01-01",
                "summary": "Tariff classification of frozen beef under CN heading 0202.",
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ0001",
                "similarity": 0.95,
                "detected_headings": ["0202"],
                "classification_signals": ["tariff classification"],
                "heading_context_snippets": ["frozen beef under CN heading 0202"],
            },
            {
                "celex": "62024CJ0002",
                "title": "Strong relevant ruling under CN heading 9503",
                "date": "2024-02-01",
                "summary": (
                    "The Court assessed plastic toy figures for customs classification "
                    "under CN heading 9503."
                ),
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ0002",
                "similarity": 0.81,
                "detected_headings": ["9503"],
                "classification_signals": ["customs classification"],
                "heading_context_snippets": [
                    "plastic toy figures for customs classification under CN heading 9503"
                ],
            },
        ]


@pytest.mark.asyncio
async def test_local_ecj_search_only_returns_display_grade_matches() -> None:
    """Local ECJ search suppresses matches below the 0.8 display threshold."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LOCAL,
        min_confidence_score=0.8,
    )
    engine._local_searcher = FakeLocalECJSearcher()

    rulings = await engine.search(
        taric_code="9503007001",
        product_description="plastic toy figure",
        max_results=5,
    )

    assert [ruling.case_number for ruling in rulings] == ["62024CJ0002"]
    assert rulings[0].semantic_score == pytest.approx(0.81)
    assert rulings[0].relevance_score >= 0.8


def test_ecj_filter_suppresses_llm_results_below_threshold() -> None:
    """LLM/web ECJ results need deterministic gate fields for display."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LLM,
        min_confidence_score=0.8,
    )
    rulings = [
        ECJRuling(
            case_number="C-LOW/24",
            title="Weak analogy",
            summary="Different heading and goods.",
            relevance="Different product family.",
            confidence_score=0.5,
        ),
        ECJRuling(
            case_number="C-HIGH/24",
            title="Close match",
            summary="Same heading and comparable objective characteristics.",
            relevance="Supports the candidate heading.",
            confidence_score=0.88,
            semantic_score=0.88,
            heading_match=True,
            classification_issue_match=True,
            product_overlap_score=0.5,
            relevance_score=0.88,
            relevance_reason="heading match 9503; product overlap: toy",
            detected_headings=["9503"],
            official_source_verified=True,
        ),
    ]

    assert [ruling.case_number for ruling in engine.filter_display_rulings(rulings)] == ["C-HIGH/24"]


def test_bti_url_uses_reference_and_current_language() -> None:
    """EBTI consultation links carry the BTI reference and UI language."""

    url = get_bti_url("PLBTIWIT-2024-001107", lang="bg")

    assert url.startswith("https://ec.europa.eu/taxation_customs/dds2/ebti/ebti_consultation.jsp?")
    assert url.count("Lang=bg") == 2
    assert "reference=PLBTIWIT-2024-001107" in url
    assert "isVisitedRef=true" in url


def test_bti_search_by_code_hides_expired_and_outdated_decisions(tmp_path) -> None:
    """BTI search returns active decisions, not expired or outdated source rows."""

    csv_dir = tmp_path / "csvs"
    csv_dir.mkdir()
    today = date.today()
    expired_end = (today - timedelta(days=10)).isoformat()
    active_start = (today - timedelta(days=5)).isoformat()
    active_end = (today + timedelta(days=365)).isoformat()
    issue_date = (today - timedelta(days=2)).isoformat()
    csv_file = csv_dir / "bti_sample.csv"
    headers = [
        "BTI_REFERENCE",
        "ISSUING_COUNTRY",
        "START_DATE_OF_VALIDITY",
        "END_DATE_OF_VALIDITY",
        "NOMENCLATURE_CODE",
        "CLASSIFICATION_JUSTIFICATION",
        "STATUS",
        "INVALIDATION_REASON",
        "INVALIDATION_JUSTIFICATION",
        "LANGUAGE",
        "PLACE_OF_ISSUE",
        "DATE_OF _ISSUE",
        "NAME_AND_ADDRESS",
        "DESCRIPTION_OF_GOODS",
        "KEYWORDS",
    ]
    rows = [
        [
            "EXPIRED-VALID-STATUS",
            "DE",
            "2021-01-01",
            expired_end,
            "95030070",
            "Expired despite VALID status.",
            "VALID",
            "",
            "",
            "EN",
            "Berlin",
            issue_date,
            "",
            "Old toy figure",
            "toy",
        ],
        [
            "OUTDATED",
            "DE",
            active_start,
            active_end,
            "95030070",
            "Inactive source status.",
            "Outdated",
            "",
            "",
            "EN",
            "Berlin",
            issue_date,
            "",
            "Outdated toy figure",
            "toy",
        ],
        [
            "ACTIVE",
            "DE",
            active_start,
            active_end,
            "95030070",
            "Active BTI.",
            "VALID",
            "",
            "",
            "EN",
            "Berlin",
            issue_date,
            "",
            "Toy figure",
            "toy",
        ],
    ]
    with csv_file.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)

    db_path = tmp_path / "bti.duckdb"
    db = BTIDatabase(str(db_path))
    db.load_csvs(str(csv_dir))
    db.close()

    engine = BTISearchEngine(str(db_path))
    try:
        decisions = engine.search_by_code("9503007001", min_issue_date=None)
    finally:
        engine.close()

    assert [decision.bti_reference for decision in decisions] == ["ACTIVE"]
    assert decisions[0].binding_status == "persuasive_only"


def test_chat_classification_state_filters_cached_low_ecj_and_inactive_bti() -> None:
    """Chat rendering ignores serialized weak ECJs and inactive BTIs."""

    today = date.today()
    previous_lang = get_lang()
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "9503007001",
                        "taric_code_formatted": "9503.00.70.01",
                        "description": "Toy figure",
                        "confidence": "medium",
                        "reasoning": "Compared precedent evidence.",
                        "bti_references": [
                            {
                                "bti_reference": "OUTDATED",
                                "issuing_country": "DE",
                                "nomenclature_code": "95030070",
                                "description_of_goods": "Old toy figure",
                                "classification_justification": "Inactive.",
                                "status": "Outdated",
                                "binding_status": "expired",
                            },
                            {
                                "bti_reference": "ACTIVE",
                                "issuing_country": "DE",
                                "nomenclature_code": "95030070",
                                "description_of_goods": "Toy figure",
                                "classification_justification": "Active.",
                                "status": "VALID",
                                "binding_status": "persuasive_only",
                                "start_date": (today - timedelta(days=5)).isoformat(),
                                "end_date": (today + timedelta(days=365)).isoformat(),
                            },
                        ],
                    },
                    "ecj_rulings": [
                        {
                            "case_number": "C-LOW/24",
                            "title": "Weak analogy",
                            "summary": "Different goods.",
                            "relevance": "Similarity score: 0.55",
                        },
                        {
                            "case_number": "C-HIGH/24",
                            "title": "Close match",
                            "summary": "Comparable goods.",
                            "relevance": "heading match 9503; product overlap: toy",
                            "confidence_score": 0.88,
                            "semantic_score": 0.88,
                            "heading_match": True,
                            "classification_issue_match": True,
                            "product_overlap_score": 0.5,
                            "relevance_score": 0.88,
                            "relevance_reason": "heading match 9503; product overlap: toy",
                            "detected_headings": ["9503"],
                            "taric_codes_discussed": ["9503"],
                            "official_source_verified": True,
                        },
                    ],
                }
            )
        )
    finally:
        set_lang(previous_lang)

    html = html.lower()
    assert "active" in html
    assert "c-high/24" in html
    assert "outdated" not in html
    assert "c-low/24" not in html


def test_chat_classification_state_hides_preclassification_and_unrelated_bti() -> None:
    """Chat rendering only shows active BTIs compatible with the selected TARIC code."""

    previous_lang = get_lang()
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600090",
                        "taric_code_formatted": "8507.60.00.90",
                        "description": "Lithium-ion accumulators",
                        "confidence": "medium",
                        "reasoning": "GIR 1; heading 8507 covers accumulators.",
                        "classification_warnings": [
                            {
                                "warning_type": "conflicting_bti",
                                "message": (
                                    "Similar BTI precedents point to different candidate codes "
                                    "(8507600090, 85444290). Manual review or an own BTI "
                                    "application is recommended."
                                ),
                                "affected_codes": ["8507600090", "85444290"],
                                "source_references": ["PRE-A", "PRE-B"],
                            }
                        ],
                        "bti_references": [
                            {
                                "bti_reference": "FINAL-A",
                                "issuing_country": "DE",
                                "nomenclature_code": "8507600090",
                                "description_of_goods": "Lithium-ion accumulator.",
                                "classification_justification": "GIR 1 and GIR 6.",
                                "status": "VALID",
                                "binding_status": "persuasive_only",
                            },
                            {
                                "bti_reference": "UNRELATED",
                                "issuing_country": "FR",
                                "nomenclature_code": "85444290",
                                "description_of_goods": "Cable fitted with connectors.",
                                "classification_justification": "GIR 1 and GIR 6.",
                                "status": "VALID",
                                "binding_status": "persuasive_only",
                            },
                        ],
                        "pre_classification_evidence": [
                            {
                                "candidate_code": "8507600090",
                                "source_type": "bti",
                                "source_reference": "PRE-A",
                                "product_similarity_summary": "Lithium-ion battery precedent.",
                                "legal_status": "persuasive_only",
                            },
                            {
                                "candidate_code": "85444290",
                                "source_type": "bti",
                                "source_reference": "PRE-B",
                                "product_similarity_summary": "Cable with battery pack.",
                                "legal_status": "persuasive_only",
                            },
                        ],
                    },
                }
            )
        )
    finally:
        set_lang(previous_lang)

    html = html.lower()
    assert "final-a" in html
    assert "unrelated" not in html
    assert "pre-classification bti candidates" not in html
    assert "pre-a" not in html
    assert "pre-b" not in html
    assert "similar bti precedents point to different candidate codes" not in html


def test_chat_bti_references_link_to_ebti_consultation_in_ui_language() -> None:
    """Displayed BTI references link to the official EBTI consultation page."""

    today = date.today()
    previous_lang = get_lang()
    try:
        set_lang("bg")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "4415202000",
                        "taric_code_formatted": "4415.20.20.00",
                        "description": "Flat pallets",
                        "confidence": "medium",
                        "reasoning": "Compared active BTI precedent.",
                        "bti_references": [
                            {
                                "bti_reference": "PLBTIWIT-2024-001107",
                                "issuing_country": "PL",
                                "nomenclature_code": "44152020************",
                                "description_of_goods": "Paleta plaska.",
                                "classification_justification": "AV 1 / AV 6",
                                "status": "VALID",
                                "binding_status": "persuasive_only",
                                "start_date": (today - timedelta(days=5)).isoformat(),
                                "end_date": (today + timedelta(days=365)).isoformat(),
                            }
                        ],
                    },
                }
            )
        )
    finally:
        set_lang(previous_lang)

    assert "ebti_consultation.jsp" in html
    assert "Lang=bg" in html
    assert "reference=PLBTIWIT-2024-001107" in html
    assert 'target="_blank"' in html
