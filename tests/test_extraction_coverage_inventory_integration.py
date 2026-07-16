"""Integration regressions for invoice source-row coverage inventory."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType
from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    _preserve_source_row_inventory,
)
from customs_assistant.batch.document_intelligence.models import (
    DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION,
    ExtractionRowInventoryItem,
    GoodsLineCandidate,
    InvoiceLineExtractionState,
    OcrTableRow,
)
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.core.observations import ExactCustomsNumber


def _candidate(
    description: str,
    *,
    document_id: str,
    table_id: str = "table-1",
    row_number: int = 1,
    line_number: int = 1,
) -> GoodsLineCandidate:
    return GoodsLineCandidate(
        description=description,
        value=10.0,
        exact_value=ExactCustomsNumber.parse(
            "10.00",
            locale="en",
            currency="EUR",
        ),
        currency="EUR",
        provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf",
                source_document_id=document_id,
                source_type="synthetic_table",
                table_id=table_id,
                row_number=row_number,
                line_number=line_number,
            )
        ],
    )


def test_excluded_source_row_cannot_be_promoted_by_generated_candidate() -> None:
    reconciler = DocumentReconciler()
    candidate = _candidate("SUBTOTAL", document_id="doc-excluded")
    baseline = reconciler._build_current_invoice_line_extraction_result(
        normalized_text="COMMERCIAL INVOICE\nSUBTOTAL EUR 10.00",
        document_id="doc-excluded",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
    )
    inventory = baseline.row_inventory[0].model_copy(
        update={
            "candidate_ids": (),
            "disposition": "excluded",
            "reason_codes": ("subtotal_row",),
            "disposition_proof_origin": "deterministic_source_semantics",
            "disposition_proof_version": (DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION),
        }
    )

    result = reconciler._build_current_invoice_line_extraction_result(
        normalized_text="COMMERCIAL INVOICE\nSUBTOTAL EUR 10.00",
        document_id="doc-excluded",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
        row_inventory_override=[inventory],
    )

    assert result.row_inventory[0].disposition == "excluded"
    assert result.row_inventory[0].disposition_proof_origin == "deterministic_source_semantics"
    assert result.row_inventory[0].disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
    assert "source_row_exclusion_candidate_present" in result.coverage.unresolved_gap_codes
    assert result.coverage_invariants_passed is False


def test_unrecognized_exclusion_reason_is_conservatively_unresolved() -> None:
    reconciler = DocumentReconciler()
    candidate = _candidate("Goods A", document_id="doc-unrecognized")
    baseline = reconciler._build_current_invoice_line_extraction_result(
        normalized_text="COMMERCIAL INVOICE\nGoods A EUR 10.00",
        document_id="doc-unrecognized",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
    )
    inventory = baseline.row_inventory[0].model_copy(
        update={
            "candidate_ids": (),
            "disposition": "excluded",
            "reason_codes": ("model_said_ignore",),
        }
    )

    result = reconciler._build_current_invoice_line_extraction_result(
        normalized_text="COMMERCIAL INVOICE\nGoods A EUR 10.00",
        document_id="doc-unrecognized",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
        row_inventory_override=[inventory],
    )

    assert result.row_inventory[0].disposition == "unresolved"
    assert "unrecognized_exclusion_reason" in result.row_inventory[0].reason_codes
    assert result.coverage_invariants_passed is False


def test_inferred_sequence_anchor_cannot_pass_active_coverage() -> None:
    candidate = GoodsLineCandidate(
        description="Goods without source position",
        value=10.0,
        exact_value=ExactCustomsNumber.parse(
            "10.00",
            locale="en",
            currency="EUR",
        ),
        currency="EUR",
    )

    result = DocumentReconciler()._build_current_invoice_line_extraction_result(
        normalized_text="COMMERCIAL INVOICE\nGoods without source position EUR 10.00",
        document_id="doc-inferred-anchor",
        segment_id=None,
        candidates=[candidate],
        tables=[],
        warnings=[],
        strategy_attempts=[],
        state=InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
        recompute_coverage_after_fusion=True,
    )

    assert result.coverage_invariants_passed is False
    assert result.coverage.source_anchor_check_passed is False
    assert "candidate_source_anchor_missing" in result.coverage.unresolved_gap_codes


def test_deterministic_tables_inventory_every_goods_row() -> None:
    text = """
COMMERCIAL INVOICE
| Description | Quantity | Unit price | Amount |
| --- | ---: | ---: | ---: |
| GOODS A | 1 | 10.00 | 10.00 |
| GOODS B | 2 | 10.00 | 20.00 |
| SUBTOTAL | | | 30.00 |
"""
    candidate = _candidate(
        "GOODS A",
        document_id="doc-table-inventory",
        table_id="markdown-table-1",
        row_number=2,
        line_number=5,
    )
    reconciler = DocumentReconciler()

    def strategies(name: str, **_: object):
        if name == "html_ocr_table":
            return [candidate], [], "one recovered row"
        return [], [], "not applicable"

    with patch.object(
        reconciler,
        "_invoice_line_strategy_candidates",
        side_effect=strategies,
    ):
        result = reconciler._extract_invoice_line_candidates(
            text,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            filename="invoice.pdf",
            source_type="synthetic",
            raw_text=text,
            document_id="doc-table-inventory",
        )

    assert [item.disposition for item in result.row_inventory] == [
        "excluded",
        "accepted",
        "unresolved",
        "excluded",
    ]
    assert result.coverage.source_row_signal_count == 4
    assert "source_row_unresolved" in result.coverage.unresolved_gap_codes
    assert result.coverage_invariants_passed is False
    proven_exclusions = [item for item in result.row_inventory if item.disposition == "excluded"]
    assert proven_exclusions
    assert all(
        item.disposition_proof_origin == "deterministic_source_semantics"
        and item.disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
        for item in proven_exclusions
    )


@pytest.mark.parametrize(
    "description",
    [
        "Total Quartz motor oil",
        "packing machine",
        "freight elevator parts",
        "transport container",
    ],
)
def test_goods_descriptions_with_supporting_terms_are_not_proven_exclusions(
    description: str,
) -> None:
    """Broad charge words cannot deterministically remove real goods rows."""

    disposition, reason = DocumentReconciler()._invoice_table_row_disposition(
        OcrTableRow(cells=[description, "1", "10.00"]),
        row_index=1,
        header_index=0,
        roles={"description": [0], "quantity": [1], "line_value": [2]},
        language_codes=["en"],
        continuation_excerpts=set(),
    )

    assert disposition == "unresolved"
    assert reason in {
        "non_goods_supporting_row_unverified",
        "unclassified_goods_row",
    }


def test_explicit_packaging_note_is_a_proven_source_row_exclusion() -> None:
    """A narrow source label can exclude a note without trusting an LLM reason."""

    disposition, reason = DocumentReconciler()._invoice_table_row_disposition(
        OcrTableRow(
            cells=[
                "Packaging note: supplied in IBC containers, no separate charge.",
                "",
                "",
            ]
        ),
        row_index=1,
        header_index=0,
        roles={"description": [0], "quantity": [1], "line_value": [2]},
        language_codes=["en"],
        continuation_excerpts=set(),
    )

    assert disposition == "excluded"
    assert reason == "non_goods_packaging_note"


def test_packaging_label_with_commercial_values_remains_unresolved() -> None:
    """A packaging-prefixed product row cannot receive note-row proof."""

    disposition, reason = DocumentReconciler()._invoice_table_row_disposition(
        OcrTableRow(cells=["Packaging information: sample kit", "2", "50.00"]),
        row_index=1,
        header_index=0,
        roles={"description": [0], "quantity": [1], "line_value": [2]},
        language_codes=["en"],
        continuation_excerpts=set(),
    )

    assert disposition == "unresolved"
    assert reason in {
        "non_goods_supporting_row_unverified",
        "unclassified_goods_row",
    }


def test_fusion_inventory_drops_unmapped_stale_accepted_rows() -> None:
    generated = ExtractionRowInventoryItem(
        source_row_id="source-row-current",
        source_sequence=1,
        candidate_ids=("candidate-current",),
        source_observation_ids=("obs-current",),
        disposition="accepted",
        reason_codes=("source_row_candidate",),
    )
    stale = ExtractionRowInventoryItem(
        source_row_id="source-row-stale",
        source_sequence=1,
        candidate_ids=("candidate-stale",),
        source_observation_ids=("obs-stale",),
        disposition="accepted",
        reason_codes=("source_row_candidate",),
    )

    result = _preserve_source_row_inventory(
        generated=[generated],
        supplied=[stale],
        candidate_id_map={},
    )

    assert result == [generated]


def test_fusion_inventory_preserves_proven_excluded_candidate_row() -> None:
    generated = ExtractionRowInventoryItem(
        source_row_id="source-row-subtotal",
        source_sequence=1,
        candidate_ids=("candidate-subtotal",),
        source_observation_ids=("obs-subtotal",),
        disposition="accepted",
        reason_codes=("source_row_candidate",),
    )
    supplied = generated.model_copy(
        update={
            "candidate_ids": (),
            "disposition": "excluded",
            "reason_codes": ("subtotal_row",),
            "disposition_proof_origin": "deterministic_source_semantics",
            "disposition_proof_version": (DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION),
        }
    )

    result = _preserve_source_row_inventory(
        generated=[generated],
        supplied=[supplied],
        candidate_id_map={},
    )

    assert result[0].disposition == "excluded"
    assert result[0].candidate_ids == ("candidate-subtotal",)
    assert result[0].reason_codes == ("subtotal_row",)
    assert result[0].disposition_proof_origin == "deterministic_source_semantics"
    assert result[0].disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION


def test_fusion_inventory_rejects_unproven_exclusion_reason() -> None:
    generated = ExtractionRowInventoryItem(
        source_row_id="source-row-goods",
        source_sequence=1,
        candidate_ids=("candidate-goods",),
        source_observation_ids=("obs-goods",),
        disposition="accepted",
        reason_codes=("source_row_candidate",),
    )
    supplied = generated.model_copy(
        update={
            "candidate_ids": (),
            "disposition": "excluded",
            "reason_codes": ("model_said_ignore",),
        }
    )

    result = _preserve_source_row_inventory(
        generated=[generated],
        supplied=[supplied],
        candidate_id_map={},
    )

    assert result[0].disposition == "unresolved"
    assert result[0].candidate_ids == ("candidate-goods",)
    assert "unrecognized_exclusion_reason" in result[0].reason_codes
    assert result[0].disposition_proof_origin is None
    assert result[0].disposition_proof_version == ""
