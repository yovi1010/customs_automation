"""Tests for TARIC XLSX export package normalization."""

from __future__ import annotations

import json
import re
import sys
import zipfile
from typing import TYPE_CHECKING

from openpyxl import Workbook

from customs_assistant.core.content.taric_xlsx import normalize_taric_xlsx_package

if TYPE_CHECKING:
    from pathlib import Path


def test_taric_xlsx_package_normalizes_measures_and_relationships(tmp_path: Path) -> None:
    """TARIC XLSX tables join into canonical official measure records."""

    package_path = _build_taric_xlsx_package(tmp_path)

    result = normalize_taric_xlsx_package(package_path)

    assert result.report.valid_records == 2
    assert result.report.invalid_records == 0
    assert result.report.measure_type_counts == {"122": 1, "552": 1}
    assert result.report.add_cvd_count == 1
    assert result.report.quota_count == 1
    assert result.report.condition_count == 1
    assert result.report.document_condition_count == 1
    assert result.package_summary.measure_count == 2
    assert result.package_summary.condition_count == 1
    assert result.package_summary.measure_footnote_count == 1
    assert result.package_summary.goods_nomenclature_count == 4
    assert result.package_summary.declarable_goods_count == 2
    assert result.package_summary.geographical_area_count == 2
    assert result.package_summary.measure_nomenclature_join_count == 2
    assert result.package_summary.measure_geographical_area_join_count == 2
    assert result.package_summary.orphan_condition_count == 0
    assert result.package_summary.orphan_footnote_count == 0

    add_record = result.records[0]
    assert add_record["goods_nomenclature_code"] == "7318156890"
    assert add_record["goods_nomenclature_description"] == "Threaded fasteners of iron or steel"
    assert add_record["goods_nomenclature_level"] == "TARIC10"
    assert add_record["goods_nomenclature_parent_code"] == "73181568"
    assert add_record["goods_nomenclature_declarable"] is True
    assert add_record["geographical_area_description"] == "China"
    assert add_record["additional_taric_code"] == "A123"
    assert add_record["additional_code_description"] == "Example Fasteners Ltd"
    assert add_record["regulation_id"] == "R2026/123"
    assert add_record["valid_from"] == "2026-05-13"
    assert add_record["source_metadata"]["query"]["publication_action"] == "INSERT"
    assert add_record["source_metadata"]["relationships"]["goods_nomenclature_joined"] is True
    assert (
        add_record["source_metadata"]["relationships"]["goods_nomenclature_source_workbook"]
        == "Goods_Nomenclature_20260519_1915.xlsx"
    )
    assert (
        add_record["source_metadata"]["relationships"]["geographical_area_source_workbook"]
        == "Geographical_Areas_20260519_1915.xlsx"
    )
    assert add_record["footnotes"][0]["description"] == "Anti-dumping footnote"

    quota_record = result.records[1]
    assert quota_record["goods_nomenclature_description"] == "Refined sugar"
    assert quota_record["geographical_area_description"] == "Brazil"
    assert quota_record["quota_order_number"] == "09.1234"
    assert quota_record["document_type_code"] == "L"
    assert quota_record["document_code"] == "L001"
    assert quota_record["conditions"][0]["description"] == "Import licence AGRIM"


def test_taric_xlsx_cli_writes_official_measures_payload(tmp_path: Path) -> None:
    """The silver XLSX CLI writes the normal content-ingest contract."""

    package_path = _build_taric_xlsx_package(tmp_path)
    output_path = tmp_path / "official_measures.json"
    report_path = tmp_path / "report.json"

    from tools.content_ingest.silver import normalize_taric_xlsx_export

    original_argv = sys.argv
    try:
        sys.argv = [
            "normalize_taric_xlsx_export.py",
            str(package_path),
            "--output",
            str(output_path),
            "--report",
            str(report_path),
        ]
        assert normalize_taric_xlsx_export.main() == 0
    finally:
        sys.argv = original_argv

    output_payload = json.loads(output_path.read_text(encoding="utf-8"))
    report_payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert output_payload["source_family"] == "taric_official_measures"
    assert len(output_payload["records"]) == 2
    assert report_payload["valid_records"] == 2
    assert report_payload["package_summary"]["measure_count"] == 2


def test_taric_xlsx_package_accepts_official_baseline_headers(tmp_path: Path) -> None:
    """May 2026-style baseline headers normalize into official measure records."""

    files = {
        "Duties Import 01-99.xlsx": (
            "Duties Import 01-99",
            [
                [
                    "Goods code",
                    "Add code",
                    "Order No.",
                    "Start date",
                    "End date",
                    "RED_IND",
                    "Origin",
                    "Measure type",
                    "Legal base",
                    "Duty",
                    "Origin code",
                    "Meas. type code",
                    "Description",
                ],
                [
                    "7318156890",
                    "A123",
                    "",
                    "13-05-2026",
                    "",
                    "",
                    "",
                    "Anti-dumping duty",
                    "Regulation 2026/123",
                    "39.7 % ",
                    "CN",
                    "552",
                    "Measure row text must not become area description",
                ],
            ],
        ),
        "Measure conditions.xlsx": (
            "Measure conditions",
            [
                [
                    "Goods code",
                    "Add code",
                    "Order No.",
                    "Start date",
                    "End date",
                    "Origin code",
                    "Meas. type code",
                    "Meas. cond",
                    "Sequence",
                    "Certificate",
                    "Cond. amount",
                    "Mon. unit",
                    "Meas. unit",
                    "Meas. unit qual",
                    "Meas. action",
                ],
                [
                    "7318156890",
                    "A123",
                    "",
                    "13-05-2026",
                    "",
                    "CN",
                    "552",
                    "B",
                    "1",
                    "L001",
                    "",
                    "",
                    "",
                    "",
                    "01",
                ],
            ],
        ),
        "Measure footnotes.xlsx": (
            "Measure footnotes",
            [
                [
                    "Goods code",
                    "Add code",
                    "Order No.",
                    "Origin code",
                    "Start date",
                    "End date",
                    "Meas. type code",
                    "Origin",
                    "Measure type",
                    "Footnote",
                ],
                [
                    "7318156890",
                    "A123",
                    "",
                    "CN",
                    "13-05-2026",
                    "",
                    "552",
                    "China",
                    "Anti-dumping duty",
                    "CD001",
                ],
            ],
        ),
        "Additional codes descriptions.xlsx": (
            "Additional codes descriptions",
            [
                ["Add code", "Language", "Description", "Start date", "Descr. start date", "End date"],
                ["A123", "EN", "Example Fasteners Ltd", "", "", ""],
            ],
        ),
        "Box 44 codes of the SAD.xlsx": (
            "Export Worksheet",
            [
                [
                    "Certificate code",
                    "Language",
                    "Description",
                    "Start date",
                    "Description start date",
                    "End date",
                ],
                ["L001", "EN", "Import licence AGRIM", "", "", ""],
            ],
        ),
        "Footnotes descriptions.xlsx": (
            "Footnotes descriptions",
            [
                ["Footnote", "Language", "Description", "Start date", "Descr. start date", "End date"],
                ["CD001", "EN", "Anti-dumping footnote", "", "", ""],
            ],
        ),
        "Geographical areas.xlsx": (
            "Geographical areas",
            [
                ["Geographical area id", "Language", "Description", "Start date", "End date"],
                ["CN", "EN", "People's Republic of China", "", ""],
            ],
        ),
    }
    for filename, (sheet_name, rows) in files.items():
        _write_workbook(tmp_path / filename, sheet_name, rows)
    _force_sheet_dimension_a1(tmp_path / "Box 44 codes of the SAD.xlsx")

    result = normalize_taric_xlsx_package(tmp_path)

    assert result.report.valid_records == 1
    assert result.report.condition_count == 1
    assert result.package_summary.measure_count == 1
    record = result.records[0]
    assert record["goods_nomenclature_code"] == "7318156890"
    assert record["measure_type_id"] == 552
    assert record["geographical_area_id"] == "CN"
    assert record["geographical_area_description"] == "People's Republic of China"
    assert record["additional_taric_code"] == "A123"
    assert record["additional_code_description"] == "Example Fasteners Ltd"
    assert record["valid_from"] == "2026-05-13"
    assert record["duty_expression"] == "39.7 %"
    assert record["document_code"] == "L001"
    assert record["conditions"][0]["description"] == "Import licence AGRIM"
    assert record["footnotes"][0]["description"] == "Anti-dumping footnote"


def _build_taric_xlsx_package(tmp_path: Path) -> Path:
    files = {
        "Measures_20260519_1915.xlsx": (
            "Measures",
            [
                [
                    "GOODS CODE",
                    "ADD_CODE",
                    "ORD_NUMB",
                    "START_DATE",
                    "DESCR_START_DATE",
                    "END_DATE",
                    "RED_IND",
                    "REGULATION",
                    "DUTY",
                    "GEOGR_AREA",
                    "MEAS_TYP_ID",
                    "PUBLISH",
                    "REC_SEQ_NUM",
                ],
                [
                    "7318156890",
                    "A123",
                    "",
                    "13/05/2026 00:00",
                    "",
                    "",
                    "",
                    "REGULATION R2026/123",
                    "39.7 %",
                    "CN",
                    "552",
                    "INSERT",
                    "1",
                ],
                [
                    "1701991000",
                    "",
                    "091234",
                    "13/05/2026 00:00",
                    "",
                    "",
                    "",
                    "REGULATION R2026/456",
                    "0 %",
                    "BR",
                    "122",
                    "INSERT",
                    "2",
                ],
            ],
        ),
        "Measure_Conditions_20260519_1915.xlsx": (
            "Measure_Conditions",
            [
                [
                    "GOODS CODE",
                    "ADD_CODE",
                    "ORDER_NUM",
                    "START_DATE",
                    "END_DATE",
                    "ORIGIN",
                    "MEAS_TYPE",
                    "MEAS_COND_CODE",
                    "MEAS_COND_SEQ",
                    "CERTIFICATE",
                    "COND_AMOUNT",
                    "COND_MON_UNIT",
                    "COND_MEAS_UNIT",
                    "COND_MEAS_UNIT_QUAL",
                    "MEAS_ACT_CODE",
                    "PUBLISH",
                    "REC_SEQ_NUM",
                ],
                [
                    "1701991000",
                    "",
                    "091234",
                    "13/05/2026 00:00",
                    "",
                    "BR",
                    "122",
                    "B",
                    "1",
                    "L001",
                    "",
                    "",
                    "",
                    "",
                    "01",
                    "INSERT",
                    "3",
                ],
            ],
        ),
        "Measure_Footnotes_20260519_1915.xlsx": (
            "Measure_Footnotes",
            [
                [
                    "GOODS CODE",
                    "ADD_CODE",
                    "ORDER_NUM",
                    "START_DATE",
                    "END_DATE",
                    "ORIGIN_CODE",
                    "MEAS_TYPE",
                    "FOOTNOTE",
                    "PUBLISH",
                    "REC_SEQ_NUM",
                ],
                [
                    "7318156890",
                    "A123",
                    "",
                    "13/05/2026 00:00",
                    "",
                    "CN",
                    "552",
                    "CD001",
                    "INSERT",
                    "4",
                ],
            ],
        ),
        "Add_Codes_20260519_1915.xlsx": (
            "Add_Codes",
            [
                [
                    "ADD_CODE",
                    "LANG_COD",
                    "DESCR_TEXT",
                    "PUBLISH",
                    "START_DATE",
                    "END_DATE",
                    "DESCR_START_DATE",
                    "REC_SEQ_NUM",
                ],
                ["A123", "EN", "Example Fasteners Ltd", "INSERT", "", "", "", "5"],
            ],
        ),
        "Certificates_20260519_1915.xlsx": (
            "Certificates",
            [
                [
                    "CERTIFICATE",
                    "LANG_COD",
                    "DESCR",
                    "PUBLISH",
                    "START_DATE",
                    "END_DATE",
                    "DESCR_START_DATE",
                    "REC_SEQ_NUM",
                ],
                ["L001", "EN", "Import licence AGRIM", "INSERT", "", "", "", "6"],
            ],
        ),
        "Footnotes_20260519_1915.xlsx": (
            "Footnotes",
            [
                [
                    "FOOTNOTE",
                    "LANG_COD",
                    "DESCR",
                    "PUBLISH",
                    "START_DATE",
                    "END_DATE",
                    "DESCR_START_DATE",
                    "REC_SEQ_NUM",
                ],
                ["CD001", "EN", "Anti-dumping footnote", "INSERT", "", "", "", "7"],
            ],
        ),
        "Geographical_Areas_20260519_1915.xlsx": (
            "Geographical_Areas",
            [
                ["GEOGR_AREA", "LANG_COD", "DESCR", "PUBLISH", "REC_SEQ_NUM"],
                ["CN", "EN", "China", "INSERT", "8"],
                ["BR", "EN", "Brazil", "INSERT", "9"],
            ],
        ),
        "Goods_Nomenclature_20260519_1915.xlsx": (
            "Goods_Nomenclature",
            [
                [
                    "GOODS_NOMENCLATURE_CODE",
                    "HIER_POS",
                    "LANG_COD",
                    "DESCR_TEXT",
                    "DECLARABLE",
                    "PUBLISH",
                    "REC_SEQ_NUM",
                ],
                ["731815", "1", "EN", "Threaded articles", "0", "INSERT", "10"],
                ["73181568", "2", "EN", "Other threaded fasteners", "0", "INSERT", "11"],
                ["7318156890", "3", "EN", "Threaded fasteners of iron or steel", "1", "INSERT", "12"],
                ["1701991000", "1", "EN", "Refined sugar", "1", "INSERT", "13"],
            ],
        ),
    }

    workbook_paths = []
    for filename, (sheet_name, rows) in files.items():
        path = tmp_path / filename
        _write_workbook(path, sheet_name, rows)
        workbook_paths.append(path)

    package_path = tmp_path / "TARIC_20260519_1915.zip"
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for workbook_path in workbook_paths:
            archive.write(workbook_path, workbook_path.name)
    return package_path


def _write_workbook(path: Path, sheet_name: str, rows: list[list[str]]) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name
    for row in rows:
        worksheet.append(row)
    workbook.save(path)


def _force_sheet_dimension_a1(path: Path) -> None:
    replacement_path = path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(path, "r") as source, zipfile.ZipFile(
        replacement_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as target:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                payload = re.sub(
                    b'<dimension ref="[^"]+"/>',
                    b'<dimension ref="A1"/>',
                    payload,
                    count=1,
                )
            target.writestr(info, payload)
    replacement_path.replace(path)
