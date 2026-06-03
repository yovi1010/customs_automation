"""Focused tests for valuation regulatory warning rendering."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ValuationState


def test_valuation_state_renders_regulatory_warning_summary_and_sources() -> None:
    """ValuationState surfaces TARIC regulatory warnings with a source link."""
    try:
        set_lang("en")
        html = to_xml(
            ValuationState(
                {
                    "classification": {"taric_code": "7213911000"},
                    "valuation": {
                        "valuation_method": "Transaction Value (Article 70)",
                        "customs_value": 1000.0,
                        "duty_rate": 5.0,
                        "duty_amount": 50.0,
                        "breakdown": {"steps": []},
                        "regulatory_warnings": [
                            {
                                "measure_type_id": 552,
                                "label": "Anti-dumping duty",
                                "regulation_oj_ref": "OJ L 2023/1234",
                                "manufacturer_required": True,
                            }
                        ],
                    },
                }
            )
        )
    finally:
        set_lang("bg")
    html = html.lower()

    assert "regulatory measures flagged" in html
    assert "anti-dumping duty" in html
    assert "oj reference: oj l 2023/1234" in html
    assert "manufacturer-specific review is required" in html
    assert "measures.jsp?taric=7213911000" in html
    assert "valuation sources" in html
    assert "ucc valuation method" in html
    assert "taric duty and measures" in html
