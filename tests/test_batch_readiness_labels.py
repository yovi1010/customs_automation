"""Tests for batch readiness wording and filing-ready boundaries."""

from fasthtml.core import to_xml

from app.i18n import set_lang, t
from app.pages.batch.fasthtml_routes import ItemDetailPanel, review_grid_row_payload
from customs_assistant.batch.models import ConfidenceLevel, ItemStatus, ProcessedLineItem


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
