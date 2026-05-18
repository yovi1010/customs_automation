"""Tests for structured trade treaty origin ingestion."""

import json
from pathlib import Path

from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.origin_treaties import (
    calculate_origin_treaty_coverage,
    classify_core_rule_type,
    load_origin_treaty_records,
    normalize_hs_range,
)
from customs_assistant.core.content.repository import ContentRepository

SAMPLE_TREATY_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "silver"
    / "fixtures"
    / "origin_treaty_sample.json"
)


def test_origin_treaty_fixture_preserves_citations_and_normalizes_ranges() -> None:
    """Treaty fixtures preserve anchors and normalize HS/CN PSR ranges."""
    records = load_origin_treaty_records(SAMPLE_TREATY_FIXTURE)

    assert len(records) == 1
    treaty = records[0]
    assert treaty.metadata.slug == "fixture_eu_example"
    assert treaty.coverage.status == "full"
    assert treaty.coverage.missing_categories == []

    assert treaty.articles[0].citation_anchor == "orig-3"
    assert treaty.psr_rules[0].hs_range == "ex 620120-620190"
    assert treaty.psr_rules[0].is_ex_rule is True
    assert treaty.psr_rules[0].citation_anchor == "annex-orig-2-row-6201"

    core_types = {rule.rule_type for rule in treaty.core_rules}
    assert "proof_requirements" in core_types
    assert "direct_transport" in core_types
    assert "insufficient_operations" in core_types
    assert "cumulation" in core_types


def test_origin_treaty_jsonl_reports_metadata_only_and_partial_coverage(
    tmp_path: Path,
) -> None:
    """JSONL fixtures distinguish metadata-only and partial treaty coverage."""
    jsonl_path = tmp_path / "agreements.jsonl"
    jsonl_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "slug": "metadata_only",
                        "display_name": "Metadata Only Agreement",
                        "parties": ["EU", "Nowhereland"],
                    }
                ),
                json.dumps(
                    {
                        "metadata": {
                            "slug": "partial_fixture",
                            "display_name": "Partial Agreement",
                        },
                        "articles": [
                            {
                                "article": "Article 1",
                                "title": "Origin",
                                "text": "Originating products are defined here.",
                                "anchor": "article-1",
                            }
                        ],
                        "psr": [
                            {
                                "code": "Chapter 3",
                                "rule": "Wholly obtained.",
                                "anchor": "annex-row-03",
                            }
                        ],
                        "core_rules": [
                            {
                                "category": "proof of origin",
                                "text": "Proof of origin is required.",
                            }
                        ],
                    }
                ),
            ]
        ),
        encoding="utf-8",
    )

    records = load_origin_treaty_records(jsonl_path)

    metadata_only = records[0]
    assert metadata_only.coverage.status == "metadata-only"
    assert metadata_only.coverage.missing_categories == [
        "articles",
        "psr_rules",
        "proof_requirements",
        "direct_transport",
        "insufficient_operations",
        "cumulation",
    ]

    partial = records[1]
    assert partial.coverage.status == "partial"
    assert partial.psr_rules[0].hs_range == "Chapter 03"
    assert partial.articles[0].citation_anchor == "article-1"
    assert partial.psr_rules[0].citation_anchor == "annex-row-03"
    assert "direct_transport" in partial.coverage.missing_categories
    assert "proof_requirements" not in partial.coverage.missing_categories


def test_origin_treaty_range_and_core_rule_normalizers() -> None:
    """Standalone normalizers handle CN ranges and proof/transport categories."""
    assert normalize_hs_range("ex 1604.14 to 1604.20") == (
        "ex 160414-160420",
        True,
    )
    assert normalize_hs_range("HS 8504") == ("8504", False)
    assert classify_core_rule_type(None, "Non-manipulation", "") == "direct_transport"
    assert classify_core_rule_type("certificate", "", "") == "proof_requirements"

    coverage = calculate_origin_treaty_coverage(
        article_count=1,
        psr_rule_count=1,
        core_rule_types=[
            "proof_requirements",
            "direct_transport",
            "insufficient_operations",
            "cumulation",
        ],
    )
    assert coverage.status == "full"
    assert coverage.missing_categories == []


def test_content_builder_loads_origin_treaty_fixture(tmp_path: Path) -> None:
    """Bundle builder loads normalized treaty fixtures into content.db."""
    data_dir = tmp_path / "data"
    treaty_dir = data_dir / "origin_treaties"
    treaty_dir.mkdir(parents=True)
    (treaty_dir / "agreements.json").write_text(
        SAMPLE_TREATY_FIXTURE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="treaty-test",
    )
    repo = ContentRepository(db_path, manifest_path)

    coverage = repo.get_agreement_coverage("fixture_eu_example")
    assert coverage.status == "full"
    assert coverage.missing_categories == []

    articles = repo.get_agreement_articles("fixture_eu_example", query="originating")
    assert len(articles) == 1
    assert articles[0].citation_anchor == "orig-3"
    assert articles[0].source_url_or_path == "fixtures/example-origin-protocol.html"

    rules = repo.get_origin_rules("fixture_eu_example", "620130")
    assert len(rules) == 1
    assert rules[0].hs_range == "ex 620120-620190"
    assert rules[0].is_ex_rule is True
    assert rules[0].source_citation == "Annex ORIG-2, row ex 6201"

    core = repo.get_origin_core_rules("fixture_eu_example")
    assert core.proof_requirements == "Preferential treatment requires a statement on origin."
    assert (
        core.direct_transport
        == "Originating goods shall not be altered during transport through third countries."
    )
