"""
Batch callbacks — Detail Panel Logic.
Unified reasoning display between Chat and Batch.
"""

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.shared.taric_helpers import render_classification_details
from customs_assistant.app.i18n import t

@app.callback(
    Output("detail-panel", "is_open"),
    Output("detail-title", "children"),
    Output("detail-subtitle", "children"),
    Output("detail-classification-tree", "children"),
    Output("detail-legal-notes", "children"),
    Output("detail-origin-rule", "children"),
    Output("detail-origin-docs", "children"),
    Output("detail-origin-reasoning", "children"),
    Output("detail-val-invoice", "children"),
    Output("detail-val-rate", "children"),
    Output("detail-val-duty", "children"),
    Output("detail-val-total", "children"),
    Output("detail-val-breakdown", "children"),
    Output("detail-errors", "children"),
    Output("detail-clarification-alert", "style"),
    Output("detail-clarification-text", "children"),
    Output("detail-selected-item", "data"),
    Output("detail-status-badge", "children"),
    Input("batch-review-table", "cellClicked"),
    Input("batch-review-table", "rowData"),
    State("lang-store", "data"),
    State("detail-selected-item", "data"),
    prevent_initial_call=True,
)
def show_row_details(cell_clicked: dict | None, row_data: list[dict] | None, lang_store: str | None, current_item: dict | None) -> tuple:
    """Show details in side panel."""
    # Note: Removed "detail-confidence-badge" and "detail-classification-reasoning" outputs
    # as they are now part of "detail-classification-tree"

    # Distinguish which property triggered: cellClicked vs rowData
    trigger_prop = ctx.triggered[0]["prop_id"] if ctx.triggered else ""

    row = None
    panel_open = no_update

    if "cellClicked" in trigger_prop:
        if not cell_clicked:
            return (no_update,) * 18
        row = cell_clicked.get("data")
        panel_open = True
    else:
        # rowData changed, keep current item updated
        if not current_item:
            return (no_update,) * 18
        row = current_item

    if not row:
        return (False,) + (no_update,) * 17

    line_number = row.get("line_number")
    if row_data and line_number is not None:
        for r in row_data:
            if r.get("line_number") == line_number:
                row = r
                break

    # Build classification result object/dict for helper
    classification_result = {
        "taric_code": row.get("taric_code"),
        "taric_code_formatted": None, # Let helper handle format
        "description": row.get("taric_description") or row.get("description"),
        "confidence": row.get("classification_confidence"),
        "confidence_reasoning": row.get("confidence_reasoning"),
        "classification_reasoning": row.get("classification_reasoning"),
        "reasoning": row.get("classification_reasoning"), # Duplicate for helper flexibility
        "alternatives": row.get("alternatives", []),
    }

    # Get language if possible, otherwise default to bg
    lang = lang_store or "bg"

    classification_tree = render_classification_details(classification_result, lang=lang)

    conf_str = str(row.get("classification_confidence", ""))
    conf_reason = row.get("confidence_reasoning") or ""
    if conf_str == "low":
        status_badge = html.Div([
            dbc.Badge("LOW CONFIDENCE", color="danger", className="ms-2"),
            html.Small(f" — {conf_reason}", className="text-muted ms-1") if conf_reason else None,
        ], className="d-inline")
    elif conf_str == "medium":
        status_badge = html.Div([
            dbc.Badge("MEDIUM CONFIDENCE", color="warning", className="ms-2"),
            html.Small(f" — {conf_reason}", className="text-muted ms-1") if conf_reason else None,
        ], className="d-inline")
    elif row.get("user_edited"):
        status_badge = dbc.Badge("✓ Edited", color="info", className="ms-2")
    else:
        status_badge = None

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

    return (
        panel_open,
        f"Item #{row.get('line_number')}: {(row.get('description') or '')[:50]}...",
        f"TARIC: {row.get('taric_code')} — {row.get('taric_description', '')}",
        classification_tree,
        legal_notes_display,
        origin_rule_display,
        docs_display,
        row.get("origin_reasoning") or t("origin.no_analysis", lang=lang),
        f"{inv_val:,.2f} {curr}",
        f"{rate:.2f}%" + (" (0% preferential)" if pref_eligible else ""),
        f"{duty:,.2f} {curr}",
        f"{total:,.2f} {curr}",
        row.get("duty_breakdown") or t("breakdown.no_data", lang=lang),
        errors_display,
        {"display": "block"} if clarification else {"display": "none"},
        clarification or "",
        row,
        status_badge
    )
