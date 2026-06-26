# ruff: noqa: RUF001
"""Reproduce ticket #332 Turkish e-Fatura table extraction failures."""

# ruff: noqa: E402

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType

EFATURA_OCR = """
e-FATURA
| Malzeme / Hizmet Kodu | Malzeme / Hizmet Açıklaması | Malzeme / Hizmet Açıklaması | Malzeme / Hizmet Açıklaması | Miktar | Birim | Birim Fiyat | Malzeme / Hizmet Tutarı | Teslim Şartı | Gönderim Şekli | GTİP İhracat |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 6105 | PVC | İNOVYİ | 267RD | 22.500 KG | PX | 0.9000 EUR | 20.250,00 EUR | FCA | KARAYOLU | 390410000019 |
MENŞE: BELÇİKA
TESLİM,FCA İSTANBUL
GTİP-390410000019
"""


def main() -> None:
    """Assert the issue #332 deterministic extraction contract."""

    bundle = DocumentReconciler().reconcile_text(
        EFATURA_OCR,
        filename="e_faktura.pdf",
        source_type="ocr_verified",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={"e_faktura.pdf": DocumentType.COMMERCIAL_INVOICE},
        primary_goods_document="e_faktura.pdf",
    )

    assert [line.description for line in normalized.lines] == ["PVC INOVYN 267RD"]
    line = normalized.lines[0]
    assert line.quantity == 22500
    assert line.unit == "KG"
    assert line.value == "20250.0 EUR"
    assert line.currency == "EUR"
    assert line.hs_code is None
    assert line.origin_country == "BE"
    assert bundle.declaration_facts.incoterms.incoterm is not None
    assert bundle.declaration_facts.incoterms.incoterm.value == "FCA"
    assert bundle.declaration_facts.incoterms.named_place is not None
    assert bundle.declaration_facts.incoterms.named_place.value == "ISTANBUL"
    assert line.classification_evidence is not None
    codes = line.classification_evidence.document_hs_codes
    assert [code.code for code in codes] == ["390410000019"]
    assert [code.normalized_code for code in codes] == ["390410000019"]
    assert "6105" not in {code.normalized_code for code in codes}


if __name__ == "__main__":
    main()
