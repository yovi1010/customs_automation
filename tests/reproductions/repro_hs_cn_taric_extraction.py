"""Reproduce missing deterministic HS/CN/TARIC extraction from labeled OCR text."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.batch.declaration_lines import normalize_declaration_lines  # noqa: E402
from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentEvidenceUse,
    DocumentInput,
    DocumentLinkApplicability,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)


def main() -> int:
    """Run the deterministic tariff-code reproduction."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="""
                Commercial Invoice
                Product PE - HDPE PIPE - HOSTALEN CRP100 BLACK
                Quantity 23.375 MT Value EUR 25712.50
                """,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="bill_of_lading.pdf",
                text="""
                Bill of Lading
                Commodity: Hostalen CRP 100 Black HDPE polyethylene compound in bags on pallets
                HS-No 39012090
                Net weight 23,375 kg
                """,
                confirmed_document_type=DocumentType.BILL_OF_LADING,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
            DocumentInput(
                filename="helper.md",
                text="""
                | Description | Commodity Code |
                | --- | --- |
                | Hostalen CRP 100 Black HDPE compound | 39012090 |
                """,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
            DocumentInput(
                filename="random_numbers.pdf",
                text="""
                Invoice number 39012090
                MRN 24BG00580712345678
                No tariff label appears here.
                """,
                confirmed_document_type=DocumentType.OTHER,
                confirmed_role=DocumentRole.IGNORE,
            ),
        ]
    )

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        document_links=[
            link.model_copy(
                update={
                    "applicability": DocumentLinkApplicability.LINKED,
                    "usable_for": [DocumentEvidenceUse.CLASSIFICATION],
                },
                deep=True,
            )
            for link in bundle.document_links
        ],
    )
    line = normalization.lines[0]
    evidence = line.classification_evidence
    codes = {
        (code.normalized_code, code.source_document)
        for code in (evidence.document_hs_codes if evidence else [])
    }
    print("codes:", sorted(codes))
    if ("39012090", "bill_of_lading.pdf") not in codes:
        print("FAIL: B/L HS-No code was not extracted")
        return 1
    if ("39012090", "helper.md") not in codes:
        print("FAIL: markdown table Commodity Code was not extracted")
        return 1
    if ("39012090", "random_numbers.pdf") in codes:
        print("FAIL: unlabeled invoice/MRN-like number was extracted")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
