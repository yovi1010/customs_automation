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


def test_item_detail_panel_renders_origin_diagnostics() -> None:
    """Batch detail panel exposes origin corpus and vector diagnostics."""
    item = ProcessedLineItem(
        line_number=1,
        description="Cotton shirt",
        taric_code="6205200000",
        origin_flow_status="review_required",
        origin_reasoning="More BOM evidence is needed.",
        missing_information=["bom_provided"],
        origin_evidence=[
            "Origin corpus status: partial (EU-UK TCA; corpus fixture-v1; missing core_rules).",
            "Origin diagnostic: Origin vector retrieval disabled for this corpus; exact rules and FTS treaty text were used.",
        ],
        origin_citations=["Origin treaty | Annex ORIG-2"],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "origin evidence &amp; diagnostics" in html
    assert "origin corpus status: partial" in html
    assert "origin vector retrieval disabled" in html
    assert "origin treaty | annex orig-2" in html


def test_item_detail_panel_renders_annex_22_01_origin_warning() -> None:
    """Batch detail panel elevates Annex 22-01 list-rule warnings."""
    item = ProcessedLineItem(
        line_number=1,
        description="Cotton trousers",
        taric_code="6203420000",
        origin_flow_status="no_agreement",
        origin_review_required=True,
        missing_information=["annex_22_01_list_rule"],
        origin_evidence=[
            "Annex 22-01 list rules apply to HS/CN chapter 62.",
            "Origin diagnostic: Annex 22-01 list-rule review is required before finalising non-preferential origin.",
        ],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "annex 22-01 list-rule review required" in html
    assert "annex 22-01 list rules apply" in html


def test_item_detail_panel_renders_annex_22_02_certificate_warning() -> None:
    """Batch detail panel elevates Annex 22-02 certificate warnings."""
    item = ProcessedLineItem(
        line_number=1,
        description="Plastic toy figure",
        taric_code="9503000000",
        origin_flow_status="no_agreement",
        origin_evidence=[
            "Origin diagnostic: Non-preferential origin may require a certificate of origin using the Annex 22-02 model.",
        ],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "annex 22-02 certificate may be required" in html
    assert "certificate of origin" in html
