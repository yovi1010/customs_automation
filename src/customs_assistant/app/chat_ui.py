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
from dash import html, dcc, callback, Input, Output, State, no_update, ctx, ALL
import dash_bootstrap_components as dbc
import dash_ag_grid as dag  # Ensure dag is available

from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.models import SessionStage
from customs_assistant.core.logging_config import setup_logging
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.export import generate_csv
from customs_assistant.export.audit_trail import AuditTrailExporter
from customs_assistant.core.models import LegalContext
from customs_assistant.valuation.ingestion import DocumentIngestion

# Import new components
from customs_assistant.app.components.upload_zone import create_upload_zone
from customs_assistant.app.components.review_table import create_review_table
from customs_assistant.app.components.detail_panel import create_detail_panel
from customs_assistant.app.i18n import t
from customs_assistant.app.components.ocr_verification import (
    create_ocr_verification_panel,
    create_ocr_loading_state,
    create_document_preview,
    create_validation_warning,
)

# Initialize logging first
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"Dash UI starting - logs: {log_file}")


def _smart_truncate(text: str, max_len: int) -> str:
    """Truncate text at sentence/word boundary, not mid-word."""
    if not text or len(text) <= max_len:
        return text or ""
    
    # Try to find a sentence ending before max_len
    truncated = text[:max_len]
    
    # Look for last sentence boundary (. ! ?)
    for sep in ['. ', '! ', '? ']:
        last_sep = truncated.rfind(sep)
        if last_sep > max_len * 0.5:  # At least 50% of max_len
            return truncated[:last_sep + 1]
    
    # Fall back to last space (word boundary)
    last_space = truncated.rfind(' ')
    if last_space > max_len * 0.6:
        return truncated[:last_space] + "..."
    
    return truncated + "..."

# Initialize assistant and batch processor
assistant = CustomsAssistant()
batch_processor = BatchProcessor()

# Initialize Dash app
app = dash.Dash(
    __name__,
    external_stylesheets=[
        dbc.themes.BOOTSTRAP,
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css"
    ],
    title="Customs Assistant",
    suppress_callback_exceptions=True,
)


# ============================================================================
# Layout Components
# ============================================================================

def create_header():
    return dbc.Navbar(
        dbc.Container([
            dbc.NavbarBrand(f"🛃 {t('header.title')}", className="ms-2"),
            dbc.Nav([
                # Language Switcher
                dbc.DropdownMenu(
                    label="Language / Език",
                    children=[
                        dbc.DropdownMenuItem("English", id="lang-en"),
                        dbc.DropdownMenuItem("Български", id="lang-bg"),
                    ],
                    nav=True,
                    in_navbar=True,
                    className="me-2",
                ),
                dbc.Badge(id="session-stage", color="info", className="me-2"),
                dbc.Button(t("header.new_session"), id="btn-new-session", color="secondary", size="sm"),
            ], className="ms-auto"),
        ], fluid=True),
        color="dark",
        dark=True,
        className="mb-3",
    )


def create_chat_area():
    return dbc.Card([
        dbc.CardHeader([
            html.Span("Chat", className="me-auto"),
            dbc.Button([html.I(className="bi bi-arrow-clockwise me-1"), t("chat.new_conversation")], 
                      id="btn-new-conversation", color="link", size="sm", className="text-muted p-0"),
        ], className="d-flex align-items-center", style={"flexShrink": "0"}),
        dbc.CardBody([
            # Chat history with auto-scroll container
            html.Div(
                id="chat-history",
                style={"minHeight": "300px", "overflowY": "auto", "padding": "10px"},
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
                dbc.InputGroupText(
                    dcc.Upload(
                        id="upload-image",
                        children=dbc.Button([html.I(className="bi bi-image")], color="secondary", outline=True, size="sm", style={"border": "none", "padding": "4px 8px"}),
                        accept="image/*",
                    ),
                    style={"padding": "0", "border": "none", "backgroundColor": "transparent"}
                ),
                dbc.Input(
                    id="user-input",
                    placeholder=t("chat.placeholder"),
                    type="text",
                    n_submit=0,
                    style={"borderRadius": "0"}
                ),
                dbc.Button(t("chat.send"), id="btn-send", color="primary"),
            ], className="align-items-center"),
            # Keyboard hint
            html.Small(t("chat.press_enter"), className="text-muted mt-1 d-block", style={"fontSize": "0.75rem"}),
        ], style={"display": "flex", "flexDirection": "column", "flex": "1", "minHeight": "0"}),
    ], className="h-100")


def create_results_panel():
    return dbc.Card([
        dbc.CardBody([
            # Export button at top
            html.Div([
                dbc.Button(t("results.export_audit"), id="export-audit-btn", color="secondary", size="sm", className="w-100 mb-2"),
                dcc.Download(id="download-audit"),
            ], style={"flexShrink": "0"}),
            
            # Horizontal Nav Tabs - using dbc.Nav with pills=True and horizontal layout
            dbc.Nav(
                [
                    dbc.NavItem(dbc.NavLink(f"📦 {t('tabs.classification')}", id="nav-classification", active=True, className="nav-tab-link")),
                    dbc.NavItem(dbc.NavLink(f"🌍 {t('tabs.origin')}", id="nav-origin", className="nav-tab-link")),
                    dbc.NavItem(dbc.NavLink(f"⚖️ {t('tabs.ecj')}", id="nav-ecj", className="nav-tab-link")),
                    dbc.NavItem(dbc.NavLink(f"📋 {t('tabs.bti')}", id="nav-bti", className="nav-tab-link")),
                ],
                pills=True,
                fill=True,
                className="mb-3",
                id="results-nav",
            ),
            
            # Store for active tab
            dcc.Store(id="active-results-tab", data="classification"),
            
            # Tab content panels - show/hide based on active tab
            html.Div([
                # Classification tab content
                html.Div([
                    html.Div(id="classification-result", children=html.Div([
                        html.P(t("chat.describe_product"), className="text-muted mb-2"),
                        html.Small(t("chat.click_example"), className="text-muted d-block mb-1"),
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
                    ])),
                ], className="tab-pane", id="tab-pane-classification"),
                
                # Origin tab content
                html.Div([
                    html.Div(id="origin-result", children=html.P(t("results.origin_appear"), className="text-muted mb-0")),
                ], className="tab-pane", id="tab-pane-origin", style={"display": "none"}),
                
                # ECJ tab content
                html.Div([
                    html.Div(id="ecj-result", children=html.P(t("results.ecj_appear"), className="text-muted mb-0")),
                ], className="tab-pane", id="tab-pane-ecj", style={"display": "none"}),
                
                # BTI tab content
                html.Div([
                    html.Div(id="bti-result", children=html.P(t("results.bti_appear"), className="text-muted mb-0")),
                ], className="tab-pane", id="tab-pane-bti", style={"display": "none"}),
            ], className="tab-content p-2", style={"flex": "1", "overflowY": "auto"}),
            
            # Store for tracking processing state
            dcc.Store(id="processing-state", data={"is_processing": False}),
            
            # Hidden store for dbc.Tabs compatibility (for callbacks that reference results-tabs)
            dcc.Store(id="results-tabs", data="tab-classification"),
        ], style={"display": "flex", "flexDirection": "column", "flex": "1", "padding": "0.75rem", "minHeight": "0"})
    ], className="h-100")

def create_landing_page():
    """Create the mode selection landing page."""
    return html.Div([
        html.Div([
            html.H2(t("landing.what_needed"), className="text-center mb-4 mt-4"),
            dbc.Row([
                dbc.Col([
                    dbc.Card([
                        dbc.CardBody([
                            html.Div("💬", style={"fontSize": "3rem"}, className="text-center mb-3"),
                            html.H4(t("landing.investigate"), className="text-center"),
                            html.P([
                                t("landing.complex_items"),
                                html.Br(),
                                t("landing.interactive"),
                                html.Br(),
                                t("landing.attach_images")
                            ], className="text-muted text-center"),
                            dbc.Button(t("landing.start_investigation"), id="btn-mode-chat", color="primary", className="w-100 mt-3"),
                        ])
                    ], className="h-100 mode-card")
                ], md=5),
                dbc.Col([
                    dbc.Card([
                        dbc.CardBody([
                            html.Div("📦", style={"fontSize": "3rem"}, className="text-center mb-3"),
                            html.H4(t("landing.process_export"), className="text-center"),
                            html.P([
                                t("landing.upload_ocr"),
                                html.Br(),
                                t("landing.classify_all"),
                                html.Br(),
                                t("landing.review_export")
                            ], className="text-muted text-center"),
                            dbc.Button(t("landing.process_files"), id="btn-mode-batch", color="primary", className="w-100 mt-3"),
                        ])
                    ], className="h-100 mode-card")
                ], md=5),
            ], justify="center", className="g-4"),
        ], style={"maxWidth": "800px", "margin": "0 auto"}),
    ], id="landing-page", className="py-5")


def create_batch_view():
    """Create the batch processing view."""
    return html.Div([
        # Back button
        dbc.Button([html.I(className="bi bi-arrow-left me-2"), t("chat.back")], id="btn-back-from-batch", color="link", className="mb-3"),
        
        html.H4(t("landing.process_export"), className="mb-3"),
        
        # Upload section (shown initially)
        html.Div(id="upload-section", children=[
            create_upload_zone(),
        ]),
        
        # OCR Loading state
        create_ocr_loading_state(),
        
        # OCR Verification Panel (shown after OCR, before processing)
        create_ocr_verification_panel(),
        
        # Review Table Section (Initially hidden until processed)
        html.Div(id="review-section", children=[
            dbc.Row([
                dbc.Col(html.H5(t("results.review_items")), width=True),
                dbc.Col([
                    dbc.Button([html.I(className="bi bi-download me-1"), t("results.csv")], id="btn-export-csv", color="success", size="sm", className="me-2"),
                    dbc.Button([html.I(className="bi bi-download me-1"), t("results.xml")], id="btn-export-xml", color="success", size="sm"),
                ], width="auto"),
            ], className="align-items-center mb-2"),
            
            create_review_table(),
            dcc.Download(id="download-csv"),
            dcc.Download(id="download-xml"),
        ], style={"display": "none"}),
        
        create_detail_panel(),
        
        # Store for OCR verification state
        dcc.Store(id="ocr-verification-pending", data=False),
    ], id="batch-view", style={"display": "none"}, className="p-3")


def create_chat_view():
    """Create the chat/investigate view."""
    return html.Div([
        # Back button
        dbc.Button([html.I(className="bi bi-arrow-left me-2"), t("chat.back")], id="btn-back-from-chat", color="link", className="mb-3"),
        
        dbc.Row([
            dbc.Col([create_chat_area()], md=7, className="d-flex"),
            dbc.Col([create_results_panel()], md=5, className="d-flex"),
        ], className="g-3 flex-nowrap", style={"minHeight": "calc(100vh - 150px)"}),
    ], id="chat-view", style={"display": "none"})


# Main layout
app.layout = dbc.Container([
    # Custom CSS for UX enhancements
    # Custom CSS is now loaded from assets/styles.css
    
    # Stores
    dcc.Store(id="session-id", data=""),
    dcc.Store(id="uploaded-image", data=""),
    dcc.Store(id="chat-messages", data=[]),
    dcc.Store(id="pending-message", data=""),  # For immediate display
    dcc.Store(id="current-view", data="landing"),  # Track current view
    dcc.Store(id="chat-scroll-anchor", data=""),  # Trigger for auto-scroll
    dcc.Store(id="results-tab-trigger", data=0),  # Trigger to reset results tab
    dcc.Store(id="lang-store", data="bg", storage_type="local"), # Language store
    
    html.Div(create_header(), id="header-container"),
    
    # Views (show/hide based on selection)
    create_landing_page(),
    create_chat_view(),
    create_batch_view(),
    
], fluid=True)


# ============================================================================
# Helper Functions
# ============================================================================

def render_chat_history(messages, pending_message=None, is_loading=False):
    """Render chat messages with bubble-style layout."""
    chat_display = []
    
    for msg in (messages or []):
        # Format timestamp if available
        timestamp = ""
        if msg.get("timestamp"):
            try:
                from datetime import datetime
                ts = datetime.fromisoformat(msg["timestamp"])
                timestamp = ts.strftime("%H:%M")
            except:
                pass
        
        if msg["role"] == "user":
            # User message - right aligned bubble
            content_parts = [html.Span(msg["content"])]
            if msg.get("has_image"):
                content_parts.append(html.Br())
                content_parts.append(html.Span("📷 Image attached", className="small", style={"opacity": "0.8"}))
            
            chat_display.append(
                html.Div([
                    html.Div([
                        html.Div(content_parts, className="chat-bubble-content"),
                        html.Span(timestamp, className="chat-timestamp") if timestamp else None,
                    ], className="chat-bubble chat-bubble-user")
                ], className="d-flex justify-content-end mb-3")
            )
        else:
            # Assistant message - left aligned bubble with avatar
            chat_display.append(
                html.Div([
                    # Avatar
                    html.Div("🛃", className="chat-avatar"),
                    # Message bubble
                    html.Div([
                        dcc.Markdown(msg["content"], className="chat-bubble-content mb-0"),
                        html.Span(timestamp, className="chat-timestamp") if timestamp else None,
                    ], className="chat-bubble chat-bubble-assistant")
                ], className="d-flex align-items-start mb-3")
            )
    
    # Show pending user message immediately
    if pending_message:
        chat_display.append(
            html.Div([
                html.Div([
                    html.Div([html.Span(pending_message)], className="chat-bubble-content"),
                ], className="chat-bubble chat-bubble-user")
            ], className="d-flex justify-content-end mb-3")
        )
    
    # Show loading indicator with typing animation
    if is_loading:
        chat_display.append(
            html.Div([
                # Avatar
                html.Div("🛃", className="chat-avatar"),
                # Typing bubble
                html.Div([
                    html.Div([
                        html.Span("●", className="typing-dot"),
                        html.Span("●", className="typing-dot"),
                        html.Span("●", className="typing-dot"),
                    ], className="typing-indicator"),
                    html.Div([
                        html.Div([
                            html.I(className="bi bi-check-circle-fill text-success me-1"),
                            html.Span("Received", className="small"),
                        ], style={"opacity": "0.7"}),
                        html.Div([
                            dbc.Spinner(size="sm", color="primary"),
                            html.Span("Analyzing...", className="small ms-1"),
                        ]),
                    ], className="mt-2 small text-muted"),
                ], className="chat-bubble chat-bubble-assistant chat-bubble-typing")
            ], className="d-flex align-items-start mb-3")
        )
    
    return chat_display


def render_skeleton_results():
    """Render skeleton loading placeholders for results panel."""
    return html.Div([
        html.Div(className="skeleton-line mb-2", style={
            "width": "60%", "height": "20px", "backgroundColor": "#e9ecef", 
            "borderRadius": "4px", "animation": "pulse 1.5s infinite"
        }),
        html.Div(className="skeleton-line mb-2", style={
            "width": "80%", "height": "16px", "backgroundColor": "#e9ecef",
            "borderRadius": "4px", "animation": "pulse 1.5s infinite", "animationDelay": "0.2s"
        }),
        html.Div(className="skeleton-line mb-2", style={
            "width": "40%", "height": "16px", "backgroundColor": "#e9ecef",
            "borderRadius": "4px", "animation": "pulse 1.5s infinite", "animationDelay": "0.4s"
        }),
        # CSS for pulse animation

    ], className="p-3")


# ============================================================================
# Callbacks
# ============================================================================

# View navigation callbacks
def get_welcome_message():
    return f"""{t('chat.welcome')}

{t('chat.help_with')}
{t('chat.help_classification')}
{t('chat.help_origin')}
{t('chat.help_valuation')}

{t('chat.ask_product')}

{t('chat.ask_describe')}"""


@callback(
    Output("landing-page", "style"),
    Output("chat-view", "style"),
    Output("batch-view", "style"),
    Output("current-view", "data"),
    Output("chat-messages", "data", allow_duplicate=True),
    Output("chat-history", "children", allow_duplicate=True),
    Output("session-id", "data", allow_duplicate=True),
    Input("btn-mode-chat", "n_clicks"),
    Input("btn-mode-batch", "n_clicks"),
    Input("btn-back-from-chat", "n_clicks"),
    Input("btn-back-from-batch", "n_clicks"),
    State("current-view", "data"),
    prevent_initial_call=True,
)
def switch_view(chat_clicks, batch_clicks, back_chat, back_batch, current):
    """Switch between landing, chat, and batch views."""
    triggered = ctx.triggered_id
    
    hide = {"display": "none"}
    show = {"display": "block"}
    
    if triggered == "btn-mode-chat" and chat_clicks:
        # Create new session and show welcome message
        session_id = assistant.create_session()
        welcome_messages = [{
            "role": "assistant",
            "content": get_welcome_message(),
            "timestamp": datetime.now().isoformat(),
        }]
        chat_display = render_chat_history(welcome_messages)
        return hide, show, hide, "chat", welcome_messages, chat_display, session_id
    elif triggered == "btn-mode-batch" and batch_clicks:
        return hide, hide, show, "batch", no_update, no_update, no_update
    elif triggered in ["btn-back-from-chat", "btn-back-from-batch"]:
        # Back buttons also need validation
        if (triggered == "btn-back-from-chat" and back_chat) or \
           (triggered == "btn-back-from-batch" and back_batch):
            return show, hide, hide, "landing", no_update, no_update, no_update
    
    return no_update, no_update, no_update, no_update, no_update, no_update, no_update


@callback(
    Output("session-id", "data", allow_duplicate=True),
    Output("chat-messages", "data", allow_duplicate=True),
    Output("chat-history", "children", allow_duplicate=True),
    Input("btn-new-session", "n_clicks"),
    prevent_initial_call=True,
)
def new_session(n_clicks):
    """Create a new session with welcome message."""
    session_id = assistant.create_session()
    logger.info(f"New session created: {session_id}")
    welcome_messages = [{
        "role": "assistant",
        "content": get_welcome_message(),
        "timestamp": datetime.now().isoformat(),
    }]
    chat_display = render_chat_history(welcome_messages)
    return session_id, welcome_messages, chat_display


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


# ============================================================================
# Chat UX Enhancement Callbacks
# ============================================================================

# Clickable example badges - populate input when clicked
@callback(
    Output("user-input", "value", allow_duplicate=True),
    Input({"type": "example-badge", "index": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def handle_example_badge_click(n_clicks_list):
    """Populate input with example text when badge is clicked."""
    if not any(n_clicks_list):
        return no_update
    
    # Example texts matching the badges
    examples = [
        "Stainless steel kitchen knife with wooden handle, blade length 20cm",
        "100% cotton t-shirt manufactured in Vietnam, men's size L",
        "Lithium-ion battery pack 48V 10Ah for electric bicycle",
    ]
    
    # Find which badge was clicked
    triggered = ctx.triggered_id
    if triggered and isinstance(triggered, dict):
        index = triggered.get("index", 0)
        return examples[index]
    
    return no_update


# New conversation button - clear chat history
@callback(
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
    
    # Welcome message for new conversation
    welcome_html = render_chat_history([{
        "role": "assistant", 
        "content": get_welcome_message()
    }])
    
    # Reset results to initial state with clickable examples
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
        [{"role": "assistant", "content": get_welcome_message()}],  # Reset messages
        welcome_html,
        initial_classification,
        initial_ecj,
        initial_bti,
        initial_origin,
        None,  # Clear image data
        "",    # Clear image preview
        datetime.now().timestamp(),  # Trigger tab reset
    )


# Auto-scroll chat to bottom when new messages arrive
app.clientside_callback(
    """
    function(children) {
        // Find chat history container and scroll to bottom
        var chatHistory = document.getElementById('chat-history');
        if (chatHistory) {
            setTimeout(function() {
                chatHistory.scrollTop = chatHistory.scrollHeight;
            }, 100);
        }
        return window.dash_clientside.no_update;
    }
    """,
    Output("chat-scroll-anchor", "data"),
    Input("chat-history", "children"),
)


# Show spinner immediately when reclassify button is clicked
app.clientside_callback(
    """
    function(n_clicks) {
        if (n_clicks) {
            return {'display': 'inline-block', 'marginRight': '8px'};
        }
        return window.dash_clientside.no_update;
    }
    """,
    Output("reclassify-spinner", "style"),
    Input("btn-reclassify-submit", "n_clicks"),
    prevent_initial_call=True,
)


# Nav tabs switching callback - handles clicking on nav links
@callback(
    Output("nav-classification", "active"),
    Output("nav-origin", "active"),
    Output("nav-ecj", "active"),
    Output("nav-bti", "active"),
    Output("tab-pane-classification", "style"),
    Output("tab-pane-origin", "style"),
    Output("tab-pane-ecj", "style"),
    Output("tab-pane-bti", "style"),
    Output("active-results-tab", "data"),
    Input("nav-classification", "n_clicks"),
    Input("nav-origin", "n_clicks"),
    Input("nav-ecj", "n_clicks"),
    Input("nav-bti", "n_clicks"),
    Input("results-tab-trigger", "data"),
    State("active-results-tab", "data"),
    prevent_initial_call=True,
)
def switch_results_tab(class_clicks, origin_clicks, ecj_clicks, bti_clicks, trigger_data, current_tab):
    """Switch between results tabs based on which nav link was clicked or triggered."""
    triggered = ctx.triggered_id
    
    show = {"display": "block"}
    hide = {"display": "none"}
    
    # Reset to classification on trigger (new search or new session)
    if triggered == "results-tab-trigger":
        return True, False, False, False, show, hide, hide, hide, "classification"
    
    if triggered == "nav-classification":
        return True, False, False, False, show, hide, hide, hide, "classification"
    elif triggered == "nav-origin":
        return False, True, False, False, hide, show, hide, hide, "origin"
    elif triggered == "nav-ecj":
        return False, False, True, False, hide, hide, show, hide, "ecj"
    elif triggered == "nav-bti":
        return False, False, False, True, hide, hide, hide, show, "bti"
    
    # Default to classification
    return True, False, False, False, show, hide, hide, hide, "classification"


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


# Show skeleton loading in results panel when processing starts
@callback(
    Output("classification-result", "children", allow_duplicate=True),
    Output("ecj-result", "children", allow_duplicate=True),
    Output("bti-result", "children", allow_duplicate=True),
    Output("origin-result", "children", allow_duplicate=True),
    Input("pending-message", "data"),
    State("classification-result", "children"),
    prevent_initial_call=True,
)
def show_skeleton_loading(pending_message, current_classification):
    """Show skeleton loading in results panel when processing starts."""
    if not pending_message:
        return no_update, no_update, no_update, no_update
    
    # Only show skeleton if there's no classification yet (avoid replacing real results)
    # Check if current content looks like initial state
    skeleton = render_skeleton_results()
    return skeleton, skeleton, skeleton, skeleton


# Step 2: Process the message and update everything
@callback(
    Output("chat-history", "children"),
    Output("chat-messages", "data"),
    Output("session-stage", "children"),
    Output("classification-result", "children"),
    Output("ecj-result", "children"),
    Output("bti-result", "children"),
    Output("origin-result", "children"),
    Output("session-id", "data"),
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Output("pending-message", "data", allow_duplicate=True),
    Output("results-tab-trigger", "data", allow_duplicate=True),
    Input("pending-message", "data"),
    State("session-id", "data"),
    State("uploaded-image", "data"),
    State("chat-messages", "data"),
    prevent_initial_call=True,
)
def process_message(pending_message, session_id, image_data, messages):
    """Process user message and get assistant response."""
    if not pending_message:
        return (no_update,) * 12
    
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
            "content": f"{t('chat.error_occured')} {str(e)}",
            "timestamp": datetime.now().isoformat(),
        })
        return (
            render_chat_history(messages),
            messages,
            "Error",
            no_update, no_update, no_update, no_update,
            session_id,
            "", None, "",
            no_update, # Don't switch tabs on error
        )
    
    # Add assistant response to history
    # Add assistant response to history
    if response.message:
        messages.append({
            "role": "assistant",
            "content": response.message,
            "timestamp": datetime.now().isoformat(),
        })
    
    # Add input prompt as a separate bubble if present
    if response.input_prompt and response.input_prompt.strip() not in response.message:
        messages.append({
            "role": "assistant",
            "content": response.input_prompt,
            "timestamp": datetime.now().isoformat(),
        })
    
    # Build results displays
    classification_result = no_update
    ecj_result = html.P(t("chat.searching_ecj"), className="text-muted")
    origin_result = html.P(t("chat.origin_pending"), className="text-muted")
    bti_result = html.P(t("chat.searching_bti"), className="text-muted")
    
    if response.classification:
        c = response.classification
        confidence_level = c.confidence.value.lower()
        confidence_icons = {"high": "✓", "medium": "!", "low": "✗"}
        
        classification_result = html.Div([
            # Hero TARIC code
            html.Div(c.taric_code_formatted, className="result-hero-code mb-3"),
            
            # Description
            html.P(c.description, className="text-muted mb-3", style={"fontSize": "1rem"}),
            
            # Confidence hero badge
            html.Div([
                html.Span([
                    html.Span(confidence_icons.get(confidence_level, "•"), className="me-1"),
                    f"{confidence_level.upper()} CONFIDENCE"
                ], className=f"confidence-hero {confidence_level}")
            ], className="mb-4"),
            
            # Reasoning card
            html.Div([
                html.H6([html.I(className="bi bi-lightbulb me-2"), t("results.classification_reasoning")]),
                dcc.Markdown(c.reasoning or "", className="mb-0"),
            ], className="reasoning-card"),
        ])
    
    if response.ecj_rulings:
        ecj_items = []
        for ruling in response.ecj_rulings[:5]:
            # Build ruling card content
            # Build ruling card content
            card_content = [
                # Case number with link
                html.Div([
                    c for c in [
                        html.Span(ruling.case_number or "Unknown Case", className="ecj-case-number"),
                        html.A(" ↗", href=ruling.url, target="_blank", className="text-decoration-none") if ruling.url else None,
                    ] if c is not None
                ], className="mb-2"),
            ]
            
            if ruling.title:
                card_content.append(html.Div(ruling.title, className="fw-medium mb-2", style={"fontSize": "0.95rem"}))
            
            if ruling.summary:
                card_content.append(html.Div(
                    dcc.Markdown(ruling.summary or "", className="mb-2 text-muted", style={"fontSize": "0.9rem"}),
                ))
            
            if ruling.relevance:
                card_content.append(html.Div([
                    html.Span("Relevance: ", className="text-uppercase small fw-bold", style={"color": "#586069", "fontSize": "0.75rem"}),
                    html.Span(ruling.relevance, className="small", style={"color": "#24292e"}),
                ], className="mt-2 pt-2", style={"borderTop": "1px solid #e1e4e8"}))
            
            ecj_items.append(html.Div(card_content, className="ecj-ruling-card"))
        
        ecj_result = html.Div([
            html.Div([
                html.I(className="bi bi-journal-bookmark me-2"),
                f"{len(response.ecj_rulings)} {t('results.relevant_rulings')}"
            ], className="text-muted small mb-3"),
            html.Div(ecj_items)
        ]) if ecj_items else html.P(t("results.no_rulings"), className="text-muted")
    elif response.ecj_rulings == []:
        ecj_result = html.Div([
            html.I(className="bi bi-info-circle me-2 text-muted"),
            html.Span(t("results.no_ecj_found"), className="text-muted")
        ])
    
    # Build BTI results display (bti_result already initialized above)
    bti_decisions = response.classification.bti_references if response.classification else []
    
    if bti_decisions:
        bti_items = []
        for bti in bti_decisions[:10]:  # Show up to 10 BTI decisions
            card_content = [
                # BTI reference and country
                html.Div([
                    html.Span(bti.bti_reference, className="fw-bold text-primary"),
                    html.Span(f" ({bti.issuing_country})", className="text-muted small ms-1"),
                ], className="mb-2"),
                
                # Nomenclature code
                html.Div([
                    html.Span("Code: ", className="text-uppercase small fw-bold", style={"color": "#586069", "fontSize": "0.75rem"}),
                    html.Code(bti.nomenclature_code, className="small"),
                ], className="mb-2"),
                
                # Description of goods
                html.Div([
                    html.Span("Goods: ", className="text-uppercase small fw-bold", style={"color": "#586069", "fontSize": "0.75rem"}),
                    html.Span(_smart_truncate(bti.description_of_goods, 200), 
                             className="small", style={"color": "#24292e"}),
                ], className="mb-2"),
                
                # Classification justification (if available)
                html.Div([
                    html.Span("Justification: ", className="text-uppercase small fw-bold", style={"color": "#586069", "fontSize": "0.75rem"}),
                    html.Span(_smart_truncate(bti.classification_justification, 300),
                             className="small text-muted"),
                ], className="mt-2 pt-2", style={"borderTop": "1px solid #e1e4e8"}) if bti.classification_justification else None,
            ]
            bti_items.append(html.Div([c for c in card_content if c is not None], className="bti-decision-card mb-3 p-3", 
                                      style={"backgroundColor": "#f8f9fa", "borderRadius": "8px", "border": "1px solid #e9ecef"}))
        
        bti_result = html.Div([
            html.Div([
                html.I(className="bi bi-file-earmark-text me-2"),
                f"{len(bti_decisions)} {t('results.bti_decisions')}"
            ], className="text-muted small mb-3"),
            html.Div(bti_items)
        ])
    elif response.classification:
        bti_result = html.Div([
            html.I(className="bi bi-info-circle me-2 text-muted"),
            html.Span(t("results.no_bti_found"), className="text-muted")
        ])
    
    if response.origin:
        o = response.origin
        qualifies = o.qualifies_preferential
        status_config = {
            True: {"icon": "✓", "text": "QUALIFIES", "class": "high", "color": "#0f5132"},
            False: {"icon": "✗", "text": "DOES NOT QUALIFY", "class": "low", "color": "#842029"},
            None: {"icon": "?", "text": "UNKNOWN", "class": "medium", "color": "#664d03"},
        }
        status = status_config.get(qualifies, status_config[None])
        
        origin_result = html.Div([
            # Hero agreement header
            html.Div([
                html.Div([
                    html.I(className="bi bi-globe2 me-2", style={"fontSize": "1.5rem"}),
                    html.Span(o.agreement, style={"fontSize": "1.25rem", "fontWeight": "600"})
                ], className="d-flex align-items-center mb-2"),
                
                # Qualification status
                html.Span([
                    html.Span(status["icon"], className="me-1"),
                    status["text"]
                ], className=f"confidence-hero {status['class']}")
            ], className="mb-4"),
            
            # Explanation card
            html.Div([
                html.H6([html.I(className="bi bi-file-text me-2"), t("results.explanation")]),
                dcc.Markdown(o.explanation or "", className="mb-0"),
            ], className="reasoning-card mb-3"),
            
            # Applicable rules (if any)
            html.Div([
                html.H6([html.I(className="bi bi-list-check me-2"), t("results.applicable_rules")], className="mb-3"),
                html.Div([
                    html.Div([
                        html.I(className="bi bi-chevron-right text-primary me-2"),
                        dcc.Markdown(rule.rule_text or "", className="mb-0 d-inline"),
                    ], className="mb-2 ps-2", style={"borderLeft": "3px solid #0d6efd"})
                    for rule in o.applicable_rules
                ])
            ], className="mb-3") if o.applicable_rules else None,
            
            # Conditions to meet (if any)
            html.Div([
                html.H6([html.I(className="bi bi-clipboard-check me-2"), t("results.conditions_meet")], className="mb-3"),
                html.Div([
                    html.Div([
                        html.I(className="bi bi-square text-muted me-2", style={"fontSize": "0.6rem"}),
                        html.Span(cond, style={"fontSize": "0.9rem"}),
                    ], className="mb-2")
                    for cond in o.conditions
                ])
            ]) if o.conditions else None,
        ])
    
    # Stage badge
    stage_badge = response.stage.value.replace("_", " ").title()
    
    return (
        render_chat_history(messages),
        messages,
        stage_badge,
        classification_result,
        ecj_result,
        bti_result,
        origin_result,
        session_id,
        "",  # Clear image data
        None,  # Clear image preview
        "",  # Clear pending message
        datetime.now().timestamp(), # Trigger tab switch to classification
    )


# ============================================================================
# Run server
# ============================================================================


# ============================================================================
# Batch Processing Callbacks
# ============================================================================

@callback(
    Output("queued-files-store", "data"),
    Output("file-queue-container", "style"),
    Output("file-queue-list", "children"),
    Output("file-queue-count", "children"),
    Output("context-section", "style"),
    Output("submit-section", "style"),
    Output("batch-submit-btn", "disabled"),
    Input("batch-upload", "contents"),
    Input({"type": "remove-file-btn", "index": ALL}, "n_clicks"),
    Input({"type": "set-primary-btn", "index": ALL}, "n_clicks"),
    State("batch-upload", "filename"),
    State("queued-files-store", "data"),
    prevent_initial_call=True,
)
def handle_file_queue(contents, remove_clicks, primary_clicks, filenames, current_queue):
    """Handle multi-file upload queue with add/remove and primary selection."""
    from dash import ctx
    from customs_assistant.app.components.upload_zone import create_file_queue_item
    
    triggered_id = ctx.triggered_id
    current_queue = current_queue or []
    
    # Handle remove button clicks
    if isinstance(triggered_id, dict) and triggered_id.get("type") == "remove-file-btn":
        idx = triggered_id["index"]
        removed_was_primary = any(f["index"] == idx and f.get("is_primary") for f in current_queue)
        current_queue = [f for f in current_queue if f["index"] != idx]
        # If removed file was primary, make first remaining file primary
        if removed_was_primary and current_queue:
            current_queue[0]["is_primary"] = True
    
    # Handle set-primary button clicks
    elif isinstance(triggered_id, dict) and triggered_id.get("type") == "set-primary-btn":
        idx = triggered_id["index"]
        for f in current_queue:
            f["is_primary"] = (f["index"] == idx)
    
    # Handle new file uploads
    elif contents:
        # Normalize to lists
        if not isinstance(contents, list):
            contents = [contents]
            filenames = [filenames]
        
        # Add new files to queue
        max_idx = max([f["index"] for f in current_queue], default=-1)
        has_primary = any(f.get("is_primary") for f in current_queue)
        
        for i, (content, fname) in enumerate(zip(contents, filenames)):
            ext = fname.split('.')[-1].lower()
            is_image = ext in ['png', 'jpg', 'jpeg', 'gif', 'webp']
            # First file becomes primary if no primary exists
            is_primary = (not has_primary and i == 0 and len(current_queue) == 0)
            current_queue.append({
                "index": max_idx + 1 + i,
                "filename": fname,
                "content": content,
                "preview": content if is_image else None,
                "is_primary": is_primary
            })
            if is_primary:
                has_primary = True
    
    # Ensure at least one file is primary
    if current_queue and not any(f.get("is_primary") for f in current_queue):
        current_queue[0]["is_primary"] = True
    
    # Build queue UI
    queue_items = [
        create_file_queue_item(f["filename"], f["index"], f.get("is_primary", False), f.get("preview"))
        for f in current_queue
    ]
    
    # Count text with document breakdown
    primary_count = sum(1 for f in current_queue if f.get("is_primary"))
    supporting_count = len(current_queue) - primary_count
    if supporting_count > 0:
        count_text = f"1 invoice + {supporting_count} supporting doc(s)"
    else:
        count_text = f"{len(current_queue)} file(s) ready"
    
    has_files = len(current_queue) > 0
    visible = {"display": "block"} if has_files else {"display": "none"}
    
    return (
        current_queue,
        visible,  # file-queue-container
        queue_items,
        count_text,
        visible,  # context-section
        visible,  # submit-section
        not has_files  # submit disabled if no files
    )


@callback(
    Output("context-char-count", "children"),
    Input("batch-context-input", "value"),
    prevent_initial_call=True,
)
def update_char_count(value):
    """Update character count for context input."""
    count = len(value or "")
    return f"{count} / 2000 characters"


def _extract_text_from_supporting_doc(content: str, filename: str) -> str:
    """Extract text content from supporting document for context."""
    try:
        # Decode base64 content
        if ',' in content:
            content_type, content_string = content.split(',')
            decoded = base64.b64decode(content_string)
        else:
            decoded = base64.b64decode(content)
        
        ext = filename.split('.')[-1].lower()
        
        # For text-based files, decode directly
        if ext in ['csv', 'txt']:
            return f"\n--- {filename} ---\n{decoded.decode('utf-8', errors='ignore')[:3000]}"
        
        # For PDFs, extract text if pypdf available
        if ext == 'pdf':
            try:
                import pypdf
                import io
                reader = pypdf.PdfReader(io.BytesIO(decoded))
                text = ""
                for page in reader.pages[:5]:  # First 5 pages max
                    text += page.extract_text() or ""
                if text.strip():
                    return f"\n--- {filename} ---\n{text[:3000]}"
            except:
                pass
        
        # For images, note they'll need OCR (handled by processor)
        if ext in ['png', 'jpg', 'jpeg', 'gif', 'webp']:
            return f"\n--- {filename} ---\n[Image document - will be processed via OCR]"
        
        # For Excel, try to read first sheet
        if ext in ['xlsx', 'xls']:
            try:
                import pandas as pd
                import io
                df = pd.read_excel(io.BytesIO(decoded), nrows=50)
                return f"\n--- {filename} ---\n{df.to_string()[:3000]}"
            except:
                pass
        
        return f"\n--- {filename} ---\n[Unable to extract text]"
    except Exception as e:
        logger.warning(f"Failed to extract text from {filename}: {e}")
        return f"\n--- {filename} ---\n[Extraction failed]"


@callback(
    Output("batch-job-id", "data"),
    Output("batch-poll-interval", "disabled"),
    Output("upload-progress-container", "style"),
    Output("batch-status-text", "children"),
    Output("batch-progress", "value"),
    Output("batch-progress", "label"),
    Output("upload-filename", "children"),
    Output("file-queue-container", "style", allow_duplicate=True),
    Output("context-section", "style", allow_duplicate=True),
    Output("submit-section", "style", allow_duplicate=True),
    Input("batch-submit-btn", "n_clicks"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_batch_submit(n_clicks, queued_files, context_text):
    """
    Handle batch processing with primary invoice and supporting documents.
    
    For PDF/images: This callback is skipped (returns no_update).
                    The OCR verification flow handles them instead.
    For Excel/CSV: Process directly without OCR verification.
    """
    if not n_clicks or not queued_files:
        return (no_update,) * 10
    
    # Find primary file (invoice to process)
    primary_file = next((f for f in queued_files if f.get("is_primary")), queued_files[0])
    supporting_files = [f for f in queued_files if f["index"] != primary_file["index"]]
    
    filename = primary_file["filename"]
    contents = primary_file["content"]
    
    # Determine type
    ext = filename.split('.')[-1].lower() if '.' in filename else "txt"
    
    # Check if this is a file that needs OCR verification
    # PDF and images go through OCR verification flow (handled by handle_ocr_verification_flow)
    needs_ocr = ext in ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
    
    if needs_ocr:
        # Let the OCR verification callback handle this
        return (no_update,) * 10
    
    # Excel/CSV files - process directly without OCR
    logger.info(f"Batch submit (direct): primary={filename}, supporting={len(supporting_files)} doc(s)")
    
    # Decode primary content
    content_type, content_string = contents.split(',')
    decoded = base64.b64decode(content_string)
    
    file_type = "xlsx" if ext in ["xls", "xlsx"] else ext
    
    # Build combined context from user input + supporting docs
    combined_context_parts = []
    
    if context_text:
        combined_context_parts.append(f"=== User Notes ===\n{context_text}")
    
    if supporting_files:
        combined_context_parts.append("\n=== Supporting Documents ===")
        for sf in supporting_files:
            extracted = _extract_text_from_supporting_doc(sf["content"], sf["filename"])
            combined_context_parts.append(extracted)
    
    combined_context = "\n".join(combined_context_parts) if combined_context_parts else None
    
    invoice = UploadedInvoice(
        filename=filename,
        file_type=file_type,
        raw_content=decoded,
        additional_context=combined_context
    )
    
    job_id = batch_processor.submit_job(invoice)
    
    # Status message
    status_msg = f"Processing: {filename}"
    if supporting_files:
        status_msg += f" (with {len(supporting_files)} supporting doc(s))"
    
    return (
        job_id,
        False,  # Enable interval
        {"display": "block"},  # Show progress
        t("results.starting"),
        0, "0%",
        status_msg,
        {"display": "none"},  # Hide queue
        {"display": "none"},  # Hide context
        {"display": "none"},  # Hide submit
    )


@callback(
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("review-section", "style"),
    Output("batch-review-table", "rowData"),
    Output("progress-spinner", "style", allow_duplicate=True),
    Output("batch-progress", "striped", allow_duplicate=True),
    Output("batch-progress", "animated", allow_duplicate=True),
    Output("batch-progress", "color", allow_duplicate=True),
    Input("batch-poll-interval", "n_intervals"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def poll_batch_status(n, job_id, current_rows):
    """Poll for batch job status with progressive row loading."""
    if not job_id:
        return (no_update,) * 10
        
    job = batch_processor.get_job(job_id)
    if not job:
        return (no_update,) * 10
    
    current_rows = current_rows or []
    
    # Calculate progress
    if job.total_items > 0:
        progress = (job.processed_items / job.total_items) * 100
    else:
        progress = 5 if job.status == "processing" else 0
        
    label = f"{int(progress)}%"
    
    # Build items data - show completed items progressively
    items_data = []
    for item in job.items:
        d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
        if d.get("classification_confidence"):
            d["classification_confidence"] = d["classification_confidence"].value if hasattr(d["classification_confidence"], "value") else d["classification_confidence"]
        if d.get("origin_confidence"):
            d["origin_confidence"] = d["origin_confidence"].value if hasattr(d["origin_confidence"], "value") else d["origin_confidence"]
        items_data.append(d)
    
    # Show table as soon as we have any items
    show_table = len(items_data) > 0
    table_style = {"display": "block"} if show_table else no_update
    
    # Update status text
    if job.status == "processing":
        completed = len([i for i in job.items if i.status.value != "pending"])
        status_text = f"{t('results.processing_line')} {completed + 1} of {job.total_items}..."
    elif job.status == "complete":
        status_text = t("results.processing_complete")
    else:
        status_text = t("results.processing")
    
    if job.status == "complete":
        return (
            100, "✓ Complete", 
            status_text, 
            True,  # Disable interval
            table_style,
            items_data,
            {"display": "none"},  # Hide spinner
            False,  # Disable striped
            False,  # Disable animated
            "success",  # Green progress bar
        )
        
    if job.status == "error":
        return (
            100, "Error", 
            f"❌ {t('results.error')} {job.error}", 
            True, 
            table_style,
            items_data,  # Show any completed items even on error
            {"display": "none"},  # Hide spinner
            False,  # Disable striped
            False,  # Disable animated
            "danger",  # Red progress bar
        )
    
    # Still processing - return progressive data with visible spinner and animation
    return progress, label, status_text, False, table_style, items_data, no_update, no_update, no_update, no_update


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


@callback(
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
    Input("batch-review-table", "rowData"),  # Also trigger on data updates
    prevent_initial_call=True,
)
def show_row_details(selected_rows, row_data):
    """Show details in side panel when row selected or data updates."""
    if not selected_rows:
        return (False,) + (no_update,) * 17
    
    # When rowData updates, find the matching row by line_number
    row = selected_rows[0]
    line_number = row.get("line_number")
    
    # Try to get fresh data from rowData if available
    if row_data and line_number is not None:
        for r in row_data:
            if r.get("line_number") == line_number:
                row = r  # Use the updated row data
                break

    
    # Confidence badge
    conf_str = str(row.get("classification_confidence", ""))
    confidence_badge = _get_confidence_badge(conf_str)
    
    # Status badge for header
    status_badge = None
    if conf_str == "low":
        status_badge = dbc.Badge("LOW CONFIDENCE", color="danger", className="ms-2")
    elif row.get("user_edited"):
        status_badge = dbc.Badge("✓ Edited", color="info", className="ms-2")
    
    # Format legal notes with icons
    legal_notes = row.get("legal_notes", [])
    if legal_notes:
        legal_notes_display = html.Div([
            html.Div([
                html.I(className="bi bi-bookmark-check me-2"),
                html.Span(note)
            ], className="mb-1 small") for note in legal_notes
        ])
    else:
        legal_notes_display = html.Span("No specific legal notes cited.", className="text-muted small")
    
    # Format required documents with checkboxes style
    docs = row.get("required_documents", [])
    if docs:
        docs_display = html.Div([
            html.Div([
                html.I(className="bi bi-file-earmark-text me-2"),
                html.Span(doc)
            ], className="mb-1 small") for doc in docs
        ])
    else:
        docs_display = html.Span("No documents specified.", className="text-muted small")
    
    inv_val = float(row.get("invoice_value") or 0)
    curr = row.get("currency", "EUR")
    rate = float(row.get("duty_rate") or 0)
    duty = float(row.get("duty_amount") or 0)
    total = float(row.get("customs_value") or inv_val) + duty
    
    # Preference indicator
    pref_eligible = row.get("preference_eligible", False)
    pref_agreement = row.get("preference_agreement", "")
    origin_rule_display = html.Div([
        html.Span(f"Origin: {row.get('origin_country', 'N/A')}"),
        html.Br(),
        html.Span([
            dbc.Badge("✓ Preferential", color="success") if pref_eligible else dbc.Badge("MFN Rate", color="secondary"),
            html.Small(f" ({pref_agreement})" if pref_agreement else "", className="text-muted ms-1")
        ])
    ])
    
    # Format errors/warnings
    error_msg = row.get("error_message")
    clarification = row.get("clarification_needed")
    errors_display = html.Div([
        html.Div([
            dbc.Badge("Error", color="danger", className="me-2"),
            html.Span(error_msg)
        ]) if error_msg else None,
        html.Div([
            dbc.Badge("Needs Clarification", color="warning", className="me-2"),
            html.Span(clarification, className="small")
        ], className="mt-2") if clarification else None,
    ]) if (error_msg or clarification) else html.Span("None", className="text-muted")
    
    # Clarification alert visibility
    clarification_style = {"display": "block"} if clarification else {"display": "none"}
    clarification_text = clarification or ""
    
    return (
        True, 
        f"Item #{row.get('line_number')}: {(row.get('description') or '')[:50]}...",
        f"TARIC: {row.get('taric_code')} — {row.get('taric_description', '')}",
        confidence_badge,
        row.get("classification_reasoning", "No reasoning available."),
        legal_notes_display,
        origin_rule_display,
        docs_display,
        row.get("origin_reasoning") or "No origin analysis available.",
        f"{inv_val:,.2f} {curr}",
        f"{rate:.2f}%" + (" (0% preferential)" if pref_eligible else ""),
        f"{duty:,.2f} {curr}",
        f"{total:,.2f} {curr}",
        errors_display,
        clarification_style,
        clarification_text,
        row,  # Store selected item data
        status_badge
    )

# Note: CSV export now goes through validation modal - see show_export_validation and handle_export_decision callbacks


@callback(
    Output("download-xml", "data"),
    Input("btn-export-xml", "n_clicks"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def export_results_xml(n_clicks, job_id):
    """Export results to XML."""
    if not job_id:
        return no_update
        
    job = batch_processor.get_job(job_id)
    if not job:
        return no_update
    
    # Build simple XML
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<CustomsDeclaration>']
    for item in job.items:
        lines.append('  <Item>')
        lines.append(f'    <LineNumber>{item.line_number}</LineNumber>')
        lines.append(f'    <Description>{item.description or ""}</Description>')
        lines.append(f'    <TaricCode>{item.taric_code or ""}</TaricCode>')
        lines.append(f'    <Confidence>{item.classification_confidence.value if item.classification_confidence else ""}</Confidence>')
        lines.append(f'    <Origin>{item.origin_country or ""}</Origin>')
        lines.append(f'    <CustomsValue>{item.customs_value or ""}</CustomsValue>')
        lines.append(f'    <DutyRate>{item.duty_rate or ""}</DutyRate>')
        lines.append('  </Item>')
    lines.append('</CustomsDeclaration>')
    
    xml_string = '\n'.join(lines)
    return dcc.send_string(xml_string, f"batch_export_{job_id}.xml")


@callback(
    Input("batch-review-table", "cellValueChanged"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def update_backend_on_edit(cell_change, job_id):
    """Sync table edits back to the batch processor."""
    if not cell_change or not job_id:
        return
        
    for change in cell_change:
        data = change.get("data")
        if data:
            line_number = data.get("line_number")
            field = change.get("colId")
            value = change.get("newValue")
            batch_processor.update_item(job_id, line_number, {field: value})
            logger.info(f"Updated Item {line_number}: {field} = {value}")


@callback(
    Output("download-audit", "data"),
    Input("export-audit-btn", "n_clicks"),
    State("session-id", "data"),
    prevent_initial_call=True
)
def export_audit_trail_callback(n_clicks, session_id):
    """Export audit trail for current session."""
    if not session_id:
        return no_update
        
    session = assistant.get_session(session_id)
    if not session or not session.classification:
        return no_update
        
    # Construct LegalContext from session data
    legal_context = LegalContext(
        bti_decisions=session.classification.bti_references,
        ecj_rulings=session.ecj_rulings,
        gir_rules_applied=session.classification.legal_notes_used,
        # cn_explanatory_notes not currently in session, leave empty or add later
        audit_summary=f"Audit trail generated for session {session_id}"
    )
    
    # Export as JSON by default (could add option for Markdown)
    json_output = AuditTrailExporter.to_json(session.classification, legal_context)
    
    return dict(
        content=json_output,
        filename=f"audit_trail_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    )


# ============================================================================
# Detail Panel Action Callbacks
# ============================================================================

@callback(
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
    """Handle detail panel action buttons."""
    triggered = ctx.triggered_id
    
    if not selected_item or not job_id:
        return no_update, no_update, no_update
    
    line_number = selected_item.get("line_number")
    
    if triggered in ["btn-detail-mark-reviewed", "btn-detail-accept"]:
        # Mark item as user-reviewed
        batch_processor.update_item(job_id, line_number, {
            "user_edited": True,
            "clarification_needed": ""  # Clear clarification
        })
        
        # Update row data
        updated_rows = []
        for row in current_rows:
            if row.get("line_number") == line_number:
                row = dict(row)
                row["user_edited"] = True
                row["clarification_needed"] = ""
            updated_rows.append(row)
        
        logger.info(f"Marked item {line_number} as reviewed")
        
        return updated_rows, {"display": "none"}, dbc.Badge("✓ Reviewed", color="success", className="ms-2")
    
    return no_update, no_update, no_update


@callback(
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
    """Open reclassify modal from detail panel buttons."""
    if not selected_item:
        return no_update, no_update, no_update, no_update
    
    info_content = html.Div([
        html.Strong(f"Item #{selected_item.get('line_number')}: "),
        html.Span((selected_item.get('description') or 'Unknown')[:80] + "..."),
        html.Br(),
        html.Small(f"Current TARIC: {selected_item.get('taric_code', 'N/A')}", className="text-muted"),
    ])
    clarification = selected_item.get("clarification_needed", "Provide more detailed product specifications")
    
    return True, info_content, clarification, selected_item


# ============================================================================
# Batch UI Enhancement Callbacks: Filter, Summary, Clarification, Export Validation
# ============================================================================

@callback(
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
    """Update the confidence summary stats and filter button counts."""
    if not row_data:
        return (
            {"display": "none"}, {"display": "none"},
            "0", "0", "0", "0",
            "0", "0", "0", "0", "0",
            {"display": "none"},
            []
        )
    
    # Count by confidence
    high_count = sum(1 for r in row_data if r.get("classification_confidence") == "high")
    medium_count = sum(1 for r in row_data if r.get("classification_confidence") == "medium")
    low_count = sum(1 for r in row_data if r.get("classification_confidence") == "low")
    needs_edit_count = sum(1 for r in row_data if r.get("clarification_needed") and len(r.get("clarification_needed", "")) > 0)
    total = len(row_data)
    
    # Show review button if there are low confidence items
    review_btn_style = {"display": "inline-block"} if low_count > 0 else {"display": "none"}
    
    return (
        {"display": "block"}, {"display": "flex"},
        str(high_count), str(medium_count), str(low_count), str(needs_edit_count),
        str(total), str(high_count), str(medium_count), str(low_count), str(needs_edit_count),
        review_btn_style,
        row_data  # Store full data for filtering
    )


@callback(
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
def apply_confidence_filter(all_clicks, high_clicks, medium_clicks, low_clicks, edit_clicks, full_data):
    """Filter table rows by confidence level."""
    if not full_data:
        return no_update, True, False, False, False, False, "all"
    
    triggered = ctx.triggered_id
    
    # Determine active filter
    active_states = [False, False, False, False, False]
    filtered_data = full_data
    filter_name = "all"
    
    if triggered == "filter-all":
        active_states[0] = True
        filter_name = "all"
    elif triggered == "filter-high":
        active_states[1] = True
        filtered_data = [r for r in full_data if r.get("classification_confidence") == "high"]
        filter_name = "high"
    elif triggered == "filter-medium":
        active_states[2] = True
        filtered_data = [r for r in full_data if r.get("classification_confidence") == "medium"]
        filter_name = "medium"
    elif triggered == "filter-low":
        active_states[3] = True
        filtered_data = [r for r in full_data if r.get("classification_confidence") == "low"]
        filter_name = "low"
    elif triggered == "filter-needs-edit":
        active_states[4] = True
        filtered_data = [r for r in full_data if r.get("clarification_needed") and len(r.get("clarification_needed", "")) > 0]
        filter_name = "needs_edit"
    else:
        active_states[0] = True
    
    return filtered_data, *active_states, filter_name


@callback(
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
    """Handle the reclassify modal for low-confidence items."""
    triggered = ctx.triggered_id
    
    if triggered == "btn-review-low" and row_data:
        # Find first low-confidence item
        low_items = [r for r in row_data if r.get("classification_confidence") == "low"]
        if low_items:
            item = low_items[0]
            info_content = html.Div([
                html.Strong(f"Item #{item.get('line_number')}: "),
                html.Span(item.get('description', 'Unknown')[:80] + "..."),
                html.Br(),
                html.Small(f"Current TARIC: {item.get('taric_code', 'N/A')}", className="text-muted"),
            ])
            clarification = item.get("clarification_needed", "Provide more detailed product specifications")
            return True, info_content, clarification, item
        return False, no_update, no_update, no_update
    
    if triggered in ["btn-reclassify-skip", "btn-reclassify-accept"]:
        if triggered == "btn-reclassify-accept" and current_item and job_id:
            # Mark as user-reviewed (accepted as-is)
            batch_processor.update_item(job_id, current_item.get("line_number"), {"user_edited": True})
        return False, no_update, no_update, None
    
    return no_update, no_update, no_update, no_update


@callback(
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("reclassify-modal", "is_open", allow_duplicate=True),
    Output("reclassify-spinner", "style", allow_duplicate=True),
    Input("btn-reclassify-submit", "n_clicks"),
    State("reclassify-additional-context", "value"),
    State("reclassify-item-store", "data"),
    State("batch-job-id", "data"),
    State("batch-review-table", "rowData"),
    prevent_initial_call=True,
)
def handle_reclassify_submit(n_clicks, additional_context, current_item, job_id, current_row_data):
    """Handle reclassification with additional context - actually re-runs classification."""
    logger.info(f"handle_reclassify_submit called: n_clicks={n_clicks}, additional_context={additional_context[:50] if additional_context else 'NONE'}, current_item={current_item}, job_id={job_id}")
    if not n_clicks or not current_item or not job_id:
        logger.warning(f"Early return from reclassify_submit: n_clicks={n_clicks}, current_item={current_item is not None}, job_id={job_id}")
        return no_update, no_update, {"display": "none"}
    
    if not additional_context or not additional_context.strip():
        # No additional context provided, just close
        logger.warning("Early return from reclassify_submit: No additional context provided")
        return no_update, False, {"display": "none"}
    
    # Update description with additional context
    line_number = current_item.get("line_number")
    original_desc = current_item.get("description", "")
    enhanced_desc = f"{original_desc}\n\nAdditional context: {additional_context.strip()}"
    
    # Get the job and find the item to re-classify
    job = batch_processor.get_job(job_id)
    if not job:
        logger.error(f"Job {job_id} not found for reclassification")
        return no_update, False, {"display": "none"}
    
    # Find and update the item
    item_to_reclassify = None
    for item in job.items:
        if item.line_number == line_number:
            item.description = enhanced_desc
            item.clarification_needed = ""
            item.user_edited = True
            item_to_reclassify = item
            break
    
    if not item_to_reclassify:
        logger.error(f"Item {line_number} not found in job {job_id}")
        return no_update, False, {"display": "none"}
    
    # Actually re-run classification with the enhanced description
    import asyncio
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            # Create a new assistant instance for this loop/thread
            # to avoid sharing asyncio resources (like httpx client) from the global instance
            local_assistant = CustomsAssistant()
            loop.run_until_complete(batch_processor._process_single_item(item_to_reclassify, assistant=local_assistant))
            logger.info(f"Successfully reclassified item {line_number} - new code: {item_to_reclassify.taric_code}")
        finally:
            loop.close()
    except Exception as e:
        logger.error(f"Reclassification failed for item {line_number}: {e}")
        # Keep the enhanced description even if reclassification fails
        item_to_reclassify.clarification_needed = f"Reclassification failed: {str(e)}"
    
    # Update the row data in the table with the new classification results
    updated_rows = []
    for row in current_row_data:
        if row.get("line_number") == line_number:
            row = dict(row)
            row["description"] = item_to_reclassify.description
            row["taric_code"] = item_to_reclassify.taric_code
            row["hs_code"] = item_to_reclassify.taric_code[:6] if item_to_reclassify.taric_code else ""
            row["classification_confidence"] = item_to_reclassify.confidence.value if item_to_reclassify.confidence else "low"
            row["classification_reasoning"] = item_to_reclassify.reasoning or ""
            row["clarification_needed"] = item_to_reclassify.clarification_needed or ""
            row["origin_country"] = item_to_reclassify.origin_country or ""
            row["origin_confidence"] = item_to_reclassify.origin_confidence.value if item_to_reclassify.origin_confidence else ""
            row["preference_eligible"] = item_to_reclassify.preference_eligible
            row["user_edited"] = True
        updated_rows.append(row)
    
    logger.info(f"Reclassified item {line_number} with additional context")
    
    return updated_rows, False, {"display": "none"}


@callback(
    Output("export-validation-modal", "is_open"),
    Output("export-checklist-content", "children"),
    Output("download-csv", "data", allow_duplicate=True),
    Input("btn-export-csv", "n_clicks"),
    State("batch-review-table", "rowData"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def show_export_validation(n_clicks, row_data, job_id):
    """Show export validation modal before exporting, or export directly if no issues."""
    if not n_clicks or not row_data or not job_id:
        return False, no_update, no_update
    
    # Count items by confidence
    high_count = sum(1 for r in row_data if r.get("classification_confidence") == "high")
    medium_count = sum(1 for r in row_data if r.get("classification_confidence") == "medium")
    low_count = sum(1 for r in row_data if r.get("classification_confidence") == "low")
    
    # Count items with unknown/missing origin
    unknown_origin_count = sum(1 for r in row_data if r.get("origin_country") in [None, "", "UNKNOWN"])
    
    # If all items are high/medium confidence AND no unknown origins, export directly
    if low_count == 0 and unknown_origin_count == 0:
        job = batch_processor.get_job(job_id)
        if job:
            csv_string = generate_csv(job.items)
            return False, no_update, dcc.send_string(csv_string, f"batch_export_{job_id}.csv")
        return False, no_update, no_update
    
    # Build checklist content
    checklist_items = [
        html.Div([
            html.Span("✅ ", style={"color": "green"}),
            html.Span(f"{high_count + medium_count} items ready to export"),
        ], className="mb-2"),
    ]
    
    if low_count > 0:
        checklist_items.append(html.Div([
            html.Span("⚠️ ", style={"color": "orange"}),
            html.Span(f"{low_count} items have LOW confidence - will be flagged in export"),
        ], className="mb-2 text-warning"))
    
    if unknown_origin_count > 0:
        checklist_items.append(html.Div([
            html.Span("🚫 ", style={"color": "red"}),
            html.Span(f"{unknown_origin_count} items have UNKNOWN origin country - duty rates may be incorrect"),
        ], className="mb-2 text-danger"))
    
    checklist = html.Div(checklist_items)
    
    return True, checklist, no_update


@callback(
    Output("download-csv", "data", allow_duplicate=True),
    Output("export-validation-modal", "is_open", allow_duplicate=True),
    Input("btn-export-all-flagged", "n_clicks"),
    Input("btn-export-filtered", "n_clicks"),
    Input("btn-export-cancel", "n_clicks"),
    State("batch-job-id", "data"),
    State("export-confirm-reviewed", "value"),
    prevent_initial_call=True,
)
def handle_export_decision(export_all, export_filtered, cancel, job_id, confirmed):
    """Handle export decision from validation modal."""
    triggered = ctx.triggered_id
    
    if triggered == "btn-export-cancel":
        return no_update, False
    
    if not job_id:
        return no_update, False
    
    job = batch_processor.get_job(job_id)
    if not job:
        return no_update, False
    
    items_to_export = job.items
    
    if triggered == "btn-export-filtered":
        # Export only high and medium confidence items
        items_to_export = [
            item for item in job.items 
            if item.classification_confidence and item.classification_confidence.value in ["high", "medium"]
        ]
    
    csv_string = generate_csv(items_to_export)
    
    # Add a flag column for low confidence in the export
    if triggered == "btn-export-all-flagged":
        lines = csv_string.split('\n')
        if lines:
            # Add review_needed column to header
            lines[0] = lines[0].rstrip() + ",review_needed"
            for i, item in enumerate(job.items):
                if i + 1 < len(lines):
                    needs_review = "YES" if (item.classification_confidence and item.classification_confidence.value == "low") else "NO"
                    lines[i + 1] = lines[i + 1].rstrip() + f",{needs_review}"
            csv_string = '\n'.join(lines)
    
    return dcc.send_string(csv_string, f"batch_export_{job_id}.csv"), False


# Language switching callbacks
@callback(
    Output("lang-store", "data"),
    Input("lang-en", "n_clicks"),
    Input("lang-bg", "n_clicks"),
    prevent_initial_call=True,
)
def update_language(n_en, n_bg):
    """Update language store based on selection."""
    triggered = ctx.triggered_id
    if triggered == "lang-en":
        return "en"
    elif triggered == "lang-bg":
        return "bg"
    return no_update

@callback(
    Output("header-container", "children"),
    Output("landing-page", "children"),
    Output("chat-view", "children"),
    Output("batch-view", "children"),
    Input("lang-store", "data"),
    prevent_initial_call=True,
)
def update_ui_language(lang):
    """
    Update the entire UI when language changes.
    Note: In a larger app, this would be optimized to only update text components,
    but here we regenerate the views to ensure everything is translated.
    """
    # Force reload of components with new language
    # This relies on the fact that the create_* functions use t() which pulls from current scope/state
    # However, since t() uses a global or default, we might need to pass lang to t() or set a global.
    
    # Update global language (simulated context) or passed state
    from customs_assistant.app import i18n
    i18n.DEFAULT_LANG = lang or "bg"
    
    # Return children only to avoid nested IDs and display:none issues
    # The outer containers (landing-page, chat-view, batch-view) already exist in layout
    return create_header(), create_landing_page().children, create_chat_view().children, create_batch_view().children

# ============================================================================
# OCR Verification Callbacks
# ============================================================================

def _run_ocr_for_file(file_data: dict) -> dict:
    """
    Run OCR for a single file and return result dict.
    
    Args:
        file_data: Dict with filename, content keys
    
    Returns:
        Dict with filename, text, doc_data, file_type, issues, pages
    """
    import tempfile
    import os
    
    filename = file_data["filename"]
    contents = file_data["content"]
    
    # Decode content
    content_type, content_string = contents.split(',')
    decoded_bytes = base64.b64decode(content_string)
    
    # Determine file type
    ext = filename.split('.')[-1].lower() if '.' in filename else "unknown"
    
    result = {
        "filename": filename,
        "text": "",
        "doc_data": content_string,
        "file_type": ext,
        "issues": [],
        "pages": 0,
        "status": "success",
    }
    
    try:
        # Save to temp file for OCR processing
        with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
            tmp.write(decoded_bytes)
            tmp_path = tmp.name
        
        try:
            # Initialize ingestion and run OCR
            ingestion = DocumentIngestion()
            markdown_text, pages_processed = ingestion.ocr_document(tmp_path)
            
            # Validate the extracted text
            extracted_data = ingestion.extract_invoice_data(markdown_text)
            issues, _ = ingestion.validate_extraction(extracted_data, markdown_text)
            
            result["text"] = markdown_text
            result["pages"] = pages_processed
            result["issues"] = issues or []
            result["status"] = "warning" if issues else "success"
            
        finally:
            os.unlink(tmp_path)
            
    except Exception as e:
        logger.error(f"OCR failed for {filename}: {e}")
        result["text"] = f"[OCR FAILED]\n\nError: {str(e)}\n\nYou can manually enter the document text here."
        result["issues"] = [f"OCR_FAILED: {str(e)}"]
        result["status"] = "error"
    
    return result


@callback(
    Output("upload-section", "style"),
    Output("ocr-loading-container", "style"),
    Output("ocr-verification-panel", "style"),
    Output("ocr-all-results", "data"),
    Output("ocr-current-file-idx", "data"),
    Output("ocr-file-tabs", "children"),
    Output("ocr-file-tabs", "active_tab"),
    Output("ocr-file-counter", "children"),
    Output("ocr-verify-filename", "children"),
    Output("ocr-document-viewer", "children"),
    Output("ocr-text-editor", "value"),
    Output("ocr-raw-text", "data"),
    Output("ocr-document-data", "data"),
    Output("ocr-file-type", "data"),
    Output("ocr-char-count", "children"),
    Output("ocr-validation-warnings", "children"),
    Input("batch-submit-btn", "n_clicks"),
    Input("btn-ocr-back", "n_clicks"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_ocr_verification_flow(
    submit_clicks, back_clicks,
    queued_files, context_text
):
    """
    Handle the OCR verification workflow for multiple files:
    1. Submit -> Run OCR on ALL files in parallel -> Show tabbed verification panel
    2. Back -> Return to upload
    """
    triggered = ctx.triggered_id
    hide = {"display": "none"}
    show = {"display": "block"}
    
    # 16 outputs for no_update
    no_updates = (no_update,) * 16
    
    if triggered == "btn-ocr-back":
        # Go back to upload section
        return (
            show,  # upload-section
            hide,  # ocr-loading
            hide,  # ocr-verification-panel
            [],    # ocr-all-results
            0,     # ocr-current-file-idx
            [],    # ocr-file-tabs children
            "tab-0",  # active_tab
            "0/0",  # file counter
            "",    # filename
            no_update,  # document viewer
            "",    # text editor
            "",    # raw text
            None,  # doc data
            "",    # file type
            "",    # char count
            html.Div(),  # warnings
        )
    
    if triggered == "batch-submit-btn" and submit_clicks:
        if not queued_files:
            return no_updates
        
        # Filter files that need OCR (PDFs and images)
        ocr_extensions = ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
        files_needing_ocr = []
        
        for f in queued_files:
            ext = f["filename"].split('.')[-1].lower() if '.' in f["filename"] else ""
            if ext in ocr_extensions:
                files_needing_ocr.append(f)
        
        if not files_needing_ocr:
            # No files need OCR - skip to batch processing
            return no_updates
        
        # Run OCR on all files (in sequence for now - parallel would need async)
        # TODO: Could use concurrent.futures for true parallelism
        all_results = []
        for f in files_needing_ocr:
            result = _run_ocr_for_file(f)
            all_results.append(result)
        
        if not all_results:
            return no_updates
        
        # Create tabs for each file
        from customs_assistant.app.components.ocr_verification import create_file_tab
        tabs = []
        for i, result in enumerate(all_results):
            # Determine status icon based on issues
            status = result.get("status", "success")
            tab = dbc.Tab(
                label=result["filename"][:20] + ("..." if len(result["filename"]) > 20 else ""),
                tab_id=f"tab-{i}",
                label_style={"fontSize": "13px"},
            )
            tabs.append(tab)
        
        # Show first file
        first_result = all_results[0]
        
        # Create document preview for first file
        ext = first_result["file_type"]
        content_string = first_result["doc_data"]
        
        if ext == 'pdf':
            doc_preview = html.Iframe(
                src=f"data:application/pdf;base64,{content_string}",
                style={"width": "100%", "height": "100%", "border": "none"}
            )
        else:
            mime = "image/png" if ext == "png" else f"image/{ext}"
            doc_preview = html.Img(
                src=f"data:{mime};base64,{content_string}",
                style={"maxWidth": "100%", "maxHeight": "100%", "objectFit": "contain"}
            )
        
        # Create validation warnings
        warnings = create_validation_warning(first_result["issues"]) if first_result["issues"] else html.Div()
        
        char_count = f"{len(first_result['text']):,} characters • {first_result['pages']} page(s)"
        file_counter = f"1/{len(all_results)}"
        
        return (
            hide,  # Hide upload section
            hide,  # Hide loading
            show,  # Show verification panel
            all_results,  # Store all OCR results
            0,     # Current file index
            tabs,  # Tab components
            "tab-0",  # Active tab
            file_counter,  # File counter badge
            first_result["filename"],  # Filename
            doc_preview,  # Document viewer
            first_result["text"],  # Text editor value
            first_result["text"],  # Raw text store
            content_string,  # Document data
            ext,  # File type
            char_count,  # Character count
            warnings,  # Validation warnings
        )
    
    return no_updates


@callback(
    Output("ocr-current-file-idx", "data", allow_duplicate=True),
    Output("ocr-file-counter", "children", allow_duplicate=True),
    Output("ocr-verify-filename", "children", allow_duplicate=True),
    Output("ocr-document-viewer", "children", allow_duplicate=True),
    Output("ocr-text-editor", "value", allow_duplicate=True),
    Output("ocr-raw-text", "data", allow_duplicate=True),
    Output("ocr-document-data", "data", allow_duplicate=True),
    Output("ocr-file-type", "data", allow_duplicate=True),
    Output("ocr-char-count", "children", allow_duplicate=True),
    Output("ocr-validation-warnings", "children", allow_duplicate=True),
    Output("ocr-all-results", "data", allow_duplicate=True),
    Input("ocr-file-tabs", "active_tab"),
    State("ocr-all-results", "data"),
    State("ocr-text-editor", "value"),
    State("ocr-current-file-idx", "data"),
    prevent_initial_call=True,
)
def handle_tab_switch(active_tab, all_results, current_text, current_idx):
    """
    Handle switching between file tabs.
    Saves edits to current file before switching.
    """
    if not active_tab or not all_results:
        return (no_update,) * 11
    
    # Extract new index from tab id
    new_idx = int(active_tab.replace("tab-", ""))
    
    if new_idx >= len(all_results):
        return (no_update,) * 11
    
    # Save current edits before switching
    if current_idx is not None and current_idx < len(all_results) and current_text:
        all_results[current_idx]["text"] = current_text
    
    # Load new file
    result = all_results[new_idx]
    
    # Create document preview
    ext = result["file_type"]
    content_string = result["doc_data"]
    
    if ext == 'pdf':
        doc_preview = html.Iframe(
            src=f"data:application/pdf;base64,{content_string}",
            style={"width": "100%", "height": "100%", "border": "none"}
        )
    else:
        mime = "image/png" if ext == "png" else f"image/{ext}"
        doc_preview = html.Img(
            src=f"data:{mime};base64,{content_string}",
            style={"maxWidth": "100%", "maxHeight": "100%", "objectFit": "contain"}
        )
    
    warnings = create_validation_warning(result["issues"]) if result["issues"] else html.Div()
    char_count = f"{len(result['text']):,} characters • {result['pages']} page(s)"
    file_counter = f"{new_idx + 1}/{len(all_results)}"
    
    return (
        new_idx,  # current file idx
        file_counter,  # file counter
        result["filename"],  # filename
        doc_preview,  # document viewer
        result["text"],  # text editor
        result["text"],  # raw text
        content_string,  # doc data
        ext,  # file type
        char_count,  # char count
        warnings,  # warnings
        all_results,  # updated results with saved edits
    )


@callback(
    Output("batch-job-id", "data", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("upload-progress-container", "style", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("upload-filename", "children", allow_duplicate=True),
    Output("ocr-verification-panel", "style", allow_duplicate=True),
    Output("review-section", "style", allow_duplicate=True),
    Input("btn-ocr-confirm", "n_clicks"),
    State("ocr-text-editor", "value"),
    State("ocr-all-results", "data"),
    State("ocr-current-file-idx", "data"),
    State("queued-files-store", "data"),
    State("batch-context-input", "value"),
    prevent_initial_call=True,
)
def handle_ocr_confirm_and_process(
    confirm_clicks, current_text, all_results, current_idx,
    queued_files, context_text
):
    """
    Handle OCR confirmation - proceed with batch processing using ALL verified texts.
    """
    if not confirm_clicks or not all_results:
        return (no_update,) * 9
    
    hide = {"display": "none"}
    show = {"display": "block"}
    
    # Save current edits to all_results
    if current_idx is not None and current_idx < len(all_results) and current_text:
        all_results[current_idx]["text"] = current_text
    
    # Build combined context from ALL verified OCR results
    combined_context_parts = []
    
    combined_context_parts.append("=== Verified Document Texts ===")
    for i, result in enumerate(all_results):
        combined_context_parts.append(f"\n--- Document {i+1}: {result['filename']} ---")
        combined_context_parts.append(result["text"])
    
    if context_text:
        combined_context_parts.append(f"\n=== User Notes ===\n{context_text}")
    
    # Check for any non-OCR files (Excel/CSV) that weren't processed
    if queued_files:
        ocr_extensions = ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
        non_ocr_files = [
            f for f in queued_files
            if f["filename"].split('.')[-1].lower() not in ocr_extensions
        ]
        
        if non_ocr_files:
            combined_context_parts.append("\n=== Additional Data Files ===")
            for sf in non_ocr_files:
                extracted = _extract_text_from_supporting_doc(sf["content"], sf["filename"])
                combined_context_parts.append(extracted)
    
    combined_context = "\n".join(combined_context_parts)
    
    # Use first file as the primary document
    primary_result = all_results[0]
    decoded = base64.b64decode(primary_result["doc_data"]) if primary_result["doc_data"] else b""
    
    invoice = UploadedInvoice(
        filename=primary_result["filename"],
        file_type=primary_result["file_type"],
        raw_content=decoded,
        additional_context=combined_context,
        ocr_verified=True,
    )
    
    job_id = batch_processor.submit_job(invoice)
    
    file_count = len(all_results)
    status_msg = f"Processing {file_count} verified document(s)"
    
    return (
        job_id,
        False,  # Enable polling
        show,   # Show progress container
        status_msg,
        0,
        "0%",
        f"{file_count} documents",
        hide,   # Hide verification panel
        hide,   # Hide review section (will show when done)
    )


@callback(
    Output("ocr-char-count", "children", allow_duplicate=True),
    Input("ocr-text-editor", "value"),
    prevent_initial_call=True,
)
def update_ocr_char_count(text):
    """Update character count as user edits."""
    if not text:
        return "0 characters"
    return f"{len(text):,} characters"


@callback(
    Output("ocr-document-col", "style"),
    Output("ocr-text-col", "style"),
    Output("ocr-document-col", "md"),
    Output("ocr-text-col", "md"),
    Input("ocr-view-mode", "value"),
    prevent_initial_call=True,
)
def toggle_ocr_view_mode(mode):
    """Toggle between split view, document only, and text only."""
    show = {}
    hide = {"display": "none"}
    
    if mode == "split":
        return show, show, 6, 6
    elif mode == "document":
        return show, hide, 12, 0
    elif mode == "text":
        return hide, show, 0, 12
    
    return show, show, 6, 6



def main():
    """Run the Dash server."""
    app.run(debug=True, host="0.0.0.0", port=8050)


if __name__ == "__main__":
    main()

