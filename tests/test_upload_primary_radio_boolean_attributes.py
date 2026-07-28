"""Browser-semantics coverage for primary invoice radio attributes."""

import re

from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import FileQueueItem
def _radio_markup(*, file_id: int, primary: bool) -> str:
    return to_xml(
        FileQueueItem(
            {
                "id": file_id,
                "filename": f"invoice-{file_id}.pdf",
                "is_primary": primary,
                "size_bytes": 2048,
                "source_type": "invoice" if primary else "other",
            }
        )
    )


def test_only_primary_radio_renders_html_checked_attribute() -> None:
    """An unselected radio must omit checked; checked=0 is truthy in browsers."""

    set_lang("bg")
    supporting = _radio_markup(file_id=31, primary=False)
    primary = _radio_markup(file_id=32, primary=True)
    supporting_input = re.search(
        r'<input[^>]*name="primary_invoice_selection"[^>]*>', supporting
    )
    primary_input = re.search(
        r'<input[^>]*name="primary_invoice_selection"[^>]*>', primary
    )

    assert supporting_input is not None
    assert primary_input is not None
    assert " checked=" not in supporting_input.group(0)
    assert re.search(r"\schecked(?:\s|=)", primary_input.group(0)) is not None
