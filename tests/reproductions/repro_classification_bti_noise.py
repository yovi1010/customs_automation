"""Reproduce noisy BTI conflict warnings for adjective-only matches."""

from __future__ import annotations

import asyncio
import csv
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path in sys.path:
        sys.path.remove(path)
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import Item


HEADERS = [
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


def _write_bti_csv(csv_dir: Path) -> None:
    """Write a small BTI corpus containing marker and permanent-magnet BTIs.

    Args:
        csv_dir: Directory where the CSV should be written.

    Returns:
        None.

    Raises:
        OSError: If the file cannot be written.
    """

    rows = [
        [
            "MARKER-FINAL",
            "DE",
            "2026-01-01",
            "",
            "9608200000********0***",
            "Porous-tip marker classified under heading 9608.",
            "VALID",
            "",
            "",
            "en",
            "Berlin",
            "2026-01-10",
            "",
            "Permanent marker with porous felt tip.",
            "permanent markers felt tip",
        ],
        [
            "MARKER-CN",
            "PL",
            "2026-01-01",
            "",
            "96082000**************",
            "Permanent marker classified under CN 9608 20.",
            "VALID",
            "",
            "",
            "en",
            "Warsaw",
            "2026-01-09",
            "",
            "Permanent marker pen.",
            "permanent markers",
        ],
        [
            "MARKER-TIPS",
            "CZ",
            "2026-01-01",
            "",
            "9608910020************",
            "Marker tips classified as parts.",
            "VALID",
            "",
            "",
            "en",
            "Prague",
            "2026-01-08",
            "",
            "Porous tips for markers.",
            "markers tips parts",
        ],
        [
            "MAGNET",
            "FR",
            "2026-01-01",
            "",
            "8505111028************",
            "Permanent magnet classified under heading 8505.",
            "VALID",
            "",
            "",
            "en",
            "Paris",
            "2026-01-12",
            "",
            "Permanent magnet component.",
            "permanent magnet",
        ],
        [
            "MOTOR",
            "CZ",
            "2026-01-01",
            "",
            "85015230**************",
            "Motor with permanent magnets classified under heading 8501.",
            "VALID",
            "",
            "",
            "en",
            "Prague",
            "2026-01-11",
            "",
            "AC motor with permanent magnets.",
            "permanent magnet motor",
        ],
    ]
    csv_path = csv_dir / "bti_noise.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADERS)
        writer.writerows(rows)


async def main() -> None:
    """Run the noisy BTI reproduction.

    Returns:
        None.

    Raises:
        SystemExit: If noisy evidence still creates a review warning.
    """

    llm = MagicMock()
    llm.generate = AsyncMock(
        return_value="""
{
  "taric_code": "9608200000",
  "description": "Felt-tipped and other porous-tipped pens and markers",
  "confidence": "high",
  "confidence_reasoning": "Permanent markers map directly to heading 9608.",
  "reasoning": "GIR 1 and GIR 6 classify complete porous-tip marker pens under 9608 20.",
  "alternatives": [],
  "legal_notes_used": ["Chapter 96 Note 1"],
  "needs_clarification": false
}
"""
    )

    with TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir)
        csv_dir = temp_path / "csvs"
        csv_dir.mkdir()
        db_path = temp_path / "bti.duckdb"
        _write_bti_csv(csv_dir)
        db = BTIDatabase(str(db_path))
        db.load_csvs(str(csv_dir))
        db.close()

        bti_engine = BTISearchEngine(str(db_path))
        ecj_engine = MagicMock()
        ecj_engine.search_pre_classification = AsyncMock(return_value=[])
        ecj_engine.search = AsyncMock(return_value=[])
        ecj_engine.corpus_version.return_value = "ecj-repro"

        with (
            patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
            patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
            patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
        ):
            duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
            duty_service_cls.return_value.get_valid_children = AsyncMock(return_value=[])
            classifier = TARICClassifier(llm_provider=llm)
            try:
                classifier.context_engine.get_classification_context = AsyncMock(return_value="## Chapter 96")
                result = await classifier.classify(Item(description="permanent markers", language="en"))
            finally:
                classifier.close(log=False)

    warning_types = {warning.warning_type for warning in result.classification_warnings}
    candidate_codes = {evidence.candidate_code for evidence in result.pre_classification_evidence}
    affected_codes = {
        code
        for warning in result.classification_warnings
        for code in warning.affected_codes
    }

    if "conflicting_bti" in warning_types:
        raise SystemExit(f"Unexpected conflicting_bti warning: {affected_codes}")
    if any(code.startswith("85") for code in candidate_codes | affected_codes):
        raise SystemExit(f"Chapter 85 weak-only BTIs leaked into review evidence: {candidate_codes}")
    if any(len(code) > 10 for code in candidate_codes | affected_codes):
        raise SystemExit(f"Invalid overlong TARIC code emitted: {candidate_codes | affected_codes}")
    if result.confidence.value != "high":
        raise SystemExit(f"Expected high confidence without noisy downgrade, got {result.confidence.value}")

    print("Noisy BTI conflict reproduction passed.")


if __name__ == "__main__":
    asyncio.run(main())
