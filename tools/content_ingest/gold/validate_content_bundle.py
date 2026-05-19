"""CLI for validating the regulatory content runtime bundle."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.config import get_config  # noqa: E402
from customs_assistant.core.content.validation import validate_content_bundle  # noqa: E402


def main() -> int:
    """Run content-bundle validation.

    Returns:
        Process exit code.
    """

    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=str(Path(config.regulatory_content_dir) / "content.db"),
        help="Path to content.db",
    )
    parser.add_argument(
        "--manifest",
        default=str(Path(config.regulatory_content_dir) / "manifest.json"),
        help="Path to manifest.json",
    )
    parser.add_argument(
        "--data-dir",
        default=str(Path(config.data_path)),
        help="Source data directory used for manifest checksum checks",
    )
    parser.add_argument(
        "--diagnostics",
        help="Optional path to write diagnostics JSON",
    )
    parser.add_argument(
        "--skip-source-checks",
        action="store_true",
        help="Skip manifest source-file checksum validation",
    )
    args = parser.parse_args()

    diagnostics = validate_content_bundle(
        db_path=args.db,
        manifest_path=args.manifest,
        data_dir=None if args.skip_source_checks else args.data_dir,
    )
    payload = diagnostics.model_dump(mode="json")
    payload["ok"] = diagnostics.ok
    rendered = json.dumps(payload, indent=2, sort_keys=True)

    if args.diagnostics:
        Path(args.diagnostics).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if diagnostics.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
