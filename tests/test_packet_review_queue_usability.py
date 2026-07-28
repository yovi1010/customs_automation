"""Regression tests for clear and actionable packet-review queue cards."""

from __future__ import annotations

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang, t
from app.pages.batch.fasthtml_routes import PacketReviewQueuePanel
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    PacketReviewIssueSection,
)
from customs_assistant.batch.document_intelligence.review_queue import (
    ReviewQueue,
    ReviewQueueItem,
    ReviewQueueSourceReference,
)
from customs_assistant.batch.models import BatchJob


@pytest.fixture(autouse=True)
def _reset_locale() -> None:
    """Render each usability assertion in Bulgarian and reset shared locale state."""

    set_lang("bg")
    yield
    set_lang("en")


def test_primary_invoice_correction_card_hides_audit_codes_and_opens_full_review() -> None:
    """A primary-invoice blocker must explain the correction instead of exposing audit tags."""

    item = ReviewQueueItem(
        issue_id="invalid_primary_selection:certificate-of-origin",
        source_type="validation",
        severity="blocking",
        section=PacketReviewIssueSection.PRIMARY_INVOICE,
        title="Invalid primary selection",
        message="The selected upload is not an eligible seller-to-buyer goods commercial invoice.",
        affected_documents=["certificate_of_origin.pdf"],
        field_keys=["document.primary_goods_document"],
        evidence_snippets=[
            "explicit_primary_selection",
            "non_commercial_invoice_type",
            "tentative_primary",
            "non_primary_title",
        ],
        source_references=[
            ReviewQueueSourceReference(
                document="certificate_of_origin.pdf",
                page_range=[1],
                field_key="document.primary_goods_document",
            )
        ],
    )
    job = BatchJob(
        job_id="primary-selection-usability",
        document_bundle=DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="certificate_of_origin.pdf",
                    source_file_id=72,
                    document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                    role=DocumentRole.SUPPORTING_ORIGIN,
                )
            ]
        ),
        packet_review_queue=ReviewQueue(items=[item], blocking_count=1),
    )

    html = to_xml(PacketReviewQueuePanel(job))

    assert t("batch.packet_queue_primary_invoice_title") in html
    assert t("batch.packet_queue_primary_invoice_body") in html
    assert "explicit_primary_selection" not in html
    assert "non_commercial_invoice_type" not in html
    assert 'href="/batch/ocr/review/72"' not in html
    assert 'hx-get="/batch/packet-review/document/72?page=1"' in html
    assert 'name="action" value="resolve_issue"' not in html


def test_detail_review_card_explains_how_to_confirm_or_correct_the_field() -> None:
    """A no-choice card must state the reviewer decision instead of using an opaque title."""

    item = ReviewQueueItem(
        issue_id="missing_fact:invoice.invoice_number",
        source_type="validation",
        severity="review_required",
        section=PacketReviewIssueSection.INVOICE_FACTS,
        title="Invoice number review",
        message="Invoice number needs reviewer confirmation.",
        field_keys=["invoice.invoice_number"],
        source_references=[
            ReviewQueueSourceReference(
                document="commercial_invoice.pdf",
                page_range=[1],
                field_key="invoice.invoice_number",
            )
        ],
    )
    job = BatchJob(
        job_id="detail-review-usability",
        packet_review_queue=ReviewQueue(items=[item], review_required_count=1),
    )

    html = to_xml(PacketReviewQueuePanel(job))

    assert t("batch.packet_queue_detail_title").format(
        field=t("batch.review_issue_invoice_number_field")
    ) in html
    assert t("batch.packet_queue_detail_body") in html
