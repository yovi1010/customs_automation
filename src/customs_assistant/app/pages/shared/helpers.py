"""
Shared helper functions used across pages.
"""

from datetime import datetime
from dash import html, dcc
import dash_bootstrap_components as dbc

from customs_assistant.app.i18n import t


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


def get_welcome_message():
    """Generate the welcome message for new chat sessions."""
    return f"""{t('chat.welcome')}

{t('chat.help_with')}
{t('chat.help_classification')}
{t('chat.help_origin')}
{t('chat.help_valuation')}

{t('chat.ask_product')}

{t('chat.ask_describe')}"""


def render_chat_history(messages, pending_message=None, is_loading=False):
    """Render chat messages with bubble-style layout."""
    chat_display = []
    
    for msg in (messages or []):
        # Format timestamp if available
        timestamp = ""
        if msg.get("timestamp"):
            try:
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
    ], className="p-3")
