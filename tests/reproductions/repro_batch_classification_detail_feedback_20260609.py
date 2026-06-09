"""Reproduce final Classification detail-panel feedback regressions."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.classification.classifier import (
    CLASSIFICATION_PROMPT_TEMPLATE,
    CLASSIFICATION_SYSTEM_PROMPT,
)


def _assert(condition: bool, message: str) -> None:
    """Raise an assertion error with a stable reproduction message."""

    if not condition:
        raise AssertionError(message)


def _vehicle_item() -> dict[str, object]:
    """Return a representative batch item matching the reported screenshots."""

    return {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703239000",
        "origin_country": "",
        "invoice_value": 2100.0,
        "currency": "CAD",
        "status": "success",
        "classification_confidence": "medium",
        "confidence_reasoning": (
            "The item is identified as a Ford Fusion passenger vehicle; confirm the "
            "spark-ignition engine capacity before filing."
        ),
        "classification_reasoning": (
            "Under GIR 1 and the Chapter 87 Notes, motor vehicles for the transport "
            "of persons are classified in heading 8703. As a passenger car with a "
            "spark-ignition engine it falls under subheading 8703.23."
        ),
        "legal_notes": [
            "Chapter 87 Note 3",
            "Chapter 87 Explanatory Note (GIR 2(a) application)",
        ],
        "ecj_rulings": [
            {
                "case_number": "62006CJ0486",
                "title": "Judgment of the Court (Eighth Chamber) of 6 December 2007.",
            },
            {
                "case_number": "C-486/06",
                "title": "BVBA Van Landeghem v Belgische Staat.",
            },
        ],
        "alternatives": [
            {
                "code": "8704310000",
                "description": "Motor vehicles for the transport of goods",
                "reason_rejected": (
                    "The Ford Fusion is a passenger vehicle, not a vehicle designed "
                    "for the transport of goods."
                ),
            },
            {
                "code": "8708999790",
                "description": "Parts and accessories of motor vehicles",
                "reason_rejected": "The item is a complete vehicle, not a part or accessory.",
            },
        ],
    }


def _classification_panel_is_not_duplicated() -> None:
    """Classification tab should stop after useful candidate evidence."""

    set_lang("bg")
    html = to_xml(ItemDetailPanel("classification-feedback", 0, _vehicle_item()))
    classification_tab = html.split("vibe-detail-tab-panel-classification", 1)[1].split(
        "vibe-detail-tab-panel-origin",
        1,
    )[0]

    _assert("Reviewer candidate pending" not in classification_tab, "empty reviewer candidate card is still rendered")
    _assert("Кандидат от експерт" not in classification_tab, "empty reviewer candidate badge is still rendered")
    _assert("Въведи алтернативен код" not in classification_tab, "dead alternative-code button is still rendered")
    _assert("GIR мотиви" not in classification_tab, "bottom GIR reasoning block still duplicates candidate reasoning")
    _assert("Юридически контекст" not in classification_tab, "bottom legal context block still duplicates BTI/ECJ evidence")
    _assert("Действия за експерта" not in classification_tab, "bottom reviewer actions block still duplicates the summary")
    _assert(
        "Няма изведена регулаторна експозиция" not in classification_tab,
        "empty regulatory exposure rows should be hidden",
    )
    _assert("Регулаторна експозиция" not in classification_tab, "empty exposure labels should be hidden")
    _assert("BTI/ECJ доказателства" in classification_tab, "selected candidate lost its legal evidence")
    _assert('title="Няма направени промени"' in html, "disabled save action lacks a why-disabled tooltip")
    _assert("Класификационна йерархия" in html, "classification hierarchy heading is not localized")
    _assert("Save Changes" not in html, "English save action leaked into Bulgarian panel")
    _assert("Approve Item" not in html, "English approve action leaked into Bulgarian panel")


def _classification_prompt_blocks_domain_leakage() -> None:
    """Classification prompts should forbid valuation/origin content in all rationale."""

    prompt_text = f"{CLASSIFICATION_SYSTEM_PROMPT}\n{CLASSIFICATION_PROMPT_TEMPLATE}"
    _assert(
        "Restrict your reasoning EXCLUSIVELY" in prompt_text,
        "classification prompt does not contain a strict rationale-domain boundary",
    )
    _assert("DO NOT mention origin" in prompt_text, "classification prompt does not ban origin leakage")
    _assert("incoterms" in prompt_text.lower(), "classification prompt does not ban Incoterms leakage")
    _assert("duty rates" in prompt_text.lower(), "classification prompt does not ban duty-rate leakage")


def main() -> int:
    """Run reproduction checks and return a process status code."""

    checks = [
        ("classification panel duplication", _classification_panel_is_not_duplicated),
        ("classification prompt domain boundary", _classification_prompt_blocks_domain_leakage),
    ]
    failures = 0
    for label, check in checks:
        try:
            check()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL: {label}: {exc}")
        else:
            print(f"PASS: {label}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
