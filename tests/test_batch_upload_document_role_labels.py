"""Tests for upload queue document role/type badge semantics."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import FileQueueItem


def test_primary_invoice_unknown_type_does_not_render_other_evidence() -> None:
    """The first upload badge is document role; unknown type is explicit."""

    set_lang("en")
    html = to_xml(
        FileQueueItem(
            {
                "id": 1,
                "filename": "invoice.pdf",
                "is_primary": True,
                "source_type": None,
                "size_bytes": 1024,
            }
        )
    )

    assert "Primary Invoice" in html
    assert "Type not detected" in html
    assert "Other Evidence" not in html


def test_supporting_document_known_type_renders_type_badge() -> None:
    """Known supporting document types should render as document type, not role."""

    set_lang("en")
    html = to_xml(
        FileQueueItem(
            {
                "id": 2,
                "filename": "transport.pdf",
                "is_primary": False,
                "source_type": "transport_document",
                "size_bytes": 2048,
            }
        )
    )

    assert "Supporting Doc" in html
    assert "Transport Document" in html
    assert "Other Evidence" not in html
