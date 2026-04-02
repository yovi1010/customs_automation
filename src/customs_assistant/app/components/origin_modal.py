"""
Origin determination modal components for batch processing.

Two modals:
  Modal 1 — "Do you need preferential origin check?" (Skip / Yes, configure)
  Modal 2 — Configure origin parameters (target market, trade agreement, manufacturing)
"""

from dash import html, dcc
import dash_bootstrap_components as dbc

from customs_assistant.origin.rules_data import AGREEMENT_RULES


def _build_agreement_options():
    """Build dropdown options from AGREEMENT_RULES: label = friendly name, value = slug."""
    return [
        {"label": rules.agreement_name, "value": slug}
        for slug, rules in AGREEMENT_RULES.items()
    ]


COMMON_COUNTRIES: list[str] = [
    "United Kingdom", "Japan", "Switzerland", "Vietnam", "South Korea", 
    "Singapore", "Turkey", "Norway", "Iceland", "Liechtenstein", "Canada",
    "United States", "China", "India", "Brazil", "Australia",
    "Albania", "Bosnia and Herzegovina", "North Macedonia", "Montenegro", 
    "Serbia", "Kosovo", "Moldova", "Georgia", "Ukraine", "Egypt", 
    "Israel", "Jordan", "Lebanon", "Morocco", "Palestine", "Tunisia", "Algeria"
]

def create_origin_modals():
    """Create both origin modals and the persistent config store."""
    agreement_options = _build_agreement_options()

    country_datalist = html.Datalist(
        id="country-suggestions",
        children=[html.Option(value=c) for c in COMMON_COUNTRIES]
    )

    modal1 = dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle("Origin Determination"), close_button=False),
            dbc.ModalBody([
                html.P("Where are the goods dispatched from?", className="mb-2 fw-bold"),
                dbc.Input(
                    id="origin-dispatch-country",
                    type="text",
                    list="country-suggestions",
                    placeholder="Type a country...",
                    className="mb-3",
                    autocomplete="off",
                ),
                country_datalist,
                html.Div(id="origin-fta-feedback", className="text-muted small mt-2"),
            ]),
            dbc.ModalFooter([
                dbc.Button(
                    "Skip Origin Check",
                    id="origin-skip-btn",
                    color="secondary",
                    outline=True,
                    className="me-2",
                ),
                dbc.Button(
                    [html.I(className="bi bi-search me-1"), "Check FTA"],
                    id="origin-check-fta-btn",
                    color="primary",
                ),
            ]),
        ],
        id="origin-modal-1",
        is_open=False,
        backdrop="static",
        keyboard=False,
        centered=True,
    )

    modal2 = dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle("Configure Origin Check"), close_button=False),
            dbc.ModalBody([
                html.Div(
                    id="origin-fta-success-note",
                    className="alert alert-info py-2 small mb-3",
                    style={"display": "none"}
                ),
                # Target Market
                dbc.Label("Target Market", html_for="origin-target-market", className="fw-bold"),
                dcc.Dropdown(
                    id="origin-target-market",
                    options=[
                        {"label": "EU", "value": "EU"},
                        {"label": "UK", "value": "UK"},
                        {"label": "Other", "value": "Other"},
                    ],
                    value="EU",
                    clearable=False,
                    className="mb-2",
                ),
                # Custom target market (shown only when "Other" selected)
                html.Div(
                    dbc.Input(
                        id="origin-target-market-custom",
                        placeholder="Enter target market (e.g. Switzerland, Japan…)",
                        className="mb-2",
                    ),
                    id="origin-target-market-custom-container",
                    style={"display": "none"},
                ),

                # Trade Agreement
                dbc.Label(
                    "Trade Agreement",
                    html_for="origin-trade-agreement",
                    className="fw-bold mt-2",
                ),
                dcc.Dropdown(
                    id="origin-trade-agreement",
                    options=agreement_options,
                    value=None,
                    placeholder="Select agreement",
                    clearable=True,
                    className="mb-2",
                ),
            ]),
            dbc.ModalFooter([
                dbc.Button(
                    "Cancel",
                    id="origin-cancel-btn",
                    color="secondary",
                    outline=True,
                    className="me-2",
                ),
                dbc.Button(
                    [html.I(className="bi bi-check-lg me-1"), "Apply"],
                    id="origin-apply-btn",
                    color="success",
                ),
            ]),
        ],
        id="origin-modal-2",
        is_open=False,
        backdrop="static",
        keyboard=False,
        centered=True,
    )

    # Persistent store: origin config survives navigation
    store = dcc.Store(id="origin-config-store", data={}, storage_type="session")

    # Trigger store: when set to a truthy value, Modal 1 opens.
    trigger = dcc.Store(id="origin-show-modal-trigger", data=None)

    return html.Div([modal1, modal2, store, trigger])
