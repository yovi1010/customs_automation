"""
Shared layout components (Header, Landing Page).
"""

from dash import html
import dash_bootstrap_components as dbc
from customs_assistant.app.i18n import t


def create_header():
    """Create the application header."""
    return dbc.Navbar(
        dbc.Container([
            dbc.NavbarBrand(f"🛃 {t('header.title')}", className="ms-2"),
            dbc.Nav([
                # Language Switcher
                dbc.DropdownMenu(
                    label="Language / Език",
                    children=[
                        dbc.DropdownMenuItem("English", id="lang-en"),
                        dbc.DropdownMenuItem("Български", id="lang-bg"),
                    ],
                    nav=True,
                    in_navbar=True,
                    className="me-2",
                ),
                dbc.Button(
                    html.I(className="bi bi-geo-alt-fill"),
                    id="session-stage",
                    color="info",
                    size="sm",
                    title="Origin configured",
                    className="me-2",
                ),
                dbc.Button(t("header.new_session"), id="btn-new-session", color="secondary", size="sm"),
            ], className="ms-auto"),
        ], fluid=True),
        color="dark",
        dark=True,
        className="mb-3",
    )


def create_landing_page():
    """Create the mode selection landing page."""
    return html.Div([
        html.Div([
            html.H2(t("landing.what_needed"), className="text-center mb-4 mt-4"),
            dbc.Row([
                dbc.Col([
                    dbc.Card([
                        dbc.CardBody([
                            html.Div("💬", style={"fontSize": "3rem"}, className="text-center mb-3"),
                            html.H4(t("landing.investigate"), className="text-center"),
                            html.P([
                                t("landing.complex_items"),
                                html.Br(),
                                t("landing.interactive"),
                                html.Br(),
                                t("landing.attach_images")
                            ], className="text-muted text-center"),
                            dbc.Button(t("landing.start_investigation"), id="btn-mode-chat", color="primary", className="w-100 mt-3"),
                        ])
                    ], className="h-100 mode-card")
                ], md=5),
                dbc.Col([
                    dbc.Card([
                        dbc.CardBody([
                            html.Div("📦", style={"fontSize": "3rem"}, className="text-center mb-3"),
                            html.H4(t("landing.process_export"), className="text-center"),
                            html.P([
                                t("landing.upload_ocr"),
                                html.Br(),
                                t("landing.classify_all"),
                                html.Br(),
                                t("landing.review_export")
                            ], className="text-muted text-center"),
                            dbc.Button(t("landing.process_files"), id="btn-mode-batch", color="primary", className="w-100 mt-3"),
                        ])
                    ], className="h-100 mode-card")
                ], md=5),
            ], justify="center", className="g-4"),
        ], style={"maxWidth": "800px", "margin": "0 auto"}),
    ], id="landing-page", className="py-5")
