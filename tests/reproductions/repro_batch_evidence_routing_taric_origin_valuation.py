"""Reproduce the SET_1-style batch evidence routing failure.

Run:
    python tests/reproductions/repro_batch_evidence_routing_taric_origin_valuation.py
"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from customs_assistant.batch.declaration_classification import (  # noqa: E402
    DocumentCodeCandidateExpansion,
)
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline  # noqa: E402
from customs_assistant.batch.models import BatchJob  # noqa: E402
from customs_assistant.core.models import (  # noqa: E402
    Alternative,
    ClassificationResult,
    ConfidenceLevel,
    ValuationResult,
)

from tests.batch_set1_helpers import hostalen_document_bundle  # noqa: E402


class _GenericClassifier:
    """Classifier fake that reproduces the generic 3901200000 failure mode."""

    def __init__(self) -> None:
        """Initialize call capture."""

        self.contexts: list[str] = []

    async def classify(self, item: object) -> ClassificationResult:
        """Return the generic chapter 39 placeholder result."""

        self.contexts.append(str(getattr(item, "additional_context", "")))
        return ClassificationResult(
            taric_code="3901200000",
            taric_code_formatted="3901.20.00.00",
            confidence=ConfidenceLevel.HIGH,
            description="Polymers of ethylene, specific gravity >= 0.94",
            reasoning="Generic primary-form polyethylene candidate.",
            selection_decision_source="chapter39_primary_form_guardrail",
            alternatives=[
                Alternative(
                    code="3917211010",
                    description="Rigid tubes, pipes and hoses of polymers of ethylene",
                    reason_rejected=(
                        "Rejected because linked evidence shows bags/pallets of HDPE "
                        "material and no finished pipe dimensions."
                    ),
                )
            ],
        )


class _ExpansionProvider:
    """Fake TARIC expansion provider for the document-supplied CN."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand 39012090 to the filing-ready TARIC code."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, other",
                source_document="Bill_of_Landing.pdf",
                confidence=0.95,
            )
        ]


class _ValuationProvider:
    """Fake declaration valuation provider preserving invoice value."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return deterministic Method A valuation for the invoice value."""

        _ = item_info
        value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=value,
        )


async def main() -> None:
    """Run the reproduction and assert the fixed contract."""

    classifier = _GenericClassifier()
    bundle = hostalen_document_bundle()
    result = await BatchDecisionPipeline().run(
        job=BatchJob(
            job_id="repro-evidence-routing",
            trade_direction="import",
            invoice_date=date(2026, 5, 20),
            document_bundle=bundle,
        ),
        document_bundle=bundle,
        classifier=classifier,
        document_code_expansion_provider=_ExpansionProvider(),
        valuation_provider=_ValuationProvider(),
    )

    assert result.normalized_lines[0].origin_country == "DE"
    assert result.classification_workbenches[0].source_hs_code == "39012090"
    selected = next(candidate for candidate in result.classification_workbenches[0].candidates if candidate.selected)
    assert selected.taric_code == "3901209000"
    item = result.processed_items[0]
    assert item.taric_code == "3901209000"
    assert item.origin_country == "DE"
    assert item.customs_value == 25712.50
    assert item.valuation_method_used == "Method A - Transaction Value"
    synthesis = result.synthesis.line_summaries[0]
    assert synthesis.selected_taric_code == "3901209000"
    assert "3917211010" in {alternative.code for alternative in synthesis.rejected_alternatives}
    assert "39012090" in classifier.contexts[0]
    print("repro_batch_evidence_routing_taric_origin_valuation: PASS")


if __name__ == "__main__":
    asyncio.run(main())
