"""Tests for the regulatory content repository and bundle builder."""

import json
import sqlite3
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from customs_assistant.core.config import reset_config
from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.repository import ContentRepository
from customs_assistant.core.duty_service import TaricDutyService

SAMPLE_TARIC_MEASURES_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "silver"
    / "fixtures"
    / "taric_measures_sample.json"
)

SOAP_RESPONSE_WITH_PROHIBITION = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/"
                  xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Body>
      <goo:goodsMeasForWsResponse>
         <goo:measure>
            <goo:measureTypeId>277</goo:measureTypeId>
            <goo:goodsCode>8504403000</goo:goodsCode>
            <goo:countryCode>RU</goo:countryCode>
            <goo:regulationOjRef>OJ L 2022/567</goo:regulationOjRef>
         </goo:measure>
      </goo:goodsMeasForWsResponse>
   </soapenv:Body>
</soapenv:Envelope>"""


class _FakeHttpResponse:
    """Minimal async-client response fixture for TARIC warning fallback tests."""

    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


def _create_legacy_origin_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE agreements (
                slug TEXT PRIMARY KEY,
                name TEXT,
                parent_slug TEXT,
                effective_date TEXT
            );
            CREATE TABLE articles (
                id INTEGER PRIMARY KEY,
                agreement_slug TEXT,
                article TEXT,
                subtitle TEXT,
                text TEXT
            );
            CREATE TABLE hs_rules (
                agreement_slug TEXT,
                code TEXT,
                desc TEXT,
                rule TEXT,
                is_ex_rule INTEGER DEFAULT 0,
                PRIMARY KEY (agreement_slug, code)
            );
            CREATE TABLE core_articles (
                agreement_slug TEXT NOT NULL,
                article_type TEXT NOT NULL,
                text TEXT NOT NULL,
                PRIMARY KEY (agreement_slug, article_type)
            );
            """
        )
        conn.execute(
            "INSERT INTO agreements VALUES (?, ?, ?, ?)",
            ("uk_eu", "EU-UK Trade and Cooperation Agreement", None, "2021-01-01"),
        )
        conn.execute(
            "INSERT INTO articles VALUES (?, ?, ?, ?, ?)",
            (
                1,
                "uk_eu",
                "Article ORIG.2",
                "Originating products",
                "Products are originating when they satisfy the product-specific rules.",
            ),
        )
        conn.execute(
            "INSERT INTO hs_rules VALUES (?, ?, ?, ?, ?)",
            (
                "uk_eu",
                "0201-0202",
                "Meat of bovine animals",
                "All the animals of Chapter 1 shall be wholly obtained.",
                0,
            ),
        )
        conn.execute(
            "INSERT INTO core_articles VALUES (?, ?, ?)",
            ("uk_eu", "insufficient_operations", "Simple packing is insufficient."),
        )
        conn.commit()
    finally:
        conn.close()


def _create_note_fixtures(data_dir: Path) -> None:
    hs_dir = data_dir / "hs_notes"
    cn_dir = data_dir / "cn_notes"
    hs_dir.mkdir(parents=True, exist_ok=True)
    cn_dir.mkdir(parents=True, exist_ok=True)
    (hs_dir / "customs_hierarchy.json").write_text(
        json.dumps(
            [
                {
                    "chapters": [
                        {
                            "number": "2",
                            "title": "Meat and edible meat offal",
                            "legal_notes": "Chapter 2 legal note.",
                            "explanatory_notes": "",
                            "headings": [
                                {
                                    "code": "0202",
                                    "description": "Meat of bovine animals, frozen.",
                                    "explanatory_notes": "Heading 0202 explanatory note.",
                                    "subheadings": [
                                        {
                                            "code": "0202.30",
                                            "description": "Boneless.",
                                            "content": "Subheading 020230 note.",
                                        }
                                    ],
                                }
                            ],
                        }
                    ]
                }
            ]
        ),
        encoding="utf-8",
    )
    (cn_dir / "cn_notes_parsed.json").write_text(
        json.dumps(
            {
                "020230": [
                    {
                        "codes": "020230",
                        "note": "CN note for frozen boneless bovine meat.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def _create_taric_measure_fixture(data_dir: Path) -> None:
    taric_dir = data_dir / "taric_cache"
    taric_dir.mkdir(parents=True, exist_ok=True)
    (taric_dir / "processed_taric_level_10.json").write_text(
        json.dumps(
            [
                {
                    "code": "7213911000_0",
                    "short_code": "7213911000",
                    "description": (
                        "TN Definitive anti-dumping duty applies to the product "
                        "(OJ L 2023/1234). Manufacturer-specific exemptions may apply."
                    ),
                    "full_path": "72 > 7213 > 7213911000",
                },
                {
                    "code": "1701991000_0",
                    "short_code": "1701991000",
                    "description": (
                        "TN Entry under this subheading is subject to compliance with "
                        "the goods definitions and to presentation of an import licence "
                        "as laid down in the relevant Community provisions concerning "
                        "tariff quotas for certain sugar products."
                    ),
                    "full_path": "17 > 1701 > 1701991000",
                },
            ]
        ),
        encoding="utf-8",
    )


def _copy_structured_taric_measure_fixture(data_dir: Path) -> None:
    taric_dir = data_dir / "taric_measures"
    taric_dir.mkdir(parents=True, exist_ok=True)
    (taric_dir / "official_measures.json").write_text(
        SAMPLE_TARIC_MEASURES_FIXTURE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )


def _create_nested_official_taric_measure_fixture(data_dir: Path) -> None:
    taric_dir = data_dir / "taric_measures"
    taric_dir.mkdir(parents=True, exist_ok=True)
    (taric_dir / "official_measures.json").write_text(
        json.dumps(
            {
                "source": "nested official TARIC export",
                "measures": [
                    {
                        "measure": {
                            "sid": "nested-add-7318156890-cn-a777",
                            "measureType": {"id": 552, "description": "Anti-dumping duty"},
                            "goodsNomenclature": {"itemId": "7318156890"},
                            "geographicalArea": {"id": "CN", "description": "China"},
                            "additionalCode": {
                                "typeId": "A",
                                "code": "777",
                                "description": "Nested Fasteners Ltd",
                                "manufacturer": {"name": "Nested Fasteners Ltd"},
                            },
                            "validity": {"startDate": "2024-02-01", "endDate": "2029-01-31"},
                            "dutyExpression": {"formatted": "39.7 %"},
                            "measureGeneratingRegulation": {
                                "id": "R2024/0777",
                                "officialJournal": {"series": "L", "number": "2024/777", "page": "4"},
                                "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32024R0777",
                            },
                            "description": "Nested ADD measure for a named exporting producer.",
                        }
                    },
                    {
                        "measure": {
                            "sid": "nested-cvd-7318156890-cn-c778",
                            "measureType": {"id": 554, "description": "Countervailing duty"},
                            "goodsNomenclature": {"itemId": "7318156890"},
                            "geographicalArea": {"id": "CN", "description": "China"},
                            "additionalCode": {
                                "typeId": "C",
                                "code": "778",
                                "description": "All other companies",
                            },
                            "validityStartDate": "2024-02-01",
                            "dutyExpression": [{"amount": "8.4", "unit": "%"}],
                            "regulation": {
                                "id": "R2024/0778",
                                "oj": {"series": "L", "number": "2024/778"},
                            },
                            "description": "Nested CVD measure for non-sampled exporting producers.",
                        }
                    },
                    {
                        "measure": {
                            "sid": "nested-quota-1701991000-br-091235",
                            "measureType": {"id": 122, "description": "Tariff-rate quota"},
                            "goodsNomenclature": {"itemId": "1701991000"},
                            "geographicalArea": {"id": "BR", "description": "Brazil"},
                            "validityPeriod": {"startDate": "2026-01-01", "endDate": "2026-12-31"},
                            "dutyExpression": {"rate": "0 %"},
                            "quota": {
                                "orderNumber": "09.1235",
                                "balance": {"amount": "250000", "unitCode": "KGM"},
                            },
                            "measureGeneratingRegulation": {
                                "id": "R2026/1235",
                                "officialJournal": {"series": "L", "number": "2026/1235", "page": "12"},
                            },
                            "measureConditions": [
                                {
                                    "conditionCode": "B",
                                    "certificate": {
                                        "typeCode": "L",
                                        "code": "L001",
                                        "description": "Import licence AGRIM",
                                    },
                                    "action": {
                                        "code": "01",
                                        "description": "Presentation required",
                                    },
                                    "requirementText": "Presentation of a valid import licence.",
                                }
                            ],
                            "description": "Nested tariff quota with licence proof metadata.",
                        }
                    },
                ],
            }
        ),
        encoding="utf-8",
    )


def _create_applicability_taric_measure_fixture(data_dir: Path) -> None:
    taric_dir = data_dir / "taric_measures"
    taric_dir.mkdir(parents=True, exist_ok=True)
    (taric_dir / "official_measures.json").write_text(
        json.dumps(
            {
                "measures": [
                    {
                        "measure": {
                            "sid": "broad-active-except-ru",
                            "measureType": {"id": 277, "description": "Prohibition/restriction"},
                            "goodsNomenclature": {"itemId": "8504403000"},
                            "geographicalArea": {"id": "1011", "description": "ERGA OMNES"},
                            "excludedGeographicalAreas": [{"id": "RU", "description": "Russia"}],
                            "validity": {"startDate": "2026-01-01", "endDate": "2026-12-31"},
                            "documentTypeCode": "Y",
                            "documentCode": "Y901",
                            "documentDescription": "Proof that restriction does not apply",
                            "description": "Restriction applies unless proof document Y901 is declared.",
                        }
                    },
                    {
                        "measure": {
                            "sid": "expired-cn",
                            "measureType": {"id": 552, "description": "Anti-dumping duty"},
                            "goodsNomenclature": {"itemId": "8504403000"},
                            "geographicalArea": {"id": "CN", "description": "China"},
                            "additionalCode": {"typeId": "A", "code": "123"},
                            "validity": {"startDate": "2024-01-01", "endDate": "2025-12-31"},
                            "description": "Expired ADD measure.",
                        }
                    },
                    {
                        "measure": {
                            "sid": "future-cn",
                            "measureType": {"id": 552, "description": "Anti-dumping duty"},
                            "goodsNomenclature": {"itemId": "8504403000"},
                            "geographicalArea": {"id": "CN", "description": "China"},
                            "additionalCode": {"typeId": "A", "code": "124"},
                            "validity": {"startDate": "2027-01-01"},
                            "description": "Future ADD measure.",
                        }
                    },
                    {
                        "measure": {
                            "sid": "group-br-ar",
                            "measureType": {"id": 122, "description": "Tariff-rate quota"},
                            "goodsNomenclature": {"itemId": "8504403000"},
                            "geographicalArea": {
                                "id": "1031",
                                "description": "Fixture country group",
                                "members": [{"id": "BR"}, {"id": "AR"}],
                            },
                            "validity": {"startDate": "2026-01-01", "endDate": "2026-12-31"},
                            "quota": {"orderNumber": "09.7777"},
                        }
                    },
                ],
            }
        ),
        encoding="utf-8",
    )


def _create_joined_taric_measure_fixture(data_dir: Path) -> None:
    taric_dir = data_dir / "taric_measures"
    taric_dir.mkdir(parents=True, exist_ok=True)
    (taric_dir / "official_measures.json").write_text(
        json.dumps(
            {
                "source": "joined official TARIC export",
                "records": [
                    {
                        "measure_sid": "joined-add-7318156890-cn-a777",
                        "measure_type_id": 552,
                        "measure_type": "Anti-dumping duty",
                        "goods_nomenclature_code": "7318156890",
                        "goods_nomenclature_description": "Threaded fasteners of iron or steel",
                        "goods_nomenclature_level": "TARIC10",
                        "goods_nomenclature_parent_code": "73181568",
                        "goods_nomenclature_declarable": True,
                        "geographical_area_id": "CN",
                        "geographical_area_description": "China",
                        "additional_code_type_id": "A",
                        "additional_code": "777",
                        "additional_code_description": "Example Fasteners Ltd",
                        "valid_from": "2026-05-13",
                        "duty_expression": "39.7 %",
                        "regulation_id": "R2026/0777",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_content_bundle_builds_from_legacy_origin_fixture(tmp_path):
    """Bundle builder migrates legacy origin content into canonical tables."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")

    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    assert db_path.exists()
    assert manifest_path.exists()

    repo = ContentRepository(db_path, manifest_path)
    manifest = repo.get_manifest()
    assert manifest.corpus_version == "test-corpus"
    assert manifest.schema_version == "2"
    assert manifest.content_db_schema_version == "2"
    assert manifest.origin_chunk_count >= 1
    assert manifest.origin_fts_count == manifest.origin_chunk_count


def test_content_bundle_replaces_duplicate_origin_chunk_fts_rows(tmp_path: Path) -> None:
    """Duplicate stable chunks replace FTS rows instead of inflating counts."""
    data_dir = tmp_path / "data"
    treaty_dir = data_dir / "origin_treaties"
    treaty_dir.mkdir(parents=True)
    treaty_dir.joinpath("agreements.json").write_text(
        json.dumps(
            {
                "agreements": [
                    {
                        "metadata": {
                            "slug": "fixture_duplicate",
                            "display_name": "Fixture Duplicate Agreement",
                        },
                        "articles": [
                            {
                                "article_number": "Article 1",
                                "title": "Originating products",
                                "text": "Originating products must satisfy the protocol.",
                                "citation_anchor": "article-1",
                            },
                            {
                                "article_number": "Article 1",
                                "title": "Originating products",
                                "text": "Originating products must satisfy the protocol.",
                                "citation_anchor": "article-1",
                            },
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="duplicate-chunk-test",
    )

    repo = ContentRepository(db_path, manifest_path)
    manifest = repo.get_manifest()
    assert manifest.origin_fts_count == manifest.origin_chunk_count

    conn = sqlite3.connect(db_path)
    try:
        chunk_count = conn.execute(
            "SELECT COUNT(*) FROM origin_content_chunks WHERE agreement_slug = ?",
            ("fixture_duplicate",),
        ).fetchone()[0]
        fts_count = conn.execute(
            "SELECT COUNT(*) FROM origin_content_chunks_fts WHERE agreement_slug = ?",
            ("fixture_duplicate",),
        ).fetchone()[0]
    finally:
        conn.close()
    assert fts_count == chunk_count == 1


def test_content_repository_returns_origin_rules_and_articles(tmp_path):
    """Repository resolves PSRs, articles, core rules, and coverage."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    repo = ContentRepository(db_path, manifest_path)

    rules = repo.get_origin_rules("uk_eu", "020230")
    assert len(rules) == 1
    assert rules[0].hs_range == "0201-0202"
    assert "wholly obtained" in rules[0].rule_text

    articles = repo.get_agreement_articles("uk_eu", query="originating products")
    assert len(articles) == 1
    assert articles[0].article_number == "Article ORIG.2"

    assert repo.resolve_agreement_alias("United Kingdom") == "uk_eu"
    chunks = repo.search_origin_chunks(
        "originating products",
        agreement_slug="uk_eu",
        content_types=["article"],
    )
    assert chunks
    assert chunks[0].agreement_slug == "uk_eu"
    assert chunks[0].content_type == "article"
    assert "originating" in chunks[0].text.lower()
    assert repo.get_origin_chunk(chunks[0].chunk_id) is not None

    core = repo.get_origin_core_rules("uk_eu")
    assert core.insufficient_operations == "Simple packing is insufficient."

    coverage = repo.get_agreement_coverage("uk_eu")
    assert coverage.status == "full"
    assert coverage.missing_categories == []


def test_content_repository_returns_nomenclature_and_notes(tmp_path):
    """Bundle builder exposes HS/CN notes through the repository."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _create_note_fixtures(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    repo = ContentRepository(db_path, manifest_path)

    context = repo.get_nomenclature_context("020230")
    assert context is not None
    assert context.code == "020230"
    assert context.description == "Boneless."

    children = repo.get_nomenclature_children("0202")
    assert [(child.code, child.parent_code) for child in children] == [("020230", "0202")]

    hs_notes = repo.get_explanatory_notes("020230", note_type="HS")
    assert any("Subheading 020230" in note.text for note in hs_notes)

    cn_notes = repo.get_explanatory_notes("020230", note_type="CN")
    assert cn_notes[0].text == "CN note for frozen boneless bovine meat."


def test_content_repository_returns_taric_measures(tmp_path):
    """Bundle builder exposes TARIC measure notes as structured records."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _create_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    repo = ContentRepository(db_path, manifest_path)
    anti_dumping = repo.get_taric_measures("7213911000")
    assert anti_dumping
    assert anti_dumping[0].measure_type == "Anti-dumping duty"
    assert anti_dumping[0].measure_type_id == 552
    assert anti_dumping[0].regulation_oj_ref == "OJ L 2023/1234"

    quota = repo.get_taric_measures("1701991000")
    labels = {measure.measure_type for measure in quota}
    assert "Tariff-rate quota" in labels
    assert "Prohibition/restriction" in labels


def test_content_repository_returns_structured_taric_measure_metadata(tmp_path):
    """Bundle builder exposes official-style TARIC measure metadata."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _copy_structured_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    repo = ContentRepository(db_path, manifest_path)

    anti_dumping = repo.get_taric_measures("7213911000", origin_country="CN")
    assert anti_dumping
    assert anti_dumping[0].measure_type_id == 552
    assert anti_dumping[0].origin_country == "CN"
    assert anti_dumping[0].additional_code == "A999"
    assert anti_dumping[0].additional_code_description == "Example Steel Co. Ltd"
    assert anti_dumping[0].manufacturer_required is True
    assert anti_dumping[0].valid_from == date(2023, 7, 1)
    assert anti_dumping[0].valid_to == date(2028, 6, 30)
    assert anti_dumping[0].duty_expression == "17.7 %"
    assert anti_dumping[0].regulation_id == "R2023/1234"
    assert anti_dumping[0].regulation_oj_ref == "OJ L 2023/1234"
    assert anti_dumping[0].metadata["manufacturer_name"] == "Example Steel Co. Ltd"

    assert repo.get_taric_measures("7213911000", origin_country="US") == []

    quota = repo.get_taric_measures("1701991000", origin_country="BR")
    assert quota
    assert quota[0].measure_type == "Tariff-rate quota"
    assert quota[0].quota_order_number == "09.1234"
    assert quota[0].document_type_code == "L"
    assert quota[0].document_code == "L001"
    assert quota[0].licence_required is True
    assert quota[0].metadata["quota_balance"] == "100000"


def test_content_repository_preserves_nested_official_taric_measure_metadata(tmp_path):
    """Nested official-style TARIC records survive SQLite and repository reads."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _create_nested_official_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        quota_row = conn.execute(
            "SELECT quota_metadata FROM taric_measures WHERE code = ? AND origin_country = ?",
            ("1701991000", "BR"),
        ).fetchone()
        quota_metadata = json.loads(quota_row["quota_metadata"])
    finally:
        conn.close()

    assert quota_metadata["quota_order_number"] == "09.1235"
    assert quota_metadata["quota_balance"] == "250000"
    assert quota_metadata["quota_unit"] == "KGM"
    assert quota_metadata["regulation_oj_ref"] == "OJ L 2026/1235, p. 12"
    assert quota_metadata["document_code"] == "L001"
    assert quota_metadata["licence_required"] is True
    assert quota_metadata["proof_required"] is True
    assert quota_metadata["conditions"][0]["condition_code"] == "B"
    assert quota_metadata["conditions"][0]["action_description"] == "Presentation required"

    repo = ContentRepository(db_path, manifest_path)

    cn_measures = repo.get_taric_measures("7318156890", origin_country="CN")
    by_type = {measure.measure_type_id: measure for measure in cn_measures}
    assert by_type[552].additional_code == "A777"
    assert by_type[552].additional_code_description == "Nested Fasteners Ltd"
    assert by_type[552].manufacturer_required is True
    assert by_type[552].metadata["manufacturer_name"] == "Nested Fasteners Ltd"
    assert by_type[552].regulation_oj_ref == "OJ L 2024/777, p. 4"
    assert by_type[552].valid_from == date(2024, 2, 1)
    assert by_type[554].additional_code == "C778"
    assert by_type[554].manufacturer_required is True
    assert by_type[554].duty_expression == "8.4 %"
    assert repo.get_taric_measures("7318156890", origin_country="US") == []

    quota = repo.get_taric_measures("1701991000", origin_country="BR")[0]
    assert quota.quota_order_number == "09.1235"
    assert quota.document_type_code == "L"
    assert quota.document_code == "L001"
    assert quota.licence_required is True
    assert quota.metadata["conditions"][0]["document_code"] == "L001"


def test_content_repository_filters_taric_measures_by_applicability(tmp_path):
    """Repository applies date, country, exclusion, group, and additional-code filters."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _create_applicability_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    repo = ContentRepository(db_path, manifest_path)
    reference_date = date(2026, 5, 19)

    china_measures = repo.get_taric_measures(
        "8504403000",
        origin_country="CN",
        reference_date=reference_date,
    )
    assert [measure.metadata["measure_sid"] for measure in china_measures] == [
        "broad-active-except-ru"
    ]
    assert china_measures[0].document_code == "Y901"
    assert china_measures[0].metadata["proof_required"] is True

    assert (
        repo.get_taric_measures(
            "8504403000",
            origin_country="RU",
            reference_date=reference_date,
        )
        == []
    )

    brazil_measures = repo.get_taric_measures(
        "8504403000",
        origin_country="BR",
        reference_date=reference_date,
    )
    assert [measure.metadata["measure_sid"] for measure in brazil_measures] == [
        "broad-active-except-ru",
        "group-br-ar",
    ]

    assert repo.get_taric_measures(
        "8504403000",
        origin_country="CN",
        reference_date=date(2027, 5, 19),
        additional_code="A124",
    )[0].metadata["measure_sid"] == "future-cn"


def test_content_repository_exposes_taric_relationship_metadata(tmp_path: Path) -> None:
    """Repository returns goods, area, additional-code, and declarability joins."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _create_joined_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="joined-taric-relationships",
    )

    repo = ContentRepository(db_path, manifest_path)

    measure = repo.get_taric_measures("7318156890", origin_country="CN")[0]

    assert measure.goods_description == "Threaded fasteners of iron or steel"
    assert measure.goods_level == "TARIC10"
    assert measure.goods_parent_code == "73181568"
    assert measure.declarable is True
    assert measure.geographical_area_description == "China"
    assert measure.additional_code_description == "Example Fasteners Ltd"
    assert measure.metadata["goods_nomenclature_declarable"] is True


@pytest.mark.asyncio
async def test_taric_duty_service_uses_content_bundle_for_warnings(tmp_path, monkeypatch):
    """Duty service resolves regulatory warnings from the content bundle first."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _copy_structured_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-corpus",
    )

    monkeypatch.setenv("CUSTOMS_REGULATORY_CONTENT_DB", str(db_path))
    monkeypatch.setenv("CUSTOMS_REGULATORY_CONTENT_MANIFEST", str(manifest_path))
    reset_config()
    service = TaricDutyService()

    with patch.object(service, "get_duty_rate", new_callable=AsyncMock, return_value=None), patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        side_effect=AssertionError("network fallback should not run"),
    ):
        warnings = await service._fetch_regulatory_warnings("7213911000", "CN")
        quota_warnings = await service._fetch_regulatory_warnings("1701991000", "BR")
        measure_risks = await service.get_taric_measure_risks("1701991000", "BR")

    assert warnings
    assert warnings[0].measure_type_id == 552
    assert warnings[0].label == "Anti-dumping duty"
    assert warnings[0].risk_category == "add_cvd"
    assert warnings[0].manufacturer_required is True
    assert warnings[0].additional_code_required is True
    assert warnings[0].manual_signoff_required is True
    assert "manufacturer" in warnings[0].review_fields
    assert warnings[0].origin_country == "CN"
    assert warnings[0].additional_code == "A999"
    assert warnings[0].manufacturer_required is True
    assert warnings[0].valid_from == date(2023, 7, 1)
    assert warnings[0].valid_to == date(2028, 6, 30)
    assert warnings[0].duty_expression == "17.7 %"
    assert warnings[0].metadata["regulation_id"] == "R2023/1234"

    assert quota_warnings[0].quota_order_number == "09.1234"
    assert quota_warnings[0].document_code == "L001"
    assert quota_warnings[0].licence_required is True
    assert measure_risks[0].risk_category == "quota"
    assert measure_risks[0].quota is not None
    assert measure_risks[0].quota.order_number == "09.1234"
    assert str(measure_risks[0].quota.balance) == "100000"
    assert measure_risks[0].quota.unit == "KGM"
    assert measure_risks[0].licence_or_restriction is not None
    assert measure_risks[0].licence_or_restriction.document_code == "L001"
    assert measure_risks[0].review_fields == [
        "quota_claimed",
        "proof_or_licence_present",
        "manual_signoff",
    ]


@pytest.mark.asyncio
async def test_taric_duty_service_falls_back_when_content_slice_has_no_match(
    tmp_path,
    monkeypatch,
):
    """Empty content results do not suppress live TARIC warning fallback."""
    data_dir = tmp_path / "data"
    _create_legacy_origin_db(data_dir / "origin_rules" / "origin.db")
    _copy_structured_taric_measure_fixture(data_dir)
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="partial-taric-slice",
    )

    monkeypatch.setenv("CUSTOMS_REGULATORY_CONTENT_DB", str(db_path))
    monkeypatch.setenv("CUSTOMS_REGULATORY_CONTENT_MANIFEST", str(manifest_path))
    reset_config()
    service = TaricDutyService()

    with patch(
        "httpx.AsyncClient.post",
        new_callable=AsyncMock,
        return_value=_FakeHttpResponse(SOAP_RESPONSE_WITH_PROHIBITION),
    ) as post_mock:
        warnings = await service._fetch_regulatory_warnings("9999999999", "RU")

    assert post_mock.await_count == 1
    assert len(warnings) == 1
    assert warnings[0].measure_type_id == 277
    assert warnings[0].risk_category == "restriction"
    assert warnings[0].regulation_oj_ref == "OJ L 2022/567"


def test_agreement_coverage_reports_metadata_only_for_static_stub(tmp_path):
    """Static agreements without PSR/article loads are marked metadata-only."""
    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=tmp_path / "empty-data",
        corpus_version="test-corpus",
    )

    repo = ContentRepository(db_path, manifest_path)
    coverage = repo.get_agreement_coverage("ceta")

    assert coverage.status == "metadata-only"
    assert "articles" in coverage.missing_categories
    assert "psr_rules" in coverage.missing_categories
