#!/usr/bin/env python
"""Reproduce the BTI read-only database startup failure.

This script verifies that the BTI search engine can be constructed even when
the default read-only database path is absent. Before the fix, the script
raises ``duckdb.IOException`` during engine initialization.

Run with:
    python tests/reproductions/repro_bti_missing_db.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


def main() -> int:
    """Execute the reproduction check.

    Returns:
        Process exit status. ``0`` means the engine handled a missing database
        path gracefully.
    """
    from customs_assistant.classification.bti_search import BTISearchEngine

    missing_db = ROOT / "data" / "repro_missing_bti.duckdb"
    if missing_db.exists():
        missing_db.unlink()

    engine = BTISearchEngine(db_path=str(missing_db), read_only=True)
    try:
        results = engine.search_by_code("8501")
    finally:
        engine.close()

    if results != []:
        print("Expected an empty result set for a missing BTI database.")
        return 1

    print("BTI search engine handled a missing database path cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
