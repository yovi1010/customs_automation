from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

import customs_assistant.batch.ocr_artifacts as ocr_artifacts_module
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    InvoiceLineExtractionResult,
    InvoiceLineExtractionState,
    PrimaryInvoiceScope,
    PrimaryInvoiceScopeSegment,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.extraction_candidate_fusion import (
    build_coverage_neutral_invoice_extraction,
    fuse_invoice_line_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    GoodsLineCandidate,
    InvoiceLineCandidateBatch,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.ocr_artifacts import OcrArtifactStore, canonicalize_layout_artifact
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.core.models import EvidenceProvenance
from tests.fixtures.ocr_layout_customs_case import invoice_layout_payload


def _artifact() -> OcrLayoutArtifact:
    payload = invoice_layout_payload()
    page = payload["pages"][0]  # type: ignore[index]
    page["rotation_degrees"] = 90  # type: ignore[index]
    page["reading_order"] = ["p1-b-title"]  # type: ignore[index]
    cell = page["tables"][0]["cells"][0]  # type: ignore[index]
    cell["row_span"] = 2  # type: ignore[index]
    cell["column_span"] = 3  # type: ignore[index]
    return canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(payload),
        source_content=b"synthetic-invoice-pdf",
        run_id="run-001",
        provider_config_version="mistral-ocr-latest:html",
    )


def _mismatched_total_artifact() -> OcrLayoutArtifact:
    """Return a layout invoice whose explicit total contradicts its row value."""

    payload = invoice_layout_payload()
    payload["normalized_text"] += "\nInvoice total 1.00 EUR"  # type: ignore[operator]
    return canonicalize_layout_artifact(
        OcrLayoutArtifact.model_validate(payload),
        source_content=b"synthetic-mismatched-total-invoice",
        run_id="run-mismatched-total",
        provider_config_version="mistral-ocr-latest:html",
    )


def test_content_addressed_round_trip_preserves_layout(tmp_path) -> None:
    artifact = _artifact()
    store = OcrArtifactStore(tmp_path)
    reference = store.save(artifact)
    restored = store.load(reference.artifact_id)

    assert restored == artifact
    assert restored.source_sha256 == hashlib.sha256(b"synthetic-invoice-pdf").hexdigest()
    assert restored.artifact_id == reference.artifact_id
    assert restored.pages[0].rotation_degrees == 90
    assert restored.pages[0].reading_order == ["p1-b-title"]
    assert restored.pages[0].tables[0].cells[0].row_span == 2
    assert restored.pages[0].tables[0].cells[0].column_span == 3


def test_metadata_only_duplicate_artifact_save_reuses_existing_content(tmp_path) -> None:
    store = OcrArtifactStore(tmp_path)
    first = _artifact()
    duplicate = first.model_copy(
        update={"run_id": "run-duplicate", "created_at": "2026-07-20T12:00:00+00:00"}
    )
    original_reference = store.save(first)
    original_bytes = (tmp_path / f"{first.artifact_id}.json").read_bytes()

    duplicate_reference = store.save(duplicate)

    assert duplicate_reference == original_reference
    assert (tmp_path / f"{first.artifact_id}.json").read_bytes() == original_bytes


def test_concurrent_duplicate_artifact_saves_publish_once_without_temp_files(
    tmp_path,
) -> None:
    store = OcrArtifactStore(tmp_path)
    artifact = _artifact()
    variants = tuple(
        artifact.model_copy(
            update={
                "run_id": f"concurrent-run-{index}",
                "created_at": f"2026-07-20T12:00:{index:02d}+00:00",
            }
        )
        for index in range(8)
    )

    with ThreadPoolExecutor(max_workers=len(variants)) as executor:
        references = tuple(executor.map(store.save, variants))

    assert {reference.artifact_id for reference in references} == {artifact.artifact_id}
    assert store.load(artifact.artifact_id).artifact_id == artifact.artifact_id
    assert not tuple(tmp_path.glob("*.tmp"))


def test_artifact_identity_collision_with_different_content_fails_closed(
    tmp_path,
    monkeypatch,
) -> None:
    store = OcrArtifactStore(tmp_path)
    forced_id = "a" * 64
    first = _artifact().model_copy(update={"artifact_id": forced_id})
    different = _mismatched_total_artifact().model_copy(update={"artifact_id": forced_id})
    monkeypatch.setattr(
        ocr_artifacts_module,
        "artifact_content_hash",
        lambda _artifact: forced_id,
    )
    store.save(first)
    original_bytes = (tmp_path / f"{forced_id}.json").read_bytes()

    with pytest.raises(ValueError, match="different content"):
        store.save(different)

    assert (tmp_path / f"{forced_id}.json").read_bytes() == original_bytes
    assert not tuple(tmp_path.glob("*.tmp"))


def test_layout_extraction_json_round_trip_preserves_value_and_coverage_identity() -> None:
    """Layout rows retain stable source identity beside values and coverage."""

    artifact = _artifact()
    extraction = DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
    ).extract_from_layout_artifact(
        artifact,
        filename="synthetic_invoice.pdf",
        source_type="synthetic_ocr_layout",
    )

    assert extraction.schema_version == "schema_extraction_result.v2"
    assert extraction.document_id == artifact.document_id
    assert extraction.input_artifact_ids == [artifact.artifact_id]
    assert extraction.status == extraction.coverage.status
    assert extraction.status != ExtractionRunStatus.NOT_CHECKED
    assert "legacy_schema_coverage_not_recomputed" not in extraction.migration_issue_codes

    item = extraction.line_items[0]
    assert item.candidate_id.startswith("candidate-")
    assert item.observation_ids
    assert all(observation_id.startswith("obs-") for observation_id in item.observation_ids)
    assert list(extraction.coverage.candidate_row_ids) == [item.candidate_id]
    assert list(extraction.coverage.input_observation_ids) == item.observation_ids

    inventory_item = extraction.row_inventory[0]
    assert inventory_item.source_row_id.startswith("source-row-")
    assert list(inventory_item.candidate_ids) == [item.candidate_id]
    assert list(inventory_item.source_observation_ids) == item.observation_ids

    content_sha256 = extraction.content_sha256
    restored = SchemaExtractionResult.model_validate_json(extraction.model_dump_json())
    assert restored == extraction
    assert restored.content_sha256 == content_sha256
    assert restored.line_items[0].candidate_id == item.candidate_id
    assert restored.row_inventory[0].source_row_id == inventory_item.source_row_id

    changed_value = restored.model_copy(deep=True)
    changed_value.line_items[0].description += " UPDATED"
    assert changed_value.content_sha256 != content_sha256

    changed_coverage = restored.model_copy(
        update={
            "coverage": restored.coverage.model_copy(
                update={
                    "source_table_count": restored.coverage.source_table_count + 1,
                }
            )
        }
    )
    assert changed_coverage.content_sha256 != content_sha256


def test_layout_refresh_preserves_failed_total_check_and_artifact_lineage() -> None:
    """Layout rows cannot erase a prior invoice-total mismatch or its input ID."""

    artifact = _mismatched_total_artifact()
    bundle = DocumentReconciler().reconcile_layout_artifact(
        artifact,
        filename="synthetic_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )

    extraction = bundle.invoice_line_extraction
    assert extraction.coverage.line_total_check_passed is False
    assert extraction.state == InvoiceLineExtractionState.BLOCKED
    assert extraction.status == ExtractionRunStatus.BLOCKED
    assert "invoice_total_unreconciled" in extraction.unresolved_gaps
    assert artifact.artifact_id in extraction.input_artifact_ids

    restored = DocumentBundle.model_validate_json(bundle.model_dump_json())
    assert restored.invoice_line_extraction == extraction
    assert restored.invoice_line_extraction.content_sha256 == extraction.content_sha256


def test_authoritative_segment_metadata_rebuilds_joined_layout_row_identity() -> None:
    """Schema, goods, merged, and invoice rows share authoritative coordinates."""

    artifact = _artifact()
    reconciler = DocumentReconciler()
    bundle = reconciler.reconcile_layout_artifact(
        artifact,
        filename="synthetic_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    document = DocumentInput(
        filename="synthetic_invoice.pdf",
        text=artifact.normalized_text,
        source_file_id=71,
        parent_filename="packet.pdf",
        segment_id="packet-71-pages-7",
        page_range=[7],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
        layout_artifacts=[artifact],
    )
    old_output_ids = {
        candidate_id
        for item in bundle.invoice_line_extraction.fusion_inputs
        for candidate_id in item.output_candidate_ids
    }

    reconciler._apply_document_input_metadata(bundle, document)

    invoice_extraction = bundle.invoice_line_extraction
    schema_extraction = bundle.schema_extraction_results[0]
    expected_candidate_id = invoice_extraction.candidates[0].candidate_id
    expected_observation_ids = invoice_extraction.candidates[0].observation_ids
    assert invoice_extraction.document_id == document.segment_id
    assert invoice_extraction.segment_id == document.segment_id
    assert schema_extraction.document_id == document.segment_id
    assert schema_extraction.segment_id == document.segment_id
    assert bundle.goods_candidates[0].candidate_id == expected_candidate_id
    assert bundle.merged_goods_candidates[0].candidate_id == expected_candidate_id
    assert schema_extraction.line_items[0].candidate_id == expected_candidate_id
    assert bundle.goods_candidates[0].observation_ids == expected_observation_ids
    assert bundle.merged_goods_candidates[0].observation_ids == expected_observation_ids
    assert schema_extraction.line_items[0].observation_ids == expected_observation_ids
    assert artifact.artifact_id in invoice_extraction.input_artifact_ids
    _assert_fusion_references(invoice_extraction)
    assert invoice_extraction.fusion_inputs
    assert not old_output_ids & {
        candidate_id for item in invoice_extraction.fusion_inputs for candidate_id in item.output_candidate_ids
    }
    assert all(
        provenance.source_document_id == document.segment_id
        and provenance.source_segment_id == document.segment_id
        and provenance.page_number == 7
        for item in invoice_extraction.fusion_inputs
        for provenance in item.candidate.provenance
    )
    for candidate in [
        bundle.goods_candidates[0],
        bundle.merged_goods_candidates[0],
        invoice_extraction.candidates[0],
    ]:
        assert candidate.provenance[0].source_document_id == document.segment_id
        assert candidate.provenance[0].source_segment_id == document.segment_id
        assert candidate.provenance[0].page_number == 7

    restored = DocumentBundle.model_validate_json(bundle.model_dump_json())
    assert restored == bundle


def test_packet_invoice_merge_preserves_child_artifact_identity_round_trip() -> None:
    """Packet coverage retains ordered invoice and schema artifact lineage."""

    artifact = _artifact()
    reconciler = DocumentReconciler()
    child = reconciler.reconcile_layout_artifact(
        artifact,
        filename="synthetic_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    schema_only_artifact_id = "schema-only-artifact"
    child.schema_extraction_results[0].input_artifact_ids = [
        schema_only_artifact_id,
        artifact.artifact_id,
    ]
    scope = PrimaryInvoiceScope(
        selected_primary_document="synthetic_invoice.pdf",
        included_segments=[
            PrimaryInvoiceScopeSegment(
                filename="synthetic_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                included_for="primary_invoice",
            )
        ],
    )

    merged = reconciler._merge_invoice_line_extraction_results(
        [child],
        candidates=child.goods_candidates,
        primary_invoice_scope=scope,
    )
    restored = type(merged).model_validate_json(merged.model_dump_json())

    assert merged.input_artifact_ids == [
        artifact.artifact_id,
        schema_only_artifact_id,
    ]
    assert restored == merged
    assert restored.content_sha256 == merged.content_sha256
    assert merged.fusion_policy_version == child.invoice_line_extraction.fusion_policy_version
    assert len(merged.fusion_inputs) == len(child.invoice_line_extraction.fusion_inputs)
    _assert_fusion_references(merged)


def test_packet_invoice_merge_rejects_ambiguous_legacy_provenance_ids() -> None:
    """Multiple stable IDs cannot borrow one legacy filename scope."""

    artifact = _artifact()
    reconciler = DocumentReconciler()
    child = reconciler.reconcile_layout_artifact(
        artifact,
        filename="synthetic_invoice.pdf",
        source_type="synthetic_ocr_layout",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    conflicting = child.goods_candidates[0].model_copy(deep=True)
    for provenance in conflicting.provenance:
        provenance.source_document_id = "different-layout-artifact"
    scope = PrimaryInvoiceScope(
        selected_primary_document="synthetic_invoice.pdf",
        included_segments=[
            PrimaryInvoiceScopeSegment(
                filename="synthetic_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                included_for="primary_invoice",
            )
        ],
    )

    merged = reconciler._merge_invoice_line_extraction_results(
        [child],
        candidates=[*child.goods_candidates, conflicting],
        primary_invoice_scope=scope,
    )

    assert merged.candidates == []
    assert merged.fusion_inputs == []
    assert merged.state is InvoiceLineExtractionState.BLOCKED


def test_reconcile_documents_preserves_invoice_candidate_fusion_state() -> None:
    """The normal packet path must retain raw proposals and linked decisions."""

    artifact = _artifact()
    document = DocumentInput(
        filename="synthetic_invoice.pdf",
        text=artifact.normalized_text,
        source_file_id=71,
        parent_filename="packet.pdf",
        segment_id="packet-71-pages-7",
        page_range=[7],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
        layout_artifacts=[artifact],
    )

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents([document])

    extraction = bundle.invoice_line_extraction
    assert extraction.candidates
    assert extraction.fusion_policy_version
    assert extraction.fusion_inputs
    _assert_fusion_references(extraction)


def test_schema_agent_candidate_layer_survives_metadata_and_packet_merge() -> None:
    """Review-only model rows survive audit paths without becoming goods."""

    filename = "schema_candidate_invoice.pdf"
    reconciler = DocumentReconciler(parallel_enabled=False)
    child = reconciler.reconcile_text(
        "Commercial Invoice\nInvoice Number: INV-SCHEMA-ONLY",
        filename=filename,
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    prior = child.invoice_line_extraction
    candidate = GoodsLineCandidate(
        description="LLM-only review row",
        provenance=[
            EvidenceProvenance(
                source_document=filename,
                source_document_id=prior.document_id,
                source_type="llm_extraction",
                table_id="schema-table",
                row_number=1,
                line_number=4,
            )
        ],
    )
    fusion = fuse_invoice_line_candidates(
        [
            InvoiceLineCandidateBatch(
                source_kind="schema_agent",
                strategy_name="schema_agent_candidate_r4",
                candidates=[candidate],
            )
        ],
        document_id=prior.document_id,
    )
    child.invoice_line_extraction = build_coverage_neutral_invoice_extraction(
        prior,
        fusion,
        document_id=prior.document_id,
        segment_id=None,
    )
    assert not child.goods_candidates

    document = DocumentInput(
        filename=filename,
        text="Commercial Invoice\nInvoice Number: INV-SCHEMA-ONLY",
        source_file_id=81,
        segment_id="packet-81-pages-3",
        page_range=[3],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
    )
    reconciler._apply_document_input_metadata(child, document)

    assert not child.goods_candidates
    assert [item.description for item in child.invoice_line_extraction.candidates] == ["LLM-only review row"]
    _assert_fusion_references(child.invoice_line_extraction)
    scope = PrimaryInvoiceScope(
        selected_primary_document=filename,
        included_segments=[
            PrimaryInvoiceScopeSegment(
                filename=filename,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                included_for="primary_invoice",
            )
        ],
    )
    packet_extraction = reconciler._merge_invoice_line_extraction_results(
        [child],
        candidates=[],
        primary_invoice_scope=scope,
    )

    assert [item.description for item in packet_extraction.candidates] == ["LLM-only review row"]
    assert packet_extraction.status == ExtractionRunStatus.NEEDS_REVIEW
    _assert_fusion_references(packet_extraction)


def test_identical_unpositioned_rows_from_two_children_keep_distinct_lineage() -> None:
    """Inferred child anchors prevent cross-document proposal-ID collisions."""

    reconciler = DocumentReconciler(parallel_enabled=False)
    children = []
    for index in (1, 2):
        filename = f"unpositioned_child_{index}.pdf"
        child = reconciler.reconcile_text(
            f"Commercial Invoice\nInvoice Number: INV-UNPOSITIONED-{index}",
            filename=filename,
            source_type="synthetic_ocr",
            document_type_override=DocumentType.COMMERCIAL_INVOICE,
        )
        prior = child.invoice_line_extraction
        fusion = fuse_invoice_line_candidates(
            [
                InvoiceLineCandidateBatch(
                    source_kind="schema_agent",
                    strategy_name="schema_agent_candidate_r4",
                    candidates=[
                        GoodsLineCandidate(
                            description="Same unpositioned goods",
                            value=10.0,
                            currency="EUR",
                        )
                    ],
                )
            ],
            document_id=prior.document_id,
        )
        child.invoice_line_extraction = build_coverage_neutral_invoice_extraction(
            prior,
            fusion,
            document_id=prior.document_id,
            segment_id=None,
        )
        child.documents[0].document_id = prior.document_id
        children.append(child)
    scope = PrimaryInvoiceScope(
        selected_primary_document="unpositioned_child_1.pdf",
        included_segments=[
            PrimaryInvoiceScopeSegment(
                filename=f"unpositioned_child_{index}.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=(DocumentRole.PRIMARY_GOODS_INVOICE if index == 1 else DocumentRole.SUPPORTING_GOODS_DETAIL),
                included_for=("primary_invoice" if index == 1 else "invoice_continuation"),
            )
            for index in (1, 2)
        ],
    )

    merged = reconciler._merge_invoice_line_extraction_results(
        children,
        candidates=[],
        primary_invoice_scope=scope,
    )

    assert [candidate.description for candidate in merged.candidates] == [
        "Same unpositioned goods",
        "Same unpositioned goods",
    ]
    assert len({candidate.candidate_id for candidate in merged.candidates}) == 2
    assert len({item.input_candidate_id for item in merged.fusion_inputs}) == 2
    _assert_fusion_references(merged)


def test_authoritative_page_mapping_preserves_equal_rows_on_distinct_pages() -> None:
    """Local page coordinates map independently and cannot collapse rows."""

    filename = "two_page_invoice.pdf"
    reconciler = DocumentReconciler(parallel_enabled=False)
    child = reconciler.reconcile_text(
        "Commercial Invoice\nInvoice Number: INV-TWO-PAGE",
        filename=filename,
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    prior = child.invoice_line_extraction
    candidates = [
        GoodsLineCandidate(
            description="Identical goods",
            provenance=[
                EvidenceProvenance(
                    source_document=filename,
                    source_document_id=prior.document_id,
                    source_type="synthetic_layout",
                    page_id=f"page-{page_number}",
                    page_number=page_number,
                    table_id="goods-lines",
                    row_number=1,
                    line_number=4,
                )
            ],
        )
        for page_number in (1, 2)
    ]
    fusion = fuse_invoice_line_candidates(
        [
            InvoiceLineCandidateBatch(
                source_kind="layout",
                strategy_name="layout_schema_line_items",
                candidates=candidates,
            )
        ],
        document_id=prior.document_id,
    )
    child.invoice_line_extraction = build_coverage_neutral_invoice_extraction(
        prior,
        fusion,
        document_id=prior.document_id,
        segment_id=None,
    )
    child.goods_candidates = [candidate.model_copy(deep=True) for candidate in fusion.candidates]

    document = DocumentInput(
        filename=filename,
        text="Commercial Invoice\nInvoice Number: INV-TWO-PAGE",
        source_file_id=91,
        segment_id="packet-91-pages-7-8",
        page_range=[7, 8],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
    )
    reconciler._apply_document_input_metadata(child, document)

    extraction = child.invoice_line_extraction
    assert len(extraction.candidates) == 2
    assert len({candidate.candidate_id for candidate in extraction.candidates}) == 2
    assert {candidate.provenance[0].page_number for candidate in extraction.candidates} == {7, 8}
    assert len(extraction.fusion_inputs) == 2
    _assert_fusion_references(extraction)

    reconciler._apply_document_input_metadata(child, document)
    repeated = child.invoice_line_extraction
    assert len(repeated.candidates) == 2
    assert {candidate.provenance[0].page_number for candidate in repeated.candidates} == {7, 8}
    _assert_fusion_references(repeated)


def test_out_of_range_local_page_is_preserved_without_row_collapse() -> None:
    """Malformed page coordinates stay distinct and force human review."""

    filename = "out_of_range_page_invoice.pdf"
    reconciler = DocumentReconciler(parallel_enabled=False)
    child = reconciler.reconcile_text(
        "Commercial Invoice\nInvoice Number: INV-OUT-OF-RANGE",
        filename=filename,
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    prior = child.invoice_line_extraction
    candidates = [
        GoodsLineCandidate(
            description="Identical positioned goods",
            quantity=1.0,
            unit="kg",
            value=10.0,
            currency="EUR",
            provenance=[
                EvidenceProvenance(
                    source_document=filename,
                    source_document_id=prior.document_id,
                    source_type="synthetic_layout",
                    page_number=page_number,
                    table_id="goods-lines",
                    row_number=1,
                    line_number=4,
                )
            ],
        )
        for page_number in (2, 3)
    ]
    fusion = fuse_invoice_line_candidates(
        [
            InvoiceLineCandidateBatch(
                source_kind="layout",
                strategy_name="layout_schema_line_items",
                candidates=candidates,
            )
        ],
        document_id=prior.document_id,
    )
    child.invoice_line_extraction = build_coverage_neutral_invoice_extraction(
        prior,
        fusion,
        document_id=prior.document_id,
        segment_id=None,
    )
    child.goods_candidates = [candidate.model_copy(deep=True) for candidate in fusion.candidates]
    document = DocumentInput(
        filename=filename,
        text="Commercial Invoice\nInvoice Number: INV-OUT-OF-RANGE",
        source_file_id=92,
        segment_id="packet-92-pages-7-8",
        page_range=[7, 8],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
    )

    reconciler._apply_document_input_metadata(child, document)

    extraction = child.invoice_line_extraction
    assert len(extraction.candidates) == 2
    assert {candidate.provenance[0].page_number for candidate in extraction.candidates} == {3, 8}
    assert "source_page_coordinate_out_of_range" in extraction.unresolved_gaps
    assert extraction.status == ExtractionRunStatus.NEEDS_REVIEW
    assert extraction.coverage_invariants_passed is False
    _assert_fusion_references(extraction)


def test_packet_fusion_raw_inputs_replay_with_child_document_identity() -> None:
    """A packet replay cannot replace child identity with the aggregate ID."""

    document = DocumentInput(
        filename="identity_invoice.pdf",
        text="\n".join(
            [
                "Commercial Invoice",
                "Invoice Number: INV-IDENTITY",
                "| Line | Description | Quantity | Unit | Unit Price | Amount EUR |",
                "| --- | --- | ---: | --- | ---: | ---: |",
                "| 1 | Identity goods | 1 | kg | 10.00 | 10.00 |",
                "Invoice Total EUR 10.00",
            ]
        ),
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
    )
    reconciler = DocumentReconciler(parallel_enabled=False)
    extraction = reconciler.reconcile_documents([document]).invoice_line_extraction

    assert extraction.document_id.startswith("packet-")
    assert all(
        provenance.source_document_id and provenance.source_document_id != extraction.document_id
        for item in extraction.fusion_inputs
        for provenance in item.candidate.provenance
    )
    replay = fuse_invoice_line_candidates(
        reconciler._invoice_fusion_batches_from_extraction(
            extraction,
            fallback_candidates=extraction.candidates,
        ),
        document_id=extraction.document_id,
        segment_id=extraction.segment_id,
    )
    assert [candidate.candidate_id for candidate in replay.candidates] == [
        candidate.candidate_id for candidate in extraction.candidates
    ]


def test_packet_merge_accepts_authoritative_id_with_blank_display_filename() -> None:
    """Optional display filenames cannot orphan an authoritative child row."""

    filename = "blank_display_name_invoice.pdf"
    text = "\n".join(
        [
            "Commercial Invoice",
            "Invoice Number: INV-BLANK-DISPLAY",
            "| Line | Description | Quantity | Unit | Unit Price | Amount EUR |",
            "| --- | --- | ---: | --- | ---: | ---: |",
            "| 1 | Authoritative identity goods | 1 | kg | 10.00 | 10.00 |",
            "Invoice Total EUR 10.00",
        ]
    )
    document = DocumentInput(
        filename=filename,
        text=text,
        source_file_id=102,
        segment_id="packet-102-page-1",
        page_range=[1],
        confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
        confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        reviewer_confirmed=True,
    )
    reconciler = DocumentReconciler(parallel_enabled=False)
    child = reconciler.reconcile_text(
        text,
        filename=filename,
        source_type="synthetic_ocr",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    reconciler._apply_document_input_metadata(child, document)
    for candidate in [
        *child.goods_candidates,
        *child.invoice_line_extraction.candidates,
        *(item.candidate for item in child.invoice_line_extraction.fusion_inputs),
    ]:
        for provenance in candidate.provenance:
            provenance.source_document = ""
            assert provenance.source_document_id == document.segment_id
    scope = PrimaryInvoiceScope(
        selected_primary_document=filename,
        included_segments=[
            PrimaryInvoiceScopeSegment(
                filename=filename,
                page_range=[1],
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                included_for="primary_invoice",
            )
        ],
    )

    merged = reconciler._merge_invoice_line_extraction_results(
        [child],
        candidates=child.goods_candidates,
        primary_invoice_scope=scope,
    )

    assert [candidate.description for candidate in merged.candidates] == ["Authoritative identity goods"]
    _assert_fusion_references(merged)


def test_packet_merge_synthesizes_missing_legacy_fusion_lineage() -> None:
    """Mixed stored versions retain every row but cannot claim completeness."""

    reconciler = DocumentReconciler(parallel_enabled=False)
    children = [
        reconciler.reconcile_text(
            "\n".join(
                [
                    "Commercial Invoice",
                    "Invoice Number: INV-MIXED",
                    "| Line | Description | Quantity | Unit | Unit Price | Amount EUR |",
                    "| --- | --- | ---: | --- | ---: | ---: |",
                    f"| 1 | Mixed goods {index} | 1 | kg | 10.00 | 10.00 |",
                    "Invoice Total EUR 20.00",
                ]
            ),
            filename=f"mixed_invoice_{index}.pdf",
            source_type="synthetic_ocr",
            document_type_override=DocumentType.COMMERCIAL_INVOICE,
        )
        for index in (1, 2)
    ]
    legacy = children[1].invoice_line_extraction
    children[1].invoice_line_extraction = legacy.model_copy(
        deep=True,
        update={
            "fusion_policy_version": "",
            "fusion_inputs": [],
            "candidate_alternatives": [],
            "merge_diagnostics": [],
        },
    )
    scope = PrimaryInvoiceScope(
        parent_filename="mixed_invoice_packet.pdf",
        selected_primary_document="mixed_invoice_1.pdf",
        included_segments=[
            PrimaryInvoiceScopeSegment(
                filename=f"mixed_invoice_{index}.pdf",
                parent_filename="mixed_invoice_packet.pdf",
                page_range=[index],
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=(DocumentRole.PRIMARY_GOODS_INVOICE if index == 1 else DocumentRole.SUPPORTING_GOODS_DETAIL),
                included_for=("primary_invoice" if index == 1 else "invoice_continuation"),
            )
            for index in (1, 2)
        ],
    )

    merged = reconciler._merge_invoice_line_extraction_results(
        children,
        candidates=[candidate for child in children for candidate in child.goods_candidates],
        primary_invoice_scope=scope,
    )

    selected_ids = {candidate.candidate_id for candidate in merged.candidates}
    referenced_ids = {candidate_id for item in merged.fusion_inputs for candidate_id in item.output_candidate_ids}
    assert len(selected_ids) == 2
    assert referenced_ids == selected_ids
    assert "unknown" in {item.source_kind for item in merged.fusion_inputs}
    assert "fusion_lineage_synthesized" in merged.unresolved_gaps
    assert merged.status == ExtractionRunStatus.NEEDS_REVIEW
    assert merged.coverage_invariants_passed is False
    _assert_fusion_references(merged)

    incomplete_payload = merged.model_dump(mode="json")
    incomplete_payload["fusion_inputs"] = [
        item for item in incomplete_payload["fusion_inputs"] if item["source_kind"] != "unknown"
    ]
    with pytest.raises(ValueError, match="requires fusion input lineage"):
        InvoiceLineExtractionResult.model_validate(incomplete_payload)


def test_packet_invoice_extraction_is_independent_of_input_order() -> None:
    """Primary and continuation pages produce one deterministic packet state."""

    documents = [
        DocumentInput(
            filename=f"packet_invoice_page_{page_number}.pdf",
            parent_filename="packet_invoice.pdf",
            source_file_id=101,
            segment_id=f"packet-101-page-{page_number}",
            page_range=[page_number],
            text="\n".join(
                [
                    "Commercial Invoice",
                    "Invoice Number: INV-ORDER",
                    "| Line | Description | Quantity | Unit | Unit Price | Amount EUR |",
                    "| --- | --- | ---: | --- | ---: | ---: |",
                    f"| {page_number} | Goods {'Alpha' if page_number == 1 else 'Beta'} | 1 | kg | 10.00 | 10.00 |",
                    "Invoice Total EUR 10.00",
                ]
            ),
            confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
            confirmed_role=(
                DocumentRole.PRIMARY_GOODS_INVOICE if page_number == 1 else DocumentRole.SUPPORTING_GOODS_DETAIL
            ),
            reviewer_confirmed=True,
        )
        for page_number in (1, 2)
    ]

    forward = DocumentReconciler(parallel_enabled=False).reconcile_documents(documents)
    reversed_packet = DocumentReconciler(parallel_enabled=False).reconcile_documents(list(reversed(documents)))

    assert forward.primary_invoice_scope == reversed_packet.primary_invoice_scope
    assert forward.invoice_line_extraction.model_dump(
        mode="json"
    ) == reversed_packet.invoice_line_extraction.model_dump(mode="json")
    assert forward.invoice_line_extraction.content_sha256 == reversed_packet.invoice_line_extraction.content_sha256
    assert [candidate.description for candidate in forward.invoice_line_extraction.candidates] == [
        "Goods Alpha",
        "Goods Beta",
    ]


def test_invoice_fusion_contract_rejects_broken_audit_references() -> None:
    """Persisted input and diagnostic links must resolve after serialization."""

    extraction = (
        DocumentReconciler()
        .reconcile_layout_artifact(
            _artifact(),
            filename="synthetic_invoice.pdf",
            source_type="synthetic_ocr_layout",
            document_type_override=DocumentType.COMMERCIAL_INVOICE,
        )
        .invoice_line_extraction
    )
    payload = extraction.model_dump(mode="json")
    payload["fusion_inputs"][0]["output_candidate_ids"] = ["candidate-ffffffffffffffffffffffff"]

    with pytest.raises(ValueError, match="unknown output candidate"):
        InvoiceLineExtractionResult.model_validate(payload)

    diagnostic_payload = extraction.model_dump(mode="json")
    assert any(item["input_candidate_ids"] for item in diagnostic_payload["merge_diagnostics"])
    diagnostic_payload["fusion_policy_version"] = ""
    diagnostic_payload["fusion_inputs"] = []
    diagnostic_payload["candidate_alternatives"] = []
    with pytest.raises(ValueError, match="requires a policy version"):
        InvoiceLineExtractionResult.model_validate(diagnostic_payload)


def _assert_fusion_references(
    extraction: InvoiceLineExtractionResult,
) -> None:
    """Assert that every persisted fusion link resolves in one result."""

    candidate_ids = {candidate.candidate_id for candidate in extraction.candidates}
    input_ids = {item.input_candidate_id for item in extraction.fusion_inputs}
    assert candidate_ids
    assert input_ids
    assert all(
        item.output_candidate_ids and set(item.output_candidate_ids) <= candidate_ids
        for item in extraction.fusion_inputs
    )
    assert all(
        alternative.input_candidate_id in input_ids and alternative.selected_candidate_id in candidate_ids
        for alternative in extraction.candidate_alternatives
    )
    assert all(
        set(diagnostic.input_candidate_ids) <= input_ids and set(diagnostic.output_candidate_ids) <= candidate_ids
        for diagnostic in extraction.merge_diagnostics
    )


def test_store_is_immutable_and_restart_safe(tmp_path) -> None:
    artifact = _artifact()
    OcrArtifactStore(tmp_path).save(artifact)
    restarted = OcrArtifactStore(tmp_path)
    assert restarted.load(artifact.artifact_id) == artifact

    path = tmp_path / f"{artifact.artifact_id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["normalized_text"] = "tampered"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="content hash"):
        restarted.load(artifact.artifact_id)


def test_backward_compatible_load_marks_missing_geometry(tmp_path) -> None:
    legacy = {
        "document_id": "legacy-doc",
        "provider": "legacy",
        "source": "cache",
        "normalized_text": "legacy page text",
        "pages": [{"page_number": 1, "blocks": [{"text": "legacy page text"}]}],
    }
    restored = OcrArtifactStore(tmp_path).load_payload(legacy)

    assert restored.schema_version == "2.0"
    assert restored.pages[0].page_id == "page-1"
    assert restored.layout_capability == "missing_geometry"
    assert "layout_geometry_unavailable" in restored.extraction_warnings


def test_duplicate_pages_are_rejected() -> None:
    payload = invoice_layout_payload()
    payload["pages"] = [payload["pages"][0], payload["pages"][0]]  # type: ignore[index]
    with pytest.raises(ValueError, match="duplicate page"):
        canonicalize_layout_artifact(
            OcrLayoutArtifact.model_validate(payload),
            source_content=b"duplicate",
            run_id="run-duplicate",
        )


def test_stale_atomic_write_files_are_removed_without_touching_fresh_files(
    tmp_path,
) -> None:
    """Periodic retention removes abandoned OCR writes after the shared TTL."""

    store = OcrArtifactStore(tmp_path)
    stale = tmp_path / "stale.json.tmp"
    fresh = tmp_path / "fresh.json.tmp"
    stale.write_text("incomplete", encoding="utf-8")
    fresh.write_text("incomplete", encoding="utf-8")
    old = datetime.now(UTC) - timedelta(days=1)
    os.utime(stale, (old.timestamp(), old.timestamp()))

    assert store.cleanup_stale_temporary_files(cutoff=datetime.now(UTC) - timedelta(hours=2)) == 1
    assert not stale.exists()
    assert fresh.exists()
