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
    assert "sources &amp; decisions" in html
    assert "used 2 official taric documents and 1 court precedent." in html
    assert "view full legal sources" in html
    assert "ecj classification precedent" in html
    assert "measures.jsp?taric=7213911000" in html


def test_classification_sources_label_pre_classification_as_candidate_search() -> None:
    """Pre-classification sources should read as candidate-search metadata."""
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "9608200000",
                        "taric_code_formatted": "9608.20.00.00",
                        "description": "Felt-tipped and other porous-tipped pens and markers",
                        "confidence": "high",
                        "reasoning": "GIR 1 applies.",
                        "pre_classification_evidence": [
                            {
                                "candidate_code": "96082000000",
                                "normalized_candidate_code": "9608200000",
                                "source_type": "bti",
                                "source_reference": "DE-MARKER",
                                "product_similarity_summary": "Matched product terms: markers.",
                                "reason_may_apply": "Similar marker.",
                                "reason_may_not_apply": "Persuasive only.",
                                "match_quality": "strong",
                            }
                        ],
                        "post_classification_citations": [
                            {
                                "source_type": "bti",
                                "reference": "DE-MARKER",
                                "candidate_code": "9608200000",
                                "summary": "Display enrichment only.",
                            }
                        ],
                    }
                }
            )
        )
    finally:
        set_lang("bg")
    html = html.lower()

    assert "used 1 bti decision, 1 official taric document and 1 preliminary lookup." in html
    assert "view full legal sources" in html
    assert "9608200000" in html
    assert "96082000000" not in html
    assert "display enrichment citations" not in html


def test_classification_confidence_alert_uses_actual_warning_without_generic_duplicate() -> None:
    """Confidence alerts should not prepend unrelated generic BTI warning copy."""
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "3926909790",
                        "taric_code_formatted": "3926.90.97.90",
                        "description": "Plastic article",
                        "confidence": "medium",
                        "reasoning": "BTI precedents conflict.",
                        "classification_warnings": [
                            {
                                "message": (
                                    "Similar BTI precedents point to different candidate codes "
                                    "(3926909790, 9503007001). Manual review or an own BTI "
                                    "application is recommended."
                                ),
                                "source_references": ["DE-A", "FR-B"],
                            }
                        ],
                    }
                }
            )
        )
    finally:
        set_lang("bg")
    html = html.lower()

    assert html.count("similar bti precedents point to different candidate codes") == 1
    assert "source references" in html
    assert "de-a" in html
    assert "fr-b" in html
