"""Focused tests for classification regulatory warning rendering."""

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import ClassificationState


def test_classification_state_renders_regulatory_warning_summary() -> None:
    """Classification results surface ADD/CVD, source, and review requirements."""
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "7213911000",
                    "taric_code_formatted": "7213.91.10.00",
                    "description": "Bars and rods, hot-rolled",
                    "confidence": "high",
                    "reasoning": "Classified under heading 7213.",
                    "decision_id": "classification-test",
                    "regulatory_warnings": [
                        {
                            "measure_type_id": 552,
                            "label": "Anti-dumping duty",
                            "regulation_oj_ref": "OJ L 2023/1234",
                            "manufacturer_required": True,
                            "risk_category": "add_cvd",
                            "additional_code_required": True,
                            "manual_signoff_required": True,
                        }
                    ],
                }
            }
        )
    ).lower()

    assert "regulatory measures flagged" in html
    assert "anti-dumping duty" in html
    assert "oj reference: oj l 2023/1234" in html
    assert "manufacturer-specific review is required" in html
    assert "additional taric/manufacturer code must be verified" in html
    assert "measures.jsp?taric=7213911000" in html
