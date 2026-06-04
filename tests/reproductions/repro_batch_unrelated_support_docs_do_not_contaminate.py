"""Reproduce unrelated support documents contaminating batch evidence."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.batch.document_intelligence import (  # noqa: E402
    DocumentEvidenceUse,
    DocumentInput,
    DocumentLinkApplicability,
    DocumentReconciler,
)


VEHICLE_PRIMARY_INVOICE = """
Bill to Party REBEL IMPEX 1 Belmeken Str, apt. 15 BULGARIA
Ship to Party REBEL IMPEX 1 Belmeken Str, apt. 15 BULGARIA
SELLER: 9378-6135 QUEBEC INC 4880 rue Berthlaume Pierrefonds, QC H9J3R9
Invoice Number : RA-E19061103 Invoice Date : 11.06.2019 Container N : GLDU7337000
Terms of Delivery : CIF Burgas Payment Terms : BL+150
ORIGINAL INVOICE
N Make Model Year VIN Details Amount CAD
1 Ford Fusion 2017 3FA6P0LU4HR371331 Accidented Vehicle for Export 2,100.00
2 Chevrolet Volt 2016 1G1RA6S53GU124758 Accidented Vehicle for Export 2,600.00
3 Can-Am Maverick 2017 3JBPVAP22HJ000513 Accidented Vehicle for Export 1,900.00
4 Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00
Subtotal 9,100.00 Discount 0.00 Invoice Total, CAD 9,100.00
"""


UNRELATED_TURKISH_FREIGHT_INVOICE = """
GARTNER
THE WORLD OF TRANSPORT
# RECHNUNG
13.03.2019 Auftragsnr.: O11190300291-1
von: Despak Tarim Urunleri Paketleme TR 07200 Muratpasa, Yesilova
nach: BG - Grenze BG 6500 Svilengrad
Produkt 0 EWP Zitrusfruechte Gewicht 0 / 0
Fracht 1.850,00 EUR
Netto 1.850,00 EUR
"""


UNRELATED_SECOND_COMMERCIAL_INVOICE = """
Commercial Invoice
Invoice Number: CI-ORANGE-2026
Seller: Sofia Export OOD
Buyer: Danube Import EOOD
Description: Fresh oranges
Quantity: 100 cartons
Unit price: 12.00 EUR
Total goods value: 1200.00 EUR
Country of origin: Greece
"""


def main() -> None:
    """Run the reproduction."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="inv_1.pdf",
                text=VEHICLE_PRIMARY_INVOICE,
                is_primary=True,
            ),
            DocumentInput(
                filename="turkish_freight.pdf",
                text=UNRELATED_TURKISH_FREIGHT_INVOICE,
            ),
            DocumentInput(
                filename="orange_invoice.pdf",
                text=UNRELATED_SECOND_COMMERCIAL_INVOICE,
            ),
        ]
    )

    assert bundle.primary_goods_document == "inv_1.pdf"
    assert [item["description"] for item in bundle.extraction_items()] == [
        "Ford Fusion 2017 Accidented Vehicle for Export",
        "Chevrolet Volt 2016 Accidented Vehicle for Export",
        "Can-Am Maverick 2017 Accidented Vehicle for Export",
        "Jeep Wrangler 2015 Accidented Vehicle for Export",
    ]

    freight_link = next(
        link
        for link in bundle.document_links
        if link.source_filename == "turkish_freight.pdf"
    )
    assert freight_link.applicability == DocumentLinkApplicability.UNLINKED
    assert freight_link.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]

    scoped_context = bundle.origin_supporting_context_for_primary()
    assert scoped_context.get("country_of_dispatch") not in {"TR", "Turkey"}
    assert "Zitrus" not in str(scoped_context)


if __name__ == "__main__":
    main()
