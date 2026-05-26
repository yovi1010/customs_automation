# ruff: noqa: E402, I001
"""Reproduce Epic A multilingual and deterministic-triage blockers."""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentTriageClassifier,
    DocumentType,
)


BG_INVOICE = """
Фактура
Номер на фактура: BG-1001
Дата на фактура: 12.05.2026
Продавач: София Експорт ООД
Купувач: Дунав Импорт ЕООД
Описание: Пресни портокали
Количество: 100 кашона
Единична цена: 12.00 EUR
Обща сума: 1200.00 EUR
Тегло: 980 kg
"""


MIXED_INVOICE_WITH_FREIGHT = """
Commercial Invoice
Invoice No: INV-2002
Seller: Export Ltd
Buyer: Import Ltd
Description Quantity Unit Price Total Price
Fresh oranges 100 12.00 1200.00 EUR
Freight charge 80.00 EUR
Gross Weight: 980 kg
"""


async def main() -> None:
    """Run deterministic checks that should pass after the Epic A fixes."""

    reconciler = DocumentReconciler()
    bg_bundle = reconciler.reconcile_text(BG_INVOICE, filename="bg_invoice.pdf")
    assert bg_bundle.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert bg_bundle.declaration_facts.parties.seller is not None
    assert bg_bundle.declaration_facts.parties.buyer is not None
    assert bg_bundle.declaration_facts.invoice.total_amount is not None
    assert bg_bundle.goods_candidates[0].description == "Пресни портокали"

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    decision = await classifier.classify_document(
        MIXED_INVOICE_WITH_FREIGHT,
        filename="mixed_invoice.pdf",
    )
    assert decision.document_type == DocumentType.COMMERCIAL_INVOICE
    assert decision.source == "deterministic"

    alias_decision = await classifier.classify_document(
        "This unrelated note mentions bombay routing and CMRO references.",
        filename="noise.txt",
    )
    assert alias_decision.document_type == DocumentType.UNKNOWN


if __name__ == "__main__":
    asyncio.run(main())
