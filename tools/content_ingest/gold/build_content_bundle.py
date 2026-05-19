"""CLI wrapper for building the regulatory content bundle."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.builder import build_content_bundle  # noqa: E402

if __name__ == "__main__":
    db_path, manifest_path = build_content_bundle()
    print(f"Built regulatory content database: {db_path}")
    print(f"Built regulatory content manifest: {manifest_path}")
