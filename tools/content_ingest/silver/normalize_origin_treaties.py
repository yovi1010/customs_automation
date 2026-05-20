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
from customs_assistant.core.content.origin_treaty_profiles import (  # noqa: E402
    normalize_origin_treaty_parser_profile,
    parser_profile_choices,
)


def main() -> int:
    """Normalize offline treaty extraction files.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "inputs",
        nargs="*",
        help="Extracted treaty JSON, JSONL, or text files",
    )
    parser.add_argument(
        "--bronze-manifest",
        action="append",
        default=[],
        help="Bronze origin treaty manifest with captured source paths",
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
    parser.add_argument(
        "--minimum-coverage-status",
        choices=["metadata-only", "partial", "full"],
        help="Fail when any normalized agreement is below this coverage status",
    )
    parser.add_argument(
        "--parser-profile",
        default="generic",
        choices=parser_profile_choices(),
        help="Treat non-JSON inputs as a known treaty source profile",
    )
    args = parser.parse_args()

    input_paths = [Path(input_file) for input_file in args.inputs]
    for manifest_path in [Path(path) for path in args.bronze_manifest]:
        input_paths.extend(_captured_paths_from_bronze_manifest(manifest_path))
    if not input_paths:
        parser.error("at least one input file or --bronze-manifest is required")

    result = normalize_extracted_origin_treaties(
        input_paths,
        corpus_version=args.corpus_version,
        minimum_coverage_status=args.minimum_coverage_status,
        parser_profile=normalize_origin_treaty_parser_profile(args.parser_profile),
    )
    output_payload = serialize_origin_treaty_agreements(
        result.records,
        source_files=[str(path) for path in input_paths],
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
    has_blocking = result.quality_report.blocking_issue_count > 0
    if has_invalid and args.allow_invalid:
        has_blocking = any(
            issue.metadata.get("quality_gate") is True
            for issue in result.quality_report.issues
            if issue.severity == "blocked"
        )
    return 1 if has_blocking else 0


def _captured_paths_from_bronze_manifest(manifest_path: Path) -> list[Path]:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return []
    sources = payload.get("sources")
    if not isinstance(sources, list):
        return []
    paths: list[Path] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        captured_path = source.get("captured_path")
        if isinstance(captured_path, str) and captured_path.strip():
            paths.append(Path(captured_path))
    return paths


if __name__ == "__main__":
    raise SystemExit(main())
