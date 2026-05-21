"""Normalize full TARIC XLSX baseline packages into staging JSON."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.taric_baseline import load_taric_baseline_package  # noqa: E402


def main() -> int:
    """Normalize a TARIC baseline package.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="TARIC baseline XLSX ZIP, directory, or workbook")
    parser.add_argument(
        "--output",
        help="Destination staging JSON path. Omit to only print/write the compact report.",
    )
    parser.add_argument(
        "--report",
        help="Optional compact quality-report JSON path.",
    )
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="Count and classify rows without embedding row payloads in the staging JSON.",
    )
    parser.add_argument(
        "--fail-on-issues",
        action="store_true",
        help="Return a non-zero exit when unrecognized worksheets are encountered.",
    )
    args = parser.parse_args()

    result = load_taric_baseline_package(
        Path(args.input),
        include_rows=not args.metadata_only,
    )
    output_payload = {
        **result.model_dump(mode="json"),
        "normalized_at": datetime.now(UTC).isoformat(),
    }
    report_payload = {
        **result.report_payload(),
        "normalized_at": output_payload["normalized_at"],
    }

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(output_payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    rendered_report = json.dumps(report_payload, indent=2, sort_keys=True)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(rendered_report + "\n", encoding="utf-8")

    print(rendered_report)
    return 1 if args.fail_on_issues and result.issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
