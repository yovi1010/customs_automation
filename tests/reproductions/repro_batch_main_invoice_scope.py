"""Reproduce batch extraction leaking supporting-document goods into invoice rows."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentInput,
    DocumentReconciler,
)


BULGARIAN_MAIN_INVOICE_OCR = """
# ФАКТУРА
№ 0000000051
от дата: 26/02/2017 г.
Валута: BGN

№ Код Наименование МЕ Кол-во Цена Отст. % Отст. ст-т Стойност ДДС % Стойност ДДС Обща стойност
1 001 Артикул 1 бр 4.00 650.00 10.00 65.0000 2340.00 20.00 468.00 2808.00
2 004 Артикул 4 бр 1.00 120.00 0.00 0.0000 120.00 20.00 24.00 144.00
3 005 Артикул 5 тон 1.25 300.00 20.00 60.0000 300.00 20.00 60.00 360.00
4 006 Артикул 6 бр 2.00 80.00 0.00 0.0000 160.00 20.00 32.00 192.00

Стойност на сделката: 2920.00
Сума за плащане: 3504.00
словом: три хиляди петстотин и четири лева
"""


SUPPORTING_VEHICLE_DOCUMENT_OCR = """
Supporting document reference only
Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00 CAD
"""


def main() -> None:
    """Run the reproduction."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="main_commercial_invoice.pdf",
                text=BULGARIAN_MAIN_INVOICE_OCR,
                is_primary=True,
            ),
            DocumentInput(
                filename="supporting_reference.pdf",
                text=SUPPORTING_VEHICLE_DOCUMENT_OCR,
            ),
        ]
    )

    assert bundle.primary_goods_document == "main_commercial_invoice.pdf"

    items = bundle.extraction_items()
    assert [item["description"] for item in items] == [
        "Артикул 1",
        "Артикул 4",
        "Артикул 5",
        "Артикул 6",
    ]
    assert [item["value"] for item in items] == [2340.0, 120.0, 300.0, 160.0]
    assert {item["currency"] for item in items} == {"BGN"}
    assert not any("Jeep Wrangler" in str(item["description"]) for item in items)


if __name__ == "__main__":
    main()
