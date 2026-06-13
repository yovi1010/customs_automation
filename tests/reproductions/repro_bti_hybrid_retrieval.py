"""Reproduce hybrid BTI retrieval expectations without live embeddings."""

from __future__ import annotations

import csv
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import TYPE_CHECKING
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from fasthtml.core import to_xml

from app.i18n import get_lang, set_lang
from app.pages.chat.fasthtml_routes import ClassificationState
from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.core.config import EmbeddingProvider, get_config, set_config

if TYPE_CHECKING:
    from collections.abc import Sequence


class FakeEmbeddingProvider:
    """Deterministic embedding provider for the reproduction."""

    provider = EmbeddingProvider.OPENAI
    model = "fake-bti-embedding"

    async def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Return deterministic vectors for every text.

        Args:
            texts: Text values to embed.

        Returns:
            Stable fake vectors.
        """

        return [[float(len(text)), float(index + 1)] for index, text in enumerate(texts)]


class FakeCollection:
    """Minimal Chroma collection fake returning configured references."""

    def __init__(self) -> None:
        self.query_ids = [["KW-BTI", "VEC-BTI", "SEM-BTI", "WEAK-BTI"]]

    def query(self, **_: object) -> dict[str, list[list[object]]]:
        """Return fake vector candidates.

        Returns:
            Chroma-like query payload.
        """

        return {
            "ids": self.query_ids,
            "distances": [[0.05, 0.08, 0.04, 0.30]],
        }


class FakeClient:
    """Minimal Chroma persistent client fake."""

    def __init__(self, path: str) -> None:
        self.path = path

    def get_collection(self, name: str) -> FakeCollection:
        """Return a fake collection.

        Args:
            name: Requested collection name.

        Returns:
            Fake collection.
        """

        return FakeCollection()


def _install_fake_chroma() -> None:
    fake_module = ModuleType("chromadb")
    fake_module.PersistentClient = FakeClient
    sys.modules["chromadb"] = fake_module


def _write_fixture_csv(csv_dir: Path) -> None:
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
            "KW-BTI",
            "DE",
            "2026-01-01",
            "",
            "85076000",
            "Classified as lithium-ion accumulators.",
            "VALID",
            "",
            "",
            "EN",
            "Berlin",
            "2026-01-10",
            "",
            "Lithium battery pack for e-bike.",
            "battery pack",
        ],
        [
            "VEC-BTI",
            "FR",
            "2026-01-01",
            "",
            "85076000",
            "Classified as rechargeable accumulators.",
            "VALID",
            "",
            "",
            "EN",
            "Paris",
            "2026-01-11",
            "",
            "Rechargeable accumulator module for electric cycles.",
            "accumulator module",
        ],
        [
            "SEM-BTI",
            "FR",
            "2026-01-01",
            "",
            "85076000",
            "Classified as electrochemical accumulators based on objective accumulator characteristics.",
            "VALID",
            "",
            "",
            "EN",
            "Paris",
            "2026-01-13",
            "",
            "Portable stored energy cartridge for personal mobility systems.",
            "stored energy cartridge",
        ],
        [
            "WEAK-BTI",
            "NL",
            "2026-01-01",
            "",
            "39269097",
            "Classified as plastic articles.",
            "VALID",
            "",
            "",
            "EN",
            "Amsterdam",
            "2026-01-12",
            "",
            "Plastic storage box.",
            "plastic box",
        ],
    ]
    csv_path = csv_dir / "bti.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)


def _assert_hybrid_retrieval() -> None:
    with TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        csv_dir = root / "csv"
        csv_dir.mkdir()
        _write_fixture_csv(csv_dir)
        db_path = root / "bti.duckdb"
        db = BTIDatabase(str(db_path))
        db.load_csvs(str(csv_dir))
        db.close()

        index_path = root / "bti-chroma"
        index_path.mkdir()
        _install_fake_chroma()
        previous_config = get_config()
        set_config(previous_config.model_copy(update={"embedding_provider": EmbeddingProvider.OPENAI}))
        try:
            with patch(
                "customs_assistant.classification.bti_search.get_embedding_provider",
                return_value=FakeEmbeddingProvider(),
            ):
                engine = BTISearchEngine(
                    str(db_path),
                    vector_index_path=str(index_path),
                )
                try:
                    candidates = engine.search_by_product_candidates(
                        "lithium battery pack for e-bike",
                        chapter_hints=["85"],
                        limit=5,
                    )
                finally:
                    engine.close()
        finally:
            set_config(previous_config)

    references = [candidate.decision.bti_reference for candidate in candidates]
    if references != ["KW-BTI", "VEC-BTI", "SEM-BTI"]:
        raise SystemExit(f"Unexpected hybrid BTI references: {references}")
    kw_candidate = candidates[0]
    if set(kw_candidate.retrieval_channels) != {"keyword", "vector"}:
        raise SystemExit("Keyword/vector duplicate was not merged by BTI reference.")
    if "WEAK-BTI" in references:
        raise SystemExit("Weak vector-only BTI candidate was not deterministically rejected.")
    semantic_candidate = next(
        candidate for candidate in candidates if candidate.decision.bti_reference == "SEM-BTI"
    )
    if semantic_candidate.gate_outcome != "warning_grade_semantic":
        raise SystemExit("Strong same-chapter semantic BTI candidate was not retained as warning-grade evidence.")


def _assert_ui_hides_scores() -> None:
    previous_lang = get_lang()
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600090",
                        "description": "Lithium-ion accumulators",
                        "confidence": "medium",
                        "reasoning": "Compared active BTI precedent.",
                        "pre_classification_evidence": [
                            {
                                "source_type": "bti",
                                "candidate_code": "85076000",
                                "source_reference": "VEC-BTI",
                                "product_similarity_summary": "Matched product terms: battery, module.",
                                "product_overlap_score": 0.731,
                                "bti_decision": {
                                    "bti_reference": "VEC-BTI",
                                    "issuing_country": "FR",
                                    "nomenclature_code": "85076000",
                                    "description_of_goods": "Rechargeable accumulator module.",
                                    "classification_justification": "Classified as accumulators.",
                                    "status": "VALID",
                                    "binding_status": "persuasive_only",
                                },
                                "retrieval_metadata": {
                                    "semantic_score": 0.941,
                                    "keyword_score": 0.512,
                                },
                            }
                        ],
                    }
                }
            )
        ).lower()
    finally:
        set_lang(previous_lang)

    forbidden = ["semantic_score", "keyword_score", "product_overlap_score", "0.941", "0.731"]
    leaked = [term for term in forbidden if term in html]
    if leaked:
        raise SystemExit(f"Internal BTI retrieval scores leaked to UI: {leaked}")


def main() -> int:
    """Run the reproduction.

    Returns:
        Process exit code.
    """

    _assert_hybrid_retrieval()
    _assert_ui_hides_scores()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
