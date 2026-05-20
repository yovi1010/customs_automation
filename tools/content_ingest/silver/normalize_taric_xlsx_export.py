"""Normalize TARIC XLSX ZIP/directory exports into official_measures.json."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.taric_xlsx import normalize_taric_xlsx_package  # noqa: E402


def main() -> int:
    """Normalize a TARIC XLSX package.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="TARIC XLSX ZIP, directory, or workbook")
    parser.add_argument(
        "--output",
        required=True,
        help="Destination official_measures.json path for gold ingestion",
    )
    parser.add_argument(
        "--report",
        help="Optional quality-report JSON path",
    )
    parser.add_argument(
        "--allow-invalid",
        action="store_true",
        help="Write valid records even when invalid records are found",
    )
    parser.add_argument(
        "--fail-on-coverage-gaps",
        action="store_true",
        help="Return a non-zero exit when production coverage gaps are detected",
    )
    args = parser.parse_args()

    result = normalize_taric_xlsx_package(Path(args.input))
    output_payload = {
        "source_family": "taric_official_measures",
        "normalized_at": datetime.now(UTC).isoformat(),
        "source_files": [args.input],
        "records": result.records,
    }
    report_payload = {
        **result.report.model_dump(mode="json"),
        "package_summary": result.package_summary.model_dump(mode="json"),
    }

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output_payload, indent=2, sort_keys=True), encoding="utf-8")

    rendered_report = json.dumps(report_payload, indent=2, sort_keys=True)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(rendered_report + "\n", encoding="utf-8")
    print(rendered_report)

    if result.report.invalid_records and not args.allow_invalid:
        return 1
    if result.report.coverage_gaps and args.fail_on_coverage_gaps:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
