"""
Shared dcc.Store components used across pages.
"""

from dash import dcc


def create_shared_stores():
    """Create all shared state stores for the application."""
    return [
        dcc.Store(id="session-id", data=""),
        dcc.Store(id="uploaded-image", data=""),
        dcc.Store(id="chat-messages", data=[]),
        dcc.Store(id="pending-message", data=""),  # For immediate display
        dcc.Store(id="current-view", data="landing"),  # Track current view
        dcc.Store(id="chat-scroll-anchor", data=""),  # Trigger for auto-scroll
        dcc.Store(id="results-tab-trigger", data=0),  # Trigger to reset results tab
        dcc.Store(id="lang-store", data="bg", storage_type="local"),  # Language store
        # Progressive processing status store
        dcc.Store(id="processing-status", data={
            "stage": None,  # None, "analyzing", "classifying", "searching_ecj", "searching_bti", "complete"
            "message": "",
            "partial_result": None,
        }),
    ]
