"""Reproduce ISO-2 origin countries failing agreement resolution.

Run with:
    python tests/reproductions/repro_batch_origin_iso2_agreement.py
"""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.origin.engine import OriginEngine


def main() -> None:
    """Raise while ISO-2 partner countries do not match agreements."""

    engine = OriginEngine()
    expected = {
        "GB": "uk_eu",
        "CA": "ceta",
        "JP": "eu_japan",
        "NO": "eu_switzerland",
    }
    failures = []
    for country_code, agreement in expected.items():
        resolved, warnings = engine._extract_agreement(country_code)
        if resolved != agreement:
            failures.append(
                f"{country_code}: expected {agreement!r}, got {resolved!r}, warnings={warnings!r}"
            )
    if failures:
        raise SystemExit("REPRODUCED: ISO-2 agreement lookup failed: " + "; ".join(failures))

    print("PASS: ISO-2 origin countries resolve to preferential agreements")


if __name__ == "__main__":
    main()
