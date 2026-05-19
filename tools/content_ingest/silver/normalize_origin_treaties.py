"""Normalize extracted origin treaty records into the agreements.json contract."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.origin_treaties import (  # noqa: E402
    normalize_extracted_origin_treaties,
    serialize_origin_treaty_agreements,
)


def main() -> int:
    """Normalize offline treaty extraction files.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Extracted treaty JSON, JSONL, or text files",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Destination origin_treaties/agreements.json path",
    )
    parser.add_argument(
        "--report",
        help="Optional content-quality report JSON path",
    )
    parser.add_argument(
        "--coverage-report",
        help="Optional per-agreement coverage report JSON path",
    )
    parser.add_argument(
        "--corpus-version",
        default="",
        help="Optional corpus version stored in the quality report",
    )
    parser.add_argument(
        "--allow-invalid",
        action="store_true",
        help="Write valid agreements even when invalid extraction records are found",
    )
    args = parser.parse_args()

    input_paths = [Path(input_file) for input_file in args.inputs]
    result = normalize_extracted_origin_treaties(
        input_paths,
        corpus_version=args.corpus_version,
    )
    output_payload = serialize_origin_treaty_agreements(
        result.records,
        source_files=args.inputs,
    )

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    quality_payload = result.quality_report.model_dump(mode="json")
    rendered_quality = json.dumps(quality_payload, indent=2, sort_keys=True)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(rendered_quality + "\n", encoding="utf-8")
    print(rendered_quality)

    if args.coverage_report:
        coverage_path = Path(args.coverage_report)
        coverage_path.parent.mkdir(parents=True, exist_ok=True)
        coverage_payload = [
            report.model_dump(mode="json") for report in result.coverage_reports
        ]
        coverage_path.write_text(
            json.dumps(coverage_payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    has_invalid = result.quality_report.invalid_records > 0
    return 1 if has_invalid and not args.allow_invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
