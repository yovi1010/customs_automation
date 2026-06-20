"""Reproduce SPR-071 valuation review labels leaking non-valuation blockers.

Run:
    python tests/reproductions/repro_spr_071_valuation_review_labels.py
"""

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

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel, review_grid_row_payload
from customs_assistant.batch.review_queue import ReviewQueueIssue, build_review_queue_rows

MISSING_VALUE_BG = "Липсват данни за стойността"


def _value_ready_origin_blocked_item() -> dict[str, object]:
    return {
        "line_number": 1,
        "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        "taric_code": "3901209000",
        "classification_candidate_confirmed": True,
        "classification_confidence": "high",
        "origin_country": "DE",
        "origin_flow_status": "requires_more_info",
        "requires_proof_review": True,
        "missing_information": ["origin evidence", "proof_of_origin"],
        "invoice_value": 25712.50,
        "customs_value": 25712.50,
        "currency": "EUR",
        "valuation_method_used": "Method A - Transaction Value",
        "valuation_finality": "final",
        "status": "requires_input",
    }


def _dap_assumption_review_item() -> dict[str, object]:
    return {
        **_value_ready_origin_blocked_item(),
        "line_number": 2,
        "description": "DAP freight split review",
        "requires_proof_review": False,
        "missing_information": [],
        "incoterm": "DAP",
        "valuation_review_required_assumptions": [
            "unsplit_freight_to_eu_border",
        ],
        "valuation_finality": "requires_review",
        "status": "requires_input",
    }


def _missing_invoice_amount_item() -> dict[str, object]:
    return {
        **_value_ready_origin_blocked_item(),
        "line_number": 3,
        "description": "Missing invoice amount",
        "requires_proof_review": False,
        "missing_information": ["commercial_invoice_value"],
        "invoice_value": None,
        "customs_value": None,
        "currency": "EUR",
        "valuation_method_used": "Requires More Information",
        "valuation_finality": "requires_input",
        "status": "requires_input",
    }


def main() -> None:
    """Run the SPR-071 reproduction assertions."""

    origin_blocked = _value_ready_origin_blocked_item()
    origin_row = build_review_queue_rows([origin_blocked])[0]
    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF in origin_row.issue_keys
    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in origin_row.issue_keys

    set_lang("bg")
    origin_html = to_xml(ItemDetailPanel("spr-071", 0, origin_blocked))
    assert MISSING_VALUE_BG not in origin_html
    assert "25,712.50 EUR" in origin_html
    assert "€ 25,712.50" in origin_html

    origin_payload = review_grid_row_payload(0, origin_blocked)
    assert MISSING_VALUE_BG not in origin_payload["review_reason_summary"]
    assert "произход" in origin_payload["review_reason_summary"].casefold()

    dap_item = _dap_assumption_review_item()
    dap_row = build_review_queue_rows([dap_item])[0]
    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in dap_row.issue_keys
    dap_payload = review_grid_row_payload(1, dap_item)
    dap_summary = str(dap_payload["review_reason_summary"]).casefold()
    assert "freight" in dap_summary or "транспорт" in dap_summary
    assert MISSING_VALUE_BG.casefold() not in dap_summary

    missing_amount = _missing_invoice_amount_item()
    missing_row = build_review_queue_rows([missing_amount])[0]
    assert ReviewQueueIssue.MISSING_VALUATION_DATA in missing_row.issue_keys
    missing_html = to_xml(ItemDetailPanel("spr-071", 2, missing_amount))
    assert MISSING_VALUE_BG in missing_html

    print("SPR-071 reproduction passed")


if __name__ == "__main__":
    main()
