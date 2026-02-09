"""
Dash app factory - single source of app instance.
Import this in all modules that need to register callbacks.
"""

import dash
import dash_bootstrap_components as dbc

app = dash.Dash(
    __name__,
    external_stylesheets=[
        dbc.themes.BOOTSTRAP,
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css"
    ],
    title="Customs Assistant",
    suppress_callback_exceptions=True,
)

# Expose server for production WSGI deployments
server = app.server
