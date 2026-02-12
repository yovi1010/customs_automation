"""
Chat callbacks — layout adjustments (expand/collapse results).
"""

from dash import html, dcc, Input, Output, State, no_update
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app


@app.callback(
    Output("results-expanded-store", "data"),
    Output("chat-column", "style"),
    Output("results-column", "md"),
    Output("btn-expand-results", "children"),
    Input("btn-expand-results", "n_clicks"),
    State("results-expanded-store", "data"),
    prevent_initial_call=True,
)
def toggle_results_expand(n_clicks, is_expanded):
    """Toggle the results panel between split view and full width."""
    if not n_clicks:
        return no_update, no_update, no_update, no_update

    new_state = not is_expanded

    if new_state:
        # Expanded state
        chat_style = {"display": "none"}
        results_md = 12
        btn_content = [html.I(className="bi bi-arrows-collapse"), " Collapse"]
    else:
        # Normal state
        chat_style = {"display": "flex"}
        results_md = 6
        btn_content = [html.I(className="bi bi-arrows-fullscreen"), " Expand"]

    return new_state, chat_style, results_md, btn_content
