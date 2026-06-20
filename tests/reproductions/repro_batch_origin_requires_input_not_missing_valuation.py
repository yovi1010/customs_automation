"""Reproduce origin-only requires-input being mislabeled as missing valuation data.

Run:
    python -m pytest tests/reproductions/repro_batch_origin_requires_input_not_missing_valuation.py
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
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.batch.review_queue import ReviewQueueIssue, build_review_queue_rows


def _origin_blocked_value_ready_item() -> dict[str, object]:
    """Return a SET_1-like item where origin, not valuation, needs input."""

    return {
        "line_number": 1,
        "description": "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        "taric_code": "3901209000",
        "classification_candidate_confirmed": True,
        "classification_confidence": "high",
        "origin_country": "AL",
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


def test_origin_requires_input_does_not_create_missing_valuation_issue() -> None:
    """Origin-only requires-input must not be labeled as missing valuation data."""

    item = _origin_blocked_value_ready_item()

    row = build_review_queue_rows([item])[0]

    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF in row.issue_keys
    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in row.issue_keys


def test_bg_detail_panel_does_not_show_missing_value_for_origin_only_blocker() -> None:
    """The Bulgarian side panel must not show missing valuation when value exists."""

    set_lang("bg")
    html = to_xml(ItemDetailPanel("origin-only", 0, _origin_blocked_value_ready_item()))

    assert "Липсват данни за стойността" not in html
    assert "25,712.50 EUR" in html
    assert "€ 25,712.50" in html
