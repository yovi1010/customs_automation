"""
Batch callbacks — submit job & poll status.
"""

import base64
import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.app.i18n import t
from customs_assistant.app.pages.batch._state import batch_processor, logger
from customs_assistant.app.pages.batch.callbacks_upload import _extract_text_from_supporting_doc


@app.callback(
    Output("batch-job-id", "data"),
    Output("batch-poll-interval", "disabled"),
    Output("upload-progress-container", "style"),
    Output("batch-status-text", "children"),
    Output("batch-progress", "value"),
    Output("batch-progress", "label"),
    Output("upload-filename", "children"),
    Output("file-queue-container", "style", allow_duplicate=True),
    Output("context-section", "style", allow_duplicate=True),
    Output("submit-section", "style", allow_duplicate=True),
    Input("batch-submit-btn", "n_clicks"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_batch_submit(n_clicks, queued_files, context_text):
    """Handle batch processing submission."""
    if not n_clicks or not queued_files:
        return (no_update,) * 10
    
    primary_file = next((f for f in queued_files if f.get("is_primary")), queued_files[0])
    supporting_files = [f for f in queued_files if f["index"] != primary_file["index"]]
    
    filename = primary_file["filename"]
    contents = primary_file["content"]
    ext = filename.split('.')[-1].lower() if '.' in filename else "txt"
    needs_ocr = ext in ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
    
    if needs_ocr:
        return (no_update,) * 10
    
    logger.info(f"Batch submit (direct): primary={filename}")
    _, content_string = contents.split(',')
    decoded = base64.b64decode(content_string)
    file_type = "xlsx" if ext in ["xls", "xlsx"] else ext
    
    combined_context_parts = []
    if context_text:
        combined_context_parts.append(f"=== User Notes ===\n{context_text}")
    if supporting_files:
        combined_context_parts.append("\n=== Supporting Documents ===")
        for sf in supporting_files:
            combined_context_parts.append(_extract_text_from_supporting_doc(sf["content"], sf["filename"]))
    
    combined_context = "\n".join(combined_context_parts) if combined_context_parts else None
    
    invoice = UploadedInvoice(
        filename=filename,
        file_type=file_type,
        raw_content=decoded,
        additional_context=combined_context
    )
    
    job_id = batch_processor.submit_job(invoice)
    status_msg = f"Processing: {filename}"
    if supporting_files:
        status_msg += f" (with {len(supporting_files)} supporting doc(s))"
    
    return (
        job_id, False, {"display": "block"}, t("results.starting"),
        0, "0%", status_msg, {"display": "none"}, {"display": "none"}, {"display": "none"}
    )


@app.callback(
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("review-section", "style"),
    Output("batch-review-table", "rowData"),
    Output("progress-spinner", "style", allow_duplicate=True),
    Output("batch-progress", "striped", allow_duplicate=True),
    Output("batch-progress", "animated", allow_duplicate=True),
    Output("batch-progress", "color", allow_duplicate=True),
    Input("batch-poll-interval", "n_intervals"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def poll_batch_status(n, job_id, current_rows):
    """Poll for batch status."""
    if not job_id:
        return (no_update,) * 10
        
    job = batch_processor.get_job(job_id)
    if not job:
        return (no_update,) * 10
    
    progress = (job.processed_items / job.total_items) * 100 if job.total_items > 0 else 0
    label = f"{int(progress)}%"
    
    items_data = []
    for item in job.items:
        d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
        if d.get("classification_confidence"):
            d["classification_confidence"] = d["classification_confidence"].value if hasattr(d["classification_confidence"], "value") else d["classification_confidence"]
        if d.get("origin_confidence"):
            d["origin_confidence"] = d["origin_confidence"].value if hasattr(d["origin_confidence"], "value") else d["origin_confidence"]
        items_data.append(d)
    
    show_table = len(items_data) > 0
    table_style = {"display": "block"} if show_table else no_update
    
    if job.status == "complete":
        return 100, "✓ Complete", t("results.processing_complete"), True, table_style, items_data, {"display": "none"}, False, False, "success"
    if job.status == "error":
        return 100, "Error", f"❌ {t('results.error')} {job.error}", True, table_style, items_data, {"display": "none"}, False, False, "danger"
    
    completed = len([i for i in job.items if i.status.value != "pending"])
    status_text = f"{t('results.processing_line')} {completed + 1} of {job.total_items}..."
    return progress, label, status_text, False, table_style, items_data, no_update, no_update, no_update, no_update
