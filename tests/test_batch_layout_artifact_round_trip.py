from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    InvoiceLineExtractionState,
    PrimaryInvoiceScope,
    PrimaryInvoiceScopeSegment,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.batch.ocr_artifacts import OcrArtifactStore, canonicalize_layout_artifact
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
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
    assert extraction.state == InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY
    assert extraction.status == ExtractionRunStatus.NEEDS_REVIEW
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
