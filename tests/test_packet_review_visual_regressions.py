"""Focused regressions for the source-grounded packet review presentation."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import (
    PacketReviewSurface,
    ReviewDocument,
    ReviewFact,
    SourceLink,
    render_packet_review_surface,
)
from app.i18n import set_lang
from app.main import hdrs
from app.routes.batch_review_surface import _review_value_text


def _approved_surface() -> PacketReviewSurface:
    source = SourceLink(
        document_id="commercial-invoice",
        page_number=1,
        field_key="invoice.seller",
        excerpt="Synthetic seller address",
    )
    return PacketReviewSurface(
        packet_id="visual-regression-packet",
        revision=6,
        snapshot_id="visual-regression-snapshot",
        snapshot_sha256="b9697d94" + ("a" * 56),
        readiness="ready",
        is_approved=True,
        documents=(
            ReviewDocument(
                document_id="commercial-invoice",
                title="commercial_invoice.pdf",
                role="primary_goods_invoice",
                extraction_state="confirmed",
                pages=(1,),
                page_text=((1, "Synthetic seller address"),),
            ),
        ),
        header_facts=(
            ReviewFact(
                field_key="invoice.seller",
                label="Seller",
                value=(
                    "Synthetic seller name and a deliberately long two-line address "
                    "used to verify compact table truncation."
                ),
                confidence=0.74,
                sources=(source,),
                state="ambiguous",
            ),
            ReviewFact(
                field_key="invoice.number",
                label="Invoice number",
                value="CI-TR-24-127-2",
                confidence=0.86,
                sources=(source,),
                state="confirmed",
            ),
        ),
    )


def test_packet_review_stylesheet_uses_a_fresh_cache_version() -> None:
    """The new workspace CSS must not be masked by a stale browser cache."""

    html = "".join(to_xml(item) for item in hdrs)

    assert '/assets/custom.css?v=3.8' in html


def test_legacy_stringified_date_mapping_renders_only_the_canonical_date() -> None:
    """Persisted legacy mapping strings must not leak backend syntax into the UI."""

    rendered = _review_value_text(
        "{'raw_date': '11 MARCH 2024', 'parsed_date': '2024-03-11', "
        "'status': 'parsed', 'requires_confirmation': False}"
    )

    assert rendered == "2024-03-11"


def test_fact_table_uses_localized_badges_and_explicit_column_structure() -> None:
    """Status, confidence, and column sizing remain visually distinct."""

    set_lang("bg")
    html = to_xml(render_packet_review_surface(_approved_surface()))

    assert "За преглед" in html
    assert "Потвърдено" in html
    assert "ambiguousConfidence" not in html
    assert "confirmedConfidence" not in html
    assert 'class="vibe-packet-facts-col-field"' in html
    assert 'class="vibe-packet-facts-col-value"' in html
    assert 'class="vibe-packet-fact-value"' in html
    assert 'tabindex="0"' in html


def test_approved_footer_has_one_upload_action_and_success_treatment() -> None:
    """The fixed footer exposes one secondary exit and a read-only success state."""

    set_lang("bg")
    html = to_xml(render_packet_review_surface(_approved_surface()))

    assert html.count("Качи документи") == 1
    assert ">Назад към качване<" not in html
    assert "✓ Ревизия 6 е одобрена" in html
    assert 'class="vibe-packet-primary-action approved"' in html
