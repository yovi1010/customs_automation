"""
Batch callbacks — keyboard navigation and shortcuts.
"""

from dash import Input, Output, State, no_update, clientside_callback, html
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app

# Clientside callback to capture keydown events
clientside_callback(
    """
    function(id) {
        if (!window.keyboardListenerAttached) {
            document.addEventListener('keydown', function(event) {
                const key = event.key;
                const validKeys = ['ArrowLeft', 'ArrowRight', 'Enter', 'Escape', 'r', 'R'];

                // Check if batch view is visible
                const batchView = document.getElementById('batch-view');
                if (!batchView || batchView.style.display === 'none') return;

                if (validKeys.includes(key)) {
                    // Ignore if typing in input/textarea (except Escape)
                    if (['INPUT', 'TEXTAREA'].includes(document.activeElement.tagName) && key !== 'Escape') {
                        return;
                    }

                    // Update store via set_props (Dash 2.11+)
                    window.dash_clientside.set_props("batch-keyboard-listener", {data: {key: key, ts: Date.now()}});
                }
            });
            window.keyboardListenerAttached = true;
        }
        return window.dash_clientside.no_update;
    }
    """,
    Output("batch-keyboard-listener", "data"), # Dummy output to register callback
    Input("batch-view", "id"), # Trigger on load
)


@app.callback(
    Output("batch-review-table", "selectedRows"),
    Input("batch-keyboard-listener", "data"),
    State("batch-review-table", "selectedRows"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True
)
def handle_keyboard_navigation(event, selected_rows, row_data):
    """Handle ArrowLeft/ArrowRight to navigate rows."""
    if not event or not row_data: return no_update
    key = event.get("key")

    if key in ["ArrowLeft", "ArrowRight"]:
        current_idx = 0
        if selected_rows:
            # Find index of selected row in row_data
            sel_id = selected_rows[0].get("line_number")
            for i, r in enumerate(row_data):
                if r.get("line_number") == sel_id:
                    current_idx = i
                    break
        elif key == "ArrowRight":
             # If nothing selected, ArrowRight selects first
             return [row_data[0]]

        new_idx = current_idx
        if key == "ArrowLeft":
            new_idx = max(0, current_idx - 1)
        elif key == "ArrowRight":
            new_idx = min(len(row_data) - 1, current_idx + 1)

        if new_idx != current_idx:
            return [row_data[new_idx]]

    return no_update


@app.callback(
    Output("detail-panel", "is_open", allow_duplicate=True),
    Output("reclassify-modal", "is_open", allow_duplicate=True),
    Output("reclassify-item-info", "children", allow_duplicate=True),
    Output("reclassify-clarification-text", "children", allow_duplicate=True),
    Output("reclassify-item-store", "data", allow_duplicate=True),
    Input("batch-keyboard-listener", "data"),
    State("detail-panel", "is_open"),
    State("batch-review-table", "selectedRows"),
    State("reclassify-modal", "is_open"),
    prevent_initial_call=True
)
def handle_keyboard_shortcuts(event, panel_open, selected_rows, modal_open):
    """Handle Enter, Escape, R shortcuts."""
    if not event: return no_update, no_update, no_update, no_update, no_update
    key = event.get("key")

    # Escape closes modals first, then detail panel
    if key == "Escape":
        if modal_open:
             return no_update, False, no_update, no_update, no_update
        return False, no_update, no_update, no_update, no_update

    # Enter opens detail panel if row selected
    if key == "Enter":
        if selected_rows and not panel_open:
            return True, no_update, no_update, no_update, no_update

    # R opens reclassify modal
    if key in ["r", "R"]:
        if selected_rows:
             item = selected_rows[0]
             info = html.Div([
                 html.Strong(f"Item #{item.get('line_number')}: "),
                 html.Span((item.get('description') or 'Unknown')[:80] + "..."),
                 html.Br(),
                 html.Small(f"Current TARIC: {item.get('taric_code', 'N/A')}", className="text-muted")
             ])
             return no_update, True, info, item.get("clarification_needed", "Provide more detail"), item

    return no_update, no_update, no_update, no_update, no_update
