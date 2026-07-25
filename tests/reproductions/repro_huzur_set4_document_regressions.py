# ruff: noqa: E402, I001, RUF001
"""Reproduce Huzur SET_4 document triage and extraction regressions."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (str(ROOT), str(SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)


COMMERCIAL_INVOICE_OCR = """
COMMERCIAL INVOICE
SHIPPER/EXPORTER
HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
DATE 09 FEB 2024 COMMERCIAL INVOICE NO
CI-TR-24-064-2
PLACE OF LOADING
ISTANBUL/TURKEY TRAXX RATE NUMBER
X9625EM / X1437EM
CONSIGNEE / IMPORTER
BULTEM LTD
BG:126705405
City Haskovo, bul.
Bulgaria" 150, fl.5 PLACE OF DISCHARGE
BULGARIA
TERMS OF SALE
FCA ISTANBUL WITH ATR TERMS OF PAYMENT
%100 CASH IN ADVANCE
PACKING: 1250 KGS MANUFACTURER'S BIG BAGS ON PALLETS
TOTAL OF 18 BIGBAGS
NET WEIGHT : 22.500,00 KGS
GROSS WEIGHT: 22.840,00 KGS
COUNTRY OF GOODS ORIGIN:BELGIUM
HS CODE : 390410
QUANTITY (MT) DESCRIPTION UNIT PRICE EUR/MT TOTAL PRICE EUR
22,50 PVC INOVYN 267RD EUR 920,00 EUR 20.700,00
"WE HEREBY CERTIFY THIS INVOICE TO BE TRUE AND CORRECT." TOTAL FCA EUR 20.700,00
"""


CMR_OCR = """
1 Отправитель (наименование, адрес, страна)
Absender (Name, Anschrift, Land)
Internationaler Frachtbrief
HUZUR PLASTIK KIMYEVI MADDELER ITHALAT IHRACAT
SANAYI VE TICARET LIMITED SIRKETI MAHMUTBEY
NO : 11 34217 BAGCILAR/ISTANBUL/TURKEY
2 Empfänger (Name, Anschrift, Land)
BULTEM LTD
BG : 126705405
CITY HASKOVO , BUL.
BULGARIA " 150 , FL.5
3 Место разгрузки груза
Auslieferungsort des Gutes
Место / Ort : HASKOVO
Страна / Land BULGARIA
4 Ort und Tag der Übernahme des Gutes
Место / Ort ISTANBUL
Страна / Land TURKEY
6 Знаки и номера
Kennzeichen und 7 Количество мес
Anzahl der Packs 8 Род упаковки
Art der Verpack. 9 Наименование
Bezeichnung der 10 Статист. №
Statistik-Nr. 11 Вес брутто. кг
Bruttogew., kg 12 Объем, м3
18 BIGBAGS PVC INOVYN 267 22.840,00 GROSS
TOTAL 18 BIGBAGS 22.840,00 GROSS
Frachtzahlungsanweisungen FCA ISTANBUL WITH ATR
"""


EFATURA_OCR = """
e-FATURA
Fatura No: MUH2024000000408
Fatura Tarihi: 08- 02- 2024
Sıra No Malzeme / Hizmet Kodu
Malzeme / Hizmet Açıklaması Açıklamalar Miktar Birim Fiyat İskonto Oranı İskonto Tutarı KDV Oranı KDV Tutarı Malzeme / Hizmet Tutarı Teslim Şartı Eşya Kap Cinsi Kap No Kap Adet Teslim / Bedel Ödeme Yeri Gönderim Şekli GTİP İhracat
1 6105
PVC
İNOVYN
267RD 22.500 KG 0,9200 EUR %
0,00 0,00 EUR 20.700,00 EUR FCA PX 0,00 BG:12670545
City Haskovo,
bul., Bulgaria
150, fl.5 ---
BULGARIA BG
BULGARİSTAN Karayolu 390410000019
Mal / Hizmet Toplam Tutarı 20.700,00 EUR
Toplam İskonto 0,00 EUR
Vergiler Dahil Toplam Tutarı 20.700,00 EUR
Ödenecek Tutarı 20.700,00 EUR
"""


PACKING_LIST_OCR = """
HUZUR
PLASTIK
HUZUR PLASTIK KIMYEVI MADDELER
ITH.IHR.SAN VE TIC.LTD.STI.
Mahmutbey Mah.Tasocagi Yolu Cad.Balance
Gunesli No:19/2 Ic Kapi No:11 Bagcilar/IST.
PACKING LIST
SHIPPER/EXPORTER
HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
09 FEB 2024 PACKING LIST NO.
PL-TR-24-064-2
PLACE OF LOADING
ISTANBUL/TURKEY TRADE PLATE NUMBER
X9625EM / X1437EM
CONSIGNEE / IMPORTER
BULTEM LTD
BG:126705405
City Haskovo, bul.
Bulgaria* 150, fl.5 PLACE OF DISCHARGE
BULGARIA
TERMS OF SALE
FCA ISTANBUL WITH ATR TERMS OF PAYMENT
PACKING: 1250 KGS MANUFACTURER'S BIG BAGS ON PALLETS
TOTAL OF 18 BIGBAGS
NET WEIGHT : 22.500,00 KGS
GROSS WEIGHT: 22.840,00 KGS
COUNTRY OF GOODS ORIGIN:BELGIUM
HS CODE : 390410
COMMODITY DESCRIPTION NET WEIGHT TOTAL GROSS WEIGHT
PVC INOVYN 267 22.500,00 KGS 22.840,00 KGS
SIGNED BY
"""


def main() -> None:
    """Run the reproduction assertions."""

    reconciler = DocumentReconciler()

    invoice = reconciler.reconcile_text(COMMERCIAL_INVOICE_OCR, filename="commercial_invoice.pdf")
    assert invoice.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert invoice.declaration_facts.invoice.invoice_number is not None
    assert invoice.declaration_facts.invoice.invoice_number.value == "CI-TR-24-064-2"
    assert invoice.declaration_facts.invoice.total_amount is not None
    assert invoice.declaration_facts.invoice.total_amount.value == "20.700,00 EUR"
    assert invoice.declaration_facts.currencies.transaction_currency is not None
    assert invoice.declaration_facts.currencies.transaction_currency.value == "EUR"
    assert invoice.declaration_facts.parties.seller is not None
    assert "HUZUR PLASTIK" in invoice.declaration_facts.parties.seller.value
    assert invoice.declaration_facts.parties.buyer is not None
    assert "BULTEM LTD" in invoice.declaration_facts.parties.buyer.value
    assert "HUZUR PLASTIK" not in invoice.declaration_facts.parties.buyer.value
    assert [line.description for line in invoice.goods_candidates] == ["PVC INOVYN 267RD"]
    assert invoice.goods_candidates[0].value == 20700.0

    cmr = reconciler.reconcile_text(CMR_OCR, filename="cmr_1.pdf")
    assert cmr.documents[0].document_type == DocumentType.CMR
    assert cmr.transport_evidence.route_from is not None
    assert cmr.transport_evidence.route_from.value == "ISTANBUL, TURKEY"
    assert cmr.transport_evidence.route_to is not None
    assert cmr.transport_evidence.route_to.value == "HASKOVO, BULGARIA"
    assert cmr.declaration_facts.packages.package_count is not None
    assert cmr.declaration_facts.packages.package_count.value == "18"
    assert any(candidate.description == "PVC INOVYN 267" for candidate in cmr.goods_candidates)
    assert not any("адрес" in candidate.description.casefold() for candidate in cmr.goods_candidates)

    efatura = reconciler.reconcile_text(EFATURA_OCR, filename="e_faktura.pdf")
    assert efatura.documents[0].document_type == DocumentType.COMMERCIAL_INVOICE
    assert len(efatura.goods_candidates) == 1
    assert efatura.goods_candidates[0].description == "PVC INOVYN 267RD"
    assert efatura.goods_candidates[0].quantity == 22500.0
    assert efatura.goods_candidates[0].value == 20700.0

    packing = reconciler.reconcile_text(PACKING_LIST_OCR, filename="packing_list.pdf")
    assert packing.documents[0].document_type == DocumentType.PACKING_LIST
    assert packing.declaration_facts.packages.gross_weight is not None
    assert packing.declaration_facts.packages.gross_weight.value == "22.840,00 KGS"
    assert packing.declaration_facts.packages.net_weight is not None
    assert packing.declaration_facts.packages.net_weight.value == "22.500,00 KGS"
    assert packing.declaration_facts.invoice.total_amount is None
    assert packing.declaration_facts.currencies.transaction_currency is None
    assert any(candidate.description == "PVC INOVYN 267" for candidate in packing.goods_candidates)

    shipment = reconciler.reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=COMMERCIAL_INVOICE_OCR,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="e_faktura.pdf",
                text=EFATURA_OCR,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.SUPPORTING_VALUATION,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="cmr_1.pdf",
                text=CMR_OCR,
                confirmed_document_type=DocumentType.CMR,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="packing_list.pdf",
                text=PACKING_LIST_OCR,
                confirmed_document_type=DocumentType.PACKING_LIST,
                confirmed_role=DocumentRole.SUPPORTING_PACKING,
                reviewer_confirmed=True,
            ),
        ]
    )
    normalized = normalize_declaration_lines(
        shipment.declaration_facts,
        source_document_types={
            document.filename: document.document_type for document in shipment.documents
        },
        primary_goods_document=shipment.primary_goods_document,
        document_links=shipment.document_links,
    )
    assert len(normalized.lines) == 1
    assert normalized.lines[0].description == "PVC INOVYN 267RD"
    assert normalized.lines[0].value == "20700.0 EUR"
    assert shipment.primary_goods_document == "commercial_invoice.pdf"
    assert shipment.declaration_facts.invoice.invoice_number is not None
    assert shipment.declaration_facts.invoice.invoice_number.value == "CI-TR-24-064-2"
    assert shipment.declaration_facts.invoice.total_amount is not None
    assert shipment.declaration_facts.invoice.total_amount.value == "20.700,00 EUR"
    assert shipment.declaration_facts.currencies.transaction_currency is not None
    assert shipment.declaration_facts.currencies.transaction_currency.value == "EUR"

    print("Huzur SET_4 document regression reproduction passed.")


if __name__ == "__main__":
    main()
