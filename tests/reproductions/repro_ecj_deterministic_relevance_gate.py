"""Reproduce ECJ display leakage from similarity-only retrieval."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.config import ECJSearchMode


class _FakeLocalECJSearcher:
    """Return one irrelevant high-similarity case and one display-grade case."""

    async def search(
        self,
        query: str,
        top_k: int = 5,
        min_similarity: float = 0.3,
        hs_code: str | None = None,
        hs_code_boost: float = 0.15,
    ) -> list[dict[str, object]]:
        """Return deterministic candidates for the reproduction."""

        return [
            {
                "celex": "62024CJ0202",
                "title": "Classification of frozen beef cuts under CN heading 0202",
                "date": "2024-01-01",
                "summary": (
                    "The Court considered tariff classification of frozen beef under "
                    "CN heading 0202 and the Combined Nomenclature."
                ),
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ0202",
                "similarity": 0.95,
                "detected_headings": ["0202"],
                "classification_signals": ["tariff classification", "Combined Nomenclature"],
                "heading_context_snippets": [
                    "tariff classification of frozen beef under CN heading 0202"
                ],
            },
            {
                "celex": "62024CJ9503",
                "title": "Classification of plastic toy figures under CN heading 9503",
                "date": "2024-02-01",
                "summary": (
                    "The Court assessed objective characteristics of plastic toy figures "
                    "for customs classification under CN heading 9503."
                ),
                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:62024CJ9503",
                "similarity": 0.88,
                "detected_headings": ["9503"],
                "classification_signals": [
                    "customs classification",
                    "objective characteristics",
                ],
                "heading_context_snippets": [
                    "plastic toy figures for customs classification under CN heading 9503"
                ],
            },
        ]


async def main() -> None:
    """Run the reproduction and assert only deterministic matches display."""

    engine = ECJSearchEngine(
        llm_provider=MagicMock(),
        mode=ECJSearchMode.LOCAL,
        min_confidence_score=0.8,
    )
    engine._local_searcher = _FakeLocalECJSearcher()

    rulings = await engine.search(
        taric_code="9503007001",
        product_description="plastic toy figure",
        max_results=3,
    )

    assert [ruling.case_number for ruling in rulings] == ["62024CJ9503"], [
        ruling.case_number for ruling in rulings
    ]


if __name__ == "__main__":
    asyncio.run(main())
