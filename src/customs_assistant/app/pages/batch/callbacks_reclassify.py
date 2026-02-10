"""
Batch callbacks — reclassify modal & submit.
"""

import asyncio
import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.app.pages.batch._state import batch_processor, logger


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
