"""
Chat/Investigation workflow callbacks.
"""

import asyncio
import logging
import base64
from datetime import datetime

from dash import html, dcc, callback, Input, Output, State, no_update, ctx, ALL
import dash_bootstrap_components as dbc

from customs_assistant.core.session import CustomsAssistant
from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.shared.helpers import (
    render_chat_history,
    render_skeleton_results,
    get_welcome_message,
    _smart_truncate
)
from customs_assistant.app.i18n import t

# Initialize assistant
assistant = CustomsAssistant()
logger = logging.getLogger(__name__)


@app.callback(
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
    
    # Extract base64 data (remove "data:image/...;base64," prefix)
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


@app.callback(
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
        # If no text but has image, allow submission
        if not image_data:
            return no_update, no_update, no_update
        user_input = "[Image for classification]"
    
    logger.info(f"User sent message: {user_input[:50]}...")
    
    # Render chat with pending message and loading indicator
    chat_display = render_chat_history(messages, pending_message=user_input, is_loading=True)
    
    return chat_display, user_input, ""  # Clear input immediately


@app.callback(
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
    skeleton = render_skeleton_results()
    return skeleton, skeleton, skeleton, skeleton


@app.callback(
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
    
    # Build BTI results display
    bti_decisions = response.classification.bti_references if response.classification else []
    
    if bti_decisions:
        bti_items = []
        for bti in bti_decisions[:10]:
            card_content = [
                html.Div([
                    html.Span(bti.bti_reference, className="fw-bold text-primary"),
                    html.Span(f" ({bti.issuing_country})", className="text-muted small ms-1"),
                ], className="mb-2"),
                html.Div([
                    html.Span("Code: ", className="text-uppercase small fw-bold", style={"color": "#586069", "fontSize": "0.75rem"}),
                    html.Code(bti.nomenclature_code, className="small"),
                ], className="mb-2"),
                html.Div([
                    html.Span("Goods: ", className="text-uppercase small fw-bold", style={"color": "#586069", "fontSize": "0.75rem"}),
                    html.Span(_smart_truncate(bti.description_of_goods, 200), 
                             className="small", style={"color": "#24292e"}),
                ], className="mb-2"),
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
            html.Div([
                html.Div([
                    html.I(className="bi bi-globe2 me-2", style={"fontSize": "1.5rem"}),
                    html.Span(o.agreement, style={"fontSize": "1.25rem", "fontWeight": "600"})
                ], className="d-flex align-items-center mb-2"),
                html.Span([
                    html.Span(status["icon"], className="me-1"),
                    status["text"]
                ], className=f"confidence-hero {status['class']}")
            ], className="mb-4"),
            html.Div([
                html.H6([html.I(className="bi bi-file-text me-2"), t("results.explanation")]),
                dcc.Markdown(o.explanation or "", className="mb-0"),
            ], className="reasoning-card mb-3"),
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


# Client-side callbacks
app.clientside_callback(
    """
    function(children) {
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
