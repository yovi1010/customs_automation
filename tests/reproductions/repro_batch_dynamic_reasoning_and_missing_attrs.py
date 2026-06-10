"""Reproduce batch detail false affordances and vague confidence guidance."""

from __future__ import annotations

from pathlib import Path
import sys

from fasthtml.core import to_xml


ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from app.i18n import set_lang  # noqa: E402
from app.pages.batch.fasthtml_routes import ItemDetailPanel  # noqa: E402


def main() -> None:
    """Verify only useful alternative toggles render and missing facts are explicit."""

    set_lang("bg")
    item_data = {
        "line_number": 1,
        "description": "Ford Fusion 2017 accidented vehicle",
        "taric_code": "8703239000",
        "taric_description": "Употребявани",
        "classification_reasoning": "Класифицира се като употребяван пътнически автомобил.",
        "classification_confidence": "medium",
        "confidence_reasoning": "Описанието е непълно за точно класифициране.",
        "missing_classification_attributes": [
            "Обем на двигателя (cc)",
            "Тип гориво",
        ],
        "status": "requires_input",
        "classification_workbench": {
            "confidence": "medium",
            "confidence_explanation": {
                "source": "mixed",
                "calibrated_meaning": (
                    "Доказателствата подкрепят вероятен отговор, но един или "
                    "повече съществени факта трябва да бъдат прегледани."
                ),
                "explanation": "Описанието е непълно за точно класифициране.",
                "downgrade_reasons": [],
            },
            "candidates": [
                {
                    "rank": 1,
                    "taric_code": "8703239000",
                    "description": "Употребявани",
                    "source": "model_primary",
                    "reasoning": "Класифицира се като пътнически автомобил.",
                    "selected": True,
                },
                {
                    "rank": 2,
                    "taric_code": "8704210000",
                    "description": "Motor vehicles for the transport of goods",
                    "source": "model_alternative",
                    "reasoning": "Rejected because the vehicle is not designed for goods transport.",
                    "selected": False,
                },
                {
                    "rank": 3,
                    "taric_code": "8705900000",
                    "description": "Special purpose motor vehicles",
                    "source": "model_alternative",
                    "reasoning": (
                        "Rejected because the description identifies a complete passenger "
                        "vehicle and does not state special-purpose equipment, permanently "
                        "mounted machinery, crane equipment, fire fighting equipment, or "
                        "another use that would move the item away from passenger vehicles."
                    ),
                    "selected": False,
                },
            ],
            "can_advance_to_taric_enrichment": False,
        },
    }

    html = to_xml(ItemDetailPanel("dynamic-reasoning", 0, item_data))
    short_card = html.split("8704210000", 1)[1].split("8705900000", 1)[0]
    long_card = html.split("8705900000", 1)[1]

    assert "Покажи още" not in short_card
    assert "vibe-alt-reason-text is-clamped" not in short_card
    assert "Покажи още" in long_card
    assert "vibe-alt-reason-text is-clamped" in long_card
    assert "Липсващи данни" in html
    assert "Обем на двигателя (cc)" in html
    assert "Тип гориво" in html


if __name__ == "__main__":
    main()
