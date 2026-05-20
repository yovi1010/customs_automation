"""Tests for official TARIC measure normalization."""

import json
from pathlib import Path

from customs_assistant.core.content.taric_measures import (
    normalize_structured_taric_measure_file,
    normalize_structured_taric_measure_payload,
)


def test_taric_measure_normalizer_reports_compliance_coverage() -> None:
    """Official-style measures normalize and report production-relevant counts."""
    payload = {
        "measures": [
            {
                "measure": {
                    "sid": "add-1",
                    "measureType": {"id": 552, "description": "Anti-dumping duty"},
                    "goodsNomenclature": {"itemId": "7318156890"},
                    "geographicalArea": {"id": "CN", "description": "China"},
                    "additionalCode": {
                        "typeId": "A",
                        "code": "123",
                        "description": "Example Manufacturer",
                    },
                    "validity": {"startDate": "2025-01-01"},
                    "dutyExpression": {"formatted": "39.7 %"},
                    "measureGeneratingRegulation": {
                        "id": "R2025/123",
                        "officialJournal": {"series": "L", "number": "2025/123"},
                    },
                }
            },
            {
                "measure": {
                    "sid": "quota-1",
                    "measureType": {"id": 122, "description": "Tariff-rate quota"},
                    "goodsNomenclature": {"itemId": "1701991000"},
                    "geographicalArea": {"id": "BR", "description": "Brazil"},
                    "validity": {"startDate": "2026-01-01"},
                    "quota": {"orderNumber": "09.1234", "balance": {"amount": "100", "unitCode": "KGM"}},
                    "measureConditions": [
                        {
                            "certificate": {
                                "typeCode": "L",
                                "code": "L001",
                                "description": "Import licence",
                            },
                            "requirementText": "Presentation of a valid certificate.",
                        }
                    ],
                }
            },
            {"measureType": {"description": "Broken"}},
            "not-an-object",
        ]
    }

    result = normalize_structured_taric_measure_payload(payload, source="official.json")

    assert len(result.records) == 2
    assert result.report.source == "official.json"
    assert result.report.total_records == 4
    assert result.report.valid_records == 2
    assert result.report.invalid_records == 2
    assert result.report.measure_type_counts == {"122": 1, "552": 1}
    assert result.report.add_cvd_count == 1
    assert result.report.quota_count == 1
    assert result.report.licence_required_count == 1
    assert result.report.proof_required_count == 1
    assert result.report.manufacturer_required_count == 1
    assert result.records[0]["additional_code"] == "123"


def test_normalize_taric_measures_cli_writes_output_and_report(tmp_path: Path) -> None:
    """The silver CLI writes canonical official_measures JSON and reports."""
    input_path = tmp_path / "raw.json"
    output_path = tmp_path / "official_measures.json"
    report_path = tmp_path / "report.json"
    input_path.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "measure_type_id": 554,
                        "measure_type": "Countervailing duty",
                        "goods_nomenclature_code": "7318156890",
                        "geographical_area_id": "CN",
                        "additional_code_type_id": "C",
                        "additional_code": "778",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    from tools.content_ingest.silver import normalize_taric_measures

    original_argv = normalize_taric_measures.sys.argv
    try:
        normalize_taric_measures.sys.argv = [
            "normalize_taric_measures.py",
            str(input_path),
            "--output",
            str(output_path),
            "--report",
            str(report_path),
        ]
        assert normalize_taric_measures.main() == 0
    finally:
        normalize_taric_measures.sys.argv = original_argv

    output_payload = json.loads(output_path.read_text(encoding="utf-8"))
    report_payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert output_payload["records"][0]["measure_type_id"] == 554
    assert report_payload["valid_records"] == 1
    assert report_payload["measure_type_counts"] == {"554": 1}
    assert report_payload["additional_code_count"] == 1


def test_taric_measure_normalizer_reads_official_xml(tmp_path: Path) -> None:
    """Official-style XML measure exports are normalized without a JSON pre-step."""
    input_path = tmp_path / "official_measures.xml"
    input_path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<taric>
  <measure>
    <sid>xml-add-1</sid>
    <measureType>
      <id>552</id>
      <description>Anti-dumping duty</description>
    </measureType>
    <goodsNomenclature>
      <goodsNomenclatureItemId>7318156890</goodsNomenclatureItemId>
    </goodsNomenclature>
    <geographicalArea>
      <id>CN</id>
      <description>China</description>
    </geographicalArea>
    <additionalCode>
      <typeId>A</typeId>
      <additionalCodeId>123</additionalCodeId>
      <description>Example Manufacturer</description>
    </additionalCode>
    <validity>
      <startDate>2026-01-01</startDate>
    </validity>
    <measureGeneratingRegulation>
      <id>R2026/123</id>
      <officialJournal>
        <series>L</series>
        <number>2026/123</number>
        <page>7</page>
      </officialJournal>
    </measureGeneratingRegulation>
    <dutyExpression>
      <formatted>39.7 %</formatted>
    </dutyExpression>
  </measure>
  <measure>
    <sid>xml-quota-1</sid>
    <measureType>
      <id>122</id>
      <description>Tariff-rate quota</description>
    </measureType>
    <goodsNomenclature>
      <itemId>1701991000</itemId>
    </goodsNomenclature>
    <geographicalArea>
      <id>1031</id>
      <members>
        <country><id>BR</id></country>
        <country><id>AR</id></country>
      </members>
    </geographicalArea>
    <excludedGeographicalAreas>
      <country><id>RU</id></country>
    </excludedGeographicalAreas>
    <validity>
      <startDate>2026-01-01</startDate>
    </validity>
    <quota>
      <orderNumber>09.1234</orderNumber>
      <balance>
        <amount>100</amount>
        <unitCode>KGM</unitCode>
      </balance>
    </quota>
    <measureConditions>
      <certificate>
        <typeCode>L</typeCode>
        <code>L001</code>
        <description>Import licence</description>
      </certificate>
      <requirementText>Presentation of a valid certificate.</requirementText>
    </measureConditions>
  </measure>
</taric>
""",
        encoding="utf-8",
    )

    result = normalize_structured_taric_measure_file(input_path)

    assert result.report.total_records == 2
    assert result.report.valid_records == 2
    assert result.report.add_cvd_count == 1
    assert result.report.quota_count == 1
    assert result.report.additional_code_count == 1
    assert result.report.condition_count == 1
    assert result.report.document_condition_count == 1
    assert result.report.quota_metadata_count == 1
    assert result.report.geographical_group_member_count == 2
    assert result.report.geographical_exclusion_count == 1
    assert result.records[0]["goods_nomenclature_code"] == "7318156890"
    assert result.records[0]["regulation_oj_ref"] == "OJ L 2026/123, p. 7"
    assert result.records[1]["geographical_area_members"] == ["BR", "AR"]
    assert result.records[1]["excluded_countries"] == ["RU"]


def test_taric_measure_normalizer_preserves_applicability_metadata() -> None:
    """Official geographical scopes, exclusions, and proof fields are normalized."""
    payload = {
        "measures": [
            {
                "measure": {
                    "measureType": {"id": 277, "description": "Prohibition/restriction"},
                    "goodsNomenclature": {"itemId": "8504403000"},
                    "geographicalArea": {
                        "id": "1031",
                        "description": "Fixture country group",
                        "members": [{"id": "BR"}, {"id": "AR"}],
                    },
                    "excludedGeographicalAreas": [{"id": "RU"}],
                    "documentTypeCode": "Y",
                    "documentCode": "Y901",
                    "documentDescription": "Proof that restriction does not apply",
                }
            },
            {
                "measure": {
                    "measureType": {"id": 122, "description": "Tariff-rate quota"},
                    "goodsNomenclature": {"itemId": "1701991000"},
                    "geographicalArea": {"id": "BR"},
                    "documentTypeCode": "L",
                    "documentCode": "L001",
                    "documentDescription": "Import licence AGRIM",
                }
            }
        ]
    }

    result = normalize_structured_taric_measure_payload(payload, source="official.json")

    assert result.report.valid_records == 2
    assert result.report.proof_required_count == 2
    assert result.report.licence_required_count == 1
    record = result.records[0]
    assert record["geographical_area_members"] == ["BR", "AR"]
    assert record["excluded_countries"] == ["RU"]
    assert record["document_code"] == "Y901"


def test_taric_measure_normalizer_emits_exposure_and_source_metadata() -> None:
    """Canonical records expose review flags and source/fetch provenance."""
    payload = {
        "source_metadata": {
            "source_url": "https://example.test/dds2/taric/measures.jsp",
            "language": "en",
            "checksum_sha256": "abc123",
            "query": {
                "taric_code": "7213911000",
                "simulation_date": "2026-05-20",
                "area": "CN",
            },
        },
        "measures": [
            {
                "measure": {
                    "sid": "add-2",
                    "measureType": {"id": 552, "description": "Anti-dumping duty"},
                    "goodsNomenclature": {"itemId": "7213911000"},
                    "geographicalArea": {"id": "CN", "description": "China"},
                    "additionalCodeType": {"id": "A"},
                    "additionalCode": {
                        "additionalCodeId": "999",
                        "description": "Example Steel Co.",
                    },
                    "validityStartDate": "2026-01-01",
                    "measureGeneratingRegulation": {
                        "id": "R2026/123",
                        "officialJournal": {"series": "L", "number": "2026/123"},
                    },
                }
            }
        ],
    }

    result = normalize_structured_taric_measure_payload(payload, source="raw-official.json")

    assert result.report.source_metadata_count == 1
    record = result.records[0]
    assert record["add_cvd_exposure"] is True
    assert record["risk_category"] == "add_cvd"
    assert record["manufacturer_required"] is True
    assert record["additional_taric_code"] == "A999"
    assert record["regulation_oj_ref"] == "OJ L 2026/123"
    assert record["country_applicability"]["geographical_area_id"] == "CN"
    assert record["source_metadata"]["source_file"] == "raw-official.json"
    assert record["source_metadata"]["source_url"] == "https://example.test/dds2/taric/measures.jsp"
    assert record["source_metadata"]["source_record_index"] == 0
    assert record["source_metadata"]["query"]["taric_code"] == "7213911000"
