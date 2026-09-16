"""Acceptance coverage for the post-OCR review workspace redesign."""

import re

from fasthtml.core import to_xml

from app.components.batch_review_surface import PacketReviewSurface, ReviewApprovalBlocker, ReviewDocument, ReviewFact, SourceLink
from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import BatchOriginControls
from app.routes.batch_review_surface import _review_value_text


def _surface() -> PacketReviewSurface:
    source = SourceLink(
        document_id="commercial-invoice",
        page_number=1,
        field_key="invoice.total_amount",
        excerpt="20,250.00 EUR",
    )
    return PacketReviewSurface(
        packet_id="packet-3f86feca-long-technical-id",
        revision=5,
        snapshot_id="snapshot-5-technical-id",
        snapshot_sha256="3f86feca" + ("a" * 56),
        readiness="needs_review",
        blocker_ids=("missing_fact:invoice.total_amount",),
        review_issue_ids=("value_disagreement:invoice.total_amount",),
        domain_statuses=("xsd: not_checked", "classification: not_checked"),
        conflict_labels=("Link entity-link:f94f1c3037991c5b555f6828: candidate",),
        audit_labels=("Revision 4: correct_fact · invoice.total_amount",),
        documents=(
            ReviewDocument(
                document_id="commercial-invoice",
                title="commercial_invoice.pdf",
                role="primary_goods_invoice",
                extraction_state="confirmed",
                pages=(1, 2),
                page_text=((1, "Invoice total 20,250.00 EUR"),),
            ),
        ),
        header_facts=(
            ReviewFact(
                field_key="invoice.total_amount",
                label="Invoice total",
                value="20,250.00 EUR",
                confidence=0.86,
                sources=(source,),
                state="ambiguous",
            ),
        ),
        approval_blockers=(
            ReviewApprovalBlocker(
                issue_id="missing_fact:invoice.total_amount",
                severity="blocking",
                message="Invoice total requires review.",
                suggested_action="Confirm the value against the invoice.",
                field_key="invoice.total_amount",
                focus_href=source.href,
            ),
        ),
    )


def test_upload_regulatory_context_is_a_stable_three_column_state_machine() -> None:
    """All nine controls stay mounted while the four inferred fields change state."""

    set_lang("en")
    html = to_xml(BatchOriginControls())

    assert 'id="batch-regulatory-context-fields"' in html
    assert len(
        re.findall(r'<input type="text"[^>]+data-origin-mode-field="true"', html)
    ) == 4
    assert "field.readOnly=auto" in html
    assert "field.value=" in html
    assert "field.dataset.manualValue" in html
    assert "✨ Auto-detect" in html


def test_structured_extraction_values_are_formatted_without_raw_dictionary_dumps() -> None:
    """Parsed date models should display their canonical date, not Python syntax."""

    rendered = _review_value_text(
        {
            "raw_date": "11 MARCH 2024",
            "parsed_date": "2024-03-11",
            "status": "parsed",
            "requires_confirmation": False,
        }
    )

    assert rendered == "2024-03-11"
    assert "{" not in rendered
