"""Tests for batch readiness wording and filing-ready boundaries."""

from pathlib import Path

from fasthtml.core import to_xml

from app.i18n import set_lang, t
from app.pages.batch.fasthtml_routes import (
    ItemDetailPanel,
    _build_review_grid_script,
    _display_string_list,
    review_grid_row_payload,
)
from customs_assistant.batch.models import ConfidenceLevel, ItemStatus, ProcessedLineItem
from customs_assistant.batch.review_queue import ReviewQueueIssue, build_review_queue_rows

ROOT_DIR = Path(__file__).resolve().parents[1]


def _ready_item() -> ProcessedLineItem:
    return ProcessedLineItem(
        line_number=1,
        description="Portable computer",
        taric_code="8517130010",
        classification_candidate_confirmed=True,
        classification_confidence=ConfidenceLevel.HIGH,
        status=ItemStatus.SUCCESS,
        invoice_value=100,
        currency="EUR",
    )


def test_ready_means_ready_for_reviewer_verification() -> None:
    """The visible ready state should not imply export or filing readiness."""

    set_lang("en")
    assert t("batch.workflow_ready") == "Ready for reviewer verification"

    row = review_grid_row_payload(0, _ready_item())
    assert row["workflow_label"] == "Ready for reviewer verification"

    html = to_xml(ItemDetailPanel("job-ready", 0, _ready_item()))
    assert "Ready for reviewer verification" in html
    assert "Ready for reviewer verification. Approval is still a separate reviewer action." in html


def test_filing_ready_wording_is_not_used_for_reviewer_ready_state() -> None:
    """Reviewer verification readiness remains separate from strict filing readiness."""

    set_lang("en")
    html = to_xml(ItemDetailPanel("job-ready", 0, _ready_item()))

    assert "Filing-ready" not in html
    assert "ready for filing" not in html.lower()


def _origin_blocked_value_ready_item() -> dict[str, object]:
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


def test_origin_only_requires_input_does_not_surface_missing_valuation() -> None:
    """Origin blockers must not reuse the missing-valuation queue issue."""

    item = _origin_blocked_value_ready_item()

    row = build_review_queue_rows([item])[0]

    assert ReviewQueueIssue.MISSING_ORIGIN_PROOF in row.issue_keys
    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in row.issue_keys

    set_lang("bg")
    html = to_xml(ItemDetailPanel("origin-only", 0, item))

    assert "Липсват данни за стойността" not in html
    assert "25,712.50 EUR" in html
    assert "€ 25,712.50" in html

    row_payload = review_grid_row_payload(0, item)
    assert "Липсват данни за стойността" not in row_payload["review_reason_summary"]
    assert "произход" in row_payload["review_reason_summary"].casefold()


def test_duty_pending_value_ready_item_does_not_surface_missing_valuation() -> None:
    """Duty lookup blockers are separate from missing customs value data."""

    set_lang("bg")
    item = {
        **_origin_blocked_value_ready_item(),
        "requires_proof_review": False,
        "origin_review_required": False,
        "missing_information": ["duty_treatment_review", "duty_rate_override"],
        "duty_rate": None,
        "duty_amount": None,
        "duty_treatment_review_required": True,
        "valuation_cascade_review": {
            "blocking_reasons": [
                "Confirmed duty rate is required before landed cost is final."
            ],
            "review_required": True,
        },
    }

    row = build_review_queue_rows([item])[0]
    row_payload = review_grid_row_payload(0, item)
    html = to_xml(ItemDetailPanel("duty-pending", 0, item))

    assert ReviewQueueIssue.DUTY_RATE_PENDING in row.issue_keys
    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in row.issue_keys
    assert t("batch.issue_duty_rate_pending") in row_payload["review_reason_summary"]
    assert "Липсват данни за стойността" not in row_payload["review_reason_summary"]
    assert "Липсват данни за стойността" not in html


def test_review_reason_detail_labels_hide_internal_keys() -> None:
    """Decision summary details should use action copy, not raw workflow keys."""

    set_lang("en")
    labels = _display_string_list(
        [
            "reviewer_decision_required",
            "classification_evidence_conflict",
            "agreement_selection",
            "duty_treatment_review",
            "decl-line-001:Cascade blocker:1",
            "duty_rate_override",
            "sale_for_export",
        ]
    )

    assert "Reviewer must approve the AI draft" in labels
    assert "Confirm classification: document evidence conflicts" in labels
    assert "Select A.TR customs-union treatment, a preferential agreement, or no preference claim" in labels
    assert "Confirm duty treatment (A.TR, MFN, or preference)" in labels
    assert "Enter or confirm duty rate" in labels
    assert "Confirm sale for export to the EU" in labels
    assert not any("decl-line" in label for label in labels)
    assert not any("_" in label for label in labels)


def test_dap_freight_assumption_is_not_missing_valuation_data() -> None:
    """DAP freight split assumptions are review reasons, not missing value data."""

    set_lang("en")
    item = {
        **_origin_blocked_value_ready_item(),
        "requires_proof_review": False,
        "missing_information": [],
        "incoterm": "DAP",
        "valuation_finality": "requires_review",
        "valuation_review_required_assumptions": [
            "unsplit_freight_to_eu_border",
        ],
    }

    row = build_review_queue_rows([item])[0]
    row_payload = review_grid_row_payload(0, item)

    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in row.issue_keys
    assert ReviewQueueIssue.VALUATION_ASSUMPTION_REVIEW in row.issue_keys
    assert "Freight split not quantified" in row_payload["review_reason_summary"]
    assert "Missing Valuation Data" not in row_payload["review_reason_summary"]


def test_missing_invoice_amount_surfaces_missing_valuation_data() -> None:
    """Missing invoice amount remains a missing valuation data issue."""

    set_lang("bg")
    item = {
        **_origin_blocked_value_ready_item(),
        "requires_proof_review": False,
        "missing_information": ["commercial_invoice_value"],
        "invoice_value": None,
        "customs_value": None,
        "currency": "EUR",
        "valuation_method_used": "Requires More Information",
        "valuation_finality": "requires_input",
    }

    row = build_review_queue_rows([item])[0]
    html = to_xml(ItemDetailPanel("missing-value", 0, item))

    assert ReviewQueueIssue.MISSING_VALUATION_DATA in row.issue_keys
    assert "Липсват данни за стойността" in html


def test_progressive_review_script_uses_valuation_specific_missing_signal() -> None:
    """Live SSE row updates must not classify all requires-input rows as valuation gaps."""

    source = (ROOT_DIR / "app" / "pages" / "batch" / "fasthtml_routes.py").read_text(
        encoding="utf-8"
    )
    valuation_issue_block = source.split("const valuationMethod", 1)[1].split(
        "const hasBlockingIssue",
        1,
    )[0]

    assert "missingCoreValue" in valuation_issue_block
    assert "normalizedMissing.includes('invoice amount')" in valuation_issue_block
    assert "'requires_review'" not in valuation_issue_block
    assert "item.status === 'requires_input'" not in valuation_issue_block
    assert "valuation_assumption_review" in valuation_issue_block


def test_progressive_review_script_refreshes_open_detail_panel_with_active_tab() -> None:
    """Live row updates should refresh the open side panel from latest item state."""

    script = str(_build_review_grid_script("spr-072", [_ready_item()], is_progressive=True))

    assert "function refreshOpenBatchItemDetails(index)" in script
    assert "document.getElementById('active-tab-spr-072-' + index)" in script
    assert (
        "'/batch/item/spr-072/' + index + '/detail?active_tab=' + "
        "encodeURIComponent(activeTab)"
    ) in script
    assert "refreshOpenBatchItemDetails(rowData.idx)" in script


def test_valuation_tab_explains_eur_no_fx_and_adjustment_action() -> None:
    """Valuation cascade cards should explain no-FX and adjustment review actions."""

    set_lang("en")
    item = {
        **_origin_blocked_value_ready_item(),
        "origin_country": "DE",
        "status": "success",
        "valuation_cascade_review": {
            "methods": [
                {
                    "method_code": "A",
                    "method_name": "Transaction Value",
                    "article": "UCC Article 70",
                    "status": "selected",
                }
            ],
            "currency_rate": {
                "status": "not_applicable",
                "note": "No currency conversion needed.",
            },
            "incoterm": {
                "logic": "Named-place coverage is reviewed to confirm freight and insurance reach the EU border.",
            },
            "related_party": {
                "status": "not_applicable",
                "note": "No related-party relationship was identified.",
            },
            "additions": [
                {
                    "label": "Assists, tooling, materials, or design work",
                    "status": "needs_review",
                    "amount": 0,
                    "currency": "EUR",
                }
            ],
        },
    }

    html = to_xml(ItemDetailPanel("valuation-action", 0, item, active_tab="valuation"))

    assert "Invoice currency EUR; conversion rate 1.0." in html
    assert "Use Valuation Overrides below to update value/duty" in html
    assert "Assists, tooling, materials, or design work" in html


def test_origin_tab_surfaces_certificate_and_atr_movement_only_evidence() -> None:
    """Origin tab should show certificate evidence and distinguish A.TR movement evidence."""

    set_lang("en")
    item = {
        **_origin_blocked_value_ready_item(),
        "origin_country": "DE",
        "proof_of_origin": "Certificate of origin",
        "origin_flow_status": "missing_evidence",
        "missing_information": ["agreement_selection"],
        "origin_evidence": [
            "Certificate of origin: European Union (Germany) from certificat_origin.pdf",
            "A.TR evidence is movement/free-circulation evidence, not product-origin proof.",
            (
                "Missing evidence for: Select a preferential agreement, choose A.TR "
                "customs union treatment, or mark no preferential claim."
            ),
        ],
    }

    html = to_xml(ItemDetailPanel("origin-evidence", 0, item, active_tab="origin"))

    assert "DE" in html
    assert "Certificate of origin" in html
    assert "certificat_origin.pdf" in html
    assert "movement/free-circulation evidence, not product-origin proof" in html
    assert "Treatment choice pending" in html
    assert "Missing Evidence" not in html
    assert "Select A.TR customs-union treatment" in html


def test_origin_tab_deduplicates_warning_and_reasoning_copy() -> None:
    """Origin warning text should not repeat as reasoning below the warning."""

    set_lang("bg")
    repeated = (
        "Select a preferential agreement, choose A.TR customs union treatment, "
        "or mark no preferential claim. A generic certificate of origin supports "
        "only country of origin; it does not prove preferential origin by itself."
    )
    item = {
        **_origin_blocked_value_ready_item(),
        "origin_country": "DE",
        "proof_of_origin": "certificate_of_origin",
        "origin_reasoning": repeated,
        "origin_evidence": [repeated],
    }

    html = to_xml(ItemDetailPanel("origin-dedup", 0, item, active_tab="origin"))

    assert html.count("Изберете митнически режим A.TR за митнически съюз") == 1
