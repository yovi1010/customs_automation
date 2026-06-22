"""Reproduce side-sheet polish tickets 2-5 before fixing them."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel, ProgressiveReviewTable
from customs_assistant.batch.models import BatchJob, ItemStatus, JobStatus, ProcessedLineItem
from customs_assistant.core.models import ConfidenceLevel


def _origin_review_json() -> str:
    """Return representative origin review JSON currently shown as raw text."""

    return json.dumps(
        {
            "qualifies": True,
            "agreement": "EU-Chile Association Agreement",
            "explanation": "The wine qualifies when the originating proof is retained.",
            "rule_applied": "Wholly obtained or sufficiently transformed",
            "required_evidence": ["Statement on origin", "Commercial invoice"],
            "next_steps": "Attach proof before final declaration.",
        }
    )


def _detail_item() -> dict[str, object]:
    """Return a detail item covering origin, summary, and valuation states."""

    return {
        "line_number": 1,
        "description": "Bottled red wine",
        "taric_code": "2204217800",
        "classification_confidence": "medium",
        "classification_candidate_confirmed": True,
        "clarification": _origin_review_json(),
        "invoice_value": 2.1,
        "currency": "EUR",
        "duty_rate": 0.0,
        "duty_amount": 0.0,
        "origin_country": "",
        "origin_status": "likely_qualifies",
        "origin_preference": "Preferential",
        "origin_confidence": "medium",
        "status": "success",
        "approved": False,
        "valuation_cascade_review": {
            "methods": [
                {
                    "method_code": "A",
                    "method_name": "Transaction Value",
                    "article": "UCC Article 70",
                    "status": "selected",
                    "required_data": [
                        {
                            "label": "Commercial invoice value",
                            "status": "present",
                        }
                    ],
                },
                {
                    "method_code": "B",
                    "method_name": "Identical Goods",
                    "article": "UCC Article 74(2)(a)",
                    "status": "skipped",
                    "fallback_reason": "Method A selected.",
                },
                {
                    "method_code": "C",
                    "method_name": "Similar Goods",
                    "article": "UCC Article 74(2)(b)",
                    "status": "not_applicable",
                },
            ],
            "currency_rate": {"status": "present", "note": "EUR base currency"},
            "incoterm": {"logic": "No adjustment needed."},
            "related_party": {"status": "present", "note": "No relationship surfaced."},
        },
    }


def test_ticket_2_origin_json_renders_as_structured_card() -> None:
    """Raw origin JSON should become readable copy without embedded actions."""

    set_lang("en")
    html = to_xml(ItemDetailPanel("side-sheet", 0, _detail_item()))

    assert "{\"qualifies\"" not in html
    assert "EU-Chile Association Agreement" in html
    assert "The wine qualifies when the originating proof is retained." in html
    assert "Rule Applied:" in html
    assert "Wholly obtained or sufficiently transformed" in html
    assert "Required Evidence:" in html
    assert "Statement on origin, Commercial invoice" in html
    assert "Next Steps:" in html
    assert "Attach proof before final declaration." in html
    assert "vibe-origin-review-card" in html
    assert "vibe-origin-review-actions" not in html
    assert "vibe-detail-review-actions" not in html
    assert "vibe-save-override-btn" in html
    assert "vibe-batch-action-approve" in html
    assert html.index("vibe-batch-detail-action-footer") > html.index("vibe-origin-review-card")


def test_ticket_3_decision_summary_uses_aligned_grid_typography() -> None:
    """Decision Summary should use the strict two-column detail grid."""

    set_lang("en")
    html = to_xml(ItemDetailPanel("side-sheet", 0, _detail_item()))
    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")

    assert "vibe-detail-summary-grid" in html
    assert "vibe-detail-summary-row" not in html
    assert ">—<" in html
    assert "2.10 EUR" in html
    assert ".vibe-detail-summary-grid" in css
    assert "grid-template-columns: 140px minmax(0, 1fr)" in css
    assert ".vibe-detail-summary-label" in css
    assert "text-align: left !important;" in css
    assert ".vibe-detail-summary-value" in css
    assert "color: #0F172A !important;" in css
    assert "font-family: \"JetBrains Mono\"" in css

    missing_value_item = _detail_item()
    missing_value_item["invoice_value"] = None
    missing_html = to_xml(ItemDetailPanel("side-sheet", 0, missing_value_item))

    assert "€ None" not in missing_html
    assert "€ null" not in missing_html
    assert "vibe-detail-summary-value font-monospace\">—</span>" in missing_html


def test_ticket_4_ucc_cascade_renders_inactive_states_as_muted_text() -> None:
    """Skipped and not-applicable UCC states should not use grey pill badges."""

    set_lang("en")
    html = to_xml(ItemDetailPanel("side-sheet", 0, _detail_item()))
    method_b = html.split("Method B - Identical Goods", 1)[1].split(
        "Method C - Similar Goods", 1
    )[0]
    method_c = html.split("Method C - Similar Goods", 1)[1].split(
        "Currency rate", 1
    )[0]

    assert "Selected" in html
    assert "Present" in html
    assert "— Skipped" in method_b
    assert "— Not Applicable" in method_c
    assert "#F1F5F9" not in method_b
    assert "#F1F5F9" not in method_c
    assert "vibe-review-status-muted" in method_b
    assert "vibe-review-status-muted" in method_c


def test_ticket_5_flush_accordions_and_primary_action_follow_design_tokens() -> None:
    """Side-sheet accordions and the approval action should follow DESIGN.md."""

    css = (ROOT_DIR / "app" / "assets" / "custom.css").read_text(encoding="utf-8")
    html = to_xml(ItemDetailPanel("side-sheet", 0, _detail_item(), active_tab="valuation"))

    assert ".vibe-batch-detail-panel .ca-accordion-header" in css
    assert "background: #FFFFFF !important;" in css
    assert "border-bottom: 1px solid #E2E8F0 !important;" in css
    assert ".vibe-batch-action-approve:disabled" in css
    assert "background: #2563EB !important;" in css
    assert "color: #FFFFFF !important;" in css
    button_start = html.rfind("<button", 0, html.index('id="approve-item-side-sheet-0"'))
    approve_button = html[button_start : html.index("</button>", button_start)]
    assert 'type="button"' in approve_button
    assert 'hx-post="/batch/item/side-sheet/0/approve"' in approve_button
    assert 'hx-target="#detail-panel-container"' in approve_button
    assert 'hx-swap="outerHTML"' in approve_button
    assert 'hx-include="#active-tab-side-sheet-0"' in approve_button


def test_batch_review_header_removes_summary_status_chips() -> None:
    """The completed results header should not show Blocked/Need Review/Ready chips."""

    set_lang("en")
    job = BatchJob(
        job_id="summary-chip-removal",
        status=JobStatus.COMPLETE,
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Laptop",
                taric_code="8471300000",
                status=ItemStatus.SUCCESS,
                classification_confidence=ConfidenceLevel.HIGH,
            )
        ],
    )
    html = to_xml(ProgressiveReviewTable(job.job_id, job))

    assert "summary-badge" not in html
    assert "Summary:" not in html
    assert "Blocked 0" not in html
    assert "Need Review 0" not in html
    assert "Ready 1" not in html
