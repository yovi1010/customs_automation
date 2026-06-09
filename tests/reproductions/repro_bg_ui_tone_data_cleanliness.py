"""Reproduce Bulgarian UI tone and structured-data cleanliness regressions.

Run with:
    python tests/reproductions/repro_bg_ui_tone_data_cleanliness.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.i18n import set_lang  # noqa: E402
from app.pages.chat.fasthtml_routes import (  # noqa: E402
    OriginState,
    ValuationState,
    _draft_valuation_rows,
    _humanize_valuation_panel_item,
)
from customs_assistant.core.localization import prompt_response_instruction  # noqa: E402
from customs_assistant.valuation.prompts import MISSING_DATA_EXTRACTION_PROMPT  # noqa: E402


def reproduce_prompt_guardrails() -> None:
    """Bulgarian prompt instructions should forbid English and internal logs."""

    language_instruction = prompt_response_instruction("bg")
    combined_prompt = f"{language_instruction}\n{MISSING_DATA_EXTRACTION_PROMPT}"

    assert "Never respond in English" in language_instruction
    assert "Do NOT expose internal technical routing" in language_instruction
    assert "No Conversational Data" in combined_prompt
    assert '"incoterm": "CIF - Какви данни липсват?"' in combined_prompt


def reproduce_dirty_incoterm_field() -> None:
    """Conversational text must not be appended to the Incoterm field."""

    set_lang("bg")
    rows = _draft_valuation_rows(
        {
            "base_price": 9100,
            "currency": "CAD",
            "invoice_date": "2019-06-11",
            "incoterm": "CIF",
            "incoterm_named_place": "Какви данни липсват?",
        },
        {},
    )
    rendered = "\n".join(value for _, value, _ in rows)

    assert "CIF - Какви данни липсват?" not in rendered
    assert "CIF" in rendered


def reproduce_bg_panel_copy() -> None:
    """Right-panel degraded states should render Bulgarian broker-facing copy."""

    set_lang("bg")
    origin_html = to_xml(
        OriginState(
            {
                "origin": {
                    "status": "requires_more_info",
                    "missing_information": ["bill of materials with component origin and value breakdown"],
                    "warnings": [
                        "Preference claim is unsupported without the missing origin evidence.; "
                        "Use MFN/non-preferential treatment for valuation unless evidence is later supplied."
                    ],
                }
            },
            include_header=False,
        )
    )

    assert "Missing information" not in origin_html
    assert "Origin diagnostics" not in origin_html
    assert "Preference claim is unsupported" not in origin_html
    assert "Липсваща информация" in origin_html

    valuation_html = to_xml(
        ValuationState(
            {
                "valuation": {
                    "transaction_value": 6086.14,
                    "currency": "EUR",
                    "customs_value": 6086.14,
                    "valuation_method": "Method A - Transaction Value",
                    "finality": "requires_input",
                    "missing_information": ["duty_rate"],
                    "calculation_blockers": [
                        "TARIC duty lookup returned no result. Cannot produce a compliant landed cost without a confirmed duty rate."
                    ],
                }
            },
            include_header=False,
        )
    )

    assert "TARIC duty lookup returned no result" not in valuation_html
    assert _humanize_valuation_panel_item("duty_rate") == "митническа ставка"


def main() -> None:
    reproduce_prompt_guardrails()
    reproduce_dirty_incoterm_field()
    reproduce_bg_panel_copy()


if __name__ == "__main__":
    main()
