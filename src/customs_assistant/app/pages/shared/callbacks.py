"""
Shared callbacks for navigation and language.
"""

import logging
from datetime import datetime
from dash import Output, Input, State, no_update, ctx
import dash_bootstrap_components as dbc

from customs_assistant.app.app_factory import app
from customs_assistant.app.pages.shared.helpers import get_welcome_message, render_chat_history
from customs_assistant.app.pages.shared.layout import create_header, create_landing_page
from customs_assistant.app.pages.chat.layout import create_chat_view
from customs_assistant.app.pages.batch.layout import create_batch_view
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.app import i18n

# Global assistant for navigation-triggered sessions
assistant = CustomsAssistant()
logger = logging.getLogger(__name__)


@app.callback(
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
        return show, hide, hide, "landing", no_update, no_update, no_update
    
    return no_update, no_update, no_update, no_update, no_update, no_update, no_update


@app.callback(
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
