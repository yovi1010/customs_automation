"""
Chat callbacks — session management.
"""

from datetime import datetime

from dash import Output, Input, no_update

from customs_assistant.app.app_factory import app
from customs_assistant.app._state import assistant, logger
from customs_assistant.app.pages.shared.helpers import get_welcome_message, render_chat_history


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
