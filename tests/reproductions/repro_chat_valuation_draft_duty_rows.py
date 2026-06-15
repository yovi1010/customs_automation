"""Reproduce missing duty rows in the Chat-Valuation draft ledger."""

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import _draft_valuation_rows


def test_bg_draft_valuation_ledger_shows_non_preferential_duty_rows() -> None:
    """A calculated non-preferential duty should be visible in the draft ledger."""

    set_lang("bg")
    rows = _draft_valuation_rows(
        {
            "base_price": 10000,
            "currency": "EUR",
            "invoice_total_payable": 10624,
            "invoice_date": "2026-06-12",
            "incoterm": "CIF",
            "incoterm_named_place": "Varna",
            "quantity": 5,
            "unit": "бройки",
            "detected_additions": {
                "transport_to_border": 500,
                "insurance": 124,
            },
            "is_related_party": False,
        },
        {
            "customs_value": 10624,
            "finality": "requires_review",
            "duty_rate": 2.7,
            "duty_amount": 286.848,
            "landed_cost_confidence": {
                "rate_choice": {
                    "selected_basis": "mfn",
                    "preferential_claimed": False,
                },
            },
        },
    )

    row_map = {label: (value, state) for label, value, state in rows}

    assert "Непреференциална митническа ставка" in row_map
    assert row_map["Непреференциална митническа ставка"] == ("2.70%", "pending")
    assert row_map["Прогнозно мито"] == ("€286.85", "pending")


def test_bg_draft_valuation_ledger_labels_preferential_rate() -> None:
    """Preferential rate choices should use the preferential label."""

    set_lang("bg")
    rows = _draft_valuation_rows(
        {"base_price": 10000, "currency": "EUR"},
        {
            "customs_value": 10000,
            "finality": "requires_review",
            "duty_rate": 0,
            "duty_amount": 0,
            "landed_cost_confidence": {
                "rate_choice": {
                    "selected_basis": "preferential",
                    "preferential_claimed": True,
                },
            },
        },
    )

    row_map = {label: (value, state) for label, value, state in rows}

    assert "Преференциална митническа ставка" in row_map
    assert row_map["Преференциална митническа ставка"] == ("0.00%", "pending")
    assert row_map["Прогнозно мито"] == ("€0.00", "pending")


if __name__ == "__main__":
    test_bg_draft_valuation_ledger_shows_non_preferential_duty_rows()
    test_bg_draft_valuation_ledger_labels_preferential_rate()
