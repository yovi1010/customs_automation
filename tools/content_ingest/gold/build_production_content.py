"""Build and validate local production regulatory content artifacts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.config import get_config  # noqa: E402
from customs_assistant.core.content.production import (  # noqa: E402
    rebuild_production_content,
)


def main() -> int:
    """Build ``content.db`` and emit production validation diagnostics.

    Returns:
        Process exit code. Returns non-zero when the built bundle fails validation.
    """

    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        default=str(Path(config.data_path)),
        help="Source data directory containing bronze/silver content inputs",
    )
    parser.add_argument(
        "--output-dir",
        default=str(Path(config.regulatory_content_dir)),
        help="Directory where content.db and manifest.json should be written",
    )
    parser.add_argument(
        "--corpus-version",
        help="Explicit corpus version to store in the manifest",
    )
    parser.add_argument(
        "--diagnostics",
        default="content-production-diagnostics.json",
        help="Path to write production diagnostics JSON",
    )
    parser.add_argument(
        "--taric-baseline",
        help="Full TARIC baseline ZIP, directory, or workbook to replay before gold build",
    )
    parser.add_argument(
        "--taric-delta",
        action="append",
        default=[],
        help=(
            "Daily TARIC publication ZIP/directory/workbook to replay chronologically. "
            "Repeat for multiple daily packages."
        ),
    )
    parser.add_argument(
        "--official-measures-output",
        help=(
            "Destination official_measures.json path. Defaults to "
            "<data-dir>/taric_measures/official_measures.json when --taric-baseline is set."
        ),
    )
    parser.add_argument(
        "--allow-invalid-taric-records",
        action="store_true",
        help="Return success even when TARIC replay reports invalid measure records",
    )
    parser.add_argument(
        "--fail-on-taric-replay-issues",
        action="store_true",
        help="Return a non-zero exit when TARIC replay warnings or errors are reported",
    )
    parser.add_argument(
        "--fail-on-taric-coverage-gaps",
        action="store_true",
        help="Return a non-zero exit when TARIC measure production coverage gaps are detected",
    )
    parser.add_argument(
        "--skip-source-checks",
        action="store_true",
        help="Skip manifest source-file checksum validation",
    )
    parser.add_argument(
        "--origin-vector-index-path",
        help="Optional Chroma vector-index path to record in the manifest",
    )
    parser.add_argument(
        "--origin-vector-index-checksum",
        help="Optional checksum for the Chroma vector index",
    )
    parser.add_argument(
        "--origin-vector-index-version",
        help="Optional vector-index version label",
    )
    args = parser.parse_args()

    if args.taric_delta and not args.taric_baseline:
        parser.error("--taric-delta requires --taric-baseline")
    if args.official_measures_output and not args.taric_baseline:
        parser.error("--official-measures-output requires --taric-baseline")

    result = rebuild_production_content(
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        corpus_version=args.corpus_version,
        diagnostics_path=args.diagnostics,
        taric_baseline_path=args.taric_baseline,
        taric_daily_delta_paths=args.taric_delta,
        official_measures_path=args.official_measures_output,
        skip_source_checks=args.skip_source_checks,
        origin_vector_index_path=args.origin_vector_index_path,
        origin_vector_index_checksum=args.origin_vector_index_checksum,
        origin_vector_index_version=args.origin_vector_index_version,
    )
    payload = result.diagnostics_payload()
    rendered = json.dumps(payload, indent=2, sort_keys=True)

    if result.official_measures_path:
        print(f"Built official TARIC measures: {result.official_measures_path}")
    print(f"Built regulatory content database: {result.db_path}")
    print(f"Built regulatory content manifest: {result.manifest_path}")
    print(f"Wrote production diagnostics: {args.diagnostics}")
    print(rendered)

    taric_replay = result.taric_state_replay
    if taric_replay is not None:
        if taric_replay.measure_report.invalid_records and not args.allow_invalid_taric_records:
            return 1
        if taric_replay.issues and args.fail_on_taric_replay_issues:
            return 1
        if taric_replay.measure_report.coverage_gaps and args.fail_on_taric_coverage_gaps:
            return 1
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
