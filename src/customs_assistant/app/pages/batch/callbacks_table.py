"""
Batch callbacks — table details, filtering, editing.
"""

import logging
from datetime import datetime

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.batch._state import batch_processor, logger


# show_row_details and _get_confidence_badge moved to callbacks_detail.py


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
    """Mark as reviewed: update status to REVIEWED, stamp timestamp, clear clarification."""
    if not selected_item or not job_id: return no_update, no_update, no_update
    line_number = selected_item.get("line_number")
    reviewed_at = datetime.now().isoformat()
    batch_processor.update_item(job_id, line_number, {
        "user_edited": True,
        "clarification_needed": "",
        "status": "reviewed",
        "reviewed_at": reviewed_at,
    })
    updated_rows = [
        dict(row, user_edited=True, clarification_needed="", status="reviewed")
        if row.get("line_number") == line_number else row
        for row in current_rows
    ]
    return updated_rows, {"display": "none"}, dbc.Badge("✓ Reviewed", color="success", className="ms-2")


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
    State("full-row-data", "data"),
    State("current-filter", "data"),
    prevent_initial_call=True,
)
def update_confidence_summary(row_data, full_row_data, current_filter):
    """Update summary row."""
    # Update full_row_data from row_data when no filter is active (i.e. row_data IS the full set).
    # When a filter is active, row_data is a filtered subset — don't overwrite the full store.
    if not current_filter or current_filter == "all":
        if row_data:
            full_row_data = row_data
    elif not full_row_data and row_data:
        # First load with a filter somehow active — seed from what we have
        full_row_data = row_data

    if not full_row_data: 
        return ({"display": "none"},) * 2 + ("0",) * 9 + ({"display": "none"}, [])
    
    # Calculate stats based on FULL data, not just visible (filtered) rows
    high = sum(1 for r in full_row_data if r.get("classification_confidence") == "high")
    med = sum(1 for r in full_row_data if r.get("classification_confidence") == "medium")
    low = sum(1 for r in full_row_data if r.get("classification_confidence") == "low")
    edit = sum(1 for r in full_row_data if r.get("clarification_needed"))
    total = len(full_row_data)

    # Determine visibility of "Review Low Confidence" button (only if low > 0)
    btn_review_style = {"display": "inline-block"} if low > 0 else {"display": "none"}

    return (
        {"display": "block"},     # confidence-summary-stats
        {"display": "flex"},      # filter-buttons-row (ALWAYS VISIBLE if data exists)
        str(high), str(med), str(low), str(edit), # Stats counts
        str(total), str(high), str(med), str(low), str(edit), # Filter button counts
        btn_review_style,         # btn-review-low
        full_row_data             # Persist full data
    )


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
