"""
Main entry point for the Customs Assistant Dash application.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc
import logging

from customs_assistant.app.app_factory import app
from customs_assistant.core.logging_config import setup_logging

# Import layouts
from customs_assistant.app.pages.shared.layout import create_header, create_landing_page
from customs_assistant.app.pages.chat.layout import create_chat_view
from customs_assistant.app.pages.batch.layout import create_batch_view

# Import callbacks to register them
import customs_assistant.app.pages.chat.callbacks
import customs_assistant.app.pages.batch.callbacks
import customs_assistant.app.pages.batch.callbacks_keyboard
import customs_assistant.app.pages.shared.callbacks
from customs_assistant.app.pages.shared.stores import create_shared_stores

# Initialize logging
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"Customs Assistant starting - logs: {log_file}")

# Main App Layout
app.layout = dbc.Container([
    # Shared stores
    *create_shared_stores(),
    
    # Header
    html.Div(id="header-container", children=create_header()),
    
    # View containers (only one visible at a time)
    create_landing_page(),
    create_chat_view(),
    create_batch_view(),
    
], fluid=True, className="p-0", style={"minHeight": "100vh", "backgroundColor": "#f8f9fa"})

# Expose the Flask server for gunicorn
server = app.server

import os

def main():
    """Run the Dash server."""
    port = int(os.environ.get("PORT", 8050))
    debug_mode = os.getenv("DASH_DEBUG", "false").lower() == "true"
    app.run(debug=debug_mode, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
