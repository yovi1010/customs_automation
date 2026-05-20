"""Reproduce origin treaty parser quality regressions from official captures."""

from collections import Counter
from pathlib import Path

from customs_assistant.core.content.origin_treaties import normalize_extracted_origin_treaties

BRONZE_DIR = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "customs_assistant"
    / "data"
    / "origin_treaties"
    / "bronze"
)


def test_official_ceta_transport_article_counts_as_direct_transport() -> None:
    """CETA Article 14 should satisfy direct-transport coverage."""

    result = normalize_extracted_origin_treaties(
        [BRONZE_DIR / "ceta_celex_22017a0114_01_a55e2dc873cd.zip"],
        corpus_version="repro-origin-treaty-quality",
        parser_profile="ceta",
    )

    treaty = result.records[0]
    core_types = {rule.rule_type for rule in treaty.core_rules}
    assert "direct_transport" in core_types
    assert treaty.coverage.status == "full"
    assert "direct_transport" not in treaty.coverage.missing_categories


def test_official_eu_japan_profile_ignores_non_origin_tables() -> None:
    """EU-Japan PSR extraction should not ingest TOC or unrelated annex tables."""

    result = normalize_extracted_origin_treaties(
        [BRONZE_DIR / "eu_japan_epa_celex_22018a1227_01_18a29a51b37e.xhtml"],
        corpus_version="repro-origin-treaty-quality",
        parser_profile="eu-japan",
    )

    treaty = result.records[0]
    ranges = [rule.hs_range for rule in treaty.psr_rules]
    duplicate_ranges = [
        hs_range for hs_range, count in Counter(ranges).items() if count > 1
    ]

    assert "27122018" not in ranges
    assert "Chapter 01" not in ranges
    assert any(rule.hs_range == "8701-8707" for rule in treaty.psr_rules)
    assert any(rule.hs_range == "8708" for rule in treaty.psr_rules)
    assert all(rule.hs_range != "87073" for rule in treaty.psr_rules)
    assert all(rule.hs_range != "87084" for rule in treaty.psr_rules)
    assert len(treaty.psr_rules) < 700
    assert len(duplicate_ranges) < 10
