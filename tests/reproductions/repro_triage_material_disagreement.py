"""Reproduce unsafe document-triage confidence arbitration."""

# ruff: noqa: E402

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.document_intelligence import DocumentTriageClassifier, DocumentType

HELPER_CUSTOMS_TEXT = """
Proof of origin
Packing list
Customs Office Sofia
Declaration No 26BG005807H000001
Broker: Sanitized Customs Agency
Commodity code 39012090
"""


async def main() -> None:
    """Run the reproduction assertion."""

    provider = AsyncMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "document_type": "customs_declaration",
                "role": "ignore",
                "confidence": 0.90,
                "evidence_snippets": ["Customs Office Sofia", "Declaration No 26BG005807H000001"],
                "missing_signals": [],
                "recommended_extraction_profile": "ignore",
                "needs_human_review": False,
                "rationale": "Customs office and declaration number indicate a customs helper document.",
            }
        )
    )
    classifier = DocumentTriageClassifier(provider=provider)

    decision = await classifier.classify_document(
        HELPER_CUSTOMS_TEXT,
        filename="some_helper_custom_doc.pdf",
        page_number=3,
    )

    assert decision.needs_human_review is True
    assert decision.document_type != DocumentType.PROOF_OF_ORIGIN


def test_triage_material_disagreement_reproduction() -> None:
    """Run under pytest."""

    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
