"""Regression coverage for the user-facing invoice-line review workspace."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewCandidateRow,
    ReviewFact,
    ReviewRow,
    render_packet_review_surface,
)
from app.i18n import set_lang


def test_goods_tab_hides_machine_candidates_and_exposes_one_row_editor() -> None:
    """Reviewers see final invoice lines, never candidate implementation details."""

    set_lang("en")
    fact = ReviewFact(
        field_key="goods.description",
        label="Description",
        value="PVC INOVYN 267RC",
        state="ambiguous",
    )
    surface = PacketReviewSurface(
        packet_id="packet-1",
        revision=2,
        snapshot_id="snapshot-2",
        snapshot_sha256="a" * 64,
        readiness="needs_review",
        candidate_rows=(
            ReviewCandidateRow(
                candidate_id="candidate-1",
                source_row_id="source-row-secret-id",
                source_kind="html_ocr_table",
                strategy_name="layout_table_strategy",
                confidence=0.86,
                disposition="candidate",
                values=(fact,),
            ),
        ),
        rows=(ReviewRow(line_id="goods-001", values=(fact,), warning="Check invoice total."),),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert "Candidate invoice rows" not in html
    assert "source-row-secret-id" not in html
    assert "Promote reviewed row" not in html
    assert "Reject candidate" not in html
    assert "Invoice lines" in html
    assert 'data-review-row="goods-001"' in html
    assert 'class="vibe-packet-row-edit-panel"' in html
    for field in ("description", "quantity", "unit", "unit_price", "line_value"):
        assert f'name="{field}"' in html
