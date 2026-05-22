"""Tests for production content rebuild orchestration."""

from __future__ import annotations

import json
import shutil
import sys
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook

from customs_assistant.core.content.repository import ContentRepository

CI_FIXTURE_DATA_DIR = (
    Path(__file__).resolve().parents[1]
    / "tools"
    / "content_ingest"
    / "ci_fixtures"
    / "data"
)


def test_build_production_content_replays_taric_state_and_refreshes_manifest(
    tmp_path: Path,
) -> None:
    """Gold CLI writes replayed official measures and validates the rebuilt bundle."""

    data_dir = tmp_path / "data"
    shutil.copytree(CI_FIXTURE_DATA_DIR, data_dir)
    baseline_dir = tmp_path / "baseline"
    baseline_dir.mkdir()
    _write_baseline_package(baseline_dir)
    daily_delta = _write_daily_delta_package(tmp_path)
    output_dir = tmp_path / "bundle"
    diagnostics_path = tmp_path / "content-production-diagnostics.json"

    from tools.content_ingest.gold import build_production_content

    original_argv = sys.argv
    try:
        sys.argv = [
            "build_production_content.py",
            "--data-dir",
            str(data_dir),
            "--output-dir",
            str(output_dir),
            "--corpus-version",
            "test-production-replay",
            "--taric-baseline",
            str(baseline_dir),
            "--taric-delta",
            str(daily_delta),
            "--diagnostics",
            str(diagnostics_path),
        ]
        assert build_production_content.main() == 0
    finally:
        sys.argv = original_argv

    official_measures_path = data_dir / "taric_measures" / "official_measures.json"
    official_payload = json.loads(official_measures_path.read_text(encoding="utf-8"))
    assert official_payload["source_family"] == "taric_official_measures"
    assert official_payload["replay_source_family"] == "taric_current_state"
    assert any(
        record.get("additional_taric_code") == "A999"
        for record in official_payload["records"]
    )

    manifest_payload = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_payload["corpus_version"] == "test-production-replay"
    assert manifest_payload["source_checksums"]["taric_measures/official_measures.json"]
    assert manifest_payload["row_counts"]["taric_measures"] == manifest_payload["taric_measure_count"]
    assert manifest_payload["row_counts"]["origin_content_chunks"] == manifest_payload["origin_chunk_count"]
    assert manifest_payload["row_counts"]["origin_content_chunks_fts"] == manifest_payload["origin_fts_count"]

    diagnostics_payload = json.loads(diagnostics_path.read_text(encoding="utf-8"))
    replay_diagnostics = diagnostics_payload["taric_state_replay"]
    assert diagnostics_payload["ok"] is True
    assert replay_diagnostics["measure_report"]["valid_records"] == 2
    assert replay_diagnostics["action_counts"]["import_measures.INSERT"] == 1
    assert diagnostics_payload["manifest_row_counts"]["taric_measures"] == manifest_payload["taric_measure_count"]

    repository = ContentRepository(output_dir / "content.db", output_dir / "manifest.json")
    measures = repository.get_taric_measures(
        "7318156890",
        origin_country="CN",
        reference_date="2026-05-21",
        additional_code="A999",
    )
    assert [measure.additional_code_description for measure in measures] == ["New exporter"]


def test_build_production_content_rejects_taric_delta_without_baseline(
    tmp_path: Path,
) -> None:
    """Daily delta replay requires an explicit full baseline."""

    from tools.content_ingest.gold import build_production_content

    original_argv = sys.argv
    try:
        sys.argv = [
            "build_production_content.py",
            "--data-dir",
            str(tmp_path / "data"),
            "--output-dir",
            str(tmp_path / "bundle"),
            "--taric-delta",
            str(tmp_path / "TARIC_20260520_1915.zip"),
        ]
        with pytest.raises(SystemExit) as exc_info:
            build_production_content.main()
    finally:
        sys.argv = original_argv

    assert exc_info.value.code == 2


def _write_baseline_package(path: Path) -> None:
    files = {
        "Additional codes descriptions.xlsx": (
            "Additional codes descriptions",
            [
                ["Add code", "Language", "Description", "Start date", "Descr. start date", "End date"],
                ["A123", "EN", "Example Fasteners Ltd", "01-01-2026", "01-01-2026", ""],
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
        "Nomenclature EN.xlsx": (
            "Nomenclature EN",
            [
                ["Goods code", "Start date", "End date", "Language", "Hier. Pos.", "Indent", "Description", "Descr. start date"],
                ["7318156890", "01-01-2026", "", "EN", 12, 4, "Threaded fasteners of iron or steel", "01-01-2026"],
            ],
        ),
    }
    for filename, (sheet_name, rows) in files.items():
        _write_workbook(path / filename, sheet_name, rows)


def _write_daily_delta_package(tmp_path: Path) -> Path:
    package_dir = tmp_path / "TARIC_20260520_1915"
    package_dir.mkdir()
    measures_path = package_dir / "Measures_20260520_1915.xlsx"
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
            [
                "7318156890",
                "A999",
                "",
                "21/05/2026 00:00",
                "",
                "",
                "Regulation 2026/999",
                "30 %",
                "CN",
                "552",
                "INSERT",
                "1",
            ],
        ],
    )
    add_codes_path = package_dir / "Add_Codes.xlsx"
    _write_workbook(
        add_codes_path,
        "Add_Codes",
        [
            ["ADD_CODE", "LANG_COD", "DESCR_TEXT", "PUBLISH", "REC_SEQ_NUM"],
            ["A999", "EN", "New exporter", "INSERT", "2"],
        ],
    )

    zip_path = tmp_path / "TARIC_20260520_1915.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(measures_path, measures_path.name)
        archive.write(add_codes_path, add_codes_path.name)
    return zip_path


def _write_workbook(path: Path, sheet_name: str, rows: list[list[object]]) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name
    for row in rows:
        worksheet.append(row)
    workbook.save(path)
