"""Build and validate local production regulatory content artifacts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.config import get_config  # noqa: E402
from customs_assistant.core.content.builder import build_content_bundle  # noqa: E402
from customs_assistant.core.content.validation import validate_content_bundle  # noqa: E402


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

    db_path, manifest_path = build_content_bundle(
        output_dir=args.output_dir,
        legacy_data_dir=args.data_dir,
        corpus_version=args.corpus_version,
        origin_vector_index_path=args.origin_vector_index_path,
        origin_vector_index_checksum=args.origin_vector_index_checksum,
        origin_vector_index_version=args.origin_vector_index_version,
    )
    diagnostics = validate_content_bundle(
        db_path=db_path,
        manifest_path=manifest_path,
        data_dir=None if args.skip_source_checks else args.data_dir,
    )
    payload = diagnostics.model_dump(mode="json")
    payload["ok"] = diagnostics.ok
    rendered = json.dumps(payload, indent=2, sort_keys=True)

    diagnostics_path = Path(args.diagnostics)
    diagnostics_path.parent.mkdir(parents=True, exist_ok=True)
    diagnostics_path.write_text(rendered + "\n", encoding="utf-8")
    print(f"Built regulatory content database: {db_path}")
    print(f"Built regulatory content manifest: {manifest_path}")
    print(f"Wrote production diagnostics: {diagnostics_path}")
    print(rendered)
    return 0 if diagnostics.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
