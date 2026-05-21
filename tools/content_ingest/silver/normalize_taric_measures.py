"""Normalize official-style TARIC measure JSON/XML into the runtime ingest contract."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.taric_measures import (  # noqa: E402
    TaricMeasureImportReport,
    normalize_structured_taric_measure_file,
)


def main() -> int:
    """Normalize one or more official-style TARIC measure payloads.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="Raw official-style TARIC JSON or XML files")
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

    all_records: list[dict[str, object]] = []
    reports: list[TaricMeasureImportReport] = []
    for input_file in args.inputs:
        path = Path(input_file)
        result = normalize_structured_taric_measure_file(path)
        all_records.extend(result.records)
        reports.append(result.report)

    output_payload = {
        "source_family": "taric_official_measures",
        "normalized_at": datetime.now(UTC).isoformat(),
        "source_files": args.inputs,
        "records": all_records,
    }
    report_payload = _combine_reports(reports)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output_payload, indent=2, sort_keys=True), encoding="utf-8")

    rendered_report = json.dumps(report_payload, indent=2, sort_keys=True)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(rendered_report + "\n", encoding="utf-8")
    print(rendered_report)

    has_invalid = int(report_payload["invalid_records"]) > 0
    has_coverage_gaps = int(report_payload["coverage_gap_count"]) > 0
    if has_invalid and not args.allow_invalid:
        return 1
    if has_coverage_gaps and args.fail_on_coverage_gaps:
        return 1
    return 0


def _combine_reports(reports: list[TaricMeasureImportReport]) -> dict[str, object]:
    source_reports = [report.model_dump(mode="json") for report in reports]
    measure_type_counts: dict[str, int] = {}
    for report in reports:
        for measure_type, count in report.measure_type_counts.items():
            measure_type_counts[measure_type] = measure_type_counts.get(measure_type, 0) + count
    coverage_gaps = sorted({gap for report in reports for gap in report.coverage_gaps})

    return {
        "source_count": len(reports),
        "total_records": sum(report.total_records for report in reports),
        "valid_records": sum(report.valid_records for report in reports),
        "invalid_records": sum(report.invalid_records for report in reports),
        "measure_type_counts": dict(sorted(measure_type_counts.items())),
        "add_cvd_count": sum(report.add_cvd_count for report in reports),
        "quota_count": sum(report.quota_count for report in reports),
        "licence_required_count": sum(report.licence_required_count for report in reports),
        "proof_required_count": sum(report.proof_required_count for report in reports),
        "manufacturer_required_count": sum(
            report.manufacturer_required_count for report in reports
        ),
        "additional_code_count": sum(report.additional_code_count for report in reports),
        "add_cvd_additional_code_count": sum(
            report.add_cvd_additional_code_count for report in reports
        ),
        "add_cvd_manufacturer_count": sum(report.add_cvd_manufacturer_count for report in reports),
        "document_metadata_count": sum(report.document_metadata_count for report in reports),
        "quota_order_number_count": sum(report.quota_order_number_count for report in reports),
        "quota_balance_count": sum(report.quota_balance_count for report in reports),
        "quota_unit_count": sum(report.quota_unit_count for report in reports),
        "condition_count": sum(report.condition_count for report in reports),
        "document_condition_count": sum(report.document_condition_count for report in reports),
        "quota_metadata_count": sum(report.quota_metadata_count for report in reports),
        "geographical_group_member_count": sum(
            report.geographical_group_member_count for report in reports
        ),
        "geographical_exclusion_count": sum(
            report.geographical_exclusion_count for report in reports
        ),
        "source_metadata_count": sum(report.source_metadata_count for report in reports),
        "missing_regulation_count": sum(report.missing_regulation_count for report in reports),
        "missing_oj_reference_count": sum(
            report.missing_oj_reference_count for report in reports
        ),
        "missing_validity_start_count": sum(
            report.missing_validity_start_count for report in reports
        ),
        "missing_duty_expression_count": sum(
            report.missing_duty_expression_count for report in reports
        ),
        "declaration_review_required_count": sum(
            report.declaration_review_required_count for report in reports
        ),
        "blocked_measure_count": sum(report.blocked_measure_count for report in reports),
        "coverage_gap_count": len(coverage_gaps),
        "coverage_gaps": coverage_gaps,
        "source_reports": source_reports,
    }


if __name__ == "__main__":
    raise SystemExit(main())
