"""Focused tests for chat origin rendering additions."""

from fasthtml.core import to_xml

from app.pages.chat.fasthtml_routes import OriginState


def test_origin_state_renders_citations_and_non_preferential_result() -> None:
    """OriginState renders legal citations and Art. 60 companion result."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "847130",
                    "agreement": "EU-Japan EPA",
                    "status": "likely_qualifies",
                    "confidence": "high",
                    "explanation": "Preferential origin is supported.",
                    "relevant_articles": [
                        {
                            "agreement": "EU-Japan EPA",
                            "article_number": "3.2",
                            "title": "Originating products",
                            "excerpt": "Products must satisfy the chapter-specific rule.",
                        }
                    ],
                    "citations": [
                        {
                            "title": "Annex 3-B",
                            "url": "https://example.test/annex-3-b",
                            "excerpt": "Change of chapter rule.",
                        }
                    ],
                },
                "non_preferential_result": {
                    "origin_country": "DE",
                    "origin_country_name": "Germany",
                    "rule_applied": "Art. 60 - last substantial processing",
                    "confidence": "medium",
                    "explanation": "Final assembly takes place in Germany.",
                },
            }
        )
    ).lower()

    assert "legal citations" in html
    assert "originating products" in html
    assert "annex 3-b" in html
    assert "https://example.test/annex-3-b" in html
    assert "non-preferential origin" in html
    assert "germany" in html
    assert "art. 60" in html


def test_origin_state_renders_proof_transport_missing_and_coverage_banners() -> None:
    """OriginState shows optional origin workflow banners when data is present."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "620442",
                    "agreement": "EU-UK TCA",
                    "status": "requires_more_info",
                    "confidence": "low",
                    "explanation": "More evidence is needed.",
                    "proof_of_origin": {
                        "accepted_proofs": ["Statement on origin"],
                        "recommended_proof": "Statement on origin",
                    },
                    "missing_information": ["BOM values", "input HS codes"],
                },
                "direct_transport": False,
                "direct_transport_note": "Transit evidence has not been confirmed.",
                "coverage_warnings": ["Only invoice pages were reviewed."],
            }
        )
    ).lower()

    assert "proof of origin" in html
    assert "statement on origin" in html
    assert "direct transport not confirmed" in html
    assert "transit evidence has not been confirmed" in html
    assert "missing information" in html
    assert "bom values" in html
    assert "document coverage" in html
    assert "only invoice pages were reviewed" in html
