"""Tests for official TARIC measure normalization."""

import json
from pathlib import Path

from customs_assistant.core.content.taric_measures import (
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
