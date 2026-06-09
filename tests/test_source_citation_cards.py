"""Focused tests for standardized source citation cards."""

from collections.abc import Iterator
from datetime import date, datetime

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from app.pages.chat.fasthtml_routes import (
    ClassificationState,
    OriginState,
    ValuationState,
)
from app.pages.shared.citations import (
    SourceCitationCard,
    render_source_citation_card,
)


@pytest.fixture(autouse=True)
def _english_language() -> Iterator[None]:
    """Render citation-card fixtures in English unless a test opts out."""

    set_lang("en")
    yield
    set_lang("en")


def test_source_citation_card_renders_standard_contract_fields() -> None:
    """Shared citation cards expose the standardized source UX fields."""
    html = to_xml(
        render_source_citation_card(
            SourceCitationCard(
                source_family="origin_treaty",
                title="EU-UK TCA Annex ORIG-2",
                citation_anchor="row 8501",
                effective_date="2021-01-01",
                excerpt="A change of tariff heading is required.",
                confidence=0.88,
                official_url_or_path="https://example.test/orig-2",
                coverage_status="complete",
            )
        )
    ).lower()

    assert "source-citation-card" in html
    assert "source family" in html
    assert "origin treaty" in html
    assert "citation anchor" in html
    assert "row 8501" in html
    assert "effective date" in html
    assert "2021-01-01" in html
    assert "coverage" in html
    assert "complete" in html
    assert "confidence" in html
    assert "88%" in html
    assert "official source" in html
    assert "open official portal" in html
    assert "https://example.test/orig-2" in html
    assert "a change of tariff heading is required" in html


def test_source_citation_card_renders_legal_weight_and_versions() -> None:
    """CA-P1-018: Citation cards expose legal weight and per-citation version data."""

    html = to_xml(
        render_source_citation_card(
            SourceCitationCard(
                source_family="ucc_regulation",
                title="Union Customs Code Article 70",
                citation_anchor="Article 70",
                legal_weight="binding_law",
                corpus_version="ucc-corpus-2026-05-01",
                retrieved_at=datetime(2026, 5, 1, 12, 0),
                valid_from=date(2016, 5, 1),
                excerpt="Transaction value is the primary method.",
            )
        )
    ).lower()

    assert "binding law" in html
    assert "legal weight" in html
    assert "corpus version" in html
    assert "ucc-corpus-2026-05-01" in html
    assert "retrieved" in html
    assert "2026-05-01" in html


def test_source_citation_card_labels_llm_inferred_evidence() -> None:
    """CA-P1-018: LLM-inferred evidence cannot look like legal authority."""

    html = to_xml(
        render_source_citation_card(
            SourceCitationCard(
                source_family="model_similarity",
                title="Similarity explanation",
                citation_anchor="embedding-neighbor-1",
                excerpt="Model inferred that the products are similar.",
            )
        )
    ).lower()

    assert "llm-inferred" in html
    assert "legal weight" in html
    assert "binding law" not in html


def test_chat_states_render_standard_source_cards() -> None:
    """Origin and valuation use cards; classification starts with a source summary."""
    classification_html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "7213911000",
                    "taric_code_formatted": "7213.91.10.00",
                    "description": "Concrete reinforcing bars.",
                    "confidence": "high",
                    "reasoning": "Heading 7213 covers hot-rolled bars and rods.",
                    "citations": [
                        {
                            "source_family": "taric_official_measures",
                            "title": "Daily TARIC measure",
                            "citation_anchor": "measure-7213911000",
                            "effective_date": "2026-05-22",
                            "excerpt": "Third-country duty applies.",
                            "confidence": 0.92,
                            "official_url_or_path": "https://example.test/taric",
                            "coverage_status": "complete",
                            "legal_weight": "binding_law",
                            "corpus_version": "taric-2026-05-22",
                        }
                    ],
                }
            }
        )
    ).lower()
    origin_html = to_xml(
        OriginState(
            {
                "origin": {
                    "hs_code": "8501",
                    "agreement": "EU-UK TCA",
                    "status": "likely_qualifies",
                    "confidence": "high",
                    "explanation": "Preferential origin is supported.",
                    "citations": [
                        {
                            "source_family": "origin_treaty",
                            "title": "Annex ORIG-2",
                            "citation_anchor": "row 8501",
                            "effective_date": "2021-01-01",
                            "excerpt": "Change of tariff heading.",
                            "confidence": "high",
                            "official_url_or_path": "https://example.test/orig-2",
                            "coverage_status": "partial",
                            "legal_weight": "binding_law",
                            "corpus_version": "origin-2026-05-22",
                        }
                    ],
                }
            }
        )
    ).lower()
    valuation_html = to_xml(
        ValuationState(
            {
                "classification": {"taric_code": "7213911000"},
                "valuation": {
                    "valuation_method": "Transaction Value (Article 70)",
                    "customs_value": 1000.0,
                    "duty_rate": 5.0,
                    "duty_amount": 50.0,
                    "breakdown": {"steps": []},
                    "valuation_sources": [
                        {
                            "source_family": "ucc_valuation",
                            "title": "UCC Article 70",
                            "citation_anchor": "Article 70",
                            "effective_date": "2016-05-01",
                            "excerpt": "Transaction value is the primary method.",
                            "confidence": 1.0,
                            "official_url_or_path": "https://example.test/ucc",
                            "coverage_status": "complete",
                            "legal_weight": "binding_law",
                            "corpus_version": "ucc-2026-05-22",
                        }
                    ],
                },
            }
        )
    ).lower()

    assert "source-citation-card" not in classification_html
    assert "sources: 1 taric, 1 citation" in classification_html
    assert "view full legal sources" not in classification_html

    assert "source-citation-card" in origin_html
    assert "origin treaty" in origin_html
    assert "row 8501" in origin_html
    assert "partial" in origin_html
    assert "origin-2026-05-22" in origin_html

    assert "source-citation-card" in valuation_html
    assert "ucc valuation" in valuation_html
    assert "article 70" in valuation_html
    assert "2016-05-01" in valuation_html
    assert "100%" in valuation_html
    assert "ucc-2026-05-22" in valuation_html


def test_batch_detail_panel_renders_standard_source_cards() -> None:
    """Batch origin and regulatory citations use the shared source card UX."""
    html = to_xml(
        ItemDetailPanel(
            "job-1",
            0,
            {
                "line_number": 1,
                "description": "Steel bar",
                "taric_code": "7213911000",
                "classification_confidence": "high",
                "origin_flow_status": "review_required",
                "origin_citations": [
                    {
                        "source_family": "origin_treaty",
                        "title": "EU-UK TCA Annex ORIG-2",
                        "citation_anchor": "row 7213",
                        "effective_date": "2021-01-01",
                        "excerpt": "PSR requires a change of heading.",
                        "confidence": 0.84,
                        "official_url_or_path": "https://example.test/origin",
                        "coverage_status": "partial",
                    }
                ],
                "regulatory_citations": [
                    {
                        "source_family": "taric_official_measures",
                        "title": "Anti-dumping duty",
                        "citation_anchor": "OJ L 2023/1234",
                        "effective_date": "2023-06-01",
                        "excerpt": "ADD exposure requires manufacturer review.",
                        "confidence": "high",
                        "official_url_or_path": "https://example.test/taric",
                        "coverage_status": "complete",
                    }
                ],
            },
        )
    ).lower()

    assert html.count("source-citation-card") >= 2
    assert "origin treaty" in html
    assert "row 7213" in html
    assert "2021-01-01" in html
    assert "84%" in html
    assert "taric official measures" in html
    assert "oj l 2023/1234" in html
    assert "2023-06-01" in html
    assert "official source" in html
