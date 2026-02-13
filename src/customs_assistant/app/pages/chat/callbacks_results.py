"""
Chat callbacks — message processing, results rendering, tab switching.
"""

import asyncio
import logging
from datetime import datetime

from dash import html, dcc, Input, Output, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app._state import assistant, logger
from customs_assistant.app.pages.shared.helpers import (
    render_chat_history,
    render_skeleton_results,
    _smart_truncate,
)
from customs_assistant.app.pages.shared.taric_helpers import (
    render_taric_code_link,
    render_taric_hierarchy_accordion,
)
from customs_assistant.app.i18n import t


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
    
    return True, False, False, False, show, hide, hide, hide, "classification"


@app.callback(
    Output("classification-result", "children", allow_duplicate=True),
    Output("ecj-result", "children", allow_duplicate=True),
    Output("bti-result", "children", allow_duplicate=True),
    Output("origin-result", "children", allow_duplicate=True),
    Output("processing-status", "data", allow_duplicate=True),
    Input("pending-message", "data"),
    State("classification-result", "children"),
    State("lang-store", "data"),
    prevent_initial_call=True,
)
def show_skeleton_loading(pending_message, current_classification, lang):
    """Show skeleton loading in results panel when processing starts."""
    if not pending_message:
        return no_update, no_update, no_update, no_update, no_update
    
    # Progressive loading status with stages
    status_display = html.Div([
        html.Div([
            html.I(className="bi bi-check-circle-fill text-success me-2"),
            html.Span(t("chat.status_received", lang=lang), className="small"),
        ], className="mb-2"),
        html.Div([
            dbc.Spinner(size="sm", color="primary"),
            html.Span(t("chat.status_analyzing", lang=lang), className="small ms-2"),
        ], className="mb-2"),
        html.Div([
            html.I(className="bi bi-circle text-muted me-2", style={"fontSize": "0.5rem"}),
            html.Span(t("chat.status_classifying", lang=lang), className="small text-muted"),
        ], className="mb-2"),
        html.Div([
            html.I(className="bi bi-circle text-muted me-2", style={"fontSize": "0.5rem"}),
            html.Span(t("chat.status_searching", lang=lang), className="small text-muted"),
        ]),
    ], className="p-3 processing-status")
    
    skeleton = render_skeleton_results()
    
    initial_status = {
        "stage": "analyzing",
        "message": t("chat.status_analyzing", lang=lang),
        "partial_result": None,
    }
    
    return status_display, skeleton, skeleton, skeleton, initial_status


@app.callback(
    Output("chat-history", "children"),
    Output("chat-messages", "data"),
    Output("session-stage", "title"),
    Output("classification-result", "children"),
    Output("ecj-result", "children"),
    Output("bti-result", "children"),
    Output("origin-result", "children"),
    Output("session-id", "data"),
    Output("uploaded-image", "data", allow_duplicate=True),
    Output("image-preview", "children", allow_duplicate=True),
    Output("pending-message", "data", allow_duplicate=True),
    Output("results-tab-trigger", "data", allow_duplicate=True),
    Output("processing-status", "data"),
    Input("pending-message", "data"),
    State("session-id", "data"),
    State("uploaded-image", "data"),
    State("chat-messages", "data"),
    State("lang-store", "data"),
    prevent_initial_call=True,
)
def process_message(pending_message, session_id, image_data, messages, lang):
    """Process user message and get assistant response."""
    if not pending_message:
        return (no_update,) * 13
    
    # Default language fallback
    lang = lang or "bg"
    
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
                    language=lang or "bg",
                )
            )
        finally:
            loop.close()
        
        logger.info(f"Response received: {response.message[:100]}...")
        
    except Exception as e:
        logger.error(f"Error processing message: {e}", exc_info=True)
        messages.append({
            "role": "assistant",
            "content": f"{t('chat.error_occured', lang=lang)} {str(e)}",
            "timestamp": datetime.now().isoformat(),
        })
        return (
            render_chat_history(messages),
            messages,
            "Error",
            no_update, no_update, no_update, no_update,
            session_id,
            "", None, "",
            no_update,
            {"stage": "error", "message": str(e), "partial_result": None},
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
    ecj_result = html.P(t("chat.searching_ecj", lang=lang), className="text-muted")
    origin_result = html.P(t("chat.origin_pending", lang=lang), className="text-muted")
    bti_result = html.P(t("chat.searching_bti", lang=lang), className="text-muted")
    
    if response.classification:
        c = response.classification
        confidence_level = c.confidence.value.lower()
        confidence_icons = {"high": "✓", "medium": "!", "low": "✗"}
        
        # Get the raw TARIC code (remove formatting)
        taric_code_raw = c.taric_code if hasattr(c, 'taric_code') else c.taric_code_formatted.replace(".", "")
        
        classification_result = html.Div([
            # TARIC code with hyperlink to EU database
            render_taric_code_link(taric_code_raw, c.taric_code_formatted, lang),
            html.P(c.description, className="text-muted mb-3", style={"fontSize": "1rem"}),
            html.Div([
                html.Span([
                    html.Span(confidence_icons.get(confidence_level, "•"), className="me-1"),
                    f"{confidence_level.upper()} CONFIDENCE"
                ], className=f"confidence-hero {confidence_level}")
            ], className="mb-4"),
            # Collapsible classification hierarchy tree
            render_taric_hierarchy_accordion(taric_code_raw, lang=lang),
            html.Div([
                html.H6([html.I(className="bi bi-lightbulb me-2"), t("results.classification_reasoning", lang=lang)]),
                dcc.Markdown(c.reasoning or "", className="mb-0"),
            ], className="reasoning-card mt-4"),
        ])
    
    if response.ecj_rulings:
        ecj_items = []
        for ruling in response.ecj_rulings[:5]:
            card_content = [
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
                f"{len(response.ecj_rulings)} {t('results.relevant_rulings', lang=lang)}"
            ], className="text-muted small mb-3"),
            html.Div(ecj_items)
        ]) if ecj_items else html.P(t("results.no_rulings", lang=lang), className="text-muted")
    elif response.ecj_rulings == []:
        ecj_result = html.Div([
            html.I(className="bi bi-info-circle me-2 text-muted"),
            html.Span(t("results.no_ecj_found", lang=lang), className="text-muted")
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
                f"{len(bti_decisions)} {t('results.bti_decisions', lang=lang)}"
            ], className="text-muted small mb-3"),
            html.Div(bti_items)
        ])
    elif response.classification:
        bti_result = html.Div([
            html.I(className="bi bi-info-circle me-2 text-muted"),
            html.Span(t("results.no_bti_found", lang=lang), className="text-muted")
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
                html.H6([html.I(className="bi bi-file-text me-2"), t("results.explanation", lang=lang)]),
                dcc.Markdown(o.explanation or "", className="mb-0"),
            ], className="reasoning-card mb-3"),
            html.Div([
                html.H6([html.I(className="bi bi-list-check me-2"), t("results.applicable_rules", lang=lang)], className="mb-3"),
                html.Div([
                    html.Div([
                        html.I(className="bi bi-chevron-right text-primary me-2"),
                        dcc.Markdown(rule.rule_text or "", className="mb-0 d-inline"),
                    ], className="mb-2 ps-2", style={"borderLeft": "3px solid #0d6efd"})
                    for rule in o.applicable_rules
                ])
            ], className="mb-3") if o.applicable_rules else None,
            html.Div([
                html.H6([html.I(className="bi bi-clipboard-check me-2"), t("results.conditions_meet", lang=lang)], className="mb-3"),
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
    
    # Final processing status - complete
    final_status = {
        "stage": "complete",
        "message": t("chat.status_complete", lang=lang),
        "partial_result": {
            "taric_code": response.classification.taric_code_formatted if response.classification else None,
            "ecj_count": len(response.ecj_rulings) if response.ecj_rulings else 0,
            "bti_count": len(response.classification.bti_references) if response.classification and response.classification.bti_references else 0,
        },
    }
    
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
        datetime.now().timestamp(),  # Trigger tab switch to classification
        final_status,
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
