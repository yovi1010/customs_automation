"""Reproduce SPR-066 mixed-case OCR fragments being accepted as origin."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"

for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path in sys.path:
        sys.path.remove(path)

sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))


def main() -> None:
    """Assert the certificate origin is Germany, not the OCR fragment ``Al``."""

    from customs_assistant.batch.declaration_lines import normalize_declaration_lines
    from customs_assistant.batch.document_intelligence import DocumentInput, DocumentRole, DocumentType
    from customs_assistant.batch.document_intelligence.reconciler.coordinator import DocumentReconciler

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                text="Commercial Invoice\nDescription | Quantity | Value\nHDPE resin | 1000 KG | 100 EUR\n",
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="certificat_origin.pdf",
                text=(
                    "Certificate of Origin\n"
                    "Consignee / Al\u0131c\u0131\n"
                    "Al\n"
                    "Country of Origin: Al\n"
                    "Country of Origin - Pays d'origine - Ursprungsland\n"
                    "European Union (Germany)\n"
                ),
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                page_range=[1],
            ),
        ]
    )
    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={record.filename: record.document_type for record in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    assert result.lines
    assert result.lines[0].origin_country == "DE"


if __name__ == "__main__":
    main()
