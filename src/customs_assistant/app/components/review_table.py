"""
Review table component using Dash AG Grid.
Enhanced with:
- Confidence summary header with counts
- Filter buttons for confidence levels
- Low confidence visual indicators
"""

from dash import html, dcc
import dash_ag_grid as dag
import dash_bootstrap_components as dbc
from ..i18n import t

def create_color_map():
    """Create styling rules for confidence scores. Always reflects confidence regardless of status."""
    return {
        "styleConditions": [
            {
                "condition": "params.value == 'high'",
                "style": {"backgroundColor": "#DCFCE7", "color": "#166534", "fontWeight": "bold"},
            },
            {
                "condition": "params.value == 'medium'",
                "style": {"backgroundColor": "#FEF9C3", "color": "#854D0E", "fontWeight": "bold"},
            },
            {
                "condition": "params.value == 'low'",
                "style": {"backgroundColor": "#FEE2E2", "color": "#991B1B", "fontWeight": "bold"},
            },
        ]
    }


def create_confidence_summary():
    """Create the confidence summary header with filter buttons."""
    return html.Div([
        # Summary stats row
        html.Div(id="confidence-summary-stats", children=[
            dbc.Card([
                dbc.CardBody([
                    html.Div([
                        html.Span("📊 ", style={"fontSize": "1.2rem"}),
                        html.Strong(t("table.processing_summary"), className="me-3"),
                    ], className="mb-2"),
                    html.Div([
                        html.Span([
                            dbc.Badge(f"✅ {t('table.high')}", color="success", className="me-1"),
                            html.Span(id="count-high", children="0", className="me-3"),
                        ]),
                        html.Span([
                            dbc.Badge(f"⚠️ {t('table.medium')}", color="warning", className="me-1"),
                            html.Span(id="count-medium", children="0", className="me-3"),
                        ]),
                        html.Span([
                            dbc.Badge(f"❌ {t('table.low')}", color="danger", className="me-1"),
                            html.Span(id="count-low", children="0", className="me-3"),
                        ]),
                        html.Span([
                            dbc.Badge(f"🔧 {t('table.needs_edit')}", color="info", className="me-1"),
                            html.Span(id="count-needs-edit", children="0"),
                        ]),
                    ], className="d-flex flex-wrap align-items-center"),
                ], className="py-2")
            ], className="mb-3 bg-light"),
        ], style={"display": "none"}),
        
        # Filter buttons row
        html.Div([
            dbc.ButtonGroup([
                dbc.Button([
                    f"{t('table.all')} (Alt+1) ",
                    dbc.Badge(id="filter-count-all", children="0", color="light", text_color="dark", className="ms-1")
                ], id="filter-all", color="secondary", outline=True, size="sm", active=True, className="px-2"),
                dbc.Button([
                    f"✅ {t('table.high')} (Alt+2) ",
                    dbc.Badge(id="filter-count-high", children="0", color="light", text_color="success", className="ms-1")
                ], id="filter-high", color="success", outline=True, size="sm", className="px-2"),
                dbc.Button([
                    f"⚠️ {t('table.medium')} (Alt+3) ",
                    dbc.Badge(id="filter-count-medium", children="0", color="light", text_color="warning", className="ms-1")
                ], id="filter-medium", color="warning", outline=True, size="sm", className="px-2"),
                dbc.Button([
                    f"❌ {t('table.low')} (Alt+4) ",
                    dbc.Badge(id="filter-count-low", children="0", color="light", text_color="danger", className="ms-1")
                ], id="filter-low", color="danger", outline=True, size="sm", className="px-2"),
                dbc.Button([
                    f"🔧 {t('table.needs_edit')} (Alt+5) ",
                    dbc.Badge(id="filter-count-edit", children="0", color="light", text_color="info", className="ms-1")
                ], id="filter-needs-edit", color="info", outline=True, size="sm", className="px-2"),
            ], className="mb-3"),
            
            # Hidden placeholder — button removed from UI, kept for callback compatibility
            html.Div(id="btn-review-low", style={"display": "none"}),
        ], id="filter-buttons-row", style={"display": "none"}),
        
        # Store for current filter
        dcc.Store(id="current-filter", data="all"),
        # Store for full unfiltered data
        dcc.Store(id="full-row-data", data=[]),
    ], className="mb-2")


def create_review_table():
    """Create the AG Grid review table."""
    
    columnDefs = [

        {
            "headerName": t("table.line_number"), 
            "field": "line_number", 
            "width": 55, 
            "sortable": True,
            "filter": True,
            "pinned": "left",
            "lockPinned": True
        },
        {
            "headerName": "",
            "width": 40,
            "checkboxSelection": True,
            "headerCheckboxSelection": True,
            "pinned": "left",
            "lockPinned": True,
            "suppressMenu": True,
            "sortable": False,
        },
        {
            "headerName": t("table.description"), 
            "field": "description", 
            "editable": True, 
            "minWidth": 180,
            "flex": 2,
            "filter": True,
            "pinned": "left",
            "lockPinned": True
        },
        {
            "headerName": t("table.taric"), 
            "field": "taric_code", 
            "editable": True, 
            "width": 115,
            "cellEditor": "agTextCellEditor",
            "pinned": "left",
            "cellStyle": {"fontFamily": "monospace", "letterSpacing": "0.5px"}
        },
        {
            "headerName": f"⚠️ {t('table.clarification_needed')}",
            "field": "clarification_needed",
            "editable": True,
            "flex": 2,
            "minWidth": 250,
            "wrapText": True,
            "autoHeight": True,
            "cellEditor": "agLargeTextCellEditor",
            "cellEditorParams": {"maxLength": 500, "rows": 3},
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value && params.value.length > 0", "style": {"backgroundColor": "#fff3cd", "color": "#856404", "whiteSpace": "normal", "lineHeight": "1.4", "paddingTop": "6px", "paddingBottom": "6px"}},
                ],
                "defaultStyle": {"whiteSpace": "nowrap", "overflow": "hidden", "textOverflow": "ellipsis"}
            },
            "tooltipField": "clarification_needed",
        },
        {
            "headerName": t("table.conf"), 
            "field": "classification_confidence", 
            "width": 90,
            "editable": True,
            "cellEditor": "agSelectCellEditor",
            "cellEditorParams": {"values": ["high", "medium", "low"]},
            "cellStyle": create_color_map(),
            "tooltipField": "confidence_reasoning",
        },
        {
            "headerName": t("table.origin"), 
            "field": "origin_country", 
            "editable": True, 
            "width": 80,
        },
        {
            "headerName": t("table.pref"), 
            "field": "preference_eligible", 
            "width": 75,
            "valueFormatter": {"function": f"params.value ? '✓ {t('table.yes')}' : '✗ {t('table.no')}'"}
        },
        {
            "headerName": t("table.value"), 
            "field": "invoice_value", 
            "editable": True, 
            "width": 100,
            "valueFormatter": {"function": "d3.format(',.2f')(params.value)"}
        },
        {
            "headerName": t("table.duty_rate"),
            "field": "duty_rate",
            "width": 130,
            "valueFormatter": {"function": "params.value == null ? 'N/A' : params.value === -1 ? '⚠ Check manually' : d3.format('.1f')(params.value) + '%'"},
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value === -1", "style": {"backgroundColor": "#f8d7da", "color": "#721c24", "fontWeight": "600", "fontStyle": "italic"}},
                ]
            }
        },
        {
            "headerName": t("table.duty_amount"),
            "field": "duty_amount",
            "width": 100,
            "valueFormatter": {"function": "params.value == null ? '—' : d3.format(',.2f')(params.value)"}
        },
        {
            "headerName": t("table.status"), 
            "field": "status", 
            "width": 110,
            "valueFormatter": {"function": f"""
                const v = params.value || '';
                const status = v.replace('ItemStatus.', '').toLowerCase();
                const icons = {{success: '\u2713', error: '\u2717', warning: '\u26a0', pending: '\u25cb', reclassifying: '', reviewed: '\u2713'}};
                const labels = {{success: '{t('table.status_success')}', error: '{t('table.status_error')}', warning: '{t('table.status_warning')}', pending: '{t('table.status_pending')}', reclassifying: 'Processing...', reviewed: 'Reviewed'}};
                return (icons[status] ? icons[status] + ' ' : '') + (labels[status] || status);
            """},
            "cellClassRules": {
                "status-reclassifying": "params.value === 'reclassifying'"
            },
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value && (params.value == 'error' || params.value.includes('ERROR'))", "style": {"backgroundColor": "#FEE2E2", "color": "#991B1B", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'warning' || params.value.includes('WARNING'))", "style": {"backgroundColor": "#FEF9C3", "color": "#854D0E", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'success' || params.value.includes('SUCCESS'))", "style": {"backgroundColor": "#DCFCE7", "color": "#166534", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'pending' || params.value.includes('PENDING'))", "style": {"backgroundColor": "#F1F5F9", "color": "#64748B"}},
                    {"condition": "params.value === 'reclassifying'", "style": {"backgroundColor": "#FEF9C3", "color": "#854D0E", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'reviewed' || params.value.includes('REVIEWED'))", "style": {"backgroundColor": "#EFF6FF", "color": "#2563EB", "fontWeight": "500"}}
                ]
            }
        },
    ]

    return html.Div([
        # Confidence summary and filter buttons
        create_confidence_summary(),

        html.Div(
            html.Small([
                html.I(className="bi bi-info-circle me-1"),
                "Tip: Select rows using checkboxes for bulk actions"
            ], className="text-muted"),
            id="selection-hint",
            className="mb-2",
        ),
        
        # Bulk actions toolbar (initially hidden)
        html.Div([
            html.Span("Selected items: ", className="me-2 fw-bold"),
            html.Span(id="bulk-selected-count", className="me-3"),
            dbc.ButtonGroup([
                dbc.Button([html.I(className="bi bi-check2-all me-2"), "Mark all reviewed"], id="btn-bulk-review", color="success", size="sm", outline=True),
                dbc.Button([html.I(className="bi bi-globe me-2"), "Set origin for all"], id="btn-bulk-origin", color="primary", size="sm", outline=True),
                dbc.Button([html.I(className="bi bi-arrow-repeat me-2"), "Re-classify selected"], id="btn-bulk-reclassify", color="warning", size="sm", outline=True),
            ]),
        ], id="bulk-actions-toolbar", className="mb-2 p-2 bg-light border rounded align-items-center", style={"display": "none"}),

        # AG Grid table
        dag.AgGrid(
            id="batch-review-table",
            columnDefs=columnDefs,
            rowData=[], # Initial empty data
            getRowId="params.data.line_number",  # Persist selection across data updates
            className="ag-theme-alpine",
            columnSize="sizeToFit",
            dashGridOptions={
                "rowSelection": "multiple",
                "animateRows": False,  # Disable to prevent layout shifts
                "tooltipShowDelay": 500,
                "suppressRowHoverHighlight": False,
                "getRowStyle": {
                    "function": """
                        function(params) {
                            if (params.data && params.data.classification_confidence === 'low') {
                                return {
                                    'borderLeft': '4px solid #991B1B',
                                    'backgroundColor': '#FEE2E2'
                                };
                            }
                            if (params.data && params.data.classification_confidence === 'medium') {
                                return {
                                    'borderLeft': '4px solid #854D0E',
                                    'backgroundColor': '#FEF9C3'
                                };
                            }
                            if (params.data && params.data.clarification_needed && params.data.clarification_needed.length > 0) {
                                return {
                                    'backgroundColor': '#FEF9C3',
                                    'borderLeft': '4px solid #854D0E'
                                };
                            }
                            return null;
                        }
                    """
                }
            },
            style={"height": "600px", "width": "100%"},
        ),
        
        # Re-classify modal for inline clarification workflow
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(t("modal.provide_clarification"))),
            dbc.ModalBody([
                html.Div(id="reclassify-item-info", className="mb-3"),
                html.Div([
                    html.Strong(t("modal.whats_needed") + " "),
                    html.Span(id="reclassify-clarification-text", className="text-warning"),
                ], className="mb-3 p-2 bg-warning bg-opacity-10 rounded"),
                dbc.Label(t("modal.add_more_details")),
                dbc.Textarea(
                    id="reclassify-additional-context",
                    placeholder=t("modal.placeholder_context"),
                    style={"height": "80px"},
                    className="mb-3"
                ),
                # Structured fields for better classification
                html.Hr(),
                html.Small(t("modal.structured_details"), className="text-muted d-block mb-2"),
                dbc.Row([
                    dbc.Col([
                        dbc.Label(t("modal.material"), className="small fw-bold"),
                        dbc.Input(
                            id="reclassify-material",
                            placeholder=t("modal.placeholder_material"),
                            size="sm",
                        ),
                    ], md=6),
                    dbc.Col([
                        dbc.Label(t("modal.intended_use"), className="small fw-bold"),
                        dbc.Input(
                            id="reclassify-intended-use",
                            placeholder=t("modal.placeholder_intended_use"),
                            size="sm",
                        ),
                    ], md=6),
                ], className="mb-2"),
                dbc.Row([
                    dbc.Col([
                        dbc.Label(t("modal.origin_country"), className="small fw-bold"),
                        dbc.Input(
                            id="reclassify-origin-country",
                            placeholder=t("modal.placeholder_origin_country"),
                            size="sm",
                        ),
                    ], md=6),
                ], className="mb-3"),
            ]),
            dbc.ModalFooter([
                dbc.Button(t("modal.skip"), id="btn-reclassify-skip", color="secondary", outline=True),
                dbc.Button(t("modal.accept"), id="btn-reclassify-accept", color="warning", outline=True),
                dbc.Button([
                    html.Span(dbc.Spinner(size="sm"), id="reclassify-spinner", style={"display": "none"}),
                    f" {t('modal.reclassify')}"
                ], id="btn-reclassify-submit", color="primary"),
            ]),
        ], id="reclassify-modal", is_open=False, centered=True),
        
        # Store for item being reclassified
        dcc.Store(id="reclassify-item-store", data=None),
        dcc.Store(id="reclassify-request-queue", data=None),
        
        # Pre-export validation modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle(t("modal.export_checklist"))),
            dbc.ModalBody([
                html.Div(id="export-checklist-content"),
                dbc.Checkbox(
                    id="export-confirm-reviewed",
                    label=t("modal.reviewed_low_conf"),
                    className="mt-3"
                ),
            ]),
            dbc.ModalFooter([
                dbc.Button(t("modal.cancel"), id="btn-export-cancel", color="secondary", outline=True),
                dbc.Button(t("modal.export_filtered"), id="btn-export-filtered", color="warning", outline=True),
                dbc.Button(t("modal.export_all"), id="btn-export-all-flagged", color="primary"),
            ]),
        ], id="export-validation-modal", is_open=False, centered=True),
        
        # Toast for reclassification feedback
        dbc.Toast(
            id="reclassify-feedback-toast",
            header=t("modal.reclassification_complete"),
            is_open=False,
            dismissable=True,
            duration=6000,
            icon="success",
            style={"position": "fixed", "top": 20, "right": 20, "width": 380, "zIndex": 9999},
        ),

        # Bulk origin modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle("Set Origin for Selected Items")),
            dbc.ModalBody([
                dbc.Label("Country of Origin"),
                dbc.Input(id="bulk-origin-input", placeholder="e.g. CN, US, DE", type="text"),
            ]),
            dbc.ModalFooter([
                dbc.Button("Cancel", id="btn-bulk-origin-cancel", color="secondary", outline=True),
                dbc.Button("Apply", id="btn-bulk-origin-submit", color="primary"),
            ]),
        ], id="bulk-origin-modal", is_open=False, centered=True),

        # Toast for general batch actions
        dbc.Toast(
            id="batch-toast",
            is_open=False,
            dismissable=True,
            duration=4000,
            style={"position": "fixed", "top": 20, "right": 20, "width": 380, "zIndex": 9999},
        ),
        
    ], id="table-container")
