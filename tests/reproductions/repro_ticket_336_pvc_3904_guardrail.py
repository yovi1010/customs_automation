"""Reproduce issue #336 PVC/3904 document-code guardrails.

Run:
    python tests/reproductions/repro_ticket_336_pvc_3904_guardrail.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.batch.declaration_classification import classify_declaration_line  # noqa: E402
from customs_assistant.batch.declaration_lines import (  # noqa: E402
    ClassificationEvidenceProfile,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence import DocumentType  # noqa: E402
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, Item  # noqa: E402


class FakeClassifier:
    """Return an implausible textile candidate for a PVC line."""

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the configured bad classifier result."""

        _ = item
        return ClassificationResult(
            taric_code="6109100010",
            taric_code_formatted="6109.10.00.10",
            description="T-shirts, singlets and other vests, of cotton",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Synthetic bad model choice.",
            reasoning="Incorrectly treated supplier material code as apparel.",
            legal_notes_used=[],
        )


def _pvc_line() -> NormalizedDeclarationLine:
    """Return a PVC line with raw Turkish GTIP evidence."""

    return NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="src-line-1",
        description="PVC INOVYN 267RD",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001",
            trade_name="INOVYN 267RD",
            material_family="polyvinyl chloride",
            polymer_type="PVC",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="390410000019",
                    source_document="e_faktura.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role="source_declared",
                )
            ],
        ),
    )


async def test_pvc_gtip_guardrail_promotes_3904_family() -> None:
    """PVC + raw 3904 GTIP evidence must not keep chapter 61 selected."""

    line = _pvc_line()
    document_code = line.classification_evidence.document_hs_codes[0]

    assert document_code.code == "390410000019"
    assert document_code.normalized_code == "390410000019"
    assert document_code.jurisdiction_hint == "TR_GTIP"
    assert document_code.candidate_prefixes[:3] == [
        "3904100000",
        "39041000",
        "390410",
    ]

    workbench = await classify_declaration_line(line, classifier=FakeClassifier())
    selected = next(candidate for candidate in workbench.candidates if candidate.selected)

    assert selected.taric_code.startswith("3904")
    assert selected.taric_code != "6109100010"
    assert any(candidate.taric_code == "6109100010" for candidate in workbench.candidates)
    assert any(action.action_id == "declarable_taric_required" for action in workbench.review_actions)


if __name__ == "__main__":
    import asyncio

    asyncio.run(test_pvc_gtip_guardrail_promotes_3904_family())
