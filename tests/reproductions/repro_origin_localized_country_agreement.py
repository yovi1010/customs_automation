"""Reproduce localized country names failing origin agreement resolution.

Run with:
    python tests/reproductions/repro_origin_localized_country_agreement.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.origin.engine import OriginEngine  # noqa: E402


def main() -> None:
    """Raise while localized partner countries do not match agreements."""

    engine = OriginEngine()
    expected = {
        "Япония": "eu_japan",
        "Канада": "ceta",
        "Обединено кралство": "uk_eu",
        "Виетнам": "evfta",
        "Южна Корея": "eu_korea",
        "Сингапур": "eusfta",
        "Турция": "eu_turkey",
        "Швейцария": "eu_switzerland",
        "Мароко": "pem_2023",
        "Сърбия": "pem_2023",
    }
    failures: list[str] = []
    for country_name, agreement in expected.items():
        resolved, warnings = engine._extract_agreement(country_name)
        if resolved != agreement:
            failures.append(
                f"{country_name}: expected {agreement!r}, got {resolved!r}, warnings={warnings!r}"
            )
    if failures:
        raise SystemExit(
            "REPRODUCED: localized agreement lookup failed: " + "; ".join(failures)
        )

    print("PASS: localized origin countries resolve to preferential agreements")


if __name__ == "__main__":
    main()
