"""Reproduce over-sensitive BTI conflict warnings from weak product matches."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import (
    BTIDecision,
    ClassificationResult,
    ConfidenceLevel,
    PreClassificationEvidence,
)


def _bti(reference: str, code: str, description: str) -> BTIDecision:
    """Build an active third-party BTI fixture."""

    return BTIDecision(
        bti_reference=reference,
        issuing_country="DE",
        nomenclature_code=code,
        description_of_goods=description,
        classification_justification=f"Classified under {code}.",
        keywords=description,
        status="VALID",
        start_date="2026-01-01",
        holder_match=False,
    )


def main() -> None:
    """Weak one-term BTI overlap must not trigger a conflict warning."""

    classifier = TARICClassifier(llm_provider=MagicMock())
    result = ClassificationResult(
        taric_code="8507600090",
        taric_code_formatted="8507.60.00.90",
        description="Lithium-ion accumulators",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Heading 8507 covers lithium-ion accumulators.",
        pre_classification_evidence=[
            PreClassificationEvidence(
                candidate_code="8507600090",
                source_type="bti",
                source_reference="GOOD-BTI",
                product_similarity_summary="Matched product terms: lithium-ion, battery.",
                legal_status="persuasive_only",
                reason_may_apply="Similar lithium-ion battery goods.",
                reason_may_not_apply="Third-party BTI.",
                bti_decision=_bti("GOOD-BTI", "8507600090", "Lithium-ion battery pack"),
            ),
            PreClassificationEvidence(
                candidate_code="85444290",
                source_type="bti",
                source_reference="LOOSE-BTI",
                product_similarity_summary="Matched product terms: battery.",
                legal_status="persuasive_only",
                reason_may_apply="Only shares the word battery.",
                reason_may_not_apply="Cable assembly, not an accumulator.",
                bti_decision=_bti("LOOSE-BTI", "85444290", "Cable assembly with battery"),
            ),
        ],
    )

    classifier._apply_precedent_conflict_warnings(result, language="en")

    assert result.classification_warnings == []
    assert result.confidence == ConfidenceLevel.HIGH


if __name__ == "__main__":
    main()
