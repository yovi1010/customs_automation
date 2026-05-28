"""Reproduce sparse OCR verification fields for non-template invoices."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentReconciler,
    DocumentType,
)


GERMAN_FREIGHT_INVOICE_OCR = """
GARTNER
THE WORLD OF TRANSPORT

GARTNER KG - Zentrale/Head Office: FN 25 765 s Landesgericht Wels
A-4650 Lambach, Linzer Straße 40
UID Nr. ATU 24879503

GARTNER KG · Disposition · A-4650 Lambach · Linzer Straße 40

OGL Food Trade
Lebensmittelvertrieb GmbH
Lohstrasse 25b
85445 OBERDING
DEUTSCHLAND

# RECHNUNG

<table><tr><td>Belegnummer</td><td>Kundennummer</td><td>Belegdatum</td></tr><tr><td>6041962</td><td>2102140</td><td>12.03.2019</td></tr></table>

<table><tr><td>13.03.2019 Auftragsnr.:</td><td>O11190300291-1</td><td></td><td></td></tr><tr><td>LKW:</td><td>Aufl:</td><td>Cont:</td><td>offen</td></tr><tr><td>von:</td><td>Despak Tarim Ürünleri Paketleme</td><td>TR 07200 Muratpasa,Yesilova</td><td></td></tr><tr><td>nach:</td><td>BG - Grenze</td><td>BG 6500 Svilengrad</td><td></td></tr><tr><td>Lade-Nr.:</td><td>6000239247</td><td>Ref.Nr.: 6000239247</td><td></td></tr><tr><td>Produkt</td><td>0 EWP Zitrusfrüchte</td><td>Gewicht 0 / 0</td><td></td></tr><tr><td>Fracht</td><td></td><td></td><td>1.850,00 EUR o</td></tr><tr><td colspan="2">Die Umsatzsteuer schuldet der Leistungsempfänger !</td><td>Netto</td><td>1.850,00 EUR</td></tr></table>

Für speditionelle Leistungen gelangen ausschließlich die Allgemeinen Österreichischen Spediteurbedingungen (AÖSp), jeweils letzte Fassung, kundgemacht im Amtsblatt zur Wiener Zeitung, zur Anwendung, für Beförderungsleistungen im internationalen Straßengetreuerkehr die CMR.
"""


BULGARIAN_FACTURA_OCR = """
ЕИК/ЕГН: 3333333333
ИН по ЗДДС: BG3333333333

Получател:
Фирма 3

# ФАКТУРА
## ОРИГИНАЛ
№ 0000000051
от дата: 26/02/2017 г.

Фирма издател:
Демо Архив поинт
Държава: България
Град: София

<table><tr><th>№</th><th>Код</th><th>Наименование</th><th>МЕ</th><th>Кол-во</th><th>Цена</th><th>Отст. %</th><th>Отст. ст-т</th><th>Стойност</th><th>ДДС %</th><th>Стойност ДДС</th><th>Обща стойност</th></tr><tr><td>1</td><td>001</td><td>Артикул 1</td><td>бр</td><td>4.00</td><td>650.00</td><td>10.00</td><td>65.0000</td><td>2340.00</td><td>20.00</td><td>468.00</td><td>2808.00</td></tr><tr><td>2</td><td>004</td><td>Артикул 4</td><td>бр</td><td>1.00</td><td>120.00</td><td>0.00</td><td>0.0000</td><td>120.00</td><td>20.00</td><td>24.00</td><td>144.00</td></tr><tr><td>3</td><td>005</td><td>Артикул 5</td><td>тон</td><td>1.25</td><td>300.00</td><td>20.00</td><td>60.0000</td><td>300.00</td><td>20.00</td><td>60.00</td><td>360.00</td></tr></table>

Стойност на сделката: 2760.00
ДДС: 552.00
Сума за плащане: 3312.00

словом:
три хиляди триста и дванадесет лева
"""


def main() -> None:
    """Run the reproduction."""

    reconciler = DocumentReconciler()
    german = reconciler.reconcile_text(
        GERMAN_FREIGHT_INVOICE_OCR,
        filename="inv_4.pdf",
        source_type="mistral_ocr",
    )
    german_doc = german.documents[0]
    assert german_doc.document_type == DocumentType.FREIGHT_INVOICE, german_doc
    assert german.declaration_facts.invoice.invoice_number is not None
    assert german.declaration_facts.invoice.invoice_number.value == "6041962"

    bulgarian = reconciler.reconcile_text(
        BULGARIAN_FACTURA_OCR,
        filename="faktura.png",
        source_type="mistral_ocr",
    )
    assert bulgarian.declaration_facts.invoice.invoice_number is not None
    assert bulgarian.declaration_facts.invoice.invoice_number.value == "0000000051"
    assert bulgarian.declaration_facts.currencies.transaction_currency is not None
    assert bulgarian.declaration_facts.currencies.transaction_currency.value == "BGN"
    assert bulgarian.declaration_facts.invoice.goods_value is not None
    assert bulgarian.declaration_facts.invoice.goods_value.value == "2760.00 BGN"
    assert bulgarian.declaration_facts.invoice.total_amount is not None
    assert bulgarian.declaration_facts.invoice.total_amount.value == "3312.00 BGN"
    assert len(bulgarian.goods_candidates) == 3
    assert bulgarian.goods_candidates[0].description == "Артикул 1"
    assert bulgarian.goods_candidates[0].quantity == 4.0
    assert bulgarian.goods_candidates[0].unit == "бр"
    assert bulgarian.goods_candidates[0].value == 2340.0


if __name__ == "__main__":
    main()
