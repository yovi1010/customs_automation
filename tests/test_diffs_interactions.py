"""Corrections update the value, new questions, and the authoritative CTA together."""

from bs4 import BeautifulSoup
from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.diffs import render_flow_diffs_page, render_flow_diffs_pick_html
from app.routes.batch_flow_resolution import apply_diff_value_pick, comparison_matrix_for_job
from customs_assistant.batch.document_intelligence import (
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    FieldValueOrigin,
)
from customs_assistant.batch.models import BatchJob


def arithmetic_job() -> BatchJob:
    """Build a synthetic invoice whose row and total both need correction."""
    bundle = DocumentReconciler().reconcile_text(
        "Commercial invoice\nSynthetic granules\n"
        "Truck Loading (CIP Sampletown) 22.000 KG $0.90000 $19.600,00\nTotal CIP $19.600,00",
        filename="synthetic.pdf", source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    bundle.documents[0].role = DocumentRole.PRIMARY_GOODS_INVOICE
    bundle.primary_goods_document = "synthetic.pdf"
    return BatchJob(job_id="interactive-review", owner_id="reviewer", document_bundle=bundle)


def test_row_save_preserves_single_source_mismatch_without_blocking_draft() -> None:
    set_lang("en")
    job = arithmetic_job()
    key = f"goods-line:{job.document_bundle.declaration_facts.goods.lines[0].line_id}:line_value"
    apply_diff_value_pick(job, field_key=key, value="19800", actor_id="reviewer")
    matrix = comparison_matrix_for_job(job)
    assert not matrix.question_fields
    header = next(f for f in matrix.fields if f.field_key == "invoice.total_amount")
    assert header.status == "mismatch"
    assert header.action == "confirm_source"
    doc = BeautifulSoup(render_flow_diffs_pick_html(job.job_id, matrix), "html.parser")
    assert not doc.select_one('#flow-diffs-questions [data-field-key="invoice.total_amount"]')
    updated_row = doc.select_one(f'template tr[data-field-key="{key}"]')
    assert updated_row is not None
    assert "19800" in str(updated_row.select_one(".flow-review-value"))
    assert not doc.select_one('button[hx-post$="/proceed"]').has_attr("disabled")
    assert job.packet_snapshot_ledger.active_approval is None


def test_header_correction_finishes_review_and_enables_continue() -> None:
    set_lang("en")
    job = arithmetic_job()
    key = f"goods-line:{job.document_bundle.declaration_facts.goods.lines[0].line_id}:line_value"
    for field, value in [(key, "19800"), ("invoice.total_amount", "19800 USD")]:
        apply_diff_value_pick(job, field_key=field, value=value, actor_id="reviewer")
    matrix = comparison_matrix_for_job(job)
    assert not matrix.question_fields
    doc = BeautifulSoup(render_flow_diffs_pick_html(job.job_id, matrix), "html.parser")
    assert not doc.select_one('button[hx-post$="/proceed"]').has_attr("disabled")


def test_inline_editor_keeps_input_in_value_cell_and_buttons_in_action_cell() -> None:
    from tests.test_batch_flow_diffs_design import _matrix

    matrix = _matrix()
    matrix.fields[0].status = "not_checked"
    doc = BeautifulSoup(to_xml(render_flow_diffs_page("inline", matrix)), "html.parser")
    row = doc.select_one(".flow-single-source-table tbody tr")
    value_input = row.select_one('td:nth-child(2) input[name="value"]')
    assert value_input is not None
    form = row.select_one("td:nth-child(4) form")
    assert value_input["form"] == form["id"]
    assert not form.select("details, p, input[name=value]")
    assert form.select_one('button[type="submit"]')


def test_printed_subtotal_is_not_silently_changed_by_row_edits() -> None:
    from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet

    job = arithmetic_job()
    invoice = job.document_bundle.declaration_facts.invoice
    invoice.goods_value.value_origin = FieldValueOrigin.PRINTED
    for anchor in invoice.goods_value.anchors:
        anchor.field_path = "invoice.goods_value"
    row = job.document_bundle.declaration_facts.goods.lines[0]
    apply_diff_value_pick(job, field_key=f"goods-line:{row.line_id}:line_value", value="19800", actor_id="reviewer")
    apply_diff_value_pick(job, field_key="invoice.total_amount", value="19800 USD", actor_id="reviewer")
    projected = project_reviewed_packet(job.document_bundle, job.packet_snapshot_ledger.current_snapshot)
    assert projected.declaration_facts.invoice.goods_value.value == invoice.goods_value.value
    matrix = comparison_matrix_for_job(job)
    assert not matrix.question_fields
    assert any(field.status == "mismatch" for field in matrix.fields)
    assert job.packet_snapshot_ledger.active_approval is None


def test_legacy_derived_subtotal_refreshes_without_rewriting_source() -> None:
    from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet

    job = arithmetic_job()
    job.document_bundle.declaration_facts.invoice.goods_value.value_origin = FieldValueOrigin.PRINTED
    row = job.document_bundle.declaration_facts.goods.lines[0]
    apply_diff_value_pick(job, field_key=f"goods-line:{row.line_id}:line_value", value="19800", actor_id="reviewer")
    before = job.document_bundle.model_dump_json()
    projected = project_reviewed_packet(job.document_bundle, job.packet_snapshot_ledger.current_snapshot)
    assert projected.declaration_facts.invoice.goods_value.value == "19800 USD"
    assert projected.declaration_facts.invoice.goods_value.value_origin == "calculated"
    assert job.document_bundle.model_dump_json() == before


def test_failed_save_preserves_editors_and_shows_error() -> None:
    job = arithmetic_job()
    html = render_flow_diffs_pick_html(job.job_id, comparison_matrix_for_job(job), error_message="Check the value")
    assert "Check the value" in html
    assert 'id="flow-diffs-questions"' not in html
    assert "<template>" not in html
