"""Reproduce CHAT-Valuation free-text extraction regressions.

Run:
    python tests/reproductions/repro_chat_valuation_free_text_extraction.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from customs_assistant.core.conversation import ConversationHandler  # noqa: E402
from customs_assistant.core.models import ConfidenceLevel, InvoiceAnalysis  # noqa: E402


def main() -> None:
    """Run the reproduction checks."""

    handler = object.__new__(ConversationHandler)
    bg_message = (
        "Сума 10,000 евро. Транспорт - 500 евро, Застраховка - 250 евро, "
        "Incoterm - CIF, Пристанище - Бургас, Дата на фактура - 12/06/2026. "
        "Единици - бройка, Продажба - на едро."
    )
    en_message = (
        "Invoice value EUR 10,000. Freight 500 EUR. Insurance 250 EUR. "
        "Incoterm CIF, destination port Burgas, invoice date 12/06/2026, "
        "unit pieces, wholesale sale."
    )

    base = InvoiceAnalysis(
        base_price=None,
        currency=None,
        invoice_date=None,
        incoterm=None,
        missing_fields=["quantity", "unit", "freight", "insurance", "incoterm_named_place"],
        confidence=ConfidenceLevel.MEDIUM,
    )

    for message in (bg_message, en_message):
        updated, changed = handler._merge_invoice_analysis_correction(base, message)
        assert updated.base_price == 10000.0
        assert updated.currency == "EUR"
        assert updated.detected_additions["transport_to_border"] == 500.0
        assert updated.detected_additions["insurance"] == 250.0
        assert updated.incoterm == "CIF"
        assert updated.incoterm_named_place == "Burgas"
        assert updated.invoice_date == "2026-06-12"
        assert updated.unit in {"бройка", "pcs"}
        assert "invoice_value" in changed
        assert "freight" in changed
        assert "insurance" in changed

    assert handler._parse_quantity_and_unit("Количество на стоките - 10 батерии.") == (10.0, "батерии")
    assert handler._parse_quantity_and_unit("Quantity is 10 batteries.") == (10.0, "batteries")
    assert handler._parse_quantity_and_unit("Unit is pieces.") == (None, "pcs")
    assert handler._parse_incoterm_named_place("Количество на стоките - брой", "CIF") is None
    assert handler._parse_incoterm_named_place("Unit is pieces.", "CIF") is None
    print("PASS: CHAT-Valuation free-text extraction is field-scoped")


if __name__ == "__main__":
    main()
