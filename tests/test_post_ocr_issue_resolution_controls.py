"""Regression coverage for safe issue-source navigation and guided resolution."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewDecision,
    PacketReviewDecisionEvidence,
    PacketReviewSurface,
    ReviewDocument,
    SourceLink,
    render_packet_review_surface,
)
from app.i18n import set_lang


def _surface(*, exact_source: bool) -> PacketReviewSurface:
    source = SourceLink(
        document_id="commercial-invoice",
        page_number=1 if exact_source else None,
        field_key="invoice.consignee",
    )
    return PacketReviewSurface(
        packet_id="packet-1",
        revision=1,
        snapshot_id="snapshot-1",
        snapshot_sha256="b" * 64,
        readiness="needs_review",
        documents=(
            ReviewDocument(
                document_id="commercial-invoice",
                title="commercial_invoice.pdf",
                role="primary_goods_invoice",
                extraction_state="confirmed",
                pages=(1,),
            ),
        ),
        decisions=(
            PacketReviewDecision(
                decision_id="decision-1",
                issue_ids=("missing:consignee",),
                kind="enter_value",
                field_key="invoice.consignee",
                field_label="Consignee",
                title="Confirm or correct: Consignee",
                instruction="Enter the confirmed value.",
                evidence=(
                    PacketReviewDecisionEvidence(
                        option_id="source",
                        document_label="commercial_invoice.pdf",
                        value="",
                        source=source,
                    ),
                ),
                focus_href=source.href,
                supports_manual_correction=True,
            ),
        ),
    )


def test_exact_issue_source_uses_in_workspace_navigation() -> None:
    set_lang("bg")
    html = to_xml(render_packet_review_surface(_surface(exact_source=True)))

    assert "Отвори източника" in html
    assert 'data-source-navigation="true"' in html
    assert 'data-source-focus-target="source-commercial-invoice-page-1"' in html
    assert "Разреши проблема" not in html
    assert "Запази" in html


def test_missing_page_explains_that_no_exact_source_value_was_found() -> None:
    set_lang("bg")
    html = to_xml(render_packet_review_surface(_surface(exact_source=False)))

    assert "Отвори източника" not in html
    assert "Вижте документите в десния панел" not in html
    assert "Не е намерена точна стойност" in html
    assert "Разреши проблема" not in html
