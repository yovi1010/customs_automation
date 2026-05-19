"""CLI wrapper for building the regulatory content bundle."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.builder import build_content_bundle  # noqa: E402


def main() -> int:
    """Build the regulatory content bundle.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        help="Directory where content.db and manifest.json should be written",
    )
    parser.add_argument(
        "--legacy-data-dir",
        help="Source data directory to ingest instead of the configured data path",
    )
    parser.add_argument(
        "--corpus-version",
        help="Explicit corpus version to store in the manifest",
    )
    args = parser.parse_args()

    db_path, manifest_path = build_content_bundle(
        output_dir=args.output_dir,
        legacy_data_dir=args.legacy_data_dir,
        corpus_version=args.corpus_version,
    )
    print(f"Built regulatory content database: {db_path}")
    print(f"Built regulatory content manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
