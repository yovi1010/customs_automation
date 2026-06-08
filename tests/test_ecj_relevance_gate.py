"""Tests for deterministic ECJ classification precedent gating."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from customs_assistant.classification.ecj_local_search import ECJLocalSearch
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.config import ECJSearchMode
from customs_assistant.core.models import ECJRuling


class _FixtureLocalECJSearcher:
    """Local ECJ searcher returning positive and negative golden cases."""

    async def search(
        self,
        query: str,
        top_k: int = 5,
        min_similarity: float = 0.3,
        hs_code: str | None = None,
        hs_code_boost: float = 0.15,
    ) -> list[dict[str, object]]:
        """Return deterministic ECJ candidates."""

        return [
            {
                "celex": "62024CJ0202",
                "title": "Classification of frozen beef under CN heading 0202",
                "date": "2024-01-01",
                "summary": (
                    "The Court considered tariff classification of frozen beef cuts "
                    "under CN heading 0202."
                ),
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ0202",
                "similarity": 0.96,
                "detected_headings": ["0202"],
                "classification_signals": ["tariff classification"],
                "heading_context_snippets": [
                    "tariff classification of frozen beef cuts under CN heading 0202"
                ],
            },
            {
                "celex": "62024CJ9503",
                "title": "Classification of plastic toy figures under CN heading 9503",
                "date": "2024-02-01",
                "summary": (
                    "The Court assessed the objective characteristics of plastic toy "
                    "figures for customs classification under CN heading 9503."
                ),
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ9503",
                "similarity": 0.86,
                "detected_headings": ["9503"],
                "classification_signals": [
                    "customs classification",
                    "objective characteristics",
                ],
                "heading_context_snippets": [
                    "plastic toy figures for customs classification under CN heading 9503"
                ],
            },
            {
                "celex": "62024CJ9504",
                "title": "Customs repayment procedure",
                "date": "2024-03-01",
                "summary": (
                    "The Court reviewed repayment procedure and limitation periods for "
                    "customs duties on plastic toy figures under heading 9503."
                ),
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ9504",
                "similarity": 0.91,
                "detected_headings": ["9503"],
                "classification_signals": [],
                "heading_context_snippets": [
                    "repayment procedure and limitation periods for customs duties"
                ],
            },
        ]


def test_extract_headings_requires_tariff_context() -> None:
    """Heading extraction ignores dates and keeps tariff-context codes."""

    text = (
        "The case was decided in 2024. The customs classification dispute "
        "concerned CN heading 9503.00 for toy figures and possible heading 9504."
    )

    assert ECJLocalSearch.extract_tariff_headings(text) == ["9503", "9504"]


@pytest.mark.asyncio
async def test_local_gate_accepts_same_heading_classification_case_with_product_overlap() -> None:
    """Same heading, classification issue, product overlap, and official URL pass."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LOCAL,
        min_confidence_score=0.8,
    )
    engine._local_searcher = _FixtureLocalECJSearcher()

    rulings = await engine.search(
        taric_code="9503007001",
        product_description="plastic toy figure",
        max_results=3,
    )

    assert [ruling.case_number for ruling in rulings] == ["62024CJ9503"]
    assert rulings[0].semantic_score == pytest.approx(0.86)
    assert rulings[0].relevance_score >= 0.8
    assert rulings[0].heading_match is True
    assert rulings[0].classification_issue_match is True
    assert rulings[0].official_source_verified is True
    assert rulings[0].taric_codes_discussed == ["9503"]


@pytest.mark.asyncio
async def test_local_gate_accepts_explicit_competing_heading() -> None:
    """Explicit classifier alternatives are allowed display headings."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LOCAL,
        min_confidence_score=0.8,
    )
    engine._local_searcher = _FixtureLocalECJSearcher()

    rulings = await engine.search(
        taric_code="0202000000",
        product_description="plastic toy figure",
        max_results=3,
        competing_headings=["9503"],
    )

    assert [ruling.case_number for ruling in rulings] == ["62024CJ9503"]
    assert rulings[0].taric_codes_discussed == ["9503"]


def test_gate_rejects_high_semantic_score_with_different_heading() -> None:
    """A high embedding score cannot override a heading mismatch."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LOCAL,
        min_confidence_score=0.8,
    )

    assessment = engine._assess_relevance(
        taric_code="9503007001",
        product_description="plastic toy figure",
        candidate_text="Tariff classification of frozen beef under CN heading 0202.",
        semantic_score=0.99,
        detected_headings=["0202"],
        classification_signals=["tariff classification"],
    )

    assert assessment.passed is False
    assert assessment.relevance_score < 0.8
    assert "heading mismatch" in assessment.relevance_reason


def test_gate_rejects_procedural_customs_case_without_classification_issue() -> None:
    """Procedural customs cases do not display without classification signals."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LOCAL,
        min_confidence_score=0.8,
    )

    assessment = engine._assess_relevance(
        taric_code="9503007001",
        product_description="plastic toy figure",
        candidate_text=(
            "The Court reviewed customs repayment procedure for plastic toy figures "
            "and limitation periods under heading 9503."
        ),
        semantic_score=0.95,
        detected_headings=["9503"],
        classification_signals=[],
    )

    assert assessment.passed is False
    assert assessment.relevance_score < 0.8
    assert "no customs classification issue" in assessment.relevance_reason


@pytest.mark.asyncio
async def test_llm_proposed_cases_without_official_celex_are_rejected() -> None:
    """LLM-only/generated ECJ candidates are hidden without CELEX resolution."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LLM,
        min_confidence_score=0.8,
    )

    rulings = await engine._resolve_and_gate_official_rulings(
        [
            ECJRuling(
                case_number="C-123/24",
                title="Unresolved generated case",
                summary="The case is described as relevant but has no CELEX.",
                relevance="Generated discovery result.",
                confidence_score=0.95,
            )
        ],
        taric_code="9503007001",
        product_description="plastic toy figure",
        max_results=3,
    )

    assert rulings == []
