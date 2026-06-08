"""Focused tests for chat classification citation and exposure rendering."""

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState


def test_classification_state_renders_sources_and_regulatory_exposures() -> None:
    """ClassificationState flags ADD/CVD, quota, and restriction/licence exposure."""
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "7213911000",
                        "taric_code_formatted": "7213.91.10.00",
                        "description": "Concrete reinforcing bars.",
                        "confidence": "high",
                        "reasoning": "Heading 7213 covers hot-rolled bars and rods.",
                        "legal_notes_used": ["Chapter 72 Note 1(m)"],
                        "regulatory_warnings": [
                            {
                                "measure_type_id": 552,
                                "label": "Anti-dumping duty",
                                "regulation_oj_ref": "OJ L 2023/1234",
                                "manufacturer_required": True,
                            },
                            {
                                "measure_type_id": 122,
                                "label": "Tariff-rate quota",
                            },
                            {
                                "measure_type_id": 410,
                                "label": "Import licence restriction",
                            },
                        ],
                    },
                    "ecj_rulings": [
                        {
                            "case_number": "C-123/20",
                            "title": "Classification reference",
                            "summary": "Relevant classification principle.",
                            "relevance": "heading match 7213; product overlap: concrete",
                            "relevance_reason": "heading match 7213; product overlap: concrete",
                            "taric_codes_discussed": ["7213"],
                            "detected_headings": ["7213"],
                            "heading_match": True,
                            "classification_issue_match": True,
                            "product_overlap_score": 0.5,
                            "relevance_score": 0.9,
                            "official_source_verified": True,
                        }
                    ],
                }
            )
        )
    finally:
        set_lang("bg")
    html = html.lower()

    assert "regulatory measures flagged" in html
    assert "add/cvd exposure" in html
    assert "quota exposure" in html
    assert "restriction/licence exposure" in html
    assert "manufacturer-specific review is required" in html
    assert "sources &amp; checks" in html
    assert "taric measures and nomenclature" in html
    assert "chapter 72 note 1(m)" in html
    assert "ecj classification precedent" in html
    assert "measures.jsp?taric=7213911000" in html
