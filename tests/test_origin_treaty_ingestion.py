"""Tests for structured trade treaty origin ingestion."""

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx
import pytest

from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.origin_treaties import (
    calculate_origin_treaty_coverage,
    classify_core_rule_type,
    load_origin_treaty_records,
    normalize_extracted_origin_treaties,
    normalize_hs_range,
    serialize_origin_treaty_agreements,
)
from customs_assistant.core.content.origin_treaty_profiles import (
    PARSER_PROFILE_CONFIGS,
    parser_profile_choices,
)
from customs_assistant.core.content.repository import ContentRepository
from tools.content_ingest.bronze.capture_origin_treaties import (
    OriginTreatyBronzeManifest,
    OriginTreatySourceSpec,
    capture_origin_treaty_source_urls,
    capture_origin_treaty_sources,
    load_origin_treaty_source_specs,
    write_origin_treaty_manifest,
)

SAMPLE_TREATY_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "silver"
    / "fixtures"
    / "origin_treaty_sample.json"
)
PROFILE_FIXTURE_DIR = SAMPLE_TREATY_FIXTURE.with_name("origin_profiles")
PROFILE_FIXTURES = {
    "pem": (
        PROFILE_FIXTURE_DIR / "pem_profile_fixture.html",
        "pem_2023",
        "ex 620120-620190",
        "pan-euro-med",
        "pem-row-6201",
    ),
    "ceta": (
        PROFILE_FIXTURE_DIR / "ceta_profile_fixture.html",
        "ceta",
        "1604",
        "canada",
        "ceta-row-1604",
    ),
    "uk-eu": (
        PROFILE_FIXTURE_DIR / "uk_eu_profile_fixture.html",
        "uk_eu",
        "8504",
        "united kingdom",
        "uk-row-8504",
    ),
    "eu-japan": (
        PROFILE_FIXTURE_DIR / "eu_japan_profile_fixture.html",
        "eu_japan",
        "8703",
        "jefta",
        "japan-row-8703",
    ),
}
OFFICIAL_SOURCE_MANIFEST = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "bronze"
    / "origin_treaty_official_sources.json"
)
EXPECTED_OFFICIAL_SOURCE_PROFILES = {
    "ceta": {"ceta"},
    "eu_japan": {"eu-japan"},
    "eu_korea": {"eu-korea"},
    "eu_switzerland": {"eu-switzerland"},
    "eu_turkey": {"eu-turkey"},
    "eusfta": {"eu-singapore"},
    "evfta": {"eu-vietnam"},
    "gsp_standard": {"gsp-standard"},
    "gsp_plus": {"gsp-plus"},
    "gsp_eba": {"gsp-eba"},
    "pem_2023": {"pem"},
    "uk_eu": {"uk-eu"},
}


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
    assert classify_core_rule_type("certificate of origin", "", "") == "proof_requirements"
    assert classify_core_rule_type("certificate", "", "") == "other"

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


def test_origin_treaty_extraction_jsonl_emits_coverage_and_quality_reports(
    tmp_path: Path,
) -> None:
    """Extraction JSONL records normalize to agreements and shared reports."""
    jsonl_path = tmp_path / "extracted_treaty.jsonl"
    records = [
        {
            "record_type": "agreement",
            "slug": "eu_jsonl_fixture",
            "display_name": "EU JSONL Fixture Agreement",
            "parties": ["EU", "JSONLand"],
            "source": {"url_or_path": "bronze/eu-jsonland.html", "title": "Origin Protocol"},
        },
        {
            "kind": "article",
            "agreement_slug": "eu_jsonl_fixture",
            "article": "Article ORIG.3",
            "title": "Originating products",
            "text": "Products are originating when they satisfy this protocol.",
            "anchor": "orig-3",
        },
        {
            "kind": "psr",
            "agreement_slug": "eu_jsonl_fixture",
            "code": "ex CN 1604.14 to 1604.20",
            "description": "Prepared tuna",
            "rule": "Manufacture from wholly obtained fish.",
            "source_citation": "Annex ORIG-2, row ex 1604",
        },
        {
            "kind": "core_rule",
            "agreement_slug": "eu_jsonl_fixture",
            "category": "proof of origin",
            "text": "A statement on origin is required.",
        },
    ]
    jsonl_path.write_text(
        "\n".join(json.dumps(record) for record in records),
        encoding="utf-8",
    )

    result = normalize_extracted_origin_treaties(
        [jsonl_path],
        corpus_version="treaty-jsonl-test",
    )

    assert len(result.records) == 1
    treaty = result.records[0]
    assert treaty.metadata.slug == "eu_jsonl_fixture"
    assert treaty.psr_rules[0].hs_range == "ex 160414-160420"
    assert treaty.coverage.status == "partial"

    coverage_report = result.coverage_reports[0]
    assert coverage_report.agreement_slug == "eu_jsonl_fixture"
    assert coverage_report.status == "partial"
    assert coverage_report.article_count == 1
    assert coverage_report.psr_rule_count == 1
    assert "proof_requirements" in coverage_report.loaded_categories
    assert "direct_transport" in coverage_report.missing_categories

    quality = result.quality_report
    assert quality.source_family == "origin_treaty"
    assert quality.corpus_version == "treaty-jsonl-test"
    assert quality.total_records == 4
    assert quality.valid_records == 1
    assert quality.invalid_records == 0
    assert quality.counts["agreements"] == 1
    assert quality.warning_count >= len(treaty.coverage.missing_categories)

    output_payload = serialize_origin_treaty_agreements(
        result.records,
        source_files=[str(jsonl_path)],
    )
    assert output_payload["agreements"][0]["metadata"]["slug"] == "eu_jsonl_fixture"
    assert output_payload["agreements"][0]["coverage"]["status"] == "partial"


def test_origin_treaty_parser_profiles_extract_known_treaty_fixtures() -> None:
    """Known treaty parser profiles emit normalized records with anchors and aliases."""
    for profile, (fixture_path, slug, expected_range, alias, expected_anchor) in PROFILE_FIXTURES.items():
        result = normalize_extracted_origin_treaties(
            [fixture_path],
            corpus_version=f"{profile}-profile-test",
            parser_profile=profile,
        )

        assert len(result.records) == 1
        treaty = result.records[0]
        assert treaty.metadata.slug == slug
        assert treaty.coverage.status == "full"
        assert treaty.coverage.missing_categories == []
        assert alias in treaty.aliases
        assert all(article.citation_anchor for article in treaty.articles)
        assert treaty.psr_rules[0].hs_range == expected_range
        assert treaty.psr_rules[0].citation_anchor == expected_anchor
        assert treaty.psr_rules[0].source_citation is not None
        assert treaty.metadata.source is not None
        assert treaty.metadata.source.url_or_path == str(fixture_path)


def test_origin_treaty_quality_allows_distinct_psr_revisions(
    tmp_path: Path,
) -> None:
    """Distinct validity windows keep UK-EU PSR revisions from noisy duplicate warnings."""
    jsonl_path = tmp_path / "uk_eu_psr_revisions.jsonl"
    records = [
        {
            "record_type": "agreement",
            "slug": "uk_eu",
            "display_name": "EU-UK Trade and Cooperation Agreement",
            "parties": ["EU", "United Kingdom"],
        },
        {
            "record_type": "psr",
            "agreement_slug": "uk_eu",
            "hs_range": "8504",
            "rule_text": "CTH.",
            "valid_from": "2021-01-01",
            "valid_to": "2024-12-31",
            "source_citation": "EU-UK TCA Annex ORIG-2, row 8504",
            "citation_anchor": "tca-row-8504",
        },
        {
            "record_type": "psr",
            "agreement_slug": "uk_eu",
            "hs_range": "8504",
            "rule_text": "CTH; or MaxNOM 50 % (EXW).",
            "valid_from": "2025-01-01",
            "source_citation": "Decision No 1/2024 Annex 3, row 8504",
            "citation_anchor": "annex-3-row-8504",
        },
    ]
    jsonl_path.write_text(
        "\n".join(json.dumps(record) for record in records),
        encoding="utf-8",
    )

    result = normalize_extracted_origin_treaties(
        [jsonl_path],
        corpus_version="uk-eu-psr-revision-test",
    )

    treaty = result.records[0]
    duplicate_issues = [
        issue
        for issue in result.quality_report.issues
        if issue.message == "Duplicate treaty PSR range found"
    ]

    assert duplicate_issues == []
    assert [rule.valid_from for rule in treaty.psr_rules] == [
        "2021-01-01",
        "2025-01-01",
    ]
    assert {rule.source_citation for rule in treaty.psr_rules} == {
        "EU-UK TCA Annex ORIG-2, row 8504",
        "Decision No 1/2024 Annex 3, row 8504",
    }


def test_origin_treaty_parser_profile_extracts_formex_zip(
    tmp_path: Path,
) -> None:
    """Known treaty profiles can parse official Cellar Formex XML ZIP captures."""
    formex_zip = tmp_path / "ceta_formex.zip"
    formex_xml = """<?xml version="1.0" encoding="UTF-8"?>
<DOC>
  <ARTICLE IDENTIFIER="ceta-proof">
    <TI.ART>Article 18</TI.ART>
    <STI.ART>Proof of origin</STI.ART>
    <ALINEA>A statement on origin is required.</ALINEA>
  </ARTICLE>
  <ARTICLE IDENTIFIER="ceta-cumulation">
    <TI.ART>Article 3</TI.ART>
    <STI.ART>Cumulation</STI.ART>
    <ALINEA>Materials originating in a Party may be cumulated.</ALINEA>
  </ARTICLE>
  <ARTICLE IDENTIFIER="ceta-insufficient">
    <TI.ART>Article 7</TI.ART>
    <STI.ART>Insufficient production</STI.ART>
    <ALINEA>Minimal operations do not confer origin.</ALINEA>
  </ARTICLE>
  <ARTICLE IDENTIFIER="ceta-transport">
    <TI.ART>Article 14</TI.ART>
    <STI.ART>Non-alteration</STI.ART>
    <ALINEA>Goods must not be altered during transport.</ALINEA>
  </ARTICLE>
  <TBL>
    <CORPUS>
      <ROW>
        <CELL><P>Harmonized System classification</P></CELL>
        <CELL><P>Product specific rule for sufficient production</P></CELL>
      </ROW>
      <ROW IDENTIFIER="ceta-formex-row-1604">
        <CELL><P>1604</P></CELL>
        <CELL><P>Manufacture from wholly obtained fish.</P></CELL>
      </ROW>
    </CORPUS>
  </TBL>
</DOC>
"""
    with zipfile.ZipFile(formex_zip, "w") as archive:
        archive.writestr("L_2017011EN.01049101.xml", formex_xml)

    result = normalize_extracted_origin_treaties(
        [formex_zip],
        corpus_version="formex-profile-test",
        parser_profile="ceta",
    )

    treaty = result.records[0]
    assert treaty.metadata.slug == "ceta"
    assert treaty.coverage.status == "full"
    assert treaty.psr_rules[0].hs_range == "1604"
    assert treaty.psr_rules[0].citation_anchor == "ceta-formex-row-1604"
    assert {rule.rule_type for rule in treaty.core_rules} >= {
        "proof_requirements",
        "cumulation",
        "insufficient_operations",
        "direct_transport",
    }


def test_ceta_profile_classifies_transport_through_third_country(
    tmp_path: Path,
) -> None:
    """CETA transport-through-third-country wording is direct transport."""
    fixture_path = tmp_path / "ceta_transport.html"
    fixture_path.write_text(
        """<!doctype html>
<html><body>
  <p class="oj-ti-art" id="ceta-transport-third-country">Article 14</p>
  <p class="oj-sti-art">Transport through a third country</p>
  <p class="oj-normal">Products remain under customs control while outside the territories of the Parties.</p>
  <table class="oj-table">
    <tr><th>Harmonized System classification</th><th>Product specific rule for sufficient production</th></tr>
    <tr><td>16.04</td><td>Manufacture from wholly obtained fish.</td></tr>
  </table>
</body></html>
""",
        encoding="utf-8",
    )

    result = normalize_extracted_origin_treaties(
        [fixture_path],
        corpus_version="ceta-transport-wording-test",
        parser_profile="ceta",
    )

    treaty = result.records[0]
    assert any(rule.rule_type == "direct_transport" for rule in treaty.core_rules)
    assert "direct_transport" not in treaty.coverage.missing_categories


def test_eu_japan_profile_scopes_origin_articles_and_psr_tables(
    tmp_path: Path,
) -> None:
    """EU-Japan profile ignores TOC noise and merges duplicate PSR ranges."""
    fixture_path = tmp_path / "eu_japan_noise.html"
    fixture_path.write_text(
        """<!doctype html>
<html><body>
  <p class="oj-ti-art" id="japan-general">Article 1.1</p>
  <p class="oj-sti-art">Objectives</p>
  <p class="oj-normal">This general article should not be extracted for origin scope.</p>

  <p class="oj-ti-art" id="japan-transport">Article 3.10</p>
  <p class="oj-sti-art">Non-alteration</p>
  <p class="oj-normal">Originating products shall not be altered in a third country.</p>

  <table class="oj-table">
    <tr><td>27.12.2018</td><td>EN</td><td>Official Journal of the European Union</td></tr>
    <tr><td>Chapter 3</td><td>Rules of origin and origin procedures</td></tr>
  </table>

  <p class="oj-ti-grseq-1">ANNEX 3-B</p>
  <table class="oj-table">
    <tr>
      <th>Column 1 Harmonized System classification (2017) including specific description</th>
      <th>Column 2 Product specific rule of origin</th>
    </tr>
    <tr><td>Chapter 1</td><td>Live animals</td></tr>
    <tr><td>01.01-01.06</td><td>All animals of Chapter 1 are wholly obtained.</td></tr>
    <tr><td>87.01 -87.07 (3)</td><td>MaxNOM 45 % (EXW); or RVC 60 % (FOB).</td></tr>
    <tr><td>87.08 (4)</td><td>CTH.</td></tr>
    <tr><td>87.08 (4)</td><td>RVC 55 % (FOB).</td></tr>
  </table>
</body></html>
""",
        encoding="utf-8",
    )

    result = normalize_extracted_origin_treaties(
        [fixture_path],
        corpus_version="eu-japan-profile-scope-test",
        parser_profile="eu-japan",
    )

    treaty = result.records[0]
    ranges = [rule.hs_range for rule in treaty.psr_rules]
    vehicle_parts_rule = next(
        rule for rule in treaty.psr_rules if rule.hs_range == "8708"
    )
    duplicate_issues = [
        issue
        for issue in result.quality_report.issues
        if issue.message == "Duplicate treaty PSR range found"
    ]

    assert [article.article_number for article in treaty.articles] == ["Article 3.10"]
    assert "27122018" not in ranges
    assert "Chapter 01" not in ranges
    assert "8701-8707" in ranges
    assert "87073" not in ranges
    assert "8708" in ranges
    assert "87084" not in ranges
    assert vehicle_parts_rule.rule_text == "CTH. | RVC 55 % (FOB)."
    assert duplicate_issues == []


def test_origin_treaty_profile_content_bundle_resolves_aliases_and_anchors(
    tmp_path: Path,
) -> None:
    """Profile-normalized agreements keep aliases and citation anchors in content.db."""
    fixture_path = PROFILE_FIXTURE_DIR / "eu_japan_profile_fixture.html"
    result = normalize_extracted_origin_treaties(
        [fixture_path],
        corpus_version="profile-bundle-test",
        parser_profile="eu-japan",
    )
    data_dir = tmp_path / "data"
    treaty_dir = data_dir / "origin_treaties"
    treaty_dir.mkdir(parents=True)
    (treaty_dir / "agreements.json").write_text(
        json.dumps(
            serialize_origin_treaty_agreements(
                result.records,
                source_files=[str(fixture_path)],
            ),
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="profile-bundle-test",
    )
    repo = ContentRepository(db_path, manifest_path)

    assert repo.resolve_agreement_alias("JEFTA") == "eu_japan"
    articles = repo.get_agreement_articles("eu_japan", query="originating products")
    assert articles[0].citation_anchor == "japan-art-3-2"
    rules = repo.get_origin_rules("eu_japan", "870321")
    assert rules[0].source_citation == "EU-Japan EPA Annex 3-B, row 8703"
    chunks = repo.search_origin_chunks(
        "statement on origin",
        agreement_slug="eu_japan",
        content_types=["core_rule"],
    )
    assert any(chunk.citation_anchor == "japan-proof" for chunk in chunks)


def test_origin_treaty_normalizer_cli_writes_agreements_and_reports(
    tmp_path: Path,
) -> None:
    """Silver CLI converts extracted text into agreements.json and reports."""
    text_path = tmp_path / "extracted_treaty.txt"
    output_path = tmp_path / "origin_treaties" / "agreements.json"
    quality_path = tmp_path / "origin-treaty-quality.json"
    coverage_path = tmp_path / "origin-treaty-coverage.json"
    text_path.write_text(
        "\n".join(
            [
                "agreement_slug: eu_text_fixture",
                "display_name: EU Text Fixture Agreement",
                "parties: EU; Textland",
                "source_url_or_path: bronze/eu-textland.html",
                "",
                "## Article ORIG.3: Originating products",
                "Products are originating if they satisfy this protocol.",
                "",
                "## PSR ex CN 6201.20 - 6201.90: Men's overcoats",
                "Rule: Manufacture from yarn.",
                "Citation: Annex ORIG-2, row ex 6201",
                "Anchor: annex-row-6201",
                "",
                "## Core direct_transport: Non-alteration",
                "Goods shall not be altered during transport through third countries.",
            ]
        ),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "tools/content_ingest/silver/normalize_origin_treaties.py",
            str(text_path),
            "--output",
            str(output_path),
            "--report",
            str(quality_path),
            "--coverage-report",
            str(coverage_path),
            "--corpus-version",
            "treaty-cli-test",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )

    assert '"source_family": "origin_treaty"' in completed.stdout
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    treaty = payload["agreements"][0]
    assert treaty["metadata"]["slug"] == "eu_text_fixture"
    assert treaty["psr_rules"][0]["hs_range"] == "ex 620120-620190"
    assert treaty["psr_rules"][0]["source_citation"] == "Annex ORIG-2, row ex 6201"
    assert treaty["coverage"]["status"] == "partial"

    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    assert quality["corpus_version"] == "treaty-cli-test"
    assert quality["valid_records"] == 1
    assert quality["invalid_records"] == 0

    coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    assert coverage[0]["agreement_slug"] == "eu_text_fixture"
    assert coverage[0]["loaded_categories"] == [
        "articles",
        "psr_rules",
        "direct_transport",
    ]


def test_origin_treaty_bronze_capture_checksums_and_manifest_input(
    tmp_path: Path,
) -> None:
    """Bronze capture records checksums and silver can ingest the manifest."""
    raw_source = tmp_path / "eu-tableland-origin.txt"
    bronze_dir = tmp_path / "bronze"
    output_path = tmp_path / "origin_treaties" / "agreements.json"
    quality_path = tmp_path / "quality.json"
    raw_source.write_text(
        "\n".join(
            [
                "agreement_slug: eu_tableland",
                "display_name: EU Tableland Agreement",
                "parties: EU; Tableland",
                "",
                "Article ORIG.3 - Originating products",
                "Products are originating when they satisfy this protocol.",
                "| PSR | ex CN 6201.20 - 6201.90 | Overcoats | Manufacture from yarn. | Annex ORIG-2 | row-6201 |",
                "Core proof_requirements - Proof of origin",
                "A statement on origin is required.",
            ]
        ),
        encoding="utf-8",
    )

    manifest = capture_origin_treaty_sources(
        source_paths=[raw_source],
        output_dir=bronze_dir,
        agreement_slug="eu_tableland",
        display_name="EU Tableland Agreement",
        source_url="https://example.test/eu-tableland-origin",
        source_title="EU Tableland Origin Protocol",
        parser_profile="generic",
    )
    manifest_path = bronze_dir / "origin_treaty_manifest.json"
    write_origin_treaty_manifest(manifest, manifest_path)

    source_bytes = raw_source.read_bytes()
    expected_checksum = hashlib.sha256(source_bytes).hexdigest()
    assert manifest.sources[0].sha256 == expected_checksum
    assert Path(manifest.sources[0].captured_path).read_bytes() == source_bytes
    assert manifest.sources[0].source_url == "https://example.test/eu-tableland-origin"
    assert manifest.sources[0].source_title == "EU Tableland Origin Protocol"
    assert manifest.sources[0].parser_profile == "generic"
    assert manifest.sources[0].content_type == "text/plain"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/content_ingest/silver/normalize_origin_treaties.py",
            "--bronze-manifest",
            str(manifest_path),
            "--output",
            str(output_path),
            "--report",
            str(quality_path),
            "--corpus-version",
            "bronze-manifest-test",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )

    assert '"source_family": "origin_treaty"' in completed.stdout
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    treaty = payload["agreements"][0]
    assert treaty["metadata"]["slug"] == "eu_tableland"
    assert treaty["psr_rules"][0]["hs_range"] == "ex 620120-620190"
    assert treaty["psr_rules"][0]["citation_anchor"] == "row-6201"
    assert treaty["coverage"]["status"] == "partial"


def test_origin_treaty_official_source_manifest_is_valid() -> None:
    """Checked-in official source manifest carries official parser-profile coverage."""
    manifest = load_origin_treaty_source_specs(OFFICIAL_SOURCE_MANIFEST)
    profiles_by_agreement: dict[str, set[str]] = {}
    for source in manifest.sources:
        assert source.agreement_slug is not None
        assert source.parser_profile is not None
        profiles_by_agreement.setdefault(source.agreement_slug, set()).add(
            source.parser_profile
        )

    assert manifest.source_family == "origin_treaty_official_sources"
    assert len(manifest.sources) >= 17
    assert profiles_by_agreement.keys() >= EXPECTED_OFFICIAL_SOURCE_PROFILES.keys()
    for agreement_slug, expected_profiles in EXPECTED_OFFICIAL_SOURCE_PROFILES.items():
        assert profiles_by_agreement[agreement_slug] >= expected_profiles
    assert all(source.url.startswith("https://") for source in manifest.sources)
    assert all(source.filename for source in manifest.sources)
    assert all(source.source_title for source in manifest.sources)


def test_origin_treaty_parser_profiles_cover_official_source_manifest() -> None:
    """Official source parser profiles are registered with canonical agreement metadata."""
    choices = set(parser_profile_choices())
    for expected_profiles in EXPECTED_OFFICIAL_SOURCE_PROFILES.values():
        assert choices >= expected_profiles

    expected_profile_slugs = {
        profile: agreement_slug
        for agreement_slug, profiles in EXPECTED_OFFICIAL_SOURCE_PROFILES.items()
        for profile in profiles
    }
    for profile, agreement_slug in expected_profile_slugs.items():
        config = PARSER_PROFILE_CONFIGS[profile]
        assert config.slug == agreement_slug
        assert config.aliases
        assert config.psr_source_citation


@pytest.mark.asyncio
async def test_origin_treaty_url_capture_downloads_source_specs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """URL capture downloads official sources and records HTTP metadata."""

    async def fake_get(self: httpx.AsyncClient, url: str) -> httpx.Response:
        assert self.headers["User-Agent"] == "test-agent"
        request = httpx.Request("GET", url)
        return httpx.Response(
            200,
            content=b"<html><body>Official treaty source</body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    manifest = await capture_origin_treaty_source_urls(
        source_specs=[
            OriginTreatySourceSpec(
                url="https://example.test/ceta",
                agreement_slug="ceta",
                display_name="CETA",
                parser_profile="ceta",
                source_title="Comprehensive Economic and Trade Agreement",
                filename="ceta-official.html",
            )
        ],
        output_dir=tmp_path / "bronze",
        user_agent="test-agent",
    )

    captured = manifest.sources[0]
    captured_path = Path(captured.captured_path)
    assert captured.source_path == "https://example.test/ceta"
    assert captured.source_url == "https://example.test/ceta"
    assert captured.agreement_slug == "ceta"
    assert captured.display_name == "CETA"
    assert captured.parser_profile == "ceta"
    assert captured.content_type == "text/html; charset=utf-8"
    assert captured_path.name.startswith("ceta-official_")
    assert captured_path.suffix == ".html"
    assert captured_path.read_bytes() == b"<html><body>Official treaty source</body></html>"


@pytest.mark.asyncio
async def test_origin_treaty_url_capture_rejects_empty_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """URL capture fails closed when an official source returns no bytes."""

    async def fake_get(self: httpx.AsyncClient, url: str) -> httpx.Response:
        request = httpx.Request("GET", url)
        return httpx.Response(
            200,
            content=b"",
            headers={"content-type": "text/html; charset=utf-8"},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    with pytest.raises(ValueError, match="returned no content"):
        await capture_origin_treaty_source_urls(
            source_specs=[OriginTreatySourceSpec(url="https://example.test/empty")],
            output_dir=tmp_path / "bronze",
        )


def test_origin_treaty_bronze_manifest_supports_mixed_parser_profiles(
    tmp_path: Path,
) -> None:
    """Silver CLI applies per-source parser profiles from one bronze manifest."""
    bronze_dir = tmp_path / "bronze"
    ceta_manifest = capture_origin_treaty_sources(
        source_paths=[PROFILE_FIXTURES["ceta"][0]],
        output_dir=bronze_dir,
        agreement_slug="ceta",
        display_name="CETA",
        parser_profile="ceta",
    )
    japan_manifest = capture_origin_treaty_sources(
        source_paths=[PROFILE_FIXTURES["eu-japan"][0]],
        output_dir=bronze_dir,
        agreement_slug="eu_japan",
        display_name="EU-Japan Economic Partnership Agreement",
        parser_profile="eu-japan",
    )
    manifest = OriginTreatyBronzeManifest(
        sources=[*ceta_manifest.sources, *japan_manifest.sources]
    )
    manifest_path = bronze_dir / "origin_treaty_manifest.json"
    write_origin_treaty_manifest(manifest, manifest_path)
    output_path = tmp_path / "origin_treaties" / "agreements.json"

    completed = subprocess.run(
        [
            sys.executable,
            "tools/content_ingest/silver/normalize_origin_treaties.py",
            "--bronze-manifest",
            str(manifest_path),
            "--output",
            str(output_path),
            "--corpus-version",
            "mixed-profile-bronze-test",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )

    assert '"source_family": "origin_treaty"' in completed.stdout
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    agreements = {
        agreement["metadata"]["slug"]: agreement
        for agreement in payload["agreements"]
    }
    assert set(agreements) == {"ceta", "eu_japan"}
    assert agreements["ceta"]["coverage"]["status"] == "full"
    assert agreements["eu_japan"]["coverage"]["status"] == "full"
    assert agreements["ceta"]["psr_rules"][0]["citation_anchor"] == "ceta-row-1604"
    assert (
        agreements["eu_japan"]["psr_rules"][0]["citation_anchor"]
        == "japan-row-8703"
    )


def test_origin_treaty_silver_quality_gate_blocks_low_coverage(
    tmp_path: Path,
) -> None:
    """Minimum coverage gates emit blocked quality issues and fail the CLI."""
    text_path = tmp_path / "partial_treaty.txt"
    output_path = tmp_path / "origin_treaties" / "agreements.json"
    quality_path = tmp_path / "quality.json"
    text_path.write_text(
        "\n".join(
            [
                "agreement_slug: eu_gate_fixture",
                "display_name: EU Gate Fixture",
                "Article ORIG.1 - Definitions",
                "This article defines originating products.",
            ]
        ),
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "tools/content_ingest/silver/normalize_origin_treaties.py",
            str(text_path),
            "--output",
            str(output_path),
            "--report",
            str(quality_path),
            "--minimum-coverage-status",
            "full",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 1
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    assert quality["counts"]["quality_gate_failures"] == 1
    blocked = [issue for issue in quality["issues"] if issue["severity"] == "blocked"]
    assert blocked[0]["code"] == "eu_gate_fixture"
    assert blocked[0]["metadata"]["required_status"] == "full"


def test_origin_treaty_normalizer_cli_supports_parser_profiles(
    tmp_path: Path,
) -> None:
    """Silver CLI applies profile-specific treaty parsers to captured sources."""
    for profile, (fixture_path, slug, expected_range, alias, expected_anchor) in PROFILE_FIXTURES.items():
        output_path = tmp_path / profile / "origin_treaties" / "agreements.json"
        completed = subprocess.run(
            [
                sys.executable,
                "tools/content_ingest/silver/normalize_origin_treaties.py",
                str(fixture_path),
                "--parser-profile",
                profile,
                "--output",
                str(output_path),
                "--corpus-version",
                f"{profile}-cli-profile-test",
            ],
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            capture_output=True,
            text=True,
        )

        assert '"source_family": "origin_treaty"' in completed.stdout
        payload = json.loads(output_path.read_text(encoding="utf-8"))
        treaty = payload["agreements"][0]
        assert treaty["metadata"]["slug"] == slug
        assert treaty["coverage"]["status"] == "full"
        assert alias in treaty["aliases"]
        assert treaty["psr_rules"][0]["hs_range"] == expected_range
        assert treaty["psr_rules"][0]["citation_anchor"] == expected_anchor
