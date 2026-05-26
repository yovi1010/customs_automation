"""Reproduce CA-P0-004: precedents must be in the prompt before classification."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import BTIDecision, Item


async def main() -> None:
    llm = MagicMock()
    llm.generate = AsyncMock(
        return_value="""
{
  "taric_code": "9503007001",
  "description": "Toy figure",
  "confidence": "high",
  "reasoning": "Accepted DE-B and rejected DE-A.",
  "alternatives": [],
  "legal_notes_used": [],
  "needs_clarification": false
}
"""
    )
    bti_engine = MagicMock()
    bti_engine.search_by_product.return_value = [
        BTIDecision(
            bti_reference="DE-A",
            issuing_country="DE",
            nomenclature_code="3926909790",
            description_of_goods="plastic figure",
            classification_justification="Plastic article.",
            status="VALID",
            holder_match=False,
        ),
        BTIDecision(
            bti_reference="DE-B",
            issuing_country="DE",
            nomenclature_code="9503007001",
            description_of_goods="toy figure",
            classification_justification="Toy article.",
            status="VALID",
            holder_match=False,
        ),
    ]
    bti_engine.search_by_code.return_value = []
    bti_engine.corpus_version.return_value = "bti-repro"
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
        classifier = TARICClassifier(llm_provider=llm)
        classifier.context_engine.get_classification_context = AsyncMock(return_value="## Chapter 39\n## Chapter 95")
        result = await classifier.classify(Item(description="plastic toy figure"))

    prompt = llm.generate.call_args.kwargs["prompt"]
    if "Candidate code: 3926909790" not in prompt or "Candidate code: 9503007001" not in prompt:
        raise SystemExit("Pre-classification evidence was not injected into the LLM prompt.")
    if not result.pre_classification_evidence:
        raise SystemExit("ClassificationResult did not retain pre-classification evidence.")
    print("CA-P0-004 reproduction passed.")


if __name__ == "__main__":
    asyncio.run(main())
