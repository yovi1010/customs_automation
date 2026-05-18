"""Focused tests for batch regulatory review capture UI."""

from fasthtml.core import to_xml

from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.batch.models import ProcessedLineItem


def test_item_detail_panel_renders_conditional_regulatory_review_fields() -> None:
    """Batch detail panel shows review fields only when measures require them."""
    item = ProcessedLineItem(
        line_number=1,
        description="Steel bar",
        taric_code="7213911000",
        regulatory_warnings=[
            "Anti-dumping duty (measure type 552) manufacturer-specific review required additional TARIC code review required",
        ],
        regulatory_citations=["Anti-dumping duty | OJ L 2023/1234"],
        manual_signoff_required=True,
        missing_information=["manufacturer", "additional TARIC code", "manual signoff"],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "required before approval" in html
    assert "name=\"regulatory_manufacturer\"" in html
    assert "name=\"regulatory_additional_taric_code\"" in html
    assert "name=\"regulatory_manual_signoff\"" in html
    assert "/batch/item/job-1/0/regulatory-review" in html
