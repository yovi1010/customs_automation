"""Reproduce classification panel accordion ordering and bilingual hierarchy gaps."""

from __future__ import annotations

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat import fasthtml_routes as routes


def test_bulgarian_classification_sections_are_ordered_after_confidence(monkeypatch) -> None:
    """Classification result accordions should follow the broker review order."""

    monkeypatch.setattr(
        routes,
        "_hierarchy_data",
        [
            {
                "section": "IX",
                "title": "Wood and articles of wood",
                "chapters": [
                    {
                        "number": "44",
                        "title": "Wood and articles of wood; wood charcoal",
                        "title_bg": "Дървен материал и изделия от дървен материал; дървени въглища",
                        "headings": [
                            {
                                "code": "4415",
                                "description": (
                                    "Packing cases, boxes, crates, drums and similar packings, "
                                    "of wood; cable-drums of wood; pallets, box pallets and other "
                                    "load boards, of wood; pallet collars of wood."
                                ),
                                "description_bg": (
                                    "Опаковъчни каси, кутии, щайги, барабани и подобни опаковки "
                                    "от дърво; макари за кабели от дърво; палети, бокс-палети "
                                    "и други товарни платформи от дърво; палетни надставки от дърво."
                                ),
                                "subheadings": [
                                    {
                                        "code": "4415.20",
                                        "description": "Pallets, box pallets and other load boards; pallet collars",
                                        "description_bg": (
                                            "Палети, бокс-палети и други товарни платформи; палетни надставки"
                                        ),
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    )

    try:
        set_lang("bg")
        html = to_xml(
            routes.ClassificationState(
                {
                    "classification": {
                        "taric_code": "4415202000",
                        "taric_code_formatted": "4415.20.20.00",
                        "description": "Обикновени палети; подпори за палети",
                        "confidence": "high",
                        "reasoning": "Палетите се класифицират по материала и предназначението.",
                        "alternatives": [
                            {
                                "code": "4415100000",
                                "description": "Packing cases and boxes",
                                "reason_rejected": "Not a box or crate.",
                            }
                        ],
                        "bti_references": [
                            {
                                "bti_reference": "BG-OTI-1",
                                "issuing_country": "BG",
                                "nomenclature_code": "4415202000",
                                "description_of_goods": "Дървени палети",
                            }
                        ],
                    }
                },
                include_header=False,
            )
        )
    finally:
        set_lang("en")

    section_labels = [
        "Обосновка на класификацията",
        "Класификационна йерархия",
        "Алтернативи разгледани",
        "ОТИ Решения",
    ]
    positions = [html.index(label) for label in section_labels]
    assert positions == sorted(positions)
    assert "Източници:" not in html
    assert "Източници и решения" not in html

    assert "Дървен материал и изделия от дървен материал; дървени въглища" in html
    assert "Опаковъчни каси, кутии, щайги" in html
    assert "Палети, бокс-палети и други товарни платформи" in html
    assert "Wood and articles of wood; wood charcoal" not in html
    assert "Packing cases, boxes, crates" not in html
    assert "Pallets, box pallets and other load boards" not in html
