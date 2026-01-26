"""
Detail side panel component.
Enhanced with:
- Inline clarification workflow
- Re-classify action button
- Improved error/clarification display
"""

from dash import html, dcc
import dash_bootstrap_components as dbc

def create_detail_panel():
    """Create the collapsible side panel for item details."""
    return dbc.Offcanvas(
        html.Div([
            # Header content with status indicator
            html.Div([
                html.Div([
                    html.H4(id="detail-title", children="Item Details", className="mb-0"),
                    html.Span(id="detail-status-badge", className="ms-2"),
                ], className="d-flex align-items-center"),
                html.P(id="detail-subtitle", className="text-muted mb-0"),
            ], className="mb-3"),
            
            # Clarification Alert (shown only when needed)
            html.Div(id="detail-clarification-alert", children=[
                dbc.Alert([
                    html.Div([
                        html.I(className="bi bi-exclamation-triangle me-2"),
                        html.Strong("Clarification Needed"),
                    ], className="mb-2"),
                    html.P(id="detail-clarification-text", className="small mb-2"),
                    html.Div([
                        dbc.Button(
                            [html.I(className="bi bi-pencil me-1"), "Add Details"],
                            id="btn-detail-add-context",
                            color="warning",
                            size="sm",
                            outline=True,
                            className="me-2"
                        ),
                        dbc.Button(
                            [html.I(className="bi bi-check me-1"), "Accept as-is"],
                            id="btn-detail-accept",
                            color="secondary",
                            size="sm",
                            outline=True,
                        ),
                    ]),
                ], color="warning", className="mb-3"),
            ], style={"display": "none"}),
            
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
                            html.P(id="detail-classification-reasoning", className="text-muted small"),
                            html.H6("Legal Notes Applied", className="mt-3"),
                            html.Div(id="detail-legal-notes"),
                            # Re-classify button
                            html.Div([
                                dbc.Button(
                                    [html.I(className="bi bi-arrow-repeat me-1"), "Re-classify with new info"],
                                    id="btn-detail-reclassify",
                                    color="primary",
                                    size="sm",
                                    outline=True,
                                    className="mt-3 w-100"
                                ),
                            ], id="detail-reclassify-section"),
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
                            dbc.Col(html.Strong("Invoice Value:"), width=6),
                            dbc.Col(id="detail-val-invoice", width=6)
                        ], className="mb-1"),
                        dbc.Row([
                            dbc.Col(html.Strong("Duty Rate:"), width=6),
                            dbc.Col(id="detail-val-rate", width=6)
                        ], className="mb-1"),
                        dbc.Row([
                            dbc.Col(html.Strong("Calculated Duty:"), width=6),
                            dbc.Col(id="detail-val-duty", width=6)
                        ], className="mb-1"),
                        html.Hr(),
                        dbc.Row([
                            dbc.Col(html.Strong("Total Landed Cost:"), width=6),
                            dbc.Col(id="detail-val-total", className="text-success fw-bold", width=6)
                        ]),
                    ],
                    title="💰 Valuation & Duty",
                    item_id="item-valuation"
                ),
                dbc.AccordionItem(
                    [
                        html.Div(id="detail-errors"),
                        # Quick action buttons for errors
                        html.Div(id="detail-error-actions", className="mt-3"),
                    ],
                    title="⚠️ Errors / Clarifications",
                    item_id="item-errors"
                ),
            ], start_collapsed=False, always_open=True),
            
            # Action bar at bottom
            html.Div([
                html.Hr(),
                html.Div([
                    dbc.Button(
                        [html.I(className="bi bi-check-circle me-1"), "Mark as Reviewed"],
                        id="btn-detail-mark-reviewed",
                        color="success",
                        size="sm",
                        className="w-100"
                    ),
                ], className="d-grid gap-2"),
            ], className="mt-3"),
            
            html.Small("💡 Tip: Edit values directly in the table—changes save automatically.", className="text-muted d-block mt-3"),
            
            # Store for selected item data
            dcc.Store(id="detail-selected-item", data=None),
            
        ]),
        id="detail-panel",
        title="Item Analysis",
        is_open=False,
        placement="end",
        scrollable=True,
        backdrop=False,
        style={"width": "420px"}
    )
