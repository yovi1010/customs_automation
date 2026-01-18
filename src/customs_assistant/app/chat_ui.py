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
import dash_ag_grid as dag  # Ensure dag is available

from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.models import SessionStage
from customs_assistant.core.logging_config import setup_logging
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.models import UploadedInvoice
from customs_assistant.batch.export import generate_csv
from customs_assistant.export.audit_trail import AuditTrailExporter
from customs_assistant.core.models import LegalContext

# Import new components
from customs_assistant.app.components.upload_zone import create_upload_zone
from customs_assistant.app.components.review_table import create_review_table
from customs_assistant.app.components.detail_panel import create_detail_panel

# Initialize logging first
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"Dash UI starting - logs: {log_file}")

# Initialize assistant and batch processor
assistant = CustomsAssistant()
batch_processor = BatchProcessor()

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
        
        # Export Control
        html.Div([
            dbc.Button("📄 Export Audit Trail", id="export-audit-btn", color="secondary", className="mt-3 w-100"),
            dcc.Download(id="download-audit"),
        ]),
    ])

def create_batch_tab():
    """Create the content for the Batch Review tab."""
    return html.Div([
        dbc.Row([
            dbc.Col([
                html.H4("Batch Invoice Review", className="mb-3"),
                create_upload_zone(),
                
                # Review Table Section (Initially hidden until processed)
                html.Div(id="review-section", children=[
                    dbc.Row([
                        dbc.Col(html.H5("Review Items"), width=True),
                        dbc.Col(
                            dbc.Button("📥 Export CSV", id="btn-export-csv", color="success", size="sm"),
                            width="auto"
                        ),
                    ], className="align-items-center mb-2"),
                    
                    create_review_table(),
                    dcc.Download(id="download-csv"),
                ], style={"display": "none"}),
                
            ], width=12) # Full width, side panel is Offcanvas
        ]),
        
        create_detail_panel(),
    ], className="p-3")


# Main layout
app.layout = dbc.Container([
    # Stores
    dcc.Store(id="session-id", data=""),
    dcc.Store(id="uploaded-image", data=""),
    dcc.Store(id="chat-messages", data=[]),
    dcc.Store(id="pending-message", data=""),  # For immediate display
    
    create_header(),
    
    dbc.Tabs([
        dbc.Tab(
            dbc.Row([
                dbc.Col([create_chat_area()], md=7),
                dbc.Col([create_results_panel()], md=5),
            ], className="mt-3"),
            label="💬 Chat Assistant",
            tab_id="tab-chat"
        ),
        dbc.Tab(
            create_batch_tab(),
            label="📑 Batch Review",
            tab_id="tab-batch"
        ),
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


# ============================================================================
# Batch Processing Callbacks
# ============================================================================

@callback(
    Output("batch-job-id", "data"),
    Output("batch-poll-interval", "disabled"),
    Output("upload-progress-container", "style"),
    Output("batch-status-text", "children"),
    Output("batch-progress", "value"),
    Output("batch-progress", "label"),
    Input("batch-upload", "contents"),
    State("batch-upload", "filename"),
    prevent_initial_call=True,
)
def handle_batch_upload(contents, filename):
    """Handle batch file upload."""
    if not contents:
        return no_update
        
    logger.info(f"Batch upload started: {filename}")
    
    # helper to decode
    content_type, content_string = contents.split(',')
    decoded = base64.b64decode(content_string)
    
    # Determine type
    ext = filename.split('.')[-1].lower() if '.' in filename else "txt"
    file_type = "xlsx" if ext in ["xls", "xlsx"] else ext
    
    invoice = UploadedInvoice(
        filename=filename,
        file_type=file_type,
        raw_content=decoded
    )
    
    job_id = batch_processor.submit_job(invoice)
    
    return (
        job_id,
        False,  # Enable interval
        {"display": "block"}, # Show progress
        "Processing...",
        0, "0%"
    )


@callback(
    Output("batch-progress", "value", allow_duplicate=True),
    Output("batch-progress", "label", allow_duplicate=True),
    Output("batch-status-text", "children", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("review-section", "style"),
    Output("batch-review-table", "rowData"),
    Input("batch-poll-interval", "n_intervals"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def poll_batch_status(n, job_id):
    """Poll for batch job status."""
    if not job_id:
        return no_update
        
    job = batch_processor.get_job(job_id)
    if not job:
        return no_update
        
    # Calculate progress
    if job.total_items > 0:
        progress = (job.processed_items / job.total_items) * 100
    else:
        progress = 5 if job.status == "processing" else 0
        
    label = f"{int(progress)}%"
    status_text = f"Processing item {job.processed_items}/{job.total_items}..."
    
    if job.status == "complete":
        # Prepare table data
        items_data = []
        for item in job.items:
             d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
             if d.get("classification_confidence"):
                 d["classification_confidence"] = d["classification_confidence"].value if hasattr(d["classification_confidence"], "value") else d["classification_confidence"]
             items_data.append(d)
             
        return (
            100, "100%", 
            "Processing Complete!", 
            True, # Disable interval
            {"display": "block"}, # Show review section
            items_data
        )
        
    if job.status == "error":
        return (
            100, "Error", 
            f"Error: {job.error}", 
            True, 
            no_update, 
            no_update
        )
        
    return progress, label, status_text, False, no_update, no_update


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
    Input("batch-review-table", "selectedRows"),
    prevent_initial_call=True,
)
def show_row_details(selected_rows):
    """Show details in side panel when row selected."""
    if not selected_rows:
        return False, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update, no_update
        
    row = selected_rows[0]
    
    # Confidence badge
    conf_str = str(row.get("classification_confidence", ""))
    confidence_badge = _get_confidence_badge(conf_str)
    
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
        errors_display
    )

@callback(
    Output("download-csv", "data"),
    Input("btn-export-csv", "n_clicks"),
    State("batch-job-id", "data"),
    prevent_initial_call=True,
)
def export_results(n_clicks, job_id):
    """Export results to CSV."""
    if not job_id:
        return no_update
        
    job = batch_processor.get_job(job_id)
    if not job:
        return no_update
        
    csv_string = generate_csv(job.items)
    return dcc.send_string(csv_string, f"batch_export_{job_id}.csv")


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


def main():
    """Run the Dash server."""
    app.run(debug=True, host="0.0.0.0", port=8050)


if __name__ == "__main__":
    main()
