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
                        html.Div([
                            html.Div([
                                html.Strong("Confidence: "),
                                html.Span(id="detail-confidence-badge"),
                            ], className="mb-2"),
                            html.H6("Reasoning", className="mt-3"),
                            html.P(id="detail-classification-reasoning", className="text-muted"),
                            html.H6("Legal Notes Applied", className="mt-3"),
                            html.Div(id="detail-legal-notes"),
                        ])
                    ],
                    title="🔍 Classification Logic",
                    item_id="item-classification"
                ),
                dbc.AccordionItem(
                    [
                        html.H6("Origin & Preference Status"),
                        html.Div(id="detail-origin-rule", className="mb-3"),
                        html.H6("Required Documents"),
                        html.Div(id="detail-origin-docs", className="mb-3"),
                        html.H6("Analysis"),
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
                        html.Div(id="detail-errors")
                    ],
                    title="⚠️ Errors / Clarifications",
                    item_id="item-errors"
                ),
            ], start_collapsed=False),
            
            # Note: Edits are auto-saved in the table. This panel is read-only context.
            html.Small("💡 Tip: Edit values directly in the table—changes save automatically.", className="text-muted d-block mt-3"),
            
        ]),
        id="detail-panel",
        title="Item Analysis",
        is_open=False,
        placement="end",
        scrollable=True,
        backdrop=False, # Allow interacting with table while open? Maybe better backdrop=True for mobile, but False for desktop workflow.
        style={"width": "400px"}
    )
