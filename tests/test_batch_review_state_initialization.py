"""Vertical packet-review initialization from a real reconciled bundle."""

from datetime import UTC, datetime
from unittest.mock import patch

from fasthtml.core import to_xml

from app.components.batch_review_surface import render_packet_review_surface
from app.routes.batch_review_surface import append_packet_review_command, build_packet_review_surface
from customs_assistant.batch.decision_pipeline import _approved_domain_dossiers
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.document_intelligence import (
    DocumentBundle,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    ExtractionCoverageReport,
    ExtractionRunStatus,
    InvoiceLineExtractionState,
    SchemaExtractionResult,
)
from customs_assistant.batch.document_intelligence.entity_graph import PacketEntityGraph
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import BatchJob, UploadedInvoice
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrPageLayout,
)
from customs_assistant.batch.processor import BatchProcessor

_INVOICE = """Commercial Invoice
Invoice No: INV-2026-001
Product Laptop computer HS code 847130 quantity 10 pcs goods value 18000 EUR
"""


def _bundle():
    return DocumentReconciler().reconcile_text(
        _INVOICE,
        filename="commercial_invoice.pdf",
        source_type="ocr_verified",
    )


def test_real_bundle_initializes_revision_zero_and_surface() -> None:
    bundle = _bundle()
    ledger, log = initialize_packet_review_state(packet_id="packet-1", owner_id="owner-1", bundle=bundle)
    snapshot = ledger.current_snapshot
    assert snapshot.revision == 0
    assert snapshot.command_log_position == 0
    assert log.revision == 0
    assert snapshot.reviewed_values
    assert snapshot.reviewed_rows
    assert {(role.document_id, role.document_type) for role in snapshot.reviewed_document_roles} == {
        (document_id, record.document_type.value)
        for record in bundle.documents
        for document_id in (record.document_id, record.segment_id)
        if document_id
    }
    assert snapshot.reviewed_missing_information == tuple(sorted(set(bundle.missing_information)))


def test_revision_zero_captures_entity_graph_migration_blockers() -> None:
    amount = {
        "raw_token": "100.00",
        "canonical": "100.00",
        "value": "100.00",
        "currency": "EUR",
        "scale": 2,
        "locale": "en-US",
    }
    graph = PacketEntityGraph.model_validate(
        {
            "schema_version": "packet_entity_graph.v1",
            "charge_allocations": [
                {
                    "charge_entity_id": "charge-1",
                    "decision": "approved",
                    "allocations": [
                        {
                            "allocation_id": "legacy:charge-1:invoice-1",
                            "charge_entity_id": "charge-1",
                            "target_entity_id": "invoice-1",
                            "amount": amount,
                        }
                    ],
                }
            ],
        }
    )

    ledger, _ = initialize_packet_review_state(
        packet_id="packet-migrated",
        owner_id="owner-1",
        bundle=DocumentBundle(
            bundle_id="packet-migrated",
            entity_graph=graph,
        ),
    )

    assert ledger.current_snapshot.unresolved_blocking_issue_ids == (graph.migration_issues[0].issue_id,)


def test_review_snapshot_reports_only_actual_extraction_contract_versions() -> None:
    """Legacy and absent artifacts must not be presented as current v2 data."""

    legacy_bundle = DocumentBundle()
    legacy_ledger, _ = initialize_packet_review_state(
        packet_id="legacy-packet",
        owner_id="owner-1",
        bundle=legacy_bundle,
    )
    legacy_versions = legacy_ledger.current_snapshot.schema_versions
    assert legacy_versions["invoice_line_extraction_result"] == (legacy_bundle.invoice_line_extraction.schema_version)
    assert "schema_extraction_result" not in legacy_versions

    current_result = SchemaExtractionResult(
        schema_version="schema_extraction_result.v2",
        run_id="run-review-version",
        document_id="doc-review-version",
        extractor_profile_version="candidate_r3.contract.v1",
        status=ExtractionRunStatus.BLOCKED,
        coverage=ExtractionCoverageReport(
            status=ExtractionRunStatus.BLOCKED,
            line_state=InvoiceLineExtractionState.BLOCKED,
            material_field_missing=["invoice.total_amount"],
        ),
        requested_keys=["invoice.total_amount"],
        not_found_keys=["invoice.total_amount"],
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
    )
    current_bundle = DocumentBundle(schema_extraction_results=[current_result])
    current_ledger, _ = initialize_packet_review_state(
        packet_id="current-packet",
        owner_id="owner-1",
        bundle=current_bundle,
    )
    assert current_ledger.current_snapshot.schema_versions["schema_extraction_result"] == current_result.schema_version


def test_real_reviewed_row_routes_to_normalized_line_dossier() -> None:
    bundle = _bundle()
    ledger, _ = initialize_packet_review_state(
        packet_id="packet-1",
        owner_id="owner-1",
        bundle=bundle,
    )
    snapshot = ledger.current_snapshot
    ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="reviewer-1",
        owner_id="owner-1",
        reason="Reviewed source packet",
        approved_at=datetime.now(UTC),
    )
    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id=snapshot.reviewed_rows[0].line_id,
        description="Laptop computer",
    )

    dossiers = _approved_domain_dossiers(
        job=BatchJob(job_id="packet-1", owner_id="owner-1", packet_snapshot_ledger=ledger),
        bundle=bundle,
        lines=[line],
        groups=[],
    )

    assert dossiers is not None
    assert dossiers.classification.status == "ready"
    assert {fact.line_ids for fact in dossiers.classification.facts} == {("decl-line-001",)}
    assert any(fact.value == "Laptop computer" for fact in dossiers.classification.facts)
    assert dossiers.valuation.status == "ready"


def test_submit_job_initializes_review_state_before_background_processing() -> None:
    bundle = _bundle()
    processor = BatchProcessor()
    with patch("customs_assistant.batch.processor.threading.Thread.start"):
        job_id = processor.submit_job(
            UploadedInvoice(
                filename="commercial_invoice.pdf",
                file_type="pdf",
                raw_content=b"synthetic",
                document_bundle=bundle,
            ),
            owner_id="owner-1",
        )
    job = processor.get_job(job_id, owner_id="owner-1")
    assert job is not None
    assert job.packet_snapshot_ledger is not None
    assert job.packet_review_command_log is not None
    assert build_packet_review_surface(job).documents


def test_layout_artifact_enriches_source_span_polygon_and_page_text() -> None:
    bundle = _bundle()
    bundle.documents[0].source_artifact_ids = ["artifact-1"]
    artifact = OcrLayoutArtifact(
        artifact_id="artifact-1",
        document_id="commercial_invoice.pdf",
        provider="synthetic",
        source="test",
        normalized_text=_INVOICE,
        pages=[
            OcrPageLayout(
                page_number=1,
                width=1000,
                height=2000,
                blocks=[
                    OcrLayoutBlock(
                        text="INV-2026-001",
                        bbox=OcrBoundingBox(x0=100, y0=200, x1=300, y1=260),
                    )
                ],
            )
        ],
    )
    processor = BatchProcessor()
    with patch("customs_assistant.batch.processor.threading.Thread.start"):
        job_id = processor.submit_job(
            UploadedInvoice(
                filename="commercial_invoice.pdf",
                file_type="pdf",
                raw_content=b"synthetic",
                document_bundle=bundle,
            ),
            owner_id="owner-1",
        )
    job = processor.get_job(job_id, owner_id="owner-1")
    assert job is not None
    surface = build_packet_review_surface(job, artifact_loader=lambda _: artifact)
    invoice_fact = next(item for item in surface.header_facts if item.value == "INV-2026-001")
    source = invoice_fact.sources[0]
    assert source.character_span is not None
    assert source.polygon == ((0.1, 0.1), (0.3, 0.1), (0.3, 0.13), (0.1, 0.13))
    assert surface.documents[0].page_text[0][1] == "INV-2026-001"


def test_missing_layout_artifact_links_to_scoped_source_review() -> None:
    """Unavailable retained OCR text must offer the exact source document."""

    bundle = _bundle()
    bundle.documents[0].source_file_id = 77
    bundle.documents[0].page_range = [1]
    ledger, log = initialize_packet_review_state(
        packet_id="packet-layout-fallback",
        owner_id="owner-1",
        bundle=bundle,
    )
    job = BatchJob(
        job_id="packet-layout-fallback",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )

    surface = build_packet_review_surface(job)
    html = to_xml(render_packet_review_surface(surface))

    assert surface.documents[0].source_href == (
        "/batch/ocr/review/77?sources=true&scope=document"
    )
    assert "Layout text unavailable." not in html
    assert 'href="/batch/ocr/review/77?sources=true&amp;scope=document"' in html


def test_corrected_header_value_is_projected_with_original_source() -> None:
    bundle = _bundle()
    ledger, log = initialize_packet_review_state(packet_id="packet-1", owner_id="owner-1", bundle=bundle)
    job = BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )
    append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CORRECT_FACT,
        target_id="invoice.invoice_number",
        reason="Checked source",
        after_value="INV-CORRECTED",
    )

    invoice_fact = next(
        fact for fact in build_packet_review_surface(job).header_facts if fact.field_key == "invoice.invoice_number"
    )
    assert invoice_fact.value == "INV-CORRECTED"
    assert invoice_fact.sources


def test_segmented_source_href_matches_rendered_document_target() -> None:
    bundle = _bundle()
    bundle.documents[0].segment_id = "segment-1"
    bundle.documents[0].page_range = [1]
    ledger, log = initialize_packet_review_state(packet_id="packet-1", owner_id="owner-1", bundle=bundle)
    job = BatchJob(
        job_id="packet-1",
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=log,
    )

    html = to_xml(render_packet_review_surface(build_packet_review_surface(job)))
    assert 'href="#source-segment-1-page-1"' in html
    assert 'id="source-segment-1-page-1"' in html
