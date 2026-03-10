"""
Shared callbacks for navigation and language.
"""

import logging
from datetime import datetime
from dash import Output, Input, State, no_update, ctx

from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.shared.helpers import get_welcome_message, render_chat_history
from customs_assistant.app.pages.shared.layout import create_header, create_landing_page
from customs_assistant.app.pages.chat.layout import create_chat_view
from customs_assistant.app.pages.batch.layout import create_batch_view
from customs_assistant.app._state import assistant, logger
from customs_assistant.app import i18n


@app.callback(
    Output("landing-page", "style"),
    Output("chat-view", "style"),
    Output("batch-view", "style"),
    Output("current-view", "data"),
    Output("chat-messages", "data", allow_duplicate=True),
    Output("chat-history", "children", allow_duplicate=True),
    Output("session-id", "data", allow_duplicate=True),
    Output("queued-files-store", "data", allow_duplicate=True),
    Output("batch-job-id", "data", allow_duplicate=True),
    Output("ocr-pending-invoice-store", "data", allow_duplicate=True),
    Output("batch-review-table", "rowData", allow_duplicate=True),
    Output("upload-progress-container", "style", allow_duplicate=True),
    Output("review-section", "style", allow_duplicate=True),
    Output("batch-poll-interval", "disabled", allow_duplicate=True),
    Output("upload-section", "style", allow_duplicate=True),
    Output("file-queue-container", "style", allow_duplicate=True),
    Output("file-queue-list", "children", allow_duplicate=True),
    Output("file-queue-count", "children", allow_duplicate=True),
    Output("context-section", "style", allow_duplicate=True),
    Output("submit-section", "style", allow_duplicate=True),
    Output("batch-submit-btn", "disabled", allow_duplicate=True),
    Output("batch-context-input", "value", allow_duplicate=True),
    Output("ocr-verification-panel", "style", allow_duplicate=True),
    Output("ocr-loading-container", "style", allow_duplicate=True),
    Output("batch-upload", "contents", allow_duplicate=True),
    Output("batch-upload", "filename", allow_duplicate=True),
    Input("btn-mode-chat", "n_clicks"),
    Input("btn-mode-batch", "n_clicks"),
    Input("btn-back-from-chat", "n_clicks"),
    Input("btn-back-from-batch", "n_clicks"),
    Input("btn-new-session", "n_clicks"),
    State("current-view", "data"),
    prevent_initial_call=True,
)
def switch_view(chat_clicks, batch_clicks, back_chat, back_batch, new_session_clicks, current):
    """Switch between landing, chat, and batch views, or reset to a new session."""
    triggered = ctx.triggered_id
    
    hide = {"display": "none"}
    show = {"display": "block"}
    
    # Common return values for non-updates
    no_up = (no_update,) * 26
    
    # Handle New Session (from header)
    if triggered == "btn-new-session":
        session_id = assistant.create_session()
        logger.info(f"App-wide reset via New Session: {session_id}")
        
        welcome_messages = [{
            "role": "assistant",
            "content": get_welcome_message(),
            "timestamp": datetime.now().isoformat(),
        }]
        chat_display = render_chat_history(welcome_messages)
        
        # Reset everything: 
        # 1-3. Landing visible, others hidden
        # 4. View state to landing
        # 5-6. Chat messages & display reset
        # 7. New session ID
        # 8-11. Clear batch stores
        # 12-13. Hide progress & review sections
        # 14. Disable poll interval
        # 15-26. Reset batch UI upload state
        return (
            show, hide, hide, "landing", 
            welcome_messages, chat_display, session_id,
            [], None, None, [], hide, hide, True,
            show, hide, [], "", hide, hide, True, "", hide, hide, None, None
        )

    if triggered == "btn-mode-chat" and chat_clicks:
        # Create new session and show welcome message
        session_id = assistant.create_session()
        welcome_messages = [{
            "role": "assistant",
            "content": get_welcome_message(),
            "timestamp": datetime.now().isoformat(),
        }]
        chat_display = render_chat_history(welcome_messages)
        return (hide, show, hide, "chat", welcome_messages, chat_display, session_id) + (no_update,) * 19
    
    elif triggered == "btn-mode-batch" and batch_clicks:
        return (hide, hide, show, "batch") + (no_update,) * 22
    
    elif triggered in ["btn-back-from-chat", "btn-back-from-batch"]:
        return (show, hide, hide, "landing") + (no_update,) * 22
    
    return no_up

@app.callback(
    Output("lang-store", "data"),
    Input("lang-en", "n_clicks"),
    Input("lang-bg", "n_clicks"),
    prevent_initial_call=True,
)
def update_language(n_en, n_bg):
    """Update language store based on selection."""
    triggered = ctx.triggered_id
    if triggered == "lang-en" and n_en:
        return "en"
    elif triggered == "lang-bg" and n_bg:
        return "bg"
    return no_update


@app.callback(
    Output("header-container", "children"),
    Output("landing-page", "children"),
    Output("chat-view", "children"),
    Output("batch-view", "children"),
    Input("lang-store", "data"),
    prevent_initial_call=True,
)
def update_ui_language(lang):
    """Update the entire UI when language changes."""
    i18n.DEFAULT_LANG = lang or "bg"
    
    # Return children only to avoid nested IDs
    return (
        create_header(),
        create_landing_page().children,
        create_chat_view().children,
        create_batch_view().children
    )
