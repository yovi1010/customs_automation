"""Acceptance coverage for the post-OCR review workspace redesign."""

import re

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewApprovalBlocker,
    ReviewDocument,
    ReviewFact,
    SourceLink,
    render_packet_review_surface,
)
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


def test_review_surface_is_split_into_independently_scrolling_workspace_and_viewer() -> None:
    """The review surface uses the ticketed 60/40 master-detail structure."""

    set_lang("en")
    html = to_xml(render_packet_review_surface(_surface()))

    assert 'class="vibe-packet-workspace"' in html
    assert 'data-review-workspace-left="true"' in html
    assert 'data-review-workspace-right="true"' in html
    assert "vibe-packet-workspace-main" in html
    assert "vibe-packet-source-panel" in html
    assert "commercial_invoice.pdf · Page 1 of 2" in html
    assert "document.body.classList.add('packet-review-open')" in html


def test_promoted_facts_render_as_one_compact_source_linked_table() -> None:
    """Promoted values are rows, not stacked cards with repeated correction buttons."""

    set_lang("en")
    html = to_xml(render_packet_review_surface(_surface()))

    facts = html.split('data-review-panel="facts"', 1)[1].split(
        'data-review-panel="lines"', 1
    )[0]
    assert 'class="vibe-packet-facts-table"' in facts
    for heading in ("Field", "Value", "Status", "Source", "Action"):
        assert f">{heading}<" in facts
    assert 'data-fact-row="invoice.total_amount"' in facts
    assert 'data-source-navigation="true"' in facts
    assert "Confidence 86%" in facts
    assert "Correct value" not in facts


def test_debug_metadata_is_confined_to_a_collapsed_audit_drawer() -> None:
    """Raw readiness, links, IDs, and hashes do not compete with reviewer tasks."""

    set_lang("en")
    html = to_xml(render_packet_review_surface(_surface()))
    primary = html.split('data-technical-audit="true"', 1)[0]
    audit = html.split('data-technical-audit="true"', 1)[1]

    assert "Domain readiness" not in primary
    assert "entity-link:f94f1c3037991c5b555f6828" not in primary
    assert "xsd: not_checked" not in primary
    assert "Technical audit data" in audit
    assert "entity-link:f94f1c3037991c5b555f6828" in audit
    assert "xsd: not_checked" in audit


def test_review_surface_keeps_approval_visible_in_a_fixed_action_bar() -> None:
    """The main handoff remains visible and explains why it is disabled."""

    set_lang("en")
    html = to_xml(render_packet_review_surface(_surface()))

    assert 'class="vibe-packet-action-bar"' in html
    assert "Back to upload" in html
    assert "Approve &amp; send to declaration" in html
    assert 'aria-disabled="true"' in html
    assert "Resolve 1 blocking issue before approval." in html
    assert "Version 3f86feca" in html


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
