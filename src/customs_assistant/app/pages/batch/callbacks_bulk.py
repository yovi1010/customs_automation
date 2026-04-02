"""
Batch callbacks — bulk actions.
"""

import asyncio
import logging
from dash import Input, Output, State, no_update, ctx
from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.batch._state import batch_processor, logger
from customs_assistant.core.session import CustomsAssistant

@app.callback(
    Output("bulk-actions-toolbar", "style"),
    Output("bulk-selected-count", "children"),
    Output("selection-hint", "style"),
    Output("btn-bulk-review", "disabled"),
    Output("btn-bulk-origin", "disabled"),
    Output("btn-bulk-reclassify", "disabled"),
    Input("batch-review-table", "selectedRows"),
)
def toggle_bulk_toolbar(selected_rows: list[dict] | None) -> tuple[dict, str, dict, bool, bool, bool]:
    """Update toolbar state based on selection."""
    if not selected_rows:
        return {"display": "flex"}, "0 items", {"display": "block"}, True, True, True
    count = len(selected_rows)
    return {"display": "flex"}, f"{count} items", {"display": "none"}, False, False, False

@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("batch-toast", "is_open", allow_duplicate=True),
    Output("batch-toast", "children", allow_duplicate=True),
    Output("batch-toast", "icon", allow_duplicate=True),
    Input("btn-bulk-review", "n_clicks"),
    State("batch-review-table", "selectedRows"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def handle_bulk_review(n_clicks, selected_rows, job_id, current_rows):
    """Mark all selected as reviewed."""
    if not n_clicks or not selected_rows or not job_id:
        return no_update, no_update, no_update, no_update

    selected_ids = {r.get("line_number") for r in selected_rows}

    # Update backend
    for line_number in selected_ids:
        batch_processor.update_item(job_id, line_number, {"user_edited": True, "clarification_needed": ""})

    # Update frontend
    updated_rows = [
        dict(row, user_edited=True, clarification_needed="") if row.get("line_number") in selected_ids else row
        for row in current_rows
    ]
    return updated_rows, True, f"Marked {len(selected_ids)} items as reviewed", "success"

@app.callback(
    Output("bulk-origin-modal", "is_open"),
    Input("btn-bulk-origin", "n_clicks"),
    Input("btn-bulk-origin-cancel", "n_clicks"),
    Input("btn-bulk-origin-submit", "n_clicks"),
    State("bulk-origin-modal", "is_open"),
    prevent_initial_call=True,
)
def handle_bulk_origin_modal(btn_open, btn_cancel, btn_submit, is_open):
    """Toggle bulk origin modal."""
    tid = ctx.triggered_id
    if tid == "btn-bulk-origin":
        return True
    if tid == "btn-bulk-origin-cancel":
        return False
    if tid == "btn-bulk-origin-submit":
        return False
    return no_update

@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("batch-toast", "is_open", allow_duplicate=True),
    Output("batch-toast", "children", allow_duplicate=True),
    Output("batch-toast", "icon", allow_duplicate=True),
    Input("btn-bulk-origin-submit", "n_clicks"),
    State("bulk-origin-input", "value"),
    State("batch-review-table", "selectedRows"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def submit_bulk_origin(n_clicks, origin_value, selected_rows, job_id, current_rows):
    """Apply origin to all selected."""
    if not n_clicks or not origin_value or not selected_rows or not job_id:
        return no_update, no_update, no_update, no_update

    selected_ids = {r.get("line_number") for r in selected_rows}

    # Update backend
    for line_number in selected_ids:
        batch_processor.update_item(job_id, line_number, {"origin_country": origin_value, "user_edited": True})

    # Update frontend
    updated_rows = [
        dict(row, origin_country=origin_value, user_edited=True) if row.get("line_number") in selected_ids else row
        for row in current_rows
    ]
    return updated_rows, True, f"Set origin '{origin_value}' for {len(selected_ids)} items", "success"

@app.callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("batch-toast", "is_open", allow_duplicate=True),
    Output("batch-toast", "children", allow_duplicate=True),
    Output("batch-toast", "icon", allow_duplicate=True),
    Input("btn-bulk-reclassify", "n_clicks"),
    State("batch-review-table", "selectedRows"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
async def handle_bulk_reclassify(n_clicks, selected_rows, job_id, current_rows):
    """Re-classify selected items."""
    if not n_clicks or not selected_rows or not job_id:
        return no_update, no_update, no_update, no_update

    job = batch_processor.get_job(job_id)
    if not job:
        return no_update, True, "Job not found", "danger"

    selected_ids = {r.get("line_number") for r in selected_rows}

    async def run_reclassification():
        tasks = []
        
        async def process_with_limit(item):
            await batch_processor.rate_limiter.acquire()
            item.is_reclassification = True
            return await batch_processor._process_single_item(
                item, 
                job=job, 
                language=job.language if hasattr(job, 'language') else "bg"
            )

        for item in job.items:
            if item.line_number in selected_ids:
                tasks.append(process_with_limit(item))
        
        if tasks:
            return await asyncio.gather(*tasks, return_exceptions=True)
        return []

    # Process items
    try:
        results = await run_reclassification()
        errors = [r for r in results if isinstance(r, Exception)]
        if errors:
            logger.error(f"Bulk reclassify had {len(errors)} errors: {errors[0]}")
    except Exception as e:
        logger.error(f"Bulk reclassify failed: {e}")
        return no_update, True, f"Bulk reclassification failed: {str(e)}", "danger"

    updated_rows_map = {item.line_number: item for item in job.items if item.line_number in selected_ids}

    updated_rows = []
    for row in current_rows:
        line_number = row.get("line_number")
        if line_number in updated_rows_map:
            item = updated_rows_map[line_number]
            new_row = dict(row)
            new_row.update({
                "taric_code": item.taric_code,
                "taric_description": item.taric_description,
                "classification_confidence": item.classification_confidence.value if item.classification_confidence else "low",
                "classification_reasoning": item.classification_reasoning,
                "legal_notes": item.legal_notes,
                "origin_country": item.origin_country,
                "origin_confidence": item.origin_confidence.value if item.origin_confidence else "",
                "origin_reasoning": item.origin_reasoning,
                "preference_eligible": item.preference_eligible,
                "preference_agreement": item.preference_agreement,
                "required_documents": item.required_documents,
                "duty_rate": item.duty_rate,
                "duty_amount": item.duty_amount,
                "customs_value": item.customs_value,
                "duty_breakdown": item.duty_breakdown,
                "clarification_needed": item.clarification_needed or "",
                "status": item.status.value if item.status else "pending",
                "error_message": item.error_message,
                "user_edited": True
            })
            updated_rows.append(new_row)
        else:
            updated_rows.append(row)

    msg = f"Successfully re-classified {len(selected_ids)} items"
    if errors:
        msg = f"Re-classified {len(selected_ids)} items ({len(errors)} failed)"
    
    return updated_rows, True, msg, "success" if not errors else "warning"
