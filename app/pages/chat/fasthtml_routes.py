from fasthtml.common import *
from app.i18n import t

# Bootstrap Helper Components
Card = lambda *c, **kwargs: Div(*c, cls=f"card {kwargs.get('cls', '')}", **{k: v for k, v in kwargs.items() if k != 'cls'})
CardHeader = lambda *c, **kwargs: Div(*c, cls=f"card-header {kwargs.get('cls', '')}", **{k: v for k, v in kwargs.items() if k != 'cls'})
CardBody = lambda *c, **kwargs: Div(*c, cls=f"card-body {kwargs.get('cls', '')}", **{k: v for k, v in kwargs.items() if k != 'cls'})

# Phase 1: Simple Database for Session-based chat history
# In a real app, this would be tied to session['session_id']
# We'll use a local sqlite db for now.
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
    messages.insert(role="assistant", content=t("chat.welcome"), timestamp="19:00:00")
    messages.insert(role="assistant", content=t("chat.ask_product"), timestamp="19:00:01")

def ChatMessage(msg):
    """Component to render a single message bubble."""
    # Use existing CSS classes: .chat-bubble, .chat-bubble-user, .chat-bubble-assistant
    is_user = msg['role'] == "user"
    cls = "chat-bubble-user ms-auto" if is_user else "chat-bubble-assistant"
    
    return Div(
        Div(
            Div(msg['content'], cls="chat-bubble-content"),
            Span(msg['timestamp'], cls="chat-timestamp") if msg.get('timestamp') else None,
            cls=f"chat-bubble {cls} mb-3"
        ),
        cls="d-flex w-100"
    )

def ChatArea(history):
    """Left panel: Chat history and input."""
    return Card(
        CardHeader(
            Div(
                Span(t("header.title"), cls="fw-bold"), # Using header title as placeholder for chat title
                Button(
                    I(cls="bi bi-arrow-clockwise me-1"), 
                    t("chat.new_conversation"), 
                    id="btn-new-conversation", 
                    cls="btn btn-link btn-sm text-muted p-0 ms-auto"
                ),
                cls="d-flex align-items-center w-100"
            ),
            cls="bg-white border-bottom"
        ),
        CardBody(
            # Scrollable History Window
            Div(
                *[ChatMessage(m) for m in history],
                id="chat-history",
                style="height: 500px; overflow-y: auto; padding: 15px; background-color: #fcfcfc;"
            ),
            Hr(),
            # Input Form (HTMX powered per FastHTML standards)
            Form(
                Div(
                    Span(
                        I(cls="bi bi-image"),
                        cls="btn btn-outline-secondary", 
                        style="border-radius: 0; border-right: none;"
                    ),
                    Textarea(
                        id="user-input", 
                        name="content",
                        placeholder=t("chat.placeholder"), 
                        cls="form-control", 
                        style="border-radius: 0; resize: none; height: 38px;",
                        rows="1"
                    ),
                    Button(
                        t("chat.send"), 
                        id="btn-send", 
                        cls="btn btn-primary",
                        style="border-radius: 0;"
                    ),
                    cls="input-group"
                ),
                hx_post="/chat/message", 
                hx_target="#chat-history", 
                hx_swap="beforeend",
                cls="mt-auto"
            ),
            Small(t("chat.press_enter"), cls="text-muted mt-2 d-block", style="font-size: 0.75rem"),
            cls="d-flex flex-column h-100"
        ),
        cls="h-100 border-0 shadow-sm"
    )

def ResultsPanel():
    """Right panel: Classification results, ECJ, BTI tabs."""
    return Card(
        CardBody(
            # Top Actions
            Div(
                Div(
                    Div(Button(I(cls="bi bi-arrows-fullscreen"), " Expand", cls="btn btn-outline-primary btn-sm w-100"), cls="col-4"),
                    Div(Button(t("results.export_audit"), cls="btn btn-secondary btn-sm w-100"), cls="col-8"),
                    cls="row g-2 mb-3"
                ),
                cls="flex-shrink-0"
            ),
            # Pills Navigation
            Nav(
                A(f"📦 {t('tabs.classification')}", cls="nav-link active py-2", href="#"),
                A(f"🌍 {t('tabs.origin')}", cls="nav-link py-2", href="#"),
                A(f"⚖️ {t('tabs.ecj')}", cls="nav-link py-2", href="#"),
                A(f"📋 {t('tabs.bti')}", cls="nav-link py-2", href="#"),
                cls="nav nav-pills nav-fill mb-4 border rounded p-1 bg-light",
                style="font-size: 0.85rem;"
            ),
            # Content Area
            Div(
                Div(
                    P(t("chat.describe_product"), cls="text-muted text-center mt-5"),
                    # Example badges pattern
                    Div(
                        Span("Example: Knife", cls="badge bg-light text-primary me-1 mb-1 p-2 border", style="cursor: pointer"),
                        Span("Example: T-Shirt", cls="badge bg-light text-primary me-1 mb-1 p-2 border", style="cursor: pointer"),
                        Span("Example: Battery", cls="badge bg-light text-primary mb-1 p-2 border", style="cursor: pointer"),
                        cls="text-center mt-3"
                    ),
                    cls="tab-pane active"
                ),
                cls="tab-content flex-grow-1 overflow-auto"
            ),
            cls="d-flex flex-column h-100"
        ),
        cls="h-100 border-0 shadow-sm"
    )

def render_chat_page():
    """Complete Chat View Layout."""
    history = messages() # Fetch all from db
    
    return Div(
        # Navigation
        A(I(cls="bi bi-arrow-left me-2"), t("chat.back"), href="/", cls="btn btn-link text-decoration-none mb-3"),
        
        # Two-column layout
        Div(
            Div(ChatArea(history), cls="col-md-6 d-flex flex-column px-2"),
            Div(ResultsPanel(), cls="col-md-6 d-flex flex-column px-2"),
            cls="row g-0 flex-nowrap",
            style="height: calc(100vh - 180px); min-height: 600px;"
        ),
        cls="container-fluid px-4 py-3",
        id="chat-view"
    )
