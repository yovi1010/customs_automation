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
    Output("reclassify-request-queue", "data"),
    Input("btn-reclassify-submit", "n_clicks"),
    State("reclassify-additional-context", "value"),
    State("reclassify-material", "value"),
    State("reclassify-intended-use", "value"),
    State("reclassify-origin-country", "value"),
    State("reclassify-item-store", "data"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    State("lang-store", "data"),
    prevent_initial_call=True,
)
def queue_reclassification(
    n_clicks, additional_context, material, intended_use, origin_country,
    current_item, job_id, current_row_data, language
):
    """Queue reclassification request and close modal immediately."""
    if not n_clicks or not current_item or not job_id:
        return no_update, no_update, no_update
    
    # At least one field must be provided
    has_context = (
        (additional_context and additional_context.strip()) or
        (material and material.strip()) or
        (intended_use and intended_use.strip()) or
        (origin_country and origin_country.strip())
    )
    if not has_context:
        return no_update, no_update, no_update
    
    line_number = current_item.get("line_number")

    # Update row data to show "reclassifying" status
    updated_rows = [
        dict(row, status="reclassifying") if row.get("line_number") == line_number else row
        for row in current_row_data
    ]

    request_data = {
        "job_id": job_id,
        "line_number": line_number,
        "old_confidence": current_item.get("classification_confidence", "low"),
        "description": current_item.get("description", ""),
        "context": {
            "additional_context": additional_context,
            "material": material,
            "intended_use": intended_use,
            "origin_country": origin_country
        },
        "language": language
    }

    return updated_rows, False, request_data


@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("reclassify-feedback-toast", "is_open", allow_duplicate=True),
    Output("reclassify-feedback-toast", "children", allow_duplicate=True),
    Output("reclassify-feedback-toast", "header", allow_duplicate=True),
    Output("reclassify-feedback-toast", "icon", allow_duplicate=True),
    Input("reclassify-request-queue", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def process_reclassification(request_data, current_row_data):
    """Process queued reclassification."""
    if not request_data:
        return no_update, no_update, no_update, no_update, no_update

    job_id = request_data["job_id"]
    line_number = request_data["line_number"]
    old_confidence = request_data["old_confidence"]
    description = request_data["description"]
    context_data = request_data["context"]

    additional_context = context_data.get("additional_context")
    material = context_data.get("material")
    intended_use = context_data.get("intended_use")
    origin_country = context_data.get("origin_country")
    language = request_data.get("language")

    # Build enhanced description with additional context
    desc_parts = [description]
    if additional_context and additional_context.strip():
        desc_parts.append(f"\nAdditional context: {additional_context.strip()}")
    enhanced_desc = "\n".join(desc_parts)
    
    job = batch_processor.get_job(job_id)
    if not job:
        return no_update, False, no_update, no_update, no_update
    
    item = next((i for i in job.items if i.line_number == line_number), None)
    if not item:
        return no_update, False, no_update, no_update, no_update
    
    # Update item with structured context
    logger.debug(f"Reclassify item {line_number}: enhanced_desc='{enhanced_desc[:200]}', "
                f"material='{material}', intended_use='{intended_use}', "
                f"origin_country='{origin_country}', old_confidence={old_confidence}")
    item.description = enhanced_desc
    item.clarification_needed = ""
    item.user_edited = True
    item.is_reclassification = True  # Prevent clarification overwrite
    
    # Set structured fields for the classifier
    if material and material.strip():
        item.material_info = material.strip()
    if intended_use and intended_use.strip():
        item.intended_use_info = intended_use.strip()
    if origin_country and origin_country.strip():
        item.origin_country = origin_country.strip()
    
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            local_assistant = CustomsAssistant()
            loop.run_until_complete(batch_processor._process_single_item(
                item,
                assistant=local_assistant,
                job=job,
                language=language or "bg"
            ))
        finally:
            loop.close()
    except Exception as e:
        logger.error(f"Reclassification failed: {e}")
        item.clarification_needed = f"Reclassification failed: {str(e)}"
    
    new_confidence = item.classification_confidence.value if item.classification_confidence else "low"
    
    # Build feedback message
    if new_confidence != old_confidence:
        conf_display = {"low": "LOW ❌", "medium": "MEDIUM ⚠️", "high": "HIGH ✅"}
        feedback_msg = f"Confidence changed: {conf_display.get(old_confidence, old_confidence)} → {conf_display.get(new_confidence, new_confidence)}"
        feedback_header = "Reclassification Complete"
        feedback_icon = "success" if new_confidence in ("high", "medium") else "warning"
    else:
        feedback_msg = f"Confidence unchanged ({new_confidence}). Try providing more specific details."
        feedback_header = "Reclassification Complete"
        feedback_icon = "warning"
    
    updated_rows = [
        dict(
            row,
            description=item.description,
            taric_code=item.taric_code,
            hs_code=item.taric_code[:6] if item.taric_code else "",
            classification_confidence=item.classification_confidence.value if item.classification_confidence else "low",
            classification_reasoning=item.classification_reasoning or "",
            clarification_needed=item.clarification_needed or "",
            origin_country=item.origin_country or "",
            origin_confidence=item.origin_confidence.value if item.origin_confidence else "",
            preference_eligible=item.preference_eligible,
            user_edited=True,
            status=item.status.value if hasattr(item.status, "value") else item.status
        ) if row.get("line_number") == line_number else row
        for row in current_row_data
    ]

    return updated_rows, True, feedback_msg, feedback_header, feedback_icon
