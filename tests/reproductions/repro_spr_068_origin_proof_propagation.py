"""Reproduce SPR-068 certificate proof propagation into origin context."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"

for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path in sys.path:
        sys.path.remove(path)

sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

PRIMARY_INVOICE = (
    "Commercial Invoice\n"
    "Description | Quantity | Value\n"
    "PE - HDPE PIPE - HOSTALEN CRP100 BLACK | 1000 KG | 100 EUR\n"
)


def main() -> None:
    """Run the SPR-068 proof propagation reproduction."""

    from customs_assistant.batch.decision_pipeline import _origin_context_from_line
    from customs_assistant.batch.declaration_lines import normalize_declaration_lines
    from customs_assistant.batch.declaration_origin import DeclarationOriginLineContext
    from customs_assistant.batch.document_intelligence import (
        DocumentBundle,
        DocumentInput,
        DocumentRole,
        DocumentType,
    )
    from customs_assistant.batch.document_intelligence.reconciler.coordinator import (
        DocumentReconciler,
    )
    from customs_assistant.batch.models import BatchJob

    def _bundle(*supporting_documents: DocumentInput) -> DocumentBundle:
        """Return a reconciled bundle with one primary invoice."""

        return DocumentReconciler(parallel_enabled=False).reconcile_documents(
            [
                DocumentInput(
                    filename="invoice.pdf",
                    text=PRIMARY_INVOICE,
                    is_primary=True,
                    confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                    confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                ),
                *supporting_documents,
            ]
        )

    def _context(bundle: DocumentBundle) -> DeclarationOriginLineContext:
        """Return declaration-origin context for the first normalized line."""

        result = normalize_declaration_lines(
            bundle.declaration_facts,
            source_document_types={record.filename: record.document_type for record in bundle.documents},
            primary_goods_document=bundle.primary_goods_document,
            document_links=bundle.document_links,
        )
        assert result.lines
        line = result.lines[0].model_copy(update={"hs_code": "3901209000"})
        return _origin_context_from_line(
            line,
            job=BatchJob(job_id="spr-068-repro", trade_direction="import"),
            bundle=bundle,
        )

    certificate_context = _context(
        _bundle(
            DocumentInput(
                filename="certificat_origin.pdf",
                text="Certificate of Origin\nCountry of Origin: Germany",
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                page_range=[1],
            )
        )
    )
    assert certificate_context.proof_available is True
    assert certificate_context.proof_type == "certificate_of_origin"
    assert certificate_context.proof_evidence
    assert not certificate_context.movement_evidence

    atr_context = _context(
        _bundle(
            DocumentInput(
                filename="A_TR.pdf",
                text="A.TR Movement Certificate\nCountry of exportation: Germany\nDestination: Turkey",
                confirmed_document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
                page_range=[1],
            )
        )
    )
    assert atr_context.proof_available is None
    assert atr_context.proof_type is None
    assert not atr_context.proof_evidence
    assert atr_context.movement_evidence
    assert atr_context.movement_evidence[0].evidence_type == "atr"

    print("SPR-068 reproduction passed")


if __name__ == "__main__":
    main()
