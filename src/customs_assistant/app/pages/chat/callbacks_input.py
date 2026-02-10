"""
Chat callbacks — user input, image upload, example badges.
"""

import logging
from datetime import datetime

from dash import html, dcc, Input, Output, State, no_update, ctx, ALL
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app._state import logger
from customs_assistant.app.pages.shared.helpers import (
    render_chat_history,
    get_welcome_message,
)
from customs_assistant.app.i18n import t


@app.callback(
    Output("uploaded-image", "data"),
    Output("image-preview", "children"),
    Output("btn-clear-image-visible", "style"),
    Input("upload-image", "contents"),
    State("upload-image", "filename"),
    prevent_initial_call=True,
)
def handle_image_upload(contents, filename):
    """Handle image upload and show preview."""
    if contents is None:
        return "", None, {"display": "none"}
    
    logger.info(f"Image uploaded: {filename}")
    content_type, content_string = contents.split(',')
    
    preview = html.Div([
        html.Img(src=contents, style={"maxHeight": "100px", "maxWidth": "100px"}),
        html.Span(f" {filename}", className="ms-2 text-muted"),
    ], className="d-flex align-items-center")
    
    return content_string, preview, {"display": "inline-block"}


@app.callback(
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Output("btn-clear-image-visible", "style", allow_duplicate=True),
    Input("btn-clear-image-visible", "n_clicks"),
    prevent_initial_call=True,
)
def clear_image(n_clicks):
    """Clear uploaded image."""
    return "", None, {"display": "none"}


@app.callback(
    Output("user-input", "value", allow_duplicate=True),
    Input({"type": "example-badge", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def handle_example_badge_click(n_clicks_list):
    """Populate input with example text when badge is clicked."""
    if not any(n_clicks_list):
        return no_update
    
    examples = [
        "Stainless steel kitchen knife with wooden handle, blade length 20cm",
        "100% cotton t-shirt manufactured in Vietnam, men's size L",
        "Lithium-ion battery pack 48V 10Ah for electric bicycle",
    ]
    
    triggered = ctx.triggered_id
    if triggered and isinstance(triggered, dict):
        index = triggered.get("index", 0)
        return examples[index]
    
    return no_update


@app.callback(
    Output("chat-messages", "data", allow_duplicate=True),
    Output("chat-history", "children", allow_duplicate=True),
    Output("classification-result", "children", allow_duplicate=True),
    Output("ecj-result", "children", allow_duplicate=True),
    Output("bti-result", "children", allow_duplicate=True),
    Output("origin-result", "children", allow_duplicate=True),
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Output("results-tab-trigger", "data", allow_duplicate=True),
    Input("btn-new-conversation", "n_clicks"),
    prevent_initial_call=True,
)
def start_new_conversation(n_clicks):
    """Clear chat and start fresh conversation."""
    if not n_clicks:
        return (no_update,) * 9
    
    welcome_html = render_chat_history([{
        "role": "assistant", 
        "content": get_welcome_message()
    }])
    
    initial_classification = html.Div([
        html.P("Describe a product to classify it.", className="text-muted mb-2"),
        html.Small("Click an example to try:", className="text-muted d-block mb-1"),
        html.Div([
            dbc.Badge("Stainless steel kitchen knife", id={"type": "example-badge", "index": 0}, 
                     color="light", text_color="primary", className="me-1 mb-1 example-badge", 
                     style={"cursor": "pointer", "transition": "all 0.2s"}),
            dbc.Badge("Cotton t-shirt from Vietnam", id={"type": "example-badge", "index": 1}, 
                     color="light", text_color="primary", className="me-1 mb-1 example-badge", 
                     style={"cursor": "pointer", "transition": "all 0.2s"}),
            dbc.Badge("Lithium-ion battery pack", id={"type": "example-badge", "index": 2}, 
                     color="light", text_color="primary", className="mb-1 example-badge", 
                     style={"cursor": "pointer", "transition": "all 0.2s"}),
        ], id="example-badges-container")
    ])
    
    initial_ecj = html.P("Relevant rulings will appear after classification.", className="text-muted mb-0")
    initial_bti = html.P("BTI decisions will appear after classification.", className="text-muted mb-0")
    initial_origin = html.P("Origin analysis will appear when you specify a country.", className="text-muted mb-0")
    
    return (
        [{"role": "assistant", "content": get_welcome_message()}],
        welcome_html,
        initial_classification,
        initial_ecj,
        initial_bti,
        initial_origin,
        None,
        "",
        datetime.now().timestamp(),
    )


@app.callback(
    Output("chat-history", "children", allow_duplicate=True),
    Output("pending-message", "data"),
    Output("user-input", "value", allow_duplicate=True),
    Input("btn-send", "n_clicks"),
    Input("user-input", "n_submit"),
    State("user-input", "value"),
    State("chat-messages", "data"),
    State("uploaded-image", "data"),
    prevent_initial_call=True,
)
def show_user_message_immediately(n_clicks, n_submit, user_input, messages, image_data):
    """Show user message immediately and trigger processing."""
    if not user_input or not user_input.strip():
        if not image_data:
            return no_update, no_update, no_update
        user_input = "[Image for classification]"
    
    logger.info(f"User sent message: {user_input[:50]}...")
    chat_display = render_chat_history(messages, pending_message=user_input, is_loading=True)
    return chat_display, user_input, ""
