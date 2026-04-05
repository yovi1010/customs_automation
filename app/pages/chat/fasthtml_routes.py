from fasthtml.common import *
from app.i18n import t

# Phase 1: Simple Database for Session-based chat history
db = database('data/chat_history.db')
messages = db.t.messages
if messages not in db.t:
    messages.create(
        id=int, 
        role=str, 
        content=str, 
        timestamp=str, 
        pk='id'
    )
    # Mock some data for the first time
    messages.insert(role="assistant", content="welcome", timestamp="19:00:00")

def ChatMessage(msg):
    """Component to render a single message bubble following Vibe UI."""
    is_user = msg['role'] == "user"
    is_welcome = msg['content'] == "welcome"
    
    avatar_icon = "bi-person" if is_user else "bi-box-seam"
    msg_cls = "vibe-msg-user" if is_user else ""
    bubble_cls = "vibe-user-bubble" if is_user else "vibe-assistant-bubble"
    
    if is_welcome:
        content = Div(
            P("👋 Welcome to Customs Assistant!", style="font-weight: 700; color: var(--vibe-slate-900); margin-bottom: 0.5rem;"),
            P("I'll help you with:", style="margin-bottom: 0.5rem;"),
            Ul(
                Li(Span("Classification", style="font-weight: 700; color: var(--vibe-slate-800);"), " - Find the correct TARIC code"),
                Li(Span("Origin", style="font-weight: 700; color: var(--vibe-slate-800);"), " - Check preferential treatment"),
                Li(Span("Valuation", style="font-weight: 700; color: var(--vibe-slate-800);"), " - Calculate customs value"),
                style="list-style: disc; padding-left: 1.25rem; margin-bottom: 1rem; color: var(--vibe-slate-600);"
            ),
            P("What product would you like to classify?", style="font-weight: 600; color: var(--vibe-slate-900);"),
            P("Describe it in detail (material, function, intended use) or upload an image.", style="font-size: 0.75rem; color: var(--vibe-slate-500); font-style: italic; margin-top: 0.25rem;"),
        )
    else:
        content = P(msg['content'], style="white-space: pre-wrap; margin-bottom: 0;")

    return Div(
        Div(I(cls=f"bi {avatar_icon}"), cls="vibe-avatar") if not is_user else None,
        Div(content, cls=f"vibe-bubble {bubble_cls}"),
        cls=f"vibe-msg {msg_cls} animate-in",
        id=f"msg-{msg['id']}" if 'id' in msg else None
    )

def ChatLoading(msg_id):
    """Component to render a loading state for the assistant."""
    return Div(
        Div(I(cls="bi bi-box-seam"), cls="vibe-avatar"),
        Div(
            Div(
                Div(cls="vibe-typing-dot"),
                Div(cls="vibe-typing-dot"),
                Div(cls="vibe-typing-dot"),
                cls="vibe-typing-indicator"
            ),
            Div(
                Div("Understanding your requests......", cls="vibe-loading-msg"),
                Div("Retrieving the documents.....", cls="vibe-loading-msg"),
                Div("Analyzing the documents ......", cls="vibe-loading-msg"),
                Div("Finalizing .....", cls="vibe-loading-msg"),
                cls="vibe-loading-text-container"
            ),
            cls="vibe-bubble vibe-assistant-bubble"
        ),
        cls="vibe-msg animate-in",
        id=f"msg-{msg_id}",
        hx_get=f"/chat/process/{msg_id}",
        hx_trigger="load",
        hx_swap="outerHTML"
    )

def TabButton(label, icon_cls, active=False, hx_get=None, hx_target=None):
    cls = "vibe-tab-btn"
    if active: cls += " active"
    return Button(
        I(cls=f"bi {icon_cls}"),
        label,
        cls=cls,
        hx_get=hx_get,
        hx_target=hx_target,
        hx_swap="innerHTML"
    )

def ClassificationContent():
    """Default content for Classification tab."""
    return Div(
        # Empty state by default
        Div(
            P("Describe a product to classify it.", style="color: var(--vibe-slate-600); margin-bottom: 1rem;"),
            P("Click an example to try:", style="font-size: 0.875rem; color: var(--vibe-slate-500); margin-bottom: 0.75rem;"),
            Div(
                A("Wooden Pallets", cls="vibe-example-btn", hx_post="/chat/message?content=Дървени палети за транспорт, плоски", hx_target="#chat-area", hx_swap="beforeend"),
                A("T-shirt", cls="vibe-example-btn", hx_post="/chat/message?content=Cotton T-shirt", hx_target="#chat-area", hx_swap="beforeend"),
                A("Battery", cls="vibe-example-btn", hx_post="/chat/message?content=Lithium-ion battery for laptop", hx_target="#chat-area", hx_swap="beforeend"),
                cls="vibe-example-list"
            ),
            cls="vibe-empty-state animate-in"
        ),
        cls="vibe-panel-content",
        id="result-content"
    )

def render_chat_page():
    """Complete Chat View Layout using Vibe UI."""
    history = messages()
    
    return Div(
        # Top Bar
        Div(
            A(I(cls="bi bi-arrow-left"), "Back", href="/", cls="vibe-back-btn"),
            Div(
                Span(cls="vibe-status-dot"),
                "Session Active",
                cls="vibe-session-status"
            ),
            cls="vibe-top-bar"
        ),
        
        # Split View
        Div(
            # Left: Chat Panel
            Div(
                # Chat Header
                Div(
                    H3("Investigation", cls="vibe-panel-title"),
                    Button(I(cls="bi bi-arrow-clockwise"), "New", cls="vibe-new-btn", hx_post="/session/clear", hx_target="body"),
                    cls="vibe-panel-header"
                ),
                # Messages Area
                Div(
                    *[ChatMessage(m) for m in history],
                    id="chat-area",
                    cls="vibe-chat-area"
                ),
                # Input Area
                Div(
                    Div(
                        # Hidden File Input for Drag & Drop / Image Button
                        Input(type="file", id="chat-file-input", name="file", style="display: none;", 
                              hx_post="/chat/upload", hx_target="#chat-area", hx_swap="beforeend",
                              hx_on_change="this.form.requestSubmit()"),
                        
                        # Image Upload Button
                        Button(I(cls="bi bi-image"), cls="vibe-input-action", 
                               onclick="document.getElementById('chat-file-input').click()",
                               type="button"),
                        
                        # Text Input
                        Input(
                            id="user-input",
                            name="content",
                            placeholder="Describe the product to classify or drop a file...",
                            cls="vibe-input",
                            hx_on_keydown="if(event.key=='Enter'){ document.getElementById('send-trigger').click(); event.preventDefault(); }"
                        ),
                        
                        # Send Button
                        Button(
                            I(cls="bi bi-send-fill"),
                            id="send-trigger",
                            cls="vibe-send-btn",
                            hx_post="/chat/message",
                            hx_target="#chat-area",
                            hx_swap="beforeend",
                            hx_include="#user-input",
                            onclick="setTimeout(() => { document.getElementById('user-input').value = '' }, 10)"
                        ),
                        cls="vibe-input-wrapper",
                        id="chat-input-wrapper",
                        # Drag & Drop Events
                        hx_on_dragover="event.preventDefault(); this.classList.add('dragover')",
                        hx_on_dragleave="this.classList.remove('dragover')",
                        hx_on_drop="""
                            event.preventDefault(); 
                            this.classList.remove('dragover');
                            const files = event.dataTransfer.files;
                            if(files.length > 0) {
                                const fileInput = document.getElementById('chat-file-input');
                                fileInput.files = files;
                                // Trigger formal htmx request via the hidden input
                                htmx.trigger(fileInput, 'change');
                            }
                        """
                    ),
                    cls="vibe-input-container"
                ),
                cls="vibe-panel"
            ),
            
            # Right: Results Panel
            Div(
                # Tabs Bar
                Div(
                    Div(
                        TabButton("Classification", "bi-box", active=True, hx_get="/chat/tabs/classification", hx_target="#result-content"),
                        TabButton("Origin", "bi-globe", hx_get="/chat/tabs/origin", hx_target="#result-content"),
                        TabButton("ECJ", "bi-bank", hx_get="/chat/tabs/ecj", hx_target="#result-content"),
                        TabButton("BTI", "bi-file-earmark-text", hx_get="/chat/tabs/bti", hx_target="#result-content"),
                        cls="vibe-tabs-list"
                    ),
                    Button("Export Audit Trail", cls="vibe-export-btn"),
                    cls="vibe-tabs-bar"
                ),
                ClassificationContent(),
                cls="vibe-panel"
                ),
            cls="vibe-split-view"
        ),
        cls="vibe-container",
        id="chat-view"
    )

