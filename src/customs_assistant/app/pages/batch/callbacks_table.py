"""
Batch callbacks — table details, filtering, editing.
"""

import logging

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.batch._state import batch_processor, logger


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
    """Mark as reviewed."""
    if not selected_item or not job_id: return no_update, no_update, no_update
    line_number = selected_item.get("line_number")
    batch_processor.update_item(job_id, line_number, {"user_edited": True, "clarification_needed": ""})
    updated_rows = [dict(row, user_edited=True, clarification_needed="") if row.get("line_number") == line_number else row for row in current_rows]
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
