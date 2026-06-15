"""Reproduce Chat-Valuation re-rendering the invoice form for Method A blockers."""

import json
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for path in (ROOT_DIR, SRC_DIR):
    path_text = str(path)
    if path_text not in sys.path:
        sys.path.insert(0, path_text)

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ChatMessage
from customs_assistant.core.conversation import ConversationHandler


def test_sale_for_export_blocker_is_not_an_invoice_form_prompt() -> None:
    """A complete invoice analysis should not show the form for Method A blockers."""

    set_lang("bg")
    handler = ConversationHandler(
        classifier=None,
        ecj_search=None,
        origin_engine=None,
        valuation_orchestrator=None,
        context_extractor=None,
        response_formatter=None,
    )
    prompt = handler._valuation_structural_prompt(
        ValueError(
            "REQUIRES_MORE_INFO: Confirm that the transaction is a sale for export "
            "to the EU before filing Method A."
        ),
        "bg",
    )
    html = to_xml(
        ChatMessage(
            {
                "id": 1,
                "role": "assistant",
                "module": "valuation",
                "content": prompt,
                "data": json.dumps(
                    {
                        "stage": "valuation",
                        "needs_input": True,
                        "input_prompt": prompt,
                        "invoice_analysis": {
                            "base_price": 10000,
                            "currency": "EUR",
                            "invoice_date": "2026-06-12",
                            "incoterm": "CIF",
                            "incoterm_named_place": "Varna",
                            "quantity": 5,
                            "unit": "бройки",
                            "commercial_level": "wholesale",
                            "detected_additions": {
                                "transport_to_border": 500,
                                "insurance": 123,
                            },
                            "missing_fields": [],
                            "confidence": "medium",
                        },
                    }
                ),
            }
        )
    )

    assert "sale for export" not in prompt
    assert "продажба за износ към ЕС" in prompt
    assert "vibe-valuation-rich-form" not in html


if __name__ == "__main__":
    test_sale_for_export_blocker_is_not_an_invoice_form_prompt()
