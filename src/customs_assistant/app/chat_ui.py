"""
Dash-based Chat UI for Customs Assistant.
Unified interface for classification, ECJ rulings, origin, and valuation.

Key UX improvements:
- User message appears immediately (before waiting for response)
- Loading indicator while processing
- Image upload with preview
- ECJ rulings displayed in sidebar
"""

import asyncio
import logging
import base64
from datetime import datetime
from typing import Optional

import dash
from dash import html, dcc, callback, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.models import SessionStage
from customs_assistant.core.logging_config import setup_logging

# Initialize logging first
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"Dash UI starting - logs: {log_file}")

# Initialize assistant
assistant = CustomsAssistant()

# Initialize Dash app
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
    title="Customs Assistant",
    suppress_callback_exceptions=True,
)


# ============================================================================
# Layout Components
# ============================================================================

def create_header():
    return dbc.Navbar(
        dbc.Container([
            dbc.NavbarBrand("🛃 Customs Assistant", className="ms-2"),
            dbc.Nav([
                dbc.Badge(id="session-stage", color="info", className="me-2"),
                dbc.Button("New Session", id="btn-new-session", color="secondary", size="sm"),
            ], className="ms-auto"),
        ], fluid=True),
        color="dark",
        dark=True,
        className="mb-3",
    )


def create_chat_area():
    return dbc.Card([
        dbc.CardHeader("Chat"),
        dbc.CardBody([
            # Chat history
            html.Div(
                id="chat-history",
                style={"height": "400px", "overflowY": "auto", "padding": "10px"},
            ),
            html.Hr(),
            # Loading indicator
            dbc.Spinner(
                html.Div(id="loading-indicator"),
                size="sm",
                color="primary",
                type="border",
                fullscreen=False,
            ),
            # Image preview with clear button
            html.Div([
                html.Div(id="image-preview", className="d-inline-block"),
                dbc.Button("✕ Clear", id="btn-clear-image-visible", color="link", size="sm", 
                          style={"display": "none"}, className="ms-2"),
            ], className="mb-2"),
            # Input area
            dbc.InputGroup([
                dcc.Upload(
                    id="upload-image",
                    children=dbc.Button("📷", color="secondary", outline=True),
                    accept="image/*",
                ),
                dbc.Input(
                    id="user-input",
                    placeholder="Describe the product to classify...",
                    type="text",
                    n_submit=0,
                ),
                dbc.Button("Send", id="btn-send", color="primary"),
            ]),
        ]),
    ])


def create_results_panel():
    return html.Div([
        # Classification Result
        dbc.Card([
            dbc.CardHeader("📦 Classification"),
            dbc.CardBody(id="classification-result", children="No classification yet"),
        ], className="mb-3"),
        
        # ECJ Rulings
        dbc.Card([
            dbc.CardHeader("⚖️ ECJ Rulings"),
            dbc.CardBody(id="ecj-result", children="No rulings searched yet"),
        ], className="mb-3"),
        
        # Origin
        dbc.Card([
            dbc.CardHeader("🌍 Origin"),
            dbc.CardBody(id="origin-result", children="No origin check yet"),
        ]),
    ])


# Main layout
app.layout = dbc.Container([
    # Stores
    dcc.Store(id="session-id", data=""),
    dcc.Store(id="uploaded-image", data=""),
    dcc.Store(id="chat-messages", data=[]),
    dcc.Store(id="pending-message", data=""),  # For immediate display
    

    
    create_header(),
    
    dbc.Row([
        dbc.Col([create_chat_area()], md=7),
        dbc.Col([create_results_panel()], md=5),
    ]),
], fluid=True)


# ============================================================================
# Helper Functions
# ============================================================================

def render_chat_history(messages, pending_message=None, is_loading=False):
    """Render chat messages with optional pending message and loading state."""
    chat_display = []
    
    for msg in (messages or []):
        if msg["role"] == "user":
            content_parts = [html.Strong("You: "), html.Span(msg["content"])]
            # Show image if present
            if msg.get("has_image"):
                content_parts.append(html.Br())
                content_parts.append(html.Span("📷 [Image attached]", className="text-muted"))
            chat_display.append(
                html.Div(content_parts, className="mb-2 p-2 bg-light rounded")
            )
        else:
            chat_display.append(
                html.Div([
                    html.Strong("Assistant: "),
                    dcc.Markdown(msg["content"]),
                ], className="mb-2 p-2 bg-primary bg-opacity-10 rounded")
            )
    
    # Show pending user message immediately
    if pending_message:
        chat_display.append(
            html.Div([
                html.Strong("You: "),
                html.Span(pending_message),
            ], className="mb-2 p-2 bg-light rounded")
        )
    
    # Show loading indicator
    if is_loading:
        chat_display.append(
            html.Div([
                html.Strong("Assistant: "),
                dbc.Spinner(size="sm", color="primary"),
                html.Span(" Thinking...", className="text-muted ms-2"),
            ], className="mb-2 p-2 bg-primary bg-opacity-10 rounded")
        )
    
    return chat_display


# ============================================================================
# Callbacks
# ============================================================================

@callback(
    Output("session-id", "data", allow_duplicate=True),
    Input("btn-new-session", "n_clicks"),
    prevent_initial_call=True,
)
def new_session(n_clicks):
    """Create a new session."""
    session_id = assistant.create_session()
    logger.info(f"New session created: {session_id}")
    return session_id


@callback(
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
    
    # Extract base64 data (remove "data:image/...;base64," prefix)
    content_type, content_string = contents.split(',')
    
    preview = html.Div([
        html.Img(src=contents, style={"maxHeight": "100px", "maxWidth": "100px"}),
        html.Span(f" {filename}", className="ms-2 text-muted"),
    ], className="d-flex align-items-center")
    
    return content_string, preview, {"display": "inline-block"}


@callback(
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Output("btn-clear-image-visible", "style", allow_duplicate=True),
    Input("btn-clear-image-visible", "n_clicks"),
    prevent_initial_call=True,
)
def clear_image(n_clicks):
    """Clear uploaded image."""
    return "", None, {"display": "none"}


# Step 1: Show user message immediately when send is clicked
@callback(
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
        # If no text but has image, allow submission
        if not image_data:
            return no_update, no_update, no_update
        user_input = "[Image for classification]"
    
    logger.info(f"User sent message: {user_input[:50]}...")
    
    # Render chat with pending message and loading indicator
    chat_display = render_chat_history(messages, pending_message=user_input, is_loading=True)
    
    return chat_display, user_input, ""  # Clear input immediately


# Step 2: Process the message and update everything
@callback(
    Output("chat-history", "children"),
    Output("chat-messages", "data"),
    Output("session-stage", "children"),
    Output("classification-result", "children"),
    Output("ecj-result", "children"),
    Output("origin-result", "children"),
    Output("session-id", "data"),
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Output("pending-message", "data", allow_duplicate=True),
    Input("pending-message", "data"),
    State("session-id", "data"),
    State("uploaded-image", "data"),
    State("chat-messages", "data"),
    prevent_initial_call=True,
)
def process_message(pending_message, session_id, image_data, messages):
    """Process user message and get assistant response."""
    if not pending_message:
        return (no_update,) * 10
    
    # Create session if needed
    if not session_id:
        session_id = assistant.create_session()
        logger.info(f"Created new session: {session_id}")
    
    # Add user message to history
    messages = messages or []
    messages.append({
        "role": "user",
        "content": pending_message,
        "has_image": bool(image_data),
        "timestamp": datetime.now().isoformat(),
    })
    
    # Process message
    try:
        logger.info(f"Processing message for session {session_id}")
        if image_data:
            logger.info(f"Image data present: {len(image_data)} chars")
        
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            response = loop.run_until_complete(
                assistant.process_message(
                    session_id=session_id,
                    message=pending_message,
                    image_base64=image_data if image_data else None,
                )
            )
        finally:
            loop.close()
        
        logger.info(f"Response received: {response.message[:100]}...")
        
    except Exception as e:
        logger.error(f"Error processing message: {e}", exc_info=True)
        # Return error message
        messages.append({
            "role": "assistant",
            "content": f"Sorry, an error occurred: {str(e)}",
            "timestamp": datetime.now().isoformat(),
        })
        return (
            render_chat_history(messages),
            messages,
            "Error",
            no_update, no_update, no_update,
            session_id,
            "", None, "",
        )
    
    # Add assistant response to history
    messages.append({
        "role": "assistant",
        "content": response.message,
        "timestamp": datetime.now().isoformat(),
    })
    
    # Build results displays
    classification_result = no_update
    ecj_result = no_update
    origin_result = no_update
    
    if response.classification:
        c = response.classification
        classification_result = html.Div([
            html.H5(f"TARIC: {c.taric_code_formatted}"),
            html.P(c.description),
            html.P([
                html.Strong("Confidence: "),
                dbc.Badge(
                    c.confidence.value,
                    color="success" if c.confidence.value == "high" else "warning" if c.confidence.value == "medium" else "danger",
                ),
            ]),
            html.Hr(),
            html.Strong("Reasoning:"),
            html.P(c.reasoning[:500] + "..." if len(c.reasoning) > 500 else c.reasoning, style={"fontSize": "0.9em"}),
        ])
    
    if response.ecj_rulings:
        ecj_items = []
        for ruling in response.ecj_rulings[:5]:
            ruling_content = [
                html.Strong(ruling.case_number or "Unknown Case"),
            ]
            if ruling.title:
                ruling_content.append(html.Span(f" - {ruling.title}", className="text-muted"))
            if ruling.summary:
                summary = ruling.summary[:200] + "..." if len(ruling.summary) > 200 else ruling.summary
                ruling_content.append(html.P(summary, style={"fontSize": "0.85em", "marginTop": "5px"}))
            if ruling.relevance:
                ruling_content.append(html.P([
                    html.Strong("Relevance: "),
                    html.Span(ruling.relevance[:150] + "..." if len(ruling.relevance) > 150 else ruling.relevance),
                ], style={"fontSize": "0.8em", "color": "#666"}))
            if ruling.url:
                ruling_content.append(html.A("View ruling →", href=ruling.url, target="_blank", className="small"))
            ruling_content.append(html.Hr())
            ecj_items.append(html.Div(ruling_content, className="mb-2"))
        
        ecj_result = html.Div(ecj_items) if ecj_items else html.P("No relevant rulings found.", className="text-muted")
    elif response.ecj_rulings == []:
        ecj_result = html.P("No relevant ECJ rulings found for this classification.", className="text-muted")
    
    if response.origin:
        o = response.origin
        origin_result = html.Div([
            html.H5(f"Agreement: {o.agreement}"),
            html.P([
                html.Strong("Qualifies: "),
                dbc.Badge(
                    "Yes" if o.qualifies_preferential else "No" if o.qualifies_preferential is False else "Unknown",
                    color="success" if o.qualifies_preferential else "danger" if o.qualifies_preferential is False else "secondary",
                ),
            ]),
            html.Hr(),
            html.Strong("Explanation:"),
            html.P(o.explanation[:500] + "..." if len(o.explanation) > 500 else o.explanation, style={"fontSize": "0.9em"}),
        ])
    
    # Stage badge
    stage_badge = response.stage.value.replace("_", " ").title()
    
    return (
        render_chat_history(messages),
        messages,
        stage_badge,
        classification_result,
        ecj_result,
        origin_result,
        session_id,
        "",  # Clear image data
        None,  # Clear image preview
        "",  # Clear pending message
    )


# ============================================================================
# Run server
# ============================================================================

def main():
    """Run the Dash server."""
    app.run(debug=True, host="0.0.0.0", port=8050)


if __name__ == "__main__":
    main()
