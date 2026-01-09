"""
Dash-based Chat UI for Customs Assistant.
Unified interface for classification, ECJ rulings, origin, and valuation.
"""

import asyncio
import logging
import base64
from datetime import datetime

import dash
from dash import html, dcc, callback, Input, Output, State, no_update
import dash_bootstrap_components as dbc

from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.models import SessionStage
from customs_assistant.core.logging_config import setup_logging

# Initialize logging first
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"Dash UI starting - logs: {log_file}")

# Initialize Dash app
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
    title="Customs Assistant",
)

# Global assistant instance
assistant = CustomsAssistant()
logger.info("CustomsAssistant initialized")


# ============================================================================
# Layout Components
# ============================================================================

def create_header():
    """Create app header."""
    return dbc.Navbar(
        dbc.Container([
            dbc.NavbarBrand("🛃 Customs Assistant", className="ms-2"),
            dbc.Nav([
                dbc.NavItem(dbc.NavLink("New Session", id="btn-new-session", href="#")),
            ], className="ms-auto"),
        ]),
        color="primary",
        dark=True,
        className="mb-4",
    )


def create_chat_area():
    """Create the main chat area."""
    return dbc.Card([
        dbc.CardHeader([
            html.Span("💬 Chat", className="fw-bold"),
            html.Span(id="session-stage", className="badge bg-info ms-2"),
        ]),
        dbc.CardBody([
            html.Div(id="chat-history", className="chat-history", style={
                "height": "500px",
                "overflowY": "auto",
                "padding": "10px",
            }),
        ]),
        dbc.CardFooter([
            dbc.InputGroup([
                dbc.Textarea(
                    id="user-input",
                    placeholder="Describe the product to classify...",
                    style={"height": "60px"},
                ),
                dbc.Button("Send", id="btn-send", color="primary", className="ms-2"),
            ]),
            dbc.Row([
                dbc.Col([
                    dcc.Upload(
                        id="upload-image",
                        children=dbc.Button("📷 Add Image", color="secondary", size="sm", className="mt-2"),
                        multiple=False,
                        accept="image/*",
                    ),
                ], width="auto"),
                dbc.Col([
                    html.Div(id="image-preview", className="mt-2"),
                ]),
            ]),
        ]),
    ])


def create_results_panel():
    """Create the results panel showing classification details."""
    return dbc.Card([
        dbc.CardHeader("📋 Results"),
        dbc.CardBody([
            dbc.Accordion([
                dbc.AccordionItem([
                    html.Div(id="classification-result"),
                ], title="Classification", item_id="classification"),
                dbc.AccordionItem([
                    html.Div(id="ecj-result"),
                ], title="ECJ Rulings", item_id="ecj"),
                dbc.AccordionItem([
                    html.Div(id="origin-result"),
                ], title="Origin Determination", item_id="origin"),
                dbc.AccordionItem([
                    html.Div(id="valuation-result"),
                ], title="Valuation", item_id="valuation"),
            ], id="results-accordion", start_collapsed=True),
        ]),
    ])


# Main layout
app.layout = dbc.Container([
    dcc.Store(id="session-id", data=""),
    dcc.Store(id="uploaded-image", data=""),
    dcc.Store(id="chat-messages", data=[]),
    
    create_header(),
    
    dbc.Row([
        dbc.Col([create_chat_area()], md=7),
        dbc.Col([create_results_panel()], md=5),
    ]),
], fluid=True)


# ============================================================================
# Callbacks
# ============================================================================

@callback(
    Output("session-id", "data"),
    Input("btn-new-session", "n_clicks"),
    prevent_initial_call=True,
)
def new_session(n_clicks):
    """Create a new session."""
    return assistant.create_session()


@callback(
    Output("uploaded-image", "data"),
    Output("image-preview", "children"),
    Input("upload-image", "contents"),
    prevent_initial_call=True,
)
def handle_image_upload(contents):
    """Handle image upload."""
    if contents is None:
        return "", None
    
    # Extract base64 data (remove data URL prefix)
    content_type, content_string = contents.split(',')
    
    preview = html.Img(
        src=contents,
        style={"maxHeight": "100px", "maxWidth": "100px"},
    )
    
    return content_string, preview


@callback(
    Output("chat-history", "children"),
    Output("chat-messages", "data"),
    Output("session-stage", "children"),
    Output("classification-result", "children"),
    Output("ecj-result", "children"),
    Output("origin-result", "children"),
    Output("user-input", "value"),
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Input("btn-send", "n_clicks"),
    State("user-input", "value"),
    State("session-id", "data"),
    State("uploaded-image", "data"),
    State("chat-messages", "data"),
    prevent_initial_call=True,
)
def send_message(n_clicks, user_input, session_id, image_data, messages):
    """Process user message and get assistant response."""
    if not user_input or not user_input.strip():
        return no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update
    
    logger.info(f"User message: {user_input[:100]}...")
    
    # Create session if needed
    if not session_id:
        session_id = assistant.create_session()
        logger.info(f"Created new session: {session_id}")
    
    # Add user message to history
    messages = messages or []
    messages.append({
        "role": "user",
        "content": user_input,
        "timestamp": datetime.now().isoformat(),
    })
    
    # Process message (run async)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        logger.info(f"Processing message for session {session_id}")
        response = loop.run_until_complete(
            assistant.process_message(
                session_id=session_id,
                message=user_input,
                image_base64=image_data if image_data else None,
            )
        )
        logger.info(f"Response generated: {response.message[:100]}...")
    except Exception as e:
        logger.error(f"Error processing message: {e}", exc_info=True)
        raise
    finally:
        loop.close()
    
    # Add assistant response to history
    messages.append({
        "role": "assistant",
        "content": response.message,
        "timestamp": datetime.now().isoformat(),
    })
    
    # Build chat history display
    chat_display = []
    for msg in messages:
        if msg["role"] == "user":
            chat_display.append(
                html.Div([
                    html.Strong("You: "),
                    html.Span(msg["content"]),
                ], className="mb-2 p-2 bg-light rounded")
            )
        else:
            chat_display.append(
                html.Div([
                    html.Strong("Assistant: "),
                    dcc.Markdown(msg["content"]),
                ], className="mb-2 p-2 bg-primary bg-opacity-10 rounded")
            )
    
    # Build results displays
    classification_result = None
    ecj_result = None
    origin_result = None
    
    if response.classification:
        c = response.classification
        classification_result = html.Div([
            html.H5(f"TARIC: {c.taric_code_formatted}"),
            html.P(c.description),
            html.P([
                html.Strong("Confidence: "),
                html.Span(c.confidence.value, className=f"badge bg-{'success' if c.confidence.value == 'high' else 'warning' if c.confidence.value == 'medium' else 'danger'}"),
            ]),
            html.Hr(),
            html.Strong("Reasoning:"),
            html.P(c.reasoning, style={"fontSize": "0.9em"}),
        ])
    
    if response.ecj_rulings:
        ecj_items = []
        for ruling in response.ecj_rulings[:5]:
            ecj_items.append(
                html.Div([
                    html.Strong(ruling.case_number),
                    html.Span(f" - {ruling.title}", className="text-muted"),
                    html.P(ruling.summary[:200] + "...", style={"fontSize": "0.85em"}),
                    html.A("View ruling →", href=ruling.url, target="_blank") if ruling.url else None,
                    html.Hr(),
                ], className="mb-2")
            )
        ecj_result = html.Div(ecj_items) if ecj_items else html.P("No relevant rulings found.")
    
    if response.origin:
        o = response.origin
        origin_result = html.Div([
            html.H5(f"Agreement: {o.agreement}"),
            html.P([
                html.Strong("Qualifies: "),
                html.Span(
                    "Yes" if o.qualifies_preferential else "No" if o.qualifies_preferential is False else "Unknown",
                    className=f"badge bg-{'success' if o.qualifies_preferential else 'danger' if o.qualifies_preferential is False else 'secondary'}",
                ),
            ]),
            html.Hr(),
            html.Strong("Explanation:"),
            html.P(o.explanation, style={"fontSize": "0.9em"}),
        ])
    
    # Stage badge
    stage_badge = response.stage.value.replace("_", " ").title()
    
    return (
        chat_display,
        messages,
        stage_badge,
        classification_result,
        ecj_result,
        origin_result,
        "",  # Clear input
        "",  # Clear image data
        None,  # Clear image preview
    )


# ============================================================================
# Run server
# ============================================================================

def main():
    """Run the Dash server."""
    app.run(debug=True, host="0.0.0.0", port=8050)


if __name__ == "__main__":
    main()
