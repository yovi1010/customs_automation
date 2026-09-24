"""Stable, revision-bound source citations for the editable batch draft."""

from __future__ import annotations

import fitz
import pytest
from fasthtml.common import to_xml
from starlette.testclient import TestClient

from app.pages.batch_flow.evidence_preview import render_evidence_region
from app.pages.batch_flow.source_review import source_revision, stable_source_id
from customs_assistant.batch.ocr_quality import (
    OcrBoundingBox,
    OcrLayoutArtifact,
    OcrLayoutBlock,
    OcrPageLayout,
)
from customs_assistant.batch.models import BatchJob
from tests.test_meaningful_packet_review import _packet


def test_source_ids_bind_revision_and_region_instead_of_source_order() -> None:
    job = BatchJob(job_id="citation-packet", document_bundle=_packet("Example Ltd"))
    revision = source_revision(job)
    anchor = {
        "source_document": "invoice.pdf",
        "source_file_id": 7,
        "page_number": 1,
        "table_id": "table-1",
        "row_number": 2,
        "cell_ids": ["cell-3"],
        "source_region": "row-2",
        "excerpt": "Synthetic goods row",
    }
    first = stable_source_id(job.job_id, revision, "goods.description", type("S", (), anchor)())
    same_anchor = stable_source_id(job.job_id, revision, "goods.description", type("S", (), dict(anchor))())
    moved = stable_source_id(
        job.job_id, revision, "goods.description", type("S", (), {**anchor, "source_region": "row-3"})()
    )
    changed_revision = stable_source_id(job.job_id, "s1-r0", "goods.description", type("S", (), anchor)())
    assert first == same_anchor
    assert first != moved
    assert first != changed_revision


def test_region_id_resolves_repeated_text_and_ambiguous_excerpt_abstains() -> None:
    with fitz.open() as document:
        page = document.new_page(width=400, height=400)
        page.insert_text((40, 80), "Repeated synthetic source")
        page.insert_text((40, 180), "Repeated synthetic source")
        content = document.tobytes()
    page_layout = OcrPageLayout(
        page_number=1,
        width=400,
        height=400,
        blocks=[
            OcrLayoutBlock(
                block_id="region-a", text="Repeated synthetic source",
                bbox=OcrBoundingBox(x0=30, y0=60, x1=260, y1=90),
            ),
            OcrLayoutBlock(
                block_id="region-b", text="Repeated synthetic source",
                bbox=OcrBoundingBox(x0=30, y0=160, x1=260, y1=190),
            ),
        ],
    )
    artifact = OcrLayoutArtifact(artifact_id="synthetic-layout", pages=[page_layout])

    selected = render_evidence_region(
        content, artifact, 1, source_region="region-b", excerpt="Repeated synthetic source"
    )
    assert selected is not None and selected[0].startswith(b"\x89PNG")
    assert selected[1] == "verified source region"
    assert render_evidence_region(content, artifact, 1, excerpt="Repeated synthetic source") is None


def test_source_preview_rejects_pages_outside_source_or_document_ranges() -> None:
    from types import SimpleNamespace

    from app.pages.batch_flow.routes import _citation_preview_page

    record = SimpleNamespace(page_range=[1, 2])
    assert _citation_preview_page(SimpleNamespace(page_range=[1, 2], page_number=2), record) == 2
    assert _citation_preview_page(SimpleNamespace(page_range=[1, 2], page_number=3), record) is None
    assert _citation_preview_page(SimpleNamespace(page_range=[3, 4], page_number=3), record) is None


def test_table_geometry_is_labeled_as_table_level_and_missing_geometry_abstains() -> None:
    from customs_assistant.batch.ocr_quality import OcrLayoutTable

    with fitz.open() as document:
        page = document.new_page(width=400, height=400)
        content = document.tobytes()
    page_layout = OcrPageLayout(
        page_number=1,
        width=400,
        height=400,
        tables=[OcrLayoutTable(table_id="table-1", bbox=OcrBoundingBox(x0=20, y0=30, x1=300, y1=200))],
    )
    artifact = OcrLayoutArtifact(artifact_id="synthetic-table", pages=[page_layout])
    rendered = render_evidence_region(content, artifact, 1, table_id="table-1")
    assert rendered is not None and rendered[1] == "table-level source"

    page_layout.tables[0].bbox = None
    assert render_evidence_region(content, artifact, 1, table_id="table-1") is None


def test_pixel_geometry_maps_through_the_original_pdf_crop_box() -> None:
    with fitz.open() as document:
        page = document.new_page(width=400, height=400)
        page.set_cropbox(fitz.Rect(50, 60, 350, 360))
        page.insert_text((80, 100), "Crop box source")
        content = document.tobytes()
    artifact = OcrLayoutArtifact(
        artifact_id="crop-box-layout",
        pages=[OcrPageLayout(
            page_number=1,
            width=300,
            height=300,
            blocks=[OcrLayoutBlock(
                block_id="crop-region",
                text="Crop box source",
                bbox=OcrBoundingBox(x0=20, y0=20, x1=120, y1=70),
            )],
        )],
    )
    rendered = render_evidence_region(content, artifact, 1, source_region="crop-region")
    assert rendered is not None and rendered[0].startswith(b"\x89PNG")
    with fitz.open(stream=rendered[0], filetype="png") as crop:
        assert crop[0].rect.width > 100
        assert crop[0].rect.height > 50


def test_source_review_uses_revision_bound_source_actions() -> None:
    from app.pages.batch_flow.routes import comparison_matrix_for_job
    from app.pages.batch_flow.source_review import render_draft_source_review

    job = BatchJob(job_id="citation-review", document_bundle=_packet("Example Ltd"))
    html = to_xml(render_draft_source_review(job.job_id, comparison_matrix_for_job(job), job))
    assert "citation_id=src-" in html
    assert "&amp;revision=s" in html
    assert "source_index" not in html


def test_source_review_labels_reviewer_corrections_separately() -> None:
    from app.i18n import set_lang
    from app.pages.batch_flow.routes import comparison_matrix_for_job
    from app.pages.batch_flow.source_review import render_draft_source_review

    set_lang("en")
    job = BatchJob(job_id="citation-correction", document_bundle=_packet("Example Ltd"))
    matrix = comparison_matrix_for_job(job)
    field = next(field for field in matrix.fields if field.sources)
    html = to_xml(
        render_draft_source_review(
            job.job_id,
            matrix,
            job,
            reviewed_values={field.field_key: "Reviewer-corrected synthetic value"},
        )
    )
    assert "Reviewer-corrected synthetic value" in html
    assert "reviewer corrected" in html
    set_lang("bg")


def test_calculation_and_recommendation_sheets_keep_input_and_rule_citations() -> None:
    from app.pages.batch_flow.draft import _line_row, render_origin_sheet, render_taric_sheet
    from app.pages.batch_flow.routes import comparison_matrix_for_job
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.core.models import EvidenceProvenance

    job = BatchJob(job_id="citation-domain", document_bundle=_packet("Example Ltd"))
    item = ProcessedLineItem(
        line_number=1,
        description="Synthetic goods",
        taric_code="8471300000",
        origin_country="VN",
        origin_flow_status="review_required",
        origin_citations=["Synthetic origin rule article"],
        source_provenance=[
            EvidenceProvenance(
                source_document="invoice.pdf", source_document_id="invoice-1",
                source_type="ocr_table", field_path="classification.evidence",
                excerpt="Synthetic composition evidence", page_number=1,
                table_id="table-1", row_number=2, source_region="table-1-row-2",
            ),
            EvidenceProvenance(
                source_document="invoice.pdf", source_document_id="invoice-1",
                source_type="ocr_table", field_path="valuation.invoice_value",
                excerpt="EUR 100.00", page_number=1,
            ),
        ],
    )
    job.items = [item]
    tariff = to_xml(render_taric_sheet(job.job_id, item, job=job))
    origin = to_xml(render_origin_sheet(job.job_id, item, job=job))
    line = to_xml(_line_row(job.job_id, item, matrix=comparison_matrix_for_job(job), reviewed_values={}, job=job))
    assert "citation_id=src-" in tariff
    assert "Synthetic composition evidence" in tariff
    assert "Synthetic origin rule article" in origin
    assert "review_required" in origin
    assert "EUR 100.00" not in line  # value appears as a source link, not duplicated into the editable result
    assert "citation_id=src-" in line


def test_source_citation_is_denied_from_another_session(monkeypatch) -> None:
    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from app.pages.batch_flow.routes import comparison_matrix_for_job
    from tests.batch_session_scope import bind_job_to_client

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = BatchJob(job_id="citation-cross-session", document_bundle=_packet("Example Ltd"))
    with TestClient(app_main.app) as owner_client:
        job = bind_job_to_client(owner_client, job)
        processor.jobs[job.job_id] = job
        matrix = comparison_matrix_for_job(job)
        source = next(source for field in matrix.fields for source in field.sources)
        field = next(field for field in matrix.fields if source in field.sources)
        revision = source_revision(job)
        citation_id = stable_source_id(job.job_id, revision, field.field_key, source)
        stale = owner_client.get(
            f"/batch/flow/{job.job_id}/draft/evidence?citation_id={citation_id}&revision=s999-r999"
        )
        assert stale.status_code == 409

    with TestClient(app_main.app) as other_client:
        response = other_client.get(
            f"/batch/flow/{job.job_id}/draft/evidence?citation_id={citation_id}&revision={revision}"
        )
    assert response.status_code == 404


@pytest.mark.parametrize("calculated", [True, False])
def test_provisional_preview_source_is_resolved_without_authoritative_items(monkeypatch, calculated):
    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.batch.models import ProcessedLineItem, ProvisionalDecisionPreview
    from customs_assistant.batch.provisional_decision import preview_input_hash
    from customs_assistant.core.models import EvidenceProvenance
    from app.routes.batch_flow_resolution import ensure_job_packet_review_state
    from tests.batch_session_scope import bind_job_to_client
    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    job = BatchJob(job_id="preview-source", document_bundle=_packet("Example Ltd"))
    document = job.document_bundle.documents[0]
    document.source_file_id = 7
    document.page_range = [1]
    source = EvidenceProvenance(source_document=document.filename, source_document_id=document.document_id,
        field_path="goods.description", page_number=1, excerpt="Synthetic goods")
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, job)
        ensure_job_packet_review_state(job)
        job.provisional_decision_preview = ProvisionalDecisionPreview(
            snapshot_sha256=job.packet_snapshot_ledger.current_snapshot.content_sha256,
            input_sha256=preview_input_hash(job), status="completed",
            items=[ProcessedLineItem(line_number=1, description="Synthetic goods", source_provenance=[source])])
        if not calculated:
            source_items = job.provisional_decision_preview.items
            job.provisional_decision_preview = None
            monkeypatch.setattr(BatchJob, "provisional_draft_items", lambda self: source_items)
        processor.jobs[job.job_id] = job
        monkeypatch.setattr(app_main, "_get_session_batch_file", lambda *a: {"id": 7, "mime_type": "application/pdf"})
        monkeypatch.setattr(app_main, "_batch_file_content", lambda row: b"synthetic file")
        revision = source_revision(job)
        citation = stable_source_id(job.job_id, revision, source.field_path, source)
        response = client.get(f"/batch/flow/{job.job_id}/draft/evidence?citation_id={citation}&revision={revision}")
        assert response.status_code == 200
        assert "flow-preview-frame" in response.text
        assert processor.jobs[job.job_id].items == []
