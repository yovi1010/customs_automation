"""
Detail side panel component.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc

def create_detail_panel():
    """Create the collapsible side panel for item details."""
    return dbc.Offcanvas(
        html.Div([
            # Header content
            html.Div([
                 html.H4(id="detail-title", children="Item Details"),
                 html.P(id="detail-subtitle", className="text-muted"),
            ], className="mb-3"),
            
            # Accordion for sections
            dbc.Accordion([
                dbc.AccordionItem(
                    [
                        html.P(id="detail-classification-reasoning"),
                        html.Div(id="detail-legal-notes"),
                    ],
                    title="🔍 Classification Logic",
                    item_id="item-classification"
                ),
                dbc.AccordionItem(
                    [
                        html.H6("Origin Rule Applied:"),
                        html.P(id="detail-origin-rule"),
                        html.H6("Required Documents:"),
                        html.Ul(id="detail-origin-docs"),
                        html.H6("Reasoning:"),
                         html.P(id="detail-origin-reasoning", className="small text-muted"),
                    ],
                    title="🌍 Origin Analysis",
                    item_id="item-origin"
                ),
                dbc.AccordionItem(
                    [
                        dbc.Row([
                            dbc.Col(html.Strong("Invoice Value:")),
                            dbc.Col(id="detail-val-invoice")
                        ]),
                        dbc.Row([
                            dbc.Col(html.Strong("Duty Rate:")),
                            dbc.Col(id="detail-val-rate")
                        ]),
                        dbc.Row([
                            dbc.Col(html.Strong("Calculated Duty:")),
                            dbc.Col(id="detail-val-duty")
                        ]),
                        html.Hr(),
                        dbc.Row([
                            dbc.Col(html.Strong("Total Landed Cost:")),
                            dbc.Col(id="detail-val-total", className="text-success fw-bold")
                        ]),
                    ],
                    title="💰 Valuation & Duty",
                    item_id="item-valuation"
                ),
                 dbc.AccordionItem(
                    [
                        html.Div(id="detail-errors", className="text-danger")
                    ],
                    title="⚠️ Errors / Warnings",
                    item_id="item-errors"
                ),
            ], start_collapsed=False),
            
            html.Hr(),
            dbc.Button("Apply Changes", id="btn-save-detail", color="primary", className="w-100", disabled=True),
            
        ]),
        id="detail-panel",
        title="Item Analysis",
        is_open=False,
        placement="end",
        scrollable=True,
        backdrop=False, # Allow interacting with table while open? Maybe better backdrop=True for mobile, but False for desktop workflow.
        style={"width": "400px"}
    )
