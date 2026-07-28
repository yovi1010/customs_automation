"""Regression coverage for keeping developer audit data out of reviewer UI."""

from fasthtml.core import to_xml

from app.components.batch_review_surface import PacketReviewSurface, render_packet_review_surface
from app.i18n import set_lang


def test_technical_audit_payload_is_not_rendered_in_production_workspace() -> None:
    set_lang("en")
    surface = PacketReviewSurface(
        packet_id="packet-1",
        revision=4,
        snapshot_id="snapshot-private-id",
        snapshot_sha256="c" * 64,
        readiness="needs_review",
        domain_statuses=("classification: not_checked",),
        conflict_labels=("entity-link:private-hash: candidate",),
        audit_labels=("Revision 3: edit_goods_row · source-row-private",),
    )

    html = to_xml(render_packet_review_surface(surface))

    assert "Technical audit data" not in html
    assert 'data-technical-audit="true"' not in html
    assert "snapshot-private-id" not in html
    assert "entity-link:private-hash" not in html
    assert "source-row-private" not in html
