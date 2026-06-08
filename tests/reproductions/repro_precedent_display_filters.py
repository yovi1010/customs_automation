"""Reproduce weak ECJ and expired BTI precedent display.

Run with:
    python tests/reproductions/repro_precedent_display_filters.py
"""

from __future__ import annotations

import asyncio
import csv
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for candidate in (str(ROOT_DIR), str(SRC_DIR)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.config import ECJSearchMode


class FakeLocalECJSearcher:
    """Fake local searcher returning one weak and one strong match."""

    async def search(
        self,
        query: str,
        top_k: int = 5,
        min_similarity: float = 0.3,
        hs_code: str | None = None,
        hs_code_boost: float = 0.15,
    ) -> list[dict[str, object]]:
        """Return deterministic ECJ search rows."""

        return [
            {
                "celex": "62024CJ0001",
                "title": "Weak unrelated ruling",
                "date": "2024-01-01",
                "summary": "A weak analogy for a different product family.",
                "url": "https://example.test/weak",
                "similarity": 0.79,
            },
            {
                "celex": "62024CJ0002",
                "title": "Strong relevant ruling",
                "date": "2024-02-01",
                "summary": "A close classification match.",
                "url": "https://example.test/strong",
                "similarity": 0.81,
            },
        ]


async def reproduce_ecj_threshold() -> None:
    """Prove weak local ECJ matches are not suitable for display."""

    engine = ECJSearchEngine(llm_provider=MagicMock(), mode=ECJSearchMode.LOCAL)
    engine._local_searcher = FakeLocalECJSearcher()

    rulings = await engine.search(
        taric_code="9503007001",
        product_description="plastic toy figure",
        max_results=5,
    )

    case_numbers = [ruling.case_number for ruling in rulings]
    assert case_numbers == ["62024CJ0002"], case_numbers
    assert rulings[0].confidence_score >= 0.8


def _write_bti_csv(csv_dir: Path) -> None:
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
            "2025-01-01",
            "95030070",
            "Expired despite VALID status.",
            "VALID",
            "",
            "",
            "EN",
            "Berlin",
            "2024-01-15",
            "",
            "Old toy figure",
            "toy",
        ],
        [
            "ACTIVE",
            "DE",
            "2026-01-01",
            "2027-01-01",
            "95030070",
            "Active BTI.",
            "VALID",
            "",
            "",
            "EN",
            "Berlin",
            "2026-01-15",
            "",
            "Toy figure",
            "toy",
        ],
    ]
    with (csv_dir / "bti_sample.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)


def reproduce_bti_active_only(tmp_path: Path) -> None:
    """Prove expired BTIs with VALID source status are hidden."""

    csv_dir = tmp_path / "csvs"
    csv_dir.mkdir(parents=True)
    _write_bti_csv(csv_dir)

    db_path = tmp_path / "bti.duckdb"
    db = BTIDatabase(str(db_path))
    db.load_csvs(str(csv_dir))
    db.close()

    engine = BTISearchEngine(str(db_path))
    try:
        decisions = engine.search_by_code("9503007001", min_issue_date=None)
    finally:
        engine.close()

    assert [decision.bti_reference for decision in decisions] == ["ACTIVE"], decisions
    assert all(decision.binding_status != "expired" for decision in decisions)


async def main() -> None:
    """Run both reproductions."""

    await reproduce_ecj_threshold()
    tmp_path = ROOT_DIR / ".tmp_repro_precedents"
    if tmp_path.exists():
        import shutil

        shutil.rmtree(tmp_path)
    tmp_path.mkdir()
    try:
        reproduce_bti_active_only(tmp_path)
    finally:
        import shutil

        shutil.rmtree(tmp_path, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
