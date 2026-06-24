"""Reproduce split-line commercial invoice goods extraction failure."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType


SPLIT_FORM_INVOICE_OCR = """
COMMERCIAL INVOICE
8) No & Date
PAT2024000000118 09.02.2024
13) Description of Goods
14) Quantity/unit
15) Unit-price
16) Amount
DELIVERY TERMS: DAP SOFIA,BULGARIA,INCOTERMS 2020
PE - HDPE PIPE - HOSTALEN CRP100 BLACK
23,375 MT
EUR 1.100,00 /MT
EUR 25.712,50
TOTAL
23,375 MT
EUR 1.100,00 /MT
EUR 25.712,50
"""


def main() -> None:
    """Assert that split form-line OCR yields the invoice goods row."""

    bundle = DocumentReconciler().reconcile_text(
        SPLIT_FORM_INVOICE_OCR,
        filename="commercial_invoice.pdf",
        source_type="reproduction",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    candidates = [
        candidate
        for candidate in bundle.goods_candidates
        if "HOSTALEN CRP100 BLACK" in candidate.description
    ]
    assert candidates, "Expected HOSTALEN goods candidate from split-line invoice OCR."
    candidate = candidates[0]
    assert candidate.description == "PE - HDPE PIPE - HOSTALEN CRP100 BLACK"
    assert candidate.quantity == 23.375
    assert candidate.unit == "MT"
    assert candidate.value == 25712.5
    assert candidate.currency == "EUR"


if __name__ == "__main__":
    main()
