"""Reproduce Bulgarian source excerpt policy gaps.

Run from the repository root:
    python tests/reproductions/repro_bg_source_excerpt_policy.py
"""

# ruff: noqa: E402, RUF001

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState


def reproduce_bulgarian_bti_keeps_original_foreign_text() -> None:
    """Bulgarian BTI cards should show original official excerpts."""

    try:
        set_lang("bg")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "4415202000",
                        "taric_code_formatted": "4415.20.20.00",
                        "description": "Дървени палети",
                        "confidence": "medium",
                        "reasoning": "Класификация според материала и функцията.",
                        "bti_references": [
                            {
                                "bti_reference": "DEBTI24594/23-1",
                                "issuing_country": "DE",
                                "nomenclature_code": "4415.20.20",
                                "binding_status": "persuasive_only",
                                "description_of_goods": "Paletten aus Holz fuer den Warentransport.",
                                "classification_justification": (
                                    "Die Waren sind als flache Holzpaletten einzureihen."
                                ),
                            }
                        ],
                    },
                    "bti_references": [
                        {
                            "bti_reference": "DEBTI24594/23-1",
                            "issuing_country": "DE",
                            "nomenclature_code": "4415.20.20",
                            "binding_status": "persuasive_only",
                            "description_of_goods": "Paletten aus Holz fuer den Warentransport.",
                            "classification_justification": (
                                "Die Waren sind als flache Holzpaletten einzureihen."
                            ),
                        }
                    ],
                },
                include_header=False,
            )
        )

        assert "Paletten aus Holz fuer den Warentransport." in html
        assert "Die Waren sind als flache Holzpaletten einzureihen." in html
        assert "Резюмето на източника не е налично на български." not in html
        assert "Тази ОТИ е издадена на друго лице" in html
    finally:
        set_lang("en")


def main() -> None:
    """Run all reproduction checks."""

    reproduce_bulgarian_bti_keeps_original_foreign_text()


if __name__ == "__main__":
    main()
