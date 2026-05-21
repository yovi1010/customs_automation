"""Tests for full TARIC baseline XLSX staging."""

from __future__ import annotations

import json
import re
import sys
import zipfile
from typing import TYPE_CHECKING

from openpyxl import Workbook

from customs_assistant.core.content.taric_baseline import load_taric_baseline_package

if TYPE_CHECKING:
    from pathlib import Path


def test_taric_baseline_package_stages_known_tables(tmp_path: Path) -> None:
    """The baseline loader preserves all official XLSX tables as staging rows."""

    _build_baseline_folder(tmp_path)

    result = load_taric_baseline_package(tmp_path)

    table_ids = {table.table_id for table in result.tables}
    assert {
        "additional_code_descriptions",
        "certificate_descriptions",
        "declarable_codes",
        "exchange_rates",
        "export_measures",
        "footnote_descriptions",
        "geographical_area_descriptions",
        "geographical_area_memberships",
        "import_measures",
        "legal_basis",
        "measure_conditions",
        "measure_exclusions",
        "measure_footnotes",
        "nomenclature",
        "nomenclature_footnotes",
    } <= table_ids
    assert result.workbook_count == 15
    assert result.total_row_count == 16
    assert result.issues == []

    import_measures = result.table_by_id("import_measures")
    assert import_measures is not None
    import_row = import_measures.rows[0]
    assert import_row.values["goods_code"] == "7318156890"
    assert import_row.values["start_date"] == "2026-05-13"
    assert import_row.values["origin_code"] == "CN"
    assert import_row.source_workbook == "Duties Import 01-99.xlsx"

    summary = result.summary_by_table_id("measure_conditions")
    assert summary is not None
    assert summary.key_columns == [
        "goods_code",
        "add_code",
        "order_no",
        "start_date",
        "end_date",
        "origin_code",
        "meas_type_code",
    ]
    assert result.relationship_summary.joined_measure_count == 3
    assert result.relationship_summary.import_measure_count == 2
    assert result.relationship_summary.export_measure_count == 1
    assert result.relationship_summary.condition_count == 1
    assert result.relationship_summary.measure_footnote_count == 1
    assert result.relationship_summary.exclusion_count == 1
    assert result.relationship_summary.additional_code_description_count == 1
    assert result.relationship_summary.certificate_description_count == 1
    assert result.relationship_summary.nomenclature_context_count == 2

    joined_import = next(
        measure for measure in result.joined_measures if measure.additional_code == "A123"
    )
    assert joined_import.additional_code_description == "Example Fasteners Ltd"
    assert joined_import.geographical_area_description == "China"
    assert joined_import.legal_basis is not None
    assert joined_import.legal_basis.official_journal == "L 123"
    assert joined_import.nomenclature is not None
    assert joined_import.nomenclature.description == "Other screws and bolts"
    assert joined_import.nomenclature.is_declarable is True
    assert joined_import.nomenclature_footnotes[0].footnote_code == "NC001"
    assert joined_import.conditions[0].certificate_description == "Import licence AGRIM"
    assert joined_import.footnotes[0].description == "Anti-dumping footnote"

    broad_measure = next(
        measure for measure in result.joined_measures if measure.measure_type_code == "277"
    )
    assert broad_measure.geographical_area_members == ["BR"]
    assert broad_measure.exclusions[0].excluded_country_code == "RU"


def test_taric_baseline_cli_writes_staging_state_and_report(tmp_path: Path) -> None:
    """The silver CLI writes normalized baseline staging JSON and diagnostics."""

    input_dir = tmp_path / "input"
    input_dir.mkdir()
    _build_baseline_folder(input_dir)
    output_path = tmp_path / "taric_baseline_staging.json"
    report_path = tmp_path / "taric_baseline_report.json"

    from tools.content_ingest.silver import normalize_taric_baseline

    original_argv = sys.argv
    try:
        sys.argv = [
            "normalize_taric_baseline.py",
            str(input_dir),
            "--output",
            str(output_path),
            "--report",
            str(report_path),
        ]
        assert normalize_taric_baseline.main() == 0
    finally:
        sys.argv = original_argv

    output_payload = json.loads(output_path.read_text(encoding="utf-8"))
    report_payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert output_payload["source_family"] == "taric_baseline_xlsx"
    assert report_payload["total_row_count"] == 16
    assert report_payload["table_row_counts"]["import_measures"] == 2
    assert report_payload["relationship_summary"]["joined_measure_count"] == 3
    assert report_payload["table_summaries"][0]["table_id"]


def test_taric_baseline_zip_preserves_nested_workbook_lineage(tmp_path: Path) -> None:
    """ZIP packages keep relative subfolder paths for repeated workbook names."""

    source_dir = tmp_path / "source"
    for month in ("April", "May"):
        month_dir = source_dir / "2026" / month
        month_dir.mkdir(parents=True)
        _write_workbook(
            month_dir / "Duties Import 01-99.xlsx",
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
                ],
                ["7318156890", "A123", "", "13-05-2026", "", "", "China", "Anti-dumping duty", "Regulation 2026/123", "39.7 %", "CN", "552"],
            ],
        )

    zip_path = tmp_path / "taric-baseline.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for workbook_path in sorted(source_dir.rglob("*.xlsx")):
            archive.write(workbook_path, workbook_path.relative_to(source_dir).as_posix())

    result = load_taric_baseline_package(zip_path)

    import_measures = result.table_by_id("import_measures")
    assert import_measures is not None
    source_workbooks = [row.source_workbook for row in import_measures.rows]
    assert source_workbooks == [
        "2026/April/Duties Import 01-99.xlsx",
        "2026/May/Duties Import 01-99.xlsx",
    ]
    assert len({row.row_id for row in import_measures.rows}) == 2


def test_taric_baseline_loader_handles_broken_worksheet_dimension(tmp_path: Path) -> None:
    """Official exports with ``dimension ref="A1"`` still stream all rows."""

    workbook_path = tmp_path / "Box 44 codes of the SAD.xlsx"
    _write_workbook(
        workbook_path,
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
            ["A001", "EN", "Certificate of authenticity", "01-01-2026", "01-01-2026", ""],
            ["Y901", "EN", "Proof document", "01-01-2026", "01-01-2026", ""],
        ],
    )
    _force_sheet_dimension_a1(workbook_path)

    result = load_taric_baseline_package(tmp_path)

    summary = result.summary_by_table_id("certificate_descriptions")
    assert summary is not None
    assert summary.row_count == 2
    certificates = result.table_by_id("certificate_descriptions")
    assert certificates is not None
    assert [row.values["certificate_code"] for row in certificates.rows] == ["A001", "Y901"]


def _build_baseline_folder(path: Path) -> None:
    files = {
        "Additional codes descriptions.xlsx": (
            "Additional codes descriptions",
            [
                ["Add code", "Language", "Description", "Start date", "Descr. start date", "End date"],
                ["A123", "EN", "Example Fasteners Ltd", "01-01-2026", "01-01-2026", ""],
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
                ["L001", "EN", "Import licence AGRIM", "01-01-2026", "01-01-2026", ""],
            ],
        ),
        "CCT Exchange rates.xlsx": (
            "CCT Exchange rates",
            [
                ["MON_UNIT_COD", "MON_UNIT_COD_1", "DAT_START", "DAT_END", "EXCH_RATE"],
                ["USD", "EUR", "01-05-2026", "31-05-2026", 0.92],
            ],
        ),
        "Declarable codes.xlsx": (
            "Declarable codes",
            [
                ["Goods code", "Start date", "Decl. start date", "IS_LEAF", "End date"],
                ["7318156890 80", "01-01-2026", "01-01-2026", "1", ""],
            ],
        ),
        "Duties Export 01-99.xlsx": (
            "Duties Export 01-99",
            [
                [
                    "Goods code",
                    "Add code",
                    "Order No.",
                    "Start date",
                    "End date",
                    "RED_IND",
                    "Destination",
                    "Measure type",
                    "Legal base",
                    "Duty",
                    "Dest. code",
                    "Meas. type code",
                ],
                ["1000000000", "", "", "01-01-2026", "", "", "ERGA OMNES", "Export control", "Regulation 1/26", "Cond: Y901", "1011", "477"],
            ],
        ),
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
                ],
                ["7318156890", "A123", "", "13-05-2026", "", "", "China", "Anti-dumping duty", "Regulation 2026/123", "39.7 %", "CN", "552"],
                ["7318156890", "", "", "13-05-2026", "", "", "GSP Countries", "Import control", "Regulation 2026/123", "Conditional", "1031", "277"],
            ],
        ),
        "Footnotes descriptions.xlsx": (
            "Footnotes descriptions",
            [
                ["Footnote", "Language", "Description", "Start date", "Descr. start date", "End date"],
                ["CD001", "EN", "Anti-dumping footnote", "01-01-2026", "01-01-2026", ""],
            ],
        ),
        "Geographical areas composition.xlsx": (
            "Geographical areas composition",
            [
                [
                    "Country group",
                    "Start date",
                    "Language",
                    "Abbrev.",
                    "Country group descr.",
                    "Member country",
                    "Abbrev._1",
                    "Description",
                    "Mbship start date",
                    "Mbship end date",
                    "End date",
                ],
                ["1031", "01-01-2026", "EN", "GSP", "Fixture group", "BR", "BR", "Brazil", "01-01-2026", "", ""],
            ],
        ),
        "Geographical areas description.xlsx": (
            "Geographical areas description",
            [
                ["Or./Dest.", "Language", "Abbrev.", "Description", "Start date", "Descr. start date", "End date"],
                ["CN", "EN", "CN", "China", "01-01-2026", "01-01-2026", ""],
            ],
        ),
        "Legal basis.xlsx": (
            "Legal basis",
            [
                ["Legal base", "Off. Journal", "Page", "Publ. date"],
                ["Regulation 2026/123", "L 123", "7", "13-05-2026"],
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
                ["7318156890", "A123", "", "13-05-2026", "", "CN", "552", "B", 1, "L001", "", "", "", "", "01"],
            ],
        ),
        "Measure exclusions.xlsx": (
            "Measure exclusions",
            [
                [
                    "Goods code",
                    "Add code",
                    "Order No.",
                    "Start date",
                    "End date",
                    "Origin",
                    "Measure type",
                    "Excluded country code",
                    "Origin code",
                    "Meas. type code",
                    "Excluded country",
                ],
                ["7318156890", "", "", "13-05-2026", "", "GSP Countries", "Import control", "Russia", "1031", "277", "RU"],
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
                ["7318156890", "A123", "", "CN", "13-05-2026", "", "552", "China", "Anti-dumping duty", "CD001"],
            ],
        ),
        "Nomenclature EN.xlsx": (
            "Nomenclature EN",
            [
                ["Goods code", "Start date", "End date", "Language", "Hier. Pos.", "Indent", "Description", "Descr. start date"],
                ["7318156890 80", "01-01-2026", "", "EN", 12, 4, "Other screws and bolts", "01-01-2026"],
            ],
        ),
        "Nomenclature footnotes.xlsx": (
            "Nomenclature footnotes",
            [
                ["Goods code", "Footnote code"],
                ["7318156890 80", "NC001"],
            ],
        ),
    }
    for filename, (sheet_name, rows) in files.items():
        _write_workbook(path / filename, sheet_name, rows)


def _write_workbook(path: Path, sheet_name: str, rows: list[list[object]]) -> None:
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
