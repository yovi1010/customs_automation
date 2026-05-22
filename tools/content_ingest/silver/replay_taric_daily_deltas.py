"""Replay TARIC daily publication ZIPs onto a baseline and emit current measures."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.taric_delta_replay import replay_taric_daily_deltas  # noqa: E402


def main() -> int:
    """Replay daily TARIC delta packages.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", help="Full TARIC baseline ZIP, directory, or workbook")
    parser.add_argument(
        "daily_deltas",
        nargs="*",
        help="Daily publication ZIPs/directories/workbooks to replay chronologically",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Destination current-state official_measures.json path for gold ingestion",
    )
    parser.add_argument(
        "--staging-output",
        help="Optional replayed staging-state JSON path for diagnostics",
    )
    parser.add_argument(
        "--report",
        help="Optional replay and quality-report JSON path",
    )
    parser.add_argument(
        "--allow-invalid",
        action="store_true",
        help="Write valid records even when current-state measure records fail validation",
    )
    parser.add_argument(
        "--fail-on-issues",
        action="store_true",
        help="Return a non-zero exit when replay warnings or errors are reported",
    )
    parser.add_argument(
        "--fail-on-coverage-gaps",
        action="store_true",
        help="Return a non-zero exit when production coverage gaps are detected",
    )
    args = parser.parse_args()

    result = replay_taric_daily_deltas(
        Path(args.baseline),
        [Path(path) for path in args.daily_deltas],
    )
    normalized_at = datetime.now(UTC).isoformat()
    source_files = [args.baseline, *args.daily_deltas]
    output_payload = {
        "source_family": "taric_official_measures",
        "normalized_at": normalized_at,
        "source_files": source_files,
        "replay_source_family": result.source_family,
        "records": result.records,
    }
    report_payload = {
        **result.report_payload(),
        "normalized_at": normalized_at,
    }

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output_payload, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    if args.staging_output:
        staging_path = Path(args.staging_output)
        staging_path.parent.mkdir(parents=True, exist_ok=True)
        staging_path.write_text(
            json.dumps(
                {
                    **result.current_state.model_dump(mode="json"),
                    "normalized_at": normalized_at,
                },
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )

    rendered_report = json.dumps(report_payload, indent=2, sort_keys=True)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(rendered_report + "\n", encoding="utf-8")
    print(rendered_report)

    if result.report.invalid_records and not args.allow_invalid:
        return 1
    if result.issues and args.fail_on_issues:
        return 1
    if result.report.coverage_gaps and args.fail_on_coverage_gaps:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
