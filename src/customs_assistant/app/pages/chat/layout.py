"""
Chat/Investigation workflow layout components.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc

from customs_assistant.app.i18n import t


def create_chat_area():
    """Create the chat input and history area."""
    return dbc.Card([
        dbc.CardHeader([
            html.Span(t("chat.title"), className="me-auto"),
            dbc.Button([html.I(className="bi bi-arrow-clockwise me-1"), t("chat.new_conversation")], 
                      id="btn-new-conversation", color="link", size="sm", className="text-muted p-0"),
        ], className="d-flex align-items-center", style={"flexShrink": "0"}),
        dbc.CardBody([
            # Chat history with auto-scroll container
            html.Div(
                id="chat-history",
                style={"minHeight": "300px", "overflowY": "auto", "padding": "10px"},
            ),
            html.Hr(),
            # Loading indicator
            dbc.Spinner(
                html.Div(id="loading-indicator"),
                size="sm",
                color="primary",
                type="border",
                fullscreen=False,
            ),
            # Image preview with clear button
            html.Div([
                html.Div(id="image-preview", className="d-inline-block"),
                dbc.Button("✕ Clear", id="btn-clear-image-visible", color="link", size="sm", 
                          style={"display": "none"}, className="ms-2"),
            ], className="mb-2"),
            # Input area
            dbc.InputGroup([
                dbc.InputGroupText(
                    dcc.Upload(
                        id="upload-image",
                        children=dbc.Button([html.I(className="bi bi-image")], color="secondary", outline=True, size="sm", style={"border": "none", "padding": "4px 8px"}),
                        accept="image/*",
                    ),
                    style={"padding": "0", "border": "none", "backgroundColor": "transparent"}
                ),
                dbc.Input(
                    id="user-input",
                    placeholder=t("chat.placeholder"),
                    type="text",
                    n_submit=0,
                    style={"borderRadius": "6px", "border": "1px solid var(--ca-border)"}
                ),
                dbc.Button(t("chat.send"), id="btn-send", color="primary"),
            ], className="align-items-center"),
            # Keyboard hint
            html.Small(t("chat.press_enter"), className="text-muted mt-1 d-block", style={"fontSize": "0.75rem"}),
        ], style={"display": "flex", "flexDirection": "column", "flex": "1", "minHeight": "0"}),
    ], className="h-100")


def create_results_panel():
    """Create the results panel with Classification/Origin/ECJ/BTI tabs."""
    return dbc.Card([
        dbc.CardBody([
            # Export and Expand buttons at top
            html.Div([
                dbc.Row([
                    dbc.Col(dbc.Button([html.I(className="bi bi-arrows-fullscreen"), " Expand"], id="btn-expand-results", color="outline-primary", size="sm", className="w-100"), width=4),
                    dbc.Col(dbc.Button(t("results.export_audit"), id="export-audit-btn", color="secondary", size="sm", className="w-100"), width=8),
                ], className="g-2 mb-2"),
                dcc.Download(id="download-audit"),
                dcc.Store(id="results-expanded-store", data=False),
            ], style={"flexShrink": "0"}),
            
            # Horizontal Nav Tabs - using dbc.Nav with pills=True and horizontal layout
            dbc.Nav(
                [
                    dbc.NavItem(dbc.NavLink(f"📦 {t('tabs.classification')}", id="nav-classification", active=True, className="nav-tab-link")),
                    dbc.NavItem(dbc.NavLink(f"🌍 {t('tabs.origin')}", id="nav-origin", className="nav-tab-link")),
                    dbc.NavItem(dbc.NavLink(f"⚖️ {t('tabs.ecj')}", id="nav-ecj", className="nav-tab-link")),
                    dbc.NavItem(dbc.NavLink(f"📋 {t('tabs.bti')}", id="nav-bti", className="nav-tab-link")),
                ],
                pills=True,
                fill=True,
                className="mb-3",
                id="results-nav",
            ),
            
            # Store for active tab
            dcc.Store(id="active-results-tab", data="classification"),
            
            # Tab content panels - show/hide based on active tab
            html.Div([
                # Classification tab content
                html.Div([
                    html.Div(id="classification-result", children=html.Div([
                        html.P(t("chat.describe_product"), className="text-muted mb-2"),
                        html.Small(t("chat.click_example"), className="text-muted d-block mb-1"),
                        html.Div([
                            dbc.Badge(t("examples.knife"), id={"type": "example-badge", "index": 0},
                                     color="light", text_color="primary", className="me-1 mb-1 example-badge", 
                                     style={"cursor": "pointer", "transition": "all 0.2s"}),
                            dbc.Badge(t("examples.tshirt"), id={"type": "example-badge", "index": 1},
                                     color="light", text_color="primary", className="me-1 mb-1 example-badge", 
                                     style={"cursor": "pointer", "transition": "all 0.2s"}),
                            dbc.Badge(t("examples.battery"), id={"type": "example-badge", "index": 2},
                                     color="light", text_color="primary", className="mb-1 example-badge", 
                                     style={"cursor": "pointer", "transition": "all 0.2s"}),
                        ], id="example-badges-container")
                    ])),
                ], className="tab-pane", id="tab-pane-classification", style={"display": "block"}),
                
                # Origin tab content
                html.Div([
                    html.Div(id="origin-result", children=html.P(t("results.origin_appear"), className="text-muted mb-0")),
                ], className="tab-pane", id="tab-pane-origin", style={"display": "none"}),
                
                # ECJ tab content
                html.Div([
                    html.Div(id="ecj-result", children=html.P(t("results.ecj_appear"), className="text-muted mb-0")),
                ], className="tab-pane", id="tab-pane-ecj", style={"display": "none"}),
                
                # BTI tab content
                html.Div([
                    html.Div(id="bti-result", children=html.P(t("results.bti_appear"), className="text-muted mb-0")),
                ], className="tab-pane", id="tab-pane-bti", style={"display": "none"}),
            ], className="tab-content p-2", style={"flex": "1", "overflowY": "auto"}),
            
            # Store for tracking processing state
            dcc.Store(id="processing-state", data={"is_processing": False}),
            
            # Hidden store for dbc.Tabs compatibility (for callbacks that reference results-tabs)
            dcc.Store(id="results-tabs", data="tab-classification"),
        ], style={"display": "flex", "flexDirection": "column", "flex": "1", "padding": "0.75rem", "minHeight": "0"})
    ], className="h-100")


def create_chat_view():
    """Create the complete chat/investigate view."""
    return html.Div([
        # Back button
        dbc.Button([html.I(className="bi bi-arrow-left me-2"), t("chat.back")], id="btn-back-from-chat", color="link", className="mb-3"),
        
        dbc.Row([
            dbc.Col([create_chat_area()], md=6, style={"display": "flex"}, id="chat-column"),
            dbc.Col([create_results_panel()], md=6, style={"display": "flex"}, id="results-column"),
        ], className="g-3 flex-nowrap", style={"minHeight": "calc(100vh - 150px)"}),
    ], id="chat-view", style={"display": "none"})
