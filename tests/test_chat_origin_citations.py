"""Focused tests for chat origin rendering additions."""

from collections.abc import Iterator

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import OriginState


@pytest.fixture(autouse=True)
def _english_language() -> Iterator[None]:
    """Render origin citation fixtures in English unless a test opts out."""

    set_lang("en")
    yield
    set_lang("en")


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
                    "applicable_rules": [
                        {
                            "agreement": "EU-Japan EPA",
                            "hs_range": "8471",
                            "article_ref": "Annex 3-B",
                            "rule_text": "Change of chapter rule.",
                        }
                    ],
                    "proof_of_origin": {
                        "accepted_proofs": ["Statement on origin"],
                        "recommended_proof": "Statement on origin",
                        "article_ref": "Article 3.16",
                    },
                    "direct_transport": {
                        "status": True,
                        "note": "Non-manipulation evidence is available.",
                        "article_ref": "Article 3.10",
                    },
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
    assert "product-specific rule (psr)" in html
    assert "proof of origin requirements" in html
    assert "article 3.16" in html
    assert "direct transport / non-manipulation" in html
    assert "non-manipulation evidence is available" in html
    assert "annex 3-b" in html
    assert "https://example.test/annex-3-b" in html
    assert "non-preferential companion check" in html
    assert "germany" in html
    assert "art. 60" in html


def test_origin_state_renders_annex_22_01_warning_prominently() -> None:
    """OriginState shows Annex 22-01 manual-review warning in the non-pref panel."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "620342",
                    "agreement": "No agreement",
                    "status": "likely_does_not_qualify",
                    "confidence": "medium",
                    "explanation": "Non-preferential origin applies.",
                    "non_preferential_result": {
                        "origin_country": "DE",
                        "origin_country_name": "Germany",
                        "rule_applied": "Art. 60 - last substantial processing",
                        "confidence": "medium",
                        "explanation": "Final processing takes place in Germany.",
                        "annex_22_01_check": "applicable_list_rule_required",
                        "annex_22_01_warning": "Annex 22-01 list rules apply to HS/CN chapter 62.",
                        "manual_review_required": True,
                    },
                }
            }
        )
    ).lower()

    assert "annex 22-01 list-rule review required" in html
    assert "annex 22-01 list rules apply" in html
    assert "medium" in html


def test_origin_state_renders_annex_22_02_certificate_warning() -> None:
    """OriginState shows Annex 22-02 certificate warning in the non-pref panel."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "950300",
                    "agreement": "No agreement",
                    "status": "likely_does_not_qualify",
                    "confidence": "medium",
                    "explanation": "Non-preferential origin applies.",
                    "non_preferential_result": {
                        "origin_country": "DE",
                        "origin_country_name": "Germany",
                        "rule_applied": "Art. 60 - last substantial processing",
                        "confidence": "medium",
                        "explanation": "Final processing takes place in Germany.",
                        "non_preferential_certificate_may_be_required": True,
                        "certificate_warning": (
                            "Non-preferential origin may require a certificate of origin "
                            "using the Annex 22-02 model."
                        ),
                    },
                }
            }
        )
    ).lower()

    assert "annex 22-02 certificate may be required" in html
    assert "certificate of origin" in html


def test_origin_state_renders_evidence_checklist_statuses() -> None:
    """Origin checklist items render present, missing, and needs-review statuses."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "850110",
                    "agreement": "PEM Convention",
                    "status": "requires_more_info",
                    "confidence": "low",
                    "explanation": "Cumulation evidence needs review.",
                    "evidence_checklist": {
                        "checklist_items": [
                            {
                                "requirement_id": "support:cumulation:bilateral_supplier_proof",
                                "label": "Bilateral cumulation supplier proof",
                                "status": "satisfied",
                                "evidence_status": "present",
                                "evidence_summary": "Supplier declaration supplied.",
                            },
                            {
                                "requirement_id": "support:cumulation:diagonal_partner_proof",
                                "label": "Diagonal cumulation partner proof",
                                "status": "missing",
                                "evidence_status": "missing",
                                "evidence_summary": "Partner proof missing.",
                            },
                            {
                                "requirement_id": "support:cumulation:diagonal_pem_rule_compatibility",
                                "label": "PEM rule compatibility",
                                "status": "review_required",
                                "evidence_status": "needs_review",
                                "evidence_summary": "Compatibility needs confirmation.",
                            },
                        ]
                    },
                }
            }
        )
    ).lower()

    assert "origin evidence checklist" in html
    assert "bilateral cumulation supplier proof" in html
    assert "declared" in html
    assert "missing" in html
    assert "needs review" in html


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


def test_origin_state_hides_corpus_coverage_and_vector_diagnostics() -> None:
    """Chat Origin should not expose retrieval/corpus diagnostics to users."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "620442",
                    "agreement": "EU-UK TCA",
                    "status": "requires_more_info",
                    "confidence": "low",
                    "explanation": "More evidence is needed.",
                    "agreement_coverage": {
                        "agreement_slug": "uk_eu",
                        "display_name": "EU-UK TCA",
                        "status": "partial",
                        "missing_categories": ["core_rules"],
                        "content_manifest_version": "fixture-v1",
                        "warnings": [
                            "Partial origin corpus: EU-UK TCA corpus fixture-v1 is missing core_rules; treat affected origin findings as preliminary."
                        ],
                    },
                    "warnings": [
                        "Partial origin corpus: EU-UK TCA corpus fixture-v1 is missing core_rules; treat affected origin findings as preliminary.",
                        "Origin vector retrieval disabled for this corpus; exact rules and FTS treaty text were used.",
                    ],
                    "is_preliminary": True,
                }
            }
        )
    ).lower()

    assert "partial origin corpus" not in html
    assert "fixture-v1" not in html
    assert "core_rules" not in html
    assert "origin diagnostics" not in html
    assert "origin vector retrieval disabled" not in html
    assert "origin corpus coverage" not in html


def test_origin_state_hides_status_only_legal_citations() -> None:
    """Proof and transport statuses should not be rendered as legal citations."""

    html = to_xml(
        OriginState(
            {
                "origin": {
                    "status": "likely_qualifies",
                    "confidence": "medium",
                    "explanation": "Origin is supported by supplied evidence.",
                    "proof_of_origin": {
                        "accepted_proofs": ["Origin Declaration"],
                        "recommended_proof": "Origin Declaration",
                    },
                    "direct_transport": {
                        "status": "present",
                    },
                    "citations": [
                        {
                            "title": "Internal proof status",
                            "source": "Origin agreement",
                            "text": "present",
                        }
                    ],
                }
            }
        )
    ).lower()

    assert "proof of origin" in html
    assert "direct transport confirmed" in html
    assert "legal citations" not in html
    assert "original text" not in html
    assert "internal proof status" not in html


def test_origin_state_ignores_missing_or_malformed_citations() -> None:
    """OriginState skips malformed source rows without crashing."""
    html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "620442",
                    "agreement": "EU-UK TCA",
                    "status": "likely_qualifies",
                    "confidence": "medium",
                    "explanation": "Origin can be assessed from available data.",
                    "relevant_articles": [None, "bad article"],
                    "applicable_rules": [None],
                    "citations": [None, {"url": ""}],
                }
            }
        )
    ).lower()

    assert "origin can be assessed from available data" in html
    assert "legal citations" not in html
