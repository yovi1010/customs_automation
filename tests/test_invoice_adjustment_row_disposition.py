"""Synthetic regressions for invoice credits and final-total row roles."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.extraction_candidates import (
    CandidateInvoiceRow,
    CandidateRowDisposition,
    CandidateRowDispositionKind,
)
from customs_assistant.batch.document_intelligence.extraction_evidence import (
    EvidenceRegionKind,
    ExtractionEvidenceRegion,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)


def _row(text: str, sequence: int) -> ExtractionEvidenceRegion:
    """Make a minimal synthetic table row with stable source IDs."""

    return ExtractionEvidenceRegion(
        region_id=f"region-{sequence:024x}",
        sequence=sequence,
        page_number=1,
        kind=EvidenceRegionKind.TABLE_ROW,
        text=text,
        material=True,
        observation_ids=(f"obs-{sequence:024x}",),
        source_row_id=f"source-row-{sequence:024x}",
        table_id="invoice-table",
        row_index=sequence,
    )


def test_credit_and_final_total_labels_are_proven_non_goods_rows() -> None:
    """A labeled credit and final total remain adjustments, not goods."""

    reason = DocumentObjectExtractionAgent._deterministic_non_goods_region_reason
    assert reason(_row("description=Credit note | amount=118.80 USD", 1)) == "credit_row"
    assert reason(_row("description=Invoice total | amount=18,581.20 USD", 2)) == "total_row"


def test_product_name_containing_total_is_not_a_non_goods_disposition() -> None:
    """The exact adjustment label check leaves commercial product names alone."""

    assert DocumentObjectExtractionAgent._deterministic_non_goods_region_reason(
        _row("description=Total Quartz engine oil | quantity=4 | amount=100 USD", 3)
    ) is None


def test_uncertain_non_goods_role_may_keep_its_row_candidate_for_review() -> None:
    """A candidate stays available when the model role is not source-proven."""

    disposition = CandidateRowDisposition(
        source_region_id="region-000000000000000000000004",
        disposition=CandidateRowDispositionKind.NON_GOODS,
        observation_ids=("obs-000000000000000000000004",),
        candidate=CandidateInvoiceRow(
            description="Synthetic coated sample",
            source_excerpt="Synthetic coated sample | amount=12.00 USD",
        ),
        reason_code="model_non_goods_uncertain",
    )

    assert disposition.candidate is not None
