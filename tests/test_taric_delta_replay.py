"""Tests for TARIC baseline plus daily-delta replay."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

from openpyxl import Workbook

from customs_assistant.core.content.builder import build_content_bundle
from customs_assistant.core.content.repository import ContentRepository
from customs_assistant.core.content.taric_delta_replay import replay_taric_daily_deltas


def test_taric_daily_delta_replay_applies_actions_chronologically(tmp_path: Path) -> None:
    """Daily INSERT, UPDATE, end-date, and DELETE actions produce one current state."""

    baseline_dir = tmp_path / "baseline"
    baseline_dir.mkdir()
    _build_baseline_package(baseline_dir)
    daily_20260520 = _build_daily_package(
        tmp_path,
        "TARIC_20260520_1915.zip",
        measure_rows=[
            _measure_row(
                goods_code="7318156890",
                add_code="A123",
                start_date="13/05/2026 00:00",
                end_date="20/05/2026 00:00",
                duty="",
                area="CN",
                measure_type="552",
                publish="UPDATE",
                sequence="1",
            ),
            _measure_row(
                goods_code="7318156890",
                add_code="A999",
                start_date="21/05/2026 00:00",
                end_date="",
                duty="25 %",
                area="CN",
                measure_type="552",
                publish="INSERT",
                sequence="2",
            ),
            _measure_row(
                goods_code="1701991000",
                add_code="",
                order_number="091234",
                start_date="13/05/2026 00:00",
                end_date="",
                duty="5 %",
                area="BR",
                measure_type="122",
                publish="UPDATE",
                sequence="3",
            ),
            _measure_row(
                goods_code="2000000000",
                add_code="",
                start_date="01/05/2026 00:00",
                end_date="",
                duty="",
                area="CN",
                measure_type="277",
                publish="DELETE",
                sequence="4",
            ),
        ],
        additional_code_rows=[["A999", "EN", "New exporter", "INSERT", "5"]],
        nomenclature_rows=[
            ["7318156890", "3", "EN", "Threaded fasteners of iron or steel", "1", "INSERT", "6"],
        ],
    )
    daily_20260521 = _build_daily_package(
        tmp_path,
        "TARIC_20260521_1915.zip",
        measure_rows=[
            _measure_row(
                goods_code="7318156890",
                add_code="A999",
                start_date="21/05/2026 00:00",
                end_date="",
                duty="30 %",
                area="CN",
                measure_type="552",
                publish="UPDATE",
                sequence="1",
            ),
        ],
    )

    result = replay_taric_daily_deltas(
        baseline_dir,
        [daily_20260521, daily_20260520],
    )

    assert [Path(source.source).name for source in result.daily_sources] == [
        "TARIC_20260520_1915.zip",
        "TARIC_20260521_1915.zip",
    ]
    assert result.current_state.relationship_summary.joined_measure_count == 3
    assert result.report.valid_records == 3
    assert result.report.invalid_records == 0
    assert result.action_counts["import_measures.DELETE"] == 1
    assert result.action_counts["import_measures.UPDATE"] == 3

    records = result.records
    ended = _record_for(records, "7318156890", "A123")
    inserted = _record_for(records, "7318156890", "A999")
    quota = _record_for(records, "1701991000", None)

    assert ended["valid_to"] == "2026-05-20"
    assert ended["duty_expression"] == "39.7 %"
    assert ended["conditions"][0]["document_code"] == "L001"
    assert inserted["duty_expression"] == "30 %"
    assert inserted["additional_code_description"] == "New exporter"
    assert quota["duty_expression"] == "5 %"
    assert _find_record(records, "2000000000", None) is None


def test_taric_delta_replay_output_builds_queryable_content_bundle(tmp_path: Path) -> None:
    """Replay output can be ingested into the runtime content DB and queried by date."""

    baseline_dir = tmp_path / "baseline"
    baseline_dir.mkdir()
    _build_baseline_package(baseline_dir)
    daily_delta = _build_daily_package(
        tmp_path,
        "TARIC_20260520_1915.zip",
        measure_rows=[
            _measure_row(
                goods_code="7318156890",
                add_code="A123",
                start_date="13/05/2026 00:00",
                end_date="20/05/2026 00:00",
                duty="",
                area="CN",
                measure_type="552",
                publish="UPDATE",
                sequence="1",
            ),
            _measure_row(
                goods_code="7318156890",
                add_code="A999",
                start_date="21/05/2026 00:00",
                end_date="",
                duty="30 %",
                area="CN",
                measure_type="552",
                publish="INSERT",
                sequence="2",
            ),
            _measure_row(
                goods_code="2000000000",
                add_code="",
                start_date="01/05/2026 00:00",
                end_date="",
                duty="",
                area="CN",
                measure_type="277",
                publish="DELETE",
                sequence="3",
            ),
        ],
        additional_code_rows=[["A999", "EN", "New exporter", "INSERT", "4"]],
    )
    result = replay_taric_daily_deltas(baseline_dir, [daily_delta])
    data_dir = tmp_path / "data"
    measures_dir = data_dir / "taric_measures"
    measures_dir.mkdir(parents=True)
    (measures_dir / "official_measures.json").write_text(
        json.dumps(
            {
                "source_family": "taric_official_measures",
                "records": result.records,
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    db_path, manifest_path = build_content_bundle(
        output_dir=tmp_path / "bundle",
        legacy_data_dir=data_dir,
        corpus_version="test-taric-replay",
    )
    repository = ContentRepository(db_path, manifest_path)

    active = repository.get_taric_measures(
        "7318156890",
        origin_country="CN",
        reference_date="2026-05-21",
        additional_code="A999",
    )
    ended = repository.get_taric_measures(
        "7318156890",
        origin_country="CN",
        reference_date="2026-05-21",
        additional_code="A123",
    )
    historical = repository.get_taric_measures(
        "7318156890",
        origin_country="CN",
        reference_date="2026-05-20",
        additional_code="A123",
    )
    deleted = repository.get_taric_measures(
        "2000000000",
        origin_country="CN",
        reference_date="2026-05-21",
    )

    assert [measure.duty_expression for measure in active] == ["30 %"]
    assert ended == []
    assert [measure.duty_expression for measure in historical] == ["39.7 %"]
    assert deleted == []


def test_taric_delta_replay_cli_writes_current_official_measures(tmp_path: Path) -> None:
    """The silver CLI writes current-state records and replay diagnostics."""

    baseline_dir = tmp_path / "baseline"
    baseline_dir.mkdir()
    _build_baseline_package(baseline_dir)
    daily_delta = _build_daily_package(
        tmp_path,
        "TARIC_20260520_1915.zip",
        measure_rows=[
            _measure_row(
                goods_code="7318156890",
                add_code="A999",
                start_date="21/05/2026 00:00",
                end_date="",
                duty="30 %",
                area="CN",
                measure_type="552",
                publish="INSERT",
                sequence="1",
            ),
        ],
        additional_code_rows=[["A999", "EN", "New exporter", "INSERT", "2"]],
    )
    output_path = tmp_path / "official_measures.json"
    report_path = tmp_path / "replay_report.json"

    from tools.content_ingest.silver import replay_taric_daily_deltas as replay_cli

    original_argv = sys.argv
    try:
        sys.argv = [
            "replay_taric_daily_deltas.py",
            str(baseline_dir),
            str(daily_delta),
            "--output",
            str(output_path),
            "--report",
            str(report_path),
        ]
        assert replay_cli.main() == 0
    finally:
        sys.argv = original_argv

    output_payload = json.loads(output_path.read_text(encoding="utf-8"))
    report_payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert output_payload["source_family"] == "taric_official_measures"
    assert output_payload["replay_source_family"] == "taric_current_state"
    assert any(
        record.get("additional_taric_code") == "A999"
        for record in output_payload["records"]
    )
    assert report_payload["action_counts"]["import_measures.INSERT"] == 1


def _build_baseline_package(path: Path) -> None:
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
                ["Certificate code", "Language", "Description", "Start date", "Description start date", "End date"],
                ["L001", "EN", "Import licence AGRIM", "01-01-2026", "01-01-2026", ""],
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
                [
                    "7318156890",
                    "A123",
                    "",
                    "13-05-2026",
                    "",
                    "",
                    "China",
                    "Anti-dumping duty",
                    "Regulation 2026/123",
                    "39.7 %",
                    "CN",
                    "552",
                ],
                [
                    "1701991000",
                    "",
                    "091234",
                    "13-05-2026",
                    "",
                    "",
                    "Brazil",
                    "Tariff quota",
                    "Regulation 2026/456",
                    "0 %",
                    "BR",
                    "122",
                ],
                [
                    "2000000000",
                    "",
                    "",
                    "01-05-2026",
                    "",
                    "",
                    "China",
                    "Import control",
                    "Regulation 2026/789",
                    "Conditional",
                    "CN",
                    "277",
                ],
            ],
        ),
        "Geographical areas description.xlsx": (
            "Geographical areas description",
            [
                ["Or./Dest.", "Language", "Abbrev.", "Description", "Start date", "Descr. start date", "End date"],
                ["CN", "EN", "CN", "China", "01-01-2026", "01-01-2026", ""],
                ["BR", "EN", "BR", "Brazil", "01-01-2026", "01-01-2026", ""],
            ],
        ),
        "Legal basis.xlsx": (
            "Legal basis",
            [
                ["Legal base", "Off. Journal", "Page", "Publ. date"],
                ["Regulation 2026/123", "L 123", "7", "13-05-2026"],
                ["Regulation 2026/456", "L 456", "8", "13-05-2026"],
                ["Regulation 2026/789", "L 789", "9", "01-05-2026"],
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
        "Nomenclature EN.xlsx": (
            "Nomenclature EN",
            [
                ["Goods code", "Start date", "End date", "Language", "Hier. Pos.", "Indent", "Description", "Descr. start date"],
                ["7318156890", "01-01-2026", "", "EN", 12, 4, "Threaded fasteners of iron or steel", "01-01-2026"],
                ["1701991000", "01-01-2026", "", "EN", 12, 4, "Refined sugar", "01-01-2026"],
                ["2000000000", "01-01-2026", "", "EN", 12, 4, "Deleted goods", "01-01-2026"],
            ],
        ),
    }
    for filename, (sheet_name, rows) in files.items():
        _write_workbook(path / filename, sheet_name, rows)


def _build_daily_package(
    tmp_path: Path,
    filename: str,
    *,
    measure_rows: list[list[str]],
    additional_code_rows: list[list[str]] | None = None,
    nomenclature_rows: list[list[str]] | None = None,
) -> Path:
    package_dir = tmp_path / filename.removesuffix(".zip")
    package_dir.mkdir()
    workbook_paths = []
    measures_path = package_dir / f"Measures_{filename.removeprefix('TARIC_').removesuffix('.zip')}.xlsx"
    _write_workbook(
        measures_path,
        "Measures",
        [
            [
                "GOODS CODE",
                "ADD_CODE",
                "ORD_NUMB",
                "START_DATE",
                "END_DATE",
                "RED_IND",
                "REGULATION",
                "DUTY",
                "GEOGR_AREA",
                "MEAS_TYP_ID",
                "PUBLISH",
                "REC_SEQ_NUM",
            ],
            *measure_rows,
        ],
    )
    workbook_paths.append(measures_path)
    if additional_code_rows:
        add_codes_path = package_dir / "Add_Codes.xlsx"
        _write_workbook(
            add_codes_path,
            "Add_Codes",
            [
                ["ADD_CODE", "LANG_COD", "DESCR_TEXT", "PUBLISH", "REC_SEQ_NUM"],
                *additional_code_rows,
            ],
        )
        workbook_paths.append(add_codes_path)
    if nomenclature_rows:
        nomenclature_path = package_dir / "Goods_Nomenclature.xlsx"
        _write_workbook(
            nomenclature_path,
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
                *nomenclature_rows,
            ],
        )
        workbook_paths.append(nomenclature_path)

    zip_path = tmp_path / filename
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for workbook_path in workbook_paths:
            archive.write(workbook_path, workbook_path.name)
    return zip_path


def _measure_row(
    *,
    goods_code: str,
    add_code: str,
    start_date: str,
    end_date: str,
    duty: str,
    area: str,
    measure_type: str,
    publish: str,
    sequence: str,
    order_number: str = "",
) -> list[str]:
    return [
        goods_code,
        add_code,
        order_number,
        start_date,
        end_date,
        "",
        "",
        duty,
        area,
        measure_type,
        publish,
        sequence,
    ]


def _record_for(
    records: list[dict[str, object]],
    code: str,
    additional_code: str | None,
) -> dict[str, object]:
    record = _find_record(records, code, additional_code)
    assert record is not None
    return record


def _find_record(
    records: list[dict[str, object]],
    code: str,
    additional_code: str | None,
) -> dict[str, object] | None:
    for record in records:
        if record.get("goods_nomenclature_code") != code:
            continue
        if record.get("additional_taric_code") == additional_code:
            return record
    return None


def _write_workbook(path: Path, sheet_name: str, rows: list[list[object]]) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name
    for row in rows:
        worksheet.append(row)
    workbook.save(path)
