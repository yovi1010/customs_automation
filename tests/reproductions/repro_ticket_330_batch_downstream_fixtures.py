"""Reproduce ticket #330 downstream SET_4 declaration-line leakage."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "src"))


def main() -> None:
    """Run the deterministic SET_4 OCR boundary without external services."""

    from customs_assistant.batch.declaration_lines import normalize_declaration_lines
    from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType

    fixture_path = (
        REPO_ROOT
        / "tests"
        / "fixtures"
        / "batch"
        / "set4_efatura"
        / "source_boundary.json"
    )
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    ocr_text = fixture["commercial_invoice_ocr"]
    primary_document = fixture["primary_goods_document"]
    bundle = DocumentReconciler().reconcile_text(
        ocr_text,
        filename=primary_document,
        source_type="ocr_verified",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={primary_document: DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document=primary_document,
    )
    print([line.description for line in result.lines])


if __name__ == "__main__":
    main()
