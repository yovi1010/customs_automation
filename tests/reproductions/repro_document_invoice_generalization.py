"""Reproduce invoice OCR being classified as an unknown document."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)


VEHICLE_ORIGINAL_INVOICE_TEXT = """
Bill to Party REBEL IMPEX 1 Belmeken Str, apt. 15 Contact: Daniel Angelov Tel: +359889557908 BULSTAT: 205472494
Ship to Party REBEL IMPEX 1 Belmeken Str, apt. 15 Contact: Daniel Angelov Tel: +359889557908 BULSTAT: 205472494
SELLER: 9378-6135 QUEBEC INC 4880 rue Berthlaume Pierrefonds, QC H9J3R9
Invoice Number : RA-E19061103 Invoice Date : 11.06.2019 Container N : GLDU7337000 Terms of Delivery : CIF Burgas Payment Terms : BL+150
ORIGINAL INVOICE
N Make Model Year VIN Details Amount CAD
1 Ford Fusion 2017 3FA6P0LU4HR371331 Accidented Vehicle for Export 2,100.00
2 Chevrolet Volt 2016 1G1RA6S53GU124758 Accidented Vehicle for Export 2,600.00
3 Can-Am Maverick 2017 3JBPVAP22HJ000513 Accidented Vehicle for Export 1,900.00
4 Jeep Wrangler 2015 1C4AJWAG9FL758474 Accidented Vehicle for Export 2,500.00
Subtotal 9,100.00 GST# 829358043 QST# 1219713246 Discount 0.00 Invoice Total, CAD 9,100.00
"""


def main() -> None:
    """Run the reproduction."""

    bundle = DocumentReconciler().reconcile_text(
        VEHICLE_ORIGINAL_INVOICE_TEXT,
        filename="inv_1.pdf",
        source_type="ocr_verified",
    )
    document = bundle.documents[0]

    assert document.document_type == DocumentType.COMMERCIAL_INVOICE, document
    assert document.role == DocumentRole.PRIMARY_GOODS_INVOICE, document
    assert bundle.goods_candidates, bundle
    assert bundle.goods_candidates[0].currency == "CAD", bundle.goods_candidates[0]


if __name__ == "__main__":
    main()
