"""Reproduce SPR-006 baseline XLSX header handling.

This script builds a tiny official-style TARIC baseline folder using the same
headers as the May 2026 Excel export. The pre-SPR-006 parser fails to detect
the duties table because it only knows the daily-update header names.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

from customs_assistant.core.content.taric_xlsx import normalize_taric_xlsx_package


def main() -> int:
    """Run the reproduction.

    Returns:
        Process exit code.
    """

    with TemporaryDirectory() as temp_dir:
        package_dir = Path(temp_dir)
        _write_workbook(
            package_dir / "Duties Import 01-99.xlsx",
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
                    "39.7 % ",
                    "CN",
                    "552",
                ],
            ],
        )
        result = normalize_taric_xlsx_package(package_dir)
        assert result.report.valid_records == 1
        assert result.records[0]["goods_nomenclature_code"] == "7318156890"
    return 0


def _write_workbook(path: Path, sheet_name: str, rows: list[list[str]]) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet_name
    for row in rows:
        worksheet.append(row)
    workbook.save(path)


if __name__ == "__main__":
    raise SystemExit(main())
