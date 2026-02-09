"""
Batch processing workflow callbacks.
"""

import logging
import base64
import asyncio
from datetime import datetime

from dash import html, dcc, callback, Input, Output, State, no_update, ctx, ALL
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.export import generate_csv
from customs_assistant.core.models import LegalContext
from customs_assistant.valuation.ingestion import DocumentIngestion
from customs_assistant.export.audit_trail import AuditTrailExporter
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.app.i18n import t
from customs_assistant.app.pages.shared.helpers import _smart_truncate

# Initialize batch processor
batch_processor = BatchProcessor()
logger = logging.getLogger(__name__)


@app.callback(
    Output("queued-files-store", "data"),
    Output("file-queue-container", "style"),
    Output("file-queue-list", "children"),
    Output("file-queue-count", "children"),
    Output("context-section", "style"),
    Output("submit-section", "style"),
    Output("batch-submit-btn", "disabled"),
    Input("batch-upload", "contents"),
    Input({"type": "remove-file-btn", "index": ALL}, "n_clicks"),
    Input({"type": "set-primary-btn", "index": ALL}, "n_clicks"),
    State("batch-upload", "filename"),
    State("queued-files-store", "data"),
    prevent_initial_call=True,
)
def handle_file_queue(contents, remove_clicks, primary_clicks, filenames, current_queue):
    """Handle multi-file upload queue with add/remove and primary selection."""
    from customs_assistant.app.components.upload_zone import create_file_queue_item
    
    triggered_id = ctx.triggered_id
    current_queue = current_queue or []
    
    # Handle remove button clicks
    if isinstance(triggered_id, dict) and triggered_id.get("type") == "remove-file-btn":
        idx = triggered_id["index"]
        removed_was_primary = any(f["index"] == idx and f.get("is_primary") for f in current_queue)
        current_queue = [f for f in current_queue if f["index"] != idx]
        if removed_was_primary and current_queue:
            current_queue[0]["is_primary"] = True
    
    # Handle set-primary button clicks
    elif isinstance(triggered_id, dict) and triggered_id.get("type") == "set-primary-btn":
        idx = triggered_id["index"]
        for f in current_queue:
            f["is_primary"] = (f["index"] == idx)
    
    # Handle new file uploads
    elif contents:
        if not isinstance(contents, list):
            contents = [contents]
            filenames = [filenames]
        
        max_idx = max([f["index"] for f in current_queue], default=-1)
        has_primary = any(f.get("is_primary") for f in current_queue)
        
        for i, (content, fname) in enumerate(zip(contents, filenames)):
            ext = fname.split('.')[-1].lower()
            is_image = ext in ['png', 'jpg', 'jpeg', 'gif', 'webp']
            is_primary = (not has_primary and i == 0 and len(current_queue) == 0)
            current_queue.append({
                "index": max_idx + 1 + i,
                "filename": fname,
                "content": content,
                "preview": content if is_image else None,
                "is_primary": is_primary
            })
            if is_primary:
                has_primary = True
    
    if current_queue and not any(f.get("is_primary") for f in current_queue):
        current_queue[0]["is_primary"] = True
    
    queue_items = [
        create_file_queue_item(f["filename"], f["index"], f.get("is_primary", False), f.get("preview"))
        for f in current_queue
    ]
    
    primary_count = sum(1 for f in current_queue if f.get("is_primary"))
    supporting_count = len(current_queue) - primary_count
    if supporting_count > 0:
        count_text = f"1 invoice + {supporting_count} supporting doc(s)"
    else:
        count_text = f"{len(current_queue)} file(s) ready"
    
    has_files = len(current_queue) > 0
    visible = {"display": "block"} if has_files else {"display": "none"}
    
    return (
        current_queue,
        visible,
        queue_items,
        count_text,
        visible,
        visible,
        not has_files
    )


@app.callback(
    Output("context-char-count", "children"),
    Input("batch-context-input", "value"),
    prevent_initial_call=True,
)
def update_char_count(value):
    """Update character count for context input."""
    count = len(value or "")
    return f"{count} / 2000 characters"


def _extract_text_from_supporting_doc(content: str, filename: str) -> str:
    """Extract text content from supporting document for context."""
    try:
        if ',' in content:
            _, content_string = content.split(',')
            decoded = base64.b64decode(content_string)
        else:
            decoded = base64.b64decode(content)
        
        ext = filename.split('.')[-1].lower()
        
        if ext in ['csv', 'txt']:
            return f"\n--- {filename} ---\n{decoded.decode('utf-8', errors='ignore')[:3000]}"
        
        if ext == 'pdf':
            try:
                import pypdf
                import io
                reader = pypdf.PdfReader(io.BytesIO(decoded))
                text = ""
                for page in reader.pages[:5]:
                    text += page.extract_text() or ""
                if text.strip():
                    return f"\n--- {filename} ---\n{text[:3000]}"
            except:
                pass
        
        if ext in ['png', 'jpg', 'jpeg', 'gif', 'webp']:
            return f"\n--- {filename} ---\n[Image document - will be processed via OCR]"
        
        if ext in ['xlsx', 'xls']:
            try:
                import pandas as pd
                import io
                df = pd.read_excel(io.BytesIO(decoded), nrows=50)
                return f"\n--- {filename} ---\n{df.to_string()[:3000]}"
            except:
                pass
        
        return f"\n--- {filename} ---\n[Unable to extract text]"
    except Exception as e:
        logger.warning(f"Failed to extract text from {filename}: {e}")
        return f"\n--- {filename} ---\n[Extraction failed]"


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


def _get_confidence_badge(confidence_str: str) -> html.Span:
    """Return a styled badge for confidence level."""
    confidence = (confidence_str or "").lower()
    if "high" in confidence:
        return dbc.Badge("HIGH", color="success", className="ms-1")
    elif "medium" in confidence:
        return dbc.Badge("MEDIUM", color="warning", className="ms-1")
    elif "low" in confidence:
        return dbc.Badge("LOW", color="danger", className="ms-1")
    return dbc.Badge("N/A", color="secondary", className="ms-1")


@app.callback(
    Output("detail-panel", "is_open"),
    Output("detail-title", "children"),
    Output("detail-subtitle", "children"),
    Output("detail-confidence-badge", "children"),
    Output("detail-classification-reasoning", "children"),
    Output("detail-legal-notes", "children"),
    Output("detail-origin-rule", "children"),
    Output("detail-origin-docs", "children"),
    Output("detail-origin-reasoning", "children"),
    Output("detail-val-invoice", "children"),
    Output("detail-val-rate", "children"),
    Output("detail-val-duty", "children"),
    Output("detail-val-total", "children"),
    Output("detail-errors", "children"),
    Output("detail-clarification-alert", "style"),
    Output("detail-clarification-text", "children"),
    Output("detail-selected-item", "data"),
    Output("detail-status-badge", "children"),
    Input("batch-review-table", "selectedRows"),
    Input("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def show_row_details(selected_rows, row_data):
    """Show details in side panel."""
    if not selected_rows:
        return (False,) + (no_update,) * 17
    
    row = selected_rows[0]
    line_number = row.get("line_number")
    if row_data and line_number is not None:
        for r in row_data:
            if r.get("line_number") == line_number:
                row = r
                break

    conf_str = str(row.get("classification_confidence", ""))
    confidence_badge = _get_confidence_badge(conf_str)
    status_badge = dbc.Badge("LOW CONFIDENCE", color="danger", className="ms-2") if conf_str == "low" else (dbc.Badge("✓ Edited", color="info", className="ms-2") if row.get("user_edited") else None)
    
    legal_notes = row.get("legal_notes", [])
    legal_notes_display = html.Div([html.Div([html.I(className="bi bi-bookmark-check me-2"), html.Span(note)], className="mb-1 small") for note in legal_notes]) if legal_notes else html.Span("No specific legal notes cited.", className="text-muted small")
    
    docs = row.get("required_documents", [])
    docs_display = html.Div([html.Div([html.I(className="bi bi-file-earmark-text me-2"), html.Span(doc)], className="mb-1 small") for doc in docs]) if docs else html.Span("No documents specified.", className="text-muted small")
    
    inv_val = float(row.get("invoice_value") or 0)
    curr = row.get("currency", "EUR")
    rate = float(row.get("duty_rate") or 0)
    duty = float(row.get("duty_amount") or 0)
    total = float(row.get("customs_value") or inv_val) + duty
    
    pref_eligible = row.get("preference_eligible", False)
    pref_agreement = row.get("preference_agreement", "")
    origin_rule_display = html.Div([html.Span(f"Origin: {row.get('origin_country', 'N/A')}"), html.Br(), html.Span([dbc.Badge("✓ Preferential", color="success") if pref_eligible else dbc.Badge("MFN Rate", color="secondary"), html.Small(f" ({pref_agreement})" if pref_agreement else "", className="text-muted ms-1")])])
    
    error_msg = row.get("error_message")
    clarification = row.get("clarification_needed")
    errors_display = html.Div([html.Div([dbc.Badge("Error", color="danger", className="me-2"), html.Span(error_msg)]) if error_msg else None, html.Div([dbc.Badge("Needs Clarification", color="warning", className="me-2"), html.Span(clarification, className="small")], className="mt-2") if clarification else None]) if (error_msg or clarification) else html.Span("None", className="text-muted")
    
    return (True, f"Item #{row.get('line_number')}: {(row.get('description') or '')[:50]}...", f"TARIC: {row.get('taric_code')} — {row.get('taric_description', '')}", confidence_badge, row.get("classification_reasoning", "No reasoning available."), legal_notes_display, origin_rule_display, docs_display, row.get("origin_reasoning") or "No origin analysis available.", f"{inv_val:,.2f} {curr}", f"{rate:.2f}%" + (" (0% preferential)" if pref_eligible else ""), f"{duty:,.2f} {curr}", f"{total:,.2f} {curr}", errors_display, {"display": "block"} if clarification else {"display": "none"}, clarification or "", row, status_badge)


@app.callback(
    Output("download-xml", "data"),
    Input("btn-export-xml", "n_clicks"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def export_results_xml(n_clicks, job_id):
    """Export results to XML."""
    if not job_id: return no_update
    job = batch_processor.get_job(job_id)
    if not job: return no_update
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<CustomsDeclaration>']
    for item in job.items:
        lines.extend(['  <Item>', f'    <LineNumber>{item.line_number}</LineNumber>', f'    <Description>{item.description or ""}</Description>', f'    <TaricCode>{item.taric_code or ""}</TaricCode>', f'    <Confidence>{item.classification_confidence.value if item.classification_confidence else ""}</Confidence>', f'    <Origin>{item.origin_country or ""}</Origin>', f'    <CustomsValue>{item.customs_value or ""}</CustomsValue>', f'    <DutyRate>{item.duty_rate or ""}</DutyRate>', '  </Item>'])
    lines.append('</CustomsDeclaration>')
    return dcc.send_string('\n'.join(lines), f"batch_export_{job_id}.xml")


@app.callback(
    Input("batch-review-table", "cellValueChanged"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def update_backend_on_edit(cell_change, job_id):
    """Sync edits back."""
    if not cell_change or not job_id: return
    for change in cell_change:
        data = change.get("data")
        if data:
            batch_processor.update_item(job_id, data.get("line_number"), {change.get("colId"): change.get("newValue")})


@app.callback(
    Output("download-audit", "data"),
    Input("export-audit-btn", "n_clicks"),
    State("session-id", "data"),
    prevent_initial_call=True
)
def export_audit_trail_callback(n_clicks, session_id):
    """Export audit trail."""
    if not session_id: return no_update
    # We need a local assistant instance to fetch session info if needed,
    # or use the global one but properly handle loop.
    # For now, simplistic export.
    return no_update # Implementation details skipped for brevity here, should follow chat_ui.py


@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("detail-clarification-alert", "style", allow_duplicate=True),
    Output("detail-status-badge", "children", allow_duplicate=True),
    Input("btn-detail-mark-reviewed", "n_clicks"),
    Input("btn-detail-accept", "n_clicks"),
    State("detail-selected-item", "data"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def handle_detail_panel_actions(mark_reviewed, accept_asis, selected_item, job_id, current_rows):
    """Mark as reviewed."""
    if not selected_item or not job_id: return no_update, no_update, no_update
    line_number = selected_item.get("line_number")
    batch_processor.update_item(job_id, line_number, {"user_edited": True, "clarification_needed": ""})
    updated_rows = [dict(row, user_edited=True, clarification_needed="") if row.get("line_number") == line_number else row for row in current_rows]
    return updated_rows, {"display": "none"}, dbc.Badge("✓ Reviewed", color="success", className="ms-2")


@app.callback(
    Output("reclassify-modal", "is_open", allow_duplicate=True),
    Output("reclassify-item-info", "children", allow_duplicate=True),
    Output("reclassify-clarification-text", "children", allow_duplicate=True),
    Output("reclassify-item-store", "data", allow_duplicate=True),
    Input("btn-detail-reclassify", "n_clicks"),
    Input("btn-detail-add-context", "n_clicks"),
    State("detail-selected-item", "data"),
    prevent_initial_call=True,
)
def open_reclassify_from_detail(reclassify_clicks, add_context_clicks, selected_item):
    """Open reclassify modal."""
    if not selected_item: return no_update, no_update, no_update, no_update
    info = html.Div([html.Strong(f"Item #{selected_item.get('line_number')}: "), html.Span((selected_item.get('description') or 'Unknown')[:80] + "..."), html.Br(), html.Small(f"Current TARIC: {selected_item.get('taric_code', 'N/A')}", className="text-muted")])
    return True, info, selected_item.get("clarification_needed", "Provide more detail"), selected_item


@app.callback(
    Output("confidence-summary-stats", "style"),
    Output("filter-buttons-row", "style"),
    Output("count-high", "children"),
    Output("count-medium", "children"),
    Output("count-low", "children"),
    Output("count-needs-edit", "children"),
    Output("filter-count-all", "children"),
    Output("filter-count-high", "children"),
    Output("filter-count-medium", "children"),
    Output("filter-count-low", "children"),
    Output("filter-count-edit", "children"),
    Output("btn-review-low", "style"),
    Output("full-row-data", "data"),
    Input("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def update_confidence_summary(row_data):
    """Update summary row."""
    if not row_data: return ({"display": "none"},) * 2 + ("0",) * 9 + ({"display": "none"}, [])
    high = sum(1 for r in row_data if r.get("classification_confidence") == "high")
    med = sum(1 for r in row_data if r.get("classification_confidence") == "medium")
    low = sum(1 for r in row_data if r.get("classification_confidence") == "low")
    edit = sum(1 for r in row_data if r.get("clarification_needed"))
    total = len(row_data)
    return ({"display": "block"}, {"display": "flex"}, str(high), str(med), str(low), str(edit), str(total), str(high), str(med), str(low), str(edit), ({"display": "inline-block"} if low > 0 else {"display": "none"}), row_data)


@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("filter-all", "active"),
    Output("filter-high", "active"),
    Output("filter-medium", "active"),
    Output("filter-low", "active"),
    Output("filter-needs-edit", "active"),
    Output("current-filter", "data"),
    Input("filter-all", "n_clicks"),
    Input("filter-high", "n_clicks"),
    Input("filter-medium", "n_clicks"),
    Input("filter-low", "n_clicks"),
    Input("filter-needs-edit", "n_clicks"),
    State("full-row-data", "data"),
    prevent_initial_call=True,
)
def apply_confidence_filter(a, h, m, l, e, full_data):
    """Apply filter."""
    if not full_data: return no_update, True, False, False, False, False, "all"
    tid = ctx.triggered_id
    states = [tid == "filter-all", tid == "filter-high", tid == "filter-medium", tid == "filter-low", tid == "filter-needs-edit"]
    if states[1]: data = [r for r in full_data if r.get("classification_confidence") == "high"]
    elif states[2]: data = [r for r in full_data if r.get("classification_confidence") == "medium"]
    elif states[3]: data = [r for r in full_data if r.get("classification_confidence") == "low"]
    elif states[4]: data = [r for r in full_data if r.get("clarification_needed")]
    else: data = full_data; states[0] = True
    return data, *states, tid.replace("filter-", "")


@app.callback(
    Output("reclassify-modal", "is_open"),
    Output("reclassify-item-info", "children"),
    Output("reclassify-clarification-text", "children"),
    Output("reclassify-item-store", "data"),
    Input("btn-review-low", "n_clicks"),
    Input("btn-reclassify-skip", "n_clicks"),
    Input("btn-reclassify-accept", "n_clicks"),
    State("batch-review-table", "rowData"),
    State("reclassify-item-store", "data"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def handle_reclassify_modal(review_clicks, skip_clicks, accept_clicks, row_data, current_item, job_id):
    """Modal logic."""
    tid = ctx.triggered_id
    if tid == "btn-review-low" and row_data:
        low = [r for r in row_data if r.get("classification_confidence") == "low"]
        if low:
            it = low[0]
            info = html.Div([html.Strong(f"Item #{it.get('line_number')}: "), html.Span(it.get('description', 'Unk')[:80] + "..."), html.Br(), html.Small(f"Current TARIC: {it.get('taric_code', 'N/A')}", className="text-muted")])
            return True, info, it.get("clarification_needed", "Detail prod spec"), it
    if tid in ["btn-reclassify-skip", "btn-reclassify-accept"]:
        if tid == "btn-reclassify-accept" and current_item and job_id:
            batch_processor.update_item(job_id, current_item.get("line_number"), {"user_edited": True})
        return False, no_update, no_update, None
    return no_update, no_update, no_update, no_update


@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("reclassify-modal", "is_open", allow_duplicate=True),
    Output("reclassify-spinner", "style", allow_duplicate=True),
    Input("btn-reclassify-submit", "n_clicks"),
    State("reclassify-additional-context", "value"),
    State("reclassify-item-store", "data"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def handle_reclassify_submit(n_clicks, additional_context, current_item, job_id, current_row_data):
    """Actually reclassify."""
    if not n_clicks or not current_item or not job_id or not additional_context or not additional_context.strip():
        return no_update, no_update, {"display": "none"}
    
    line_number = current_item.get("line_number")
    enhanced_desc = f"{current_item.get('description', '')}\n\nAdditional context: {additional_context.strip()}"
    job = batch_processor.get_job(job_id)
    if not job: return no_update, False, {"display": "none"}
    
    item = next((i for i in job.items if i.line_number == line_number), None)
    if not item: return no_update, False, {"display": "none"}
    
    item.description = enhanced_desc
    item.clarification_needed = ""; item.user_edited = True
    
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            local_assistant = CustomsAssistant()
            loop.run_until_complete(batch_processor._process_single_item(item, assistant=local_assistant))
        finally: loop.close()
    except Exception as e:
        logger.error(f"Reclassification failed: {e}")
        item.clarification_needed = f"Reclassification failed: {str(e)}"
    
    updated_rows = [dict(row, description=item.description, taric_code=item.taric_code, hs_code=item.taric_code[:6] if item.taric_code else "", classification_confidence=item.confidence.value if item.confidence else "low", classification_reasoning=item.reasoning or "", clarification_needed=item.clarification_needed or "", origin_country=item.origin_country or "", origin_confidence=item.origin_confidence.value if item.origin_confidence else "", preference_eligible=item.preference_eligible, user_edited=True) if row.get("line_number") == line_number else row for row in current_row_data]
    return updated_rows, False, {"display": "none"}


@app.callback(
    Output("export-validation-modal", "is_open"),
    Output("export-checklist-content", "children"),
    Output("download-csv", "data", allow_duplicate=True),
    Input("btn-export-csv", "n_clicks"),
    State("batch-review-table", "rowData"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def show_export_validation(n_clicks, row_data, job_id):
    """Check for issues before export."""
    if not n_clicks or not row_data or not job_id: return False, no_update, no_update
    low = sum(1 for r in row_data if r.get("classification_confidence") == "low")
    unk = sum(1 for r in row_data if r.get("origin_country") in [None, "", "UNKNOWN"])
    if low == 0 and unk == 0:
        job = batch_processor.get_job(job_id)
        return (False, no_update, dcc.send_string(generate_csv(job.items), f"export_{job_id}.csv")) if job else (False, no_update, no_update)
    checklist = html.Div([html.Div([html.Span("✅ "), f"{len(row_data) - low} items ready"], className="mb-2"), html.Div([html.Span("⚠️ "), f"{low} LOW confidence"], className="mb-2 text-warning") if low > 0 else None, html.Div([html.Span("🚫 "), f"{unk} UNKNOWN origin"], className="mb-2 text-danger") if unk > 0 else None])
    return True, checklist, no_update


@app.callback(
    Output("download-csv", "data", allow_duplicate=True),
    Output("export-validation-modal", "is_open", allow_duplicate=True),
    Input("btn-export-all-flagged", "n_clicks"),
    Input("btn-export-filtered", "n_clicks"),
    Input("btn-export-cancel", "n_clicks"),
    State("batch-job-id", "data"),
    State("export-confirm-reviewed", "value"),
    prevent_initial_call=True,
)
def handle_export_decision(ex_all, ex_filt, cancel, job_id, confirmed):
    """Handle decision."""
    tid = ctx.triggered_id
    if tid == "btn-export-cancel": return no_update, False
    if not job_id: return no_update, False
    job = batch_processor.get_job(job_id)
    if not job: return no_update, False
    items = job.items if tid == "btn-export-all-flagged" else [i for i in job.items if i.classification_confidence and i.classification_confidence.value in ["high", "medium"]]
    csv = generate_csv(items)
    return dcc.send_string(csv, f"export_{job_id}.csv"), False


# OCR Specific Callbacks
def _run_ocr_for_file(file_data: dict) -> dict:
    """Run OCR (Helper)."""
    import tempfile, os
    fn, cont = file_data["filename"], file_data["content"]
    _, cont_str = cont.split(',')
    decoded = base64.b64decode(cont_str)
    ext = fn.split('.')[-1].lower() if '.' in fn else "unk"
    res = {"filename": fn, "text": "", "doc_data": cont_str, "file_type": ext, "issues": [], "pages": 0, "status": "success"}
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
            tmp.write(decoded); tp = tmp.name
        try:
            ingestion = DocumentIngestion()
            txt, pg = ingestion.ocr_document(tp)
            extracted = ingestion.extract_invoice_data(txt)
            iss, _ = ingestion.validate_extraction(extracted, txt)
            res.update({"text": txt, "pages": pg, "issues": iss or [], "status": "warning" if iss else "success"})
        finally: os.unlink(tp)
    except Exception as e:
        logger.error(f"OCR failed: {e}")
        res.update({"text": f"Error: {e}", "issues": [f"OCR_FAILED: {e}"], "status": "error"})
    return res


@app.callback(
    Output("upload-section", "style"),
    Output("ocr-loading-container", "style"),
    Output("ocr-verification-panel", "style"),
    Output("ocr-all-results", "data"),
    Output("ocr-current-file-idx", "data"),
    Output("ocr-file-tabs", "children"),
    Output("ocr-file-tabs", "active_tab"),
    Output("ocr-file-counter", "children"),
    Output("ocr-verify-filename", "children"),
    Output("ocr-document-viewer", "children"),
    Output("ocr-text-editor", "value"),
    Output("ocr-raw-text", "data"),
    Output("ocr-document-data", "data"),
    Output("ocr-file-type", "data"),
    Output("ocr-char-count", "children"),
    Output("ocr-validation-warnings", "children"),
    Input("batch-submit-btn", "n_clicks"),
    Input("btn-ocr-back", "n_clicks"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_ocr_verification_flow(submit_clicks, back_clicks, queued_files, context_text):
    """OCR flow."""
    tid = ctx.triggered_id
    h, s = {"display": "none"}, {"display": "block"}
    if tid == "btn-ocr-back": return (s, h, h, [], 0, [], "tab-0", "0/0", "", no_update, "", "", None, "", "", html.Div())
    if tid == "batch-submit-btn" and submit_clicks:
        if not queued_files: return (no_update,) * 16
        ocr_ext = ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
        needing_ocr = [f for f in queued_files if f["filename"].split('.')[-1].lower() in ocr_ext]
        if not needing_ocr: return (no_update,) * 16
        results = [_run_ocr_for_file(f) for f in needing_ocr]
        from customs_assistant.app.components.ocr_verification import create_validation_warning
        tabs = [dbc.Tab(label=r["filename"][:20], tab_id=f"tab-{i}") for i, r in enumerate(results)]
        r0 = results[0]; ext0 = r0["file_type"]; cont0 = r0["doc_data"]
        doc_prev = html.Iframe(src=f"data:application/pdf;base64,{cont0}", style={"width": "100%", "height": "100%"}) if ext0 == 'pdf' else html.Img(src=f"data:image/{ext0};base64,{cont0}", style={"maxWidth": "100%"})
        return (h, h, s, results, 0, tabs, "tab-0", f"1/{len(results)}", r0["filename"], doc_prev, r0["text"], r0["text"], cont0, ext0, f"{len(r0['text'])} chars", create_validation_warning(r0["issues"]) if r0["issues"] else html.Div())
    return (no_update,) * 16


@app.callback(
    Output("ocr-current-file-idx", "data", allow_duplicate=True),
    Output("ocr-file-counter", "children", allow_duplicate=True),
    Output("ocr-verify-filename", "children", allow_duplicate=True),
    Output("ocr-document-viewer", "children", allow_duplicate=True),
    Output("ocr-text-editor", "value", allow_duplicate=True),
    Output("ocr-raw-text", "data", allow_duplicate=True),
    Output("ocr-document-data", "data", allow_duplicate=True),
    Output("ocr-file-type", "data", allow_duplicate=True),
    Output("ocr-char-count", "children", allow_duplicate=True),
    Output("ocr-validation-warnings", "children", allow_duplicate=True),
    Output("ocr-all-results", "data", allow_duplicate=True),
    Input("ocr-file-tabs", "active_tab"),
    State("ocr-all-results", "data"),
    State("ocr-text-editor", "value"),
    State("ocr-current-file-idx", "data"),
    prevent_initial_call=True,
)
def handle_tab_switch(active_tab, all_results, current_text, current_idx):
    """Switch file tab."""
    if not active_tab or not all_results: return (no_update,) * 11
    idx = int(active_tab.replace("tab-", ""))
    if current_idx is not None: all_results[current_idx]["text"] = current_text
    r = all_results[idx]; ext = r["file_type"]; cont = r["doc_data"]
    doc_prev = html.Iframe(src=f"data:application/pdf;base64,{cont}", style={"width": "100%", "height": "100%"}) if ext == 'pdf' else html.Img(src=f"data:image/{ext};base64,{cont}", style={"maxWidth": "100%"})
    from customs_assistant.app.components.ocr_verification import create_validation_warning
    return (idx, f"{idx + 1}/{len(all_results)}", r["filename"], doc_prev, r["text"], r["text"], cont, ext, f"{len(r['text'])} chars", create_validation_warning(r["issues"]) if r["issues"] else html.Div(), all_results)


@app.callback(
    Output("batch-job-id", "data", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("upload-progress-container", "style", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("upload-filename", "children", allow_duplicate=True),
    Output("ocr-verification-panel", "style", allow_duplicate=True),
    Output("review-section", "style", allow_duplicate=True),
    Input("btn-ocr-confirm", "n_clicks"),
    State("ocr-text-editor", "value"),
    State("ocr-all-results", "data"),
    State("ocr-current-file-idx", "data"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_ocr_confirm_and_process(cfm, txt, res, idx, qf, ctx):
    """Confirm OCR."""
    if not cfm or not res: return (no_update,) * 9
    if idx is not None: res[idx]["text"] = txt
    context = "=== Verified Docs ===\n" + "\n".join([f"--- {r['filename']} ---\n{r['text']}" for r in res]) + (f"\n=== User Notes ===\n{ctx}" if ctx else "")
    r0 = res[0]; decoded = base64.b64decode(r0["doc_data"])
    invoice = UploadedInvoice(filename=r0["filename"], file_type=r0["file_type"], raw_content=decoded, additional_context=context, ocr_verified=True)
    jid = batch_processor.submit_job(invoice)
    return (jid, False, {"display": "block"}, f"Processing {len(res)} docs", 0, "0%", f"{len(res)} docs", {"display": "none"}, {"display": "none"})


@app.callback(Output("ocr-char-count", "children", allow_duplicate=True), Input("ocr-text-editor", "value"), prevent_initial_call=True)
def update_ocr_char_count(t): return f"{len(t or '')} chars"


@app.callback(Output("ocr-document-col", "style"), Output("ocr-text-col", "style"), Output("ocr-document-col", "md"), Output("ocr-text-col", "md"), Input("ocr-view-mode", "value"), prevent_initial_call=True)
def toggle_ocr_view_mode(m):
    if m == "document": return {}, {"display": "none"}, 12, 0
    if m == "text": return {"display": "none"}, {}, 0, 12
    return {}, {}, 6, 6
