# ruff: noqa: E402
"""Reproduce A.TR movement evidence hidden in document metadata."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from customs_assistant.batch.decision_pipeline import _origin_movement_evidence_from_bundle
from customs_assistant.batch.document_intelligence.models import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.core.models import EvidenceProvenance


def test_atr_movement_evidence_is_detected_from_document_metadata() -> None:
    """A.TR text on an untyped/customs declaration record should still be usable."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="some_helper_custom_doc.pdf",
                document_type=DocumentType.CUSTOMS_DECLARATION,
                role=DocumentRole.SUPPORTING_ORIGIN,
                title="Turkish customs declaration",
                legal_function="A.TR Dolaşım Belgesi (V)",
                provenance=[
                    EvidenceProvenance(
                        source_document="some_helper_custom_doc.pdf",
                        field_path="origin.movement_certificate_type",
                        excerpt="18.01.2024/9925855467 A.TR Dolaşım Belgesi (V)",
                        confidence=0.82,
                    )
                ],
            )
        ]
    )

    evidence = _origin_movement_evidence_from_bundle(bundle)

    assert evidence
    assert evidence[0].value == "A.TR"
    assert evidence[0].evidence_type == "atr"


if __name__ == "__main__":
    test_atr_movement_evidence_is_detected_from_document_metadata()
