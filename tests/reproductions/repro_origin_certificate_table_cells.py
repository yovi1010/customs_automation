"""Reproduce certificate-origin OCR table extraction failures."""

# ruff: noqa: E402

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
    DocumentReconciler,
)


def _normalize_bundle_origin(certificate_text: str) -> tuple[str | None, str | None, list[str]]:
    """Return raw claimed-origin, normalized origin, and retained alternatives."""

    reconciler = DocumentReconciler(parallel_enabled=False)
    bundle = reconciler.reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                text=(
                    "Commercial Invoice\n"
                    "Description | Quantity | Value\n"
                    "PE - HDPE PIPE - HOSTALEN CRP100 BLACK | 1000 KG | 100 EUR\n"
                ),
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="certificat_origin.pdf",
                text=certificate_text,
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                page_range=[1],
            ),
        ]
    )
    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={record.filename: record.document_type for record in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    raw_claimed = (
        str(bundle.origin_evidence.claimed_origin.value)
        if bundle.origin_evidence.claimed_origin is not None
        else None
    )
    origin = normalized.lines[0].origin_country if normalized.lines else None
    alternatives = [str(fact.value) for fact in bundle.declaration_facts.alternatives]
    return raw_claimed, origin, alternatives


def main() -> None:
    """Run the reproduction assertions."""

    raw_claimed, origin, alternatives = _normalize_bundle_origin(
        "Country of Origin: CE\n"
        "<table><tr><td>Country of Origin - Pays d'origine - Ursprungsland</td>"
        "<td>European Union (Germany)</td></tr></table>"
    )
    assert raw_claimed == "European Union (Germany)", raw_claimed
    assert origin == "DE", origin
    assert "CE" in alternatives, alternatives


def test_origin_certificate_table_cells_reproduction() -> None:
    """Run under pytest."""

    main()


if __name__ == "__main__":
    main()
