"""Source-link coverage for the packet review work surface."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewDocument,
    ReviewFact,
    ReviewRow,
    SourceLink,
    render_packet_review_surface,
)


def test_every_displayed_promoted_value_preserves_exact_source_navigation() -> None:
    """Header and line facts expose document/page/span/box attributes."""

    source = SourceLink(
        document_id="document-1",
        page_number=2,
        field_key="invoice.number",
        excerpt="Invoice 42",
        character_span=(10, 20),
        polygon=((0.1, 0.2), (0.3, 0.2), (0.3, 0.4)),
        observation_ids=("obs-1",),
    )
    fact = ReviewFact(
        field_key="invoice.number",
        label="Invoice number",
        value="42",
        sources=(source,),
    )
    html = to_xml(
        render_packet_review_surface(
            PacketReviewSurface(
                packet_id="packet-1",
                revision=3,
                snapshot_id="snapshot-3",
                snapshot_sha256="a" * 64,
                readiness="needs_review",
                documents=(
                    ReviewDocument(
                        document_id="document-1",
                        title="Commercial invoice",
                        role="primary_goods",
                        extraction_state="machine extracted",
                        pages=(2,),
                    ),
                ),
                header_facts=(fact,),
                rows=(ReviewRow(line_id="line-1", values=(fact,)),),
            )
        )
    )
    assert html.count('data-document-id="document-1"') == 2
    assert html.count('data-page-number="2"') == 2
    assert html.count('data-character-span="10:20"') == 2
    assert "((0.1, 0.2), (0.3, 0.2), (0.3, 0.4))" in html
    assert 'href="#source-document-1-page-2"' in html
    assert html.count('data-source-navigation="true"') == 2
    assert html.count('data-source-excerpt="Invoice 42"') == 2
    assert 'data-source-focus-target="source-document-1-page-2"' in html


def test_missing_evidence_is_visibly_distinct() -> None:
    surface = PacketReviewSurface(
        packet_id="packet-1",
        revision=0,
        snapshot_id="snapshot-0",
        snapshot_sha256="b" * 64,
        readiness="blocked",
        blocker_ids=("missing.invoice",),
        header_facts=(
            ReviewFact(
                field_key="invoice.total",
                label="Invoice total",
                value="",
                state="missing",
            ),
        ),
    )
    html = to_xml(render_packet_review_surface(surface))
    assert 'data-evidence-state="missing"' in html
    assert "No source anchor" in html
    assert "No page layout is available" in html
    assert 'disabled="1"' in html or "disabled" in html


def test_calculated_material_value_is_explicitly_badged_for_review() -> None:
    surface = PacketReviewSurface(
        packet_id="packet-1",
        revision=0,
        snapshot_id="snapshot-0",
        snapshot_sha256="c" * 64,
        readiness="needs_review",
        header_facts=(
            ReviewFact(
                field_key="goods.unit_price",
                label="Unit price",
                value="1.25 USD",
                state="ambiguous",
                value_origin="calculated",
            ),
        ),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert "Calculated" in html
    assert 'data-value-origin="calculated"' in html
    assert 'data-evidence-state="ambiguous"' in html
