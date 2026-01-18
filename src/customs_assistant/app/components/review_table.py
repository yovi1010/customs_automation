"""
Review table component using Dash AG Grid.
"""

from dash import html
import dash_ag_grid as dag
import dash_bootstrap_components as dbc

def create_color_map():
    """Create styling rules for confidence scores."""
    return {
        "styleConditions": [
            {
                "condition": "params.value == 'high'",
                "style": {"backgroundColor": "#d4edda", "color": "#155724", "fontWeight": "bold"},
            },
            {
                "condition": "params.value == 'medium'",
                "style": {"backgroundColor": "#fff3cd", "color": "#856404", "fontWeight": "bold"},
            },
            {
                "condition": "params.value == 'low'",
                "style": {"backgroundColor": "#f8d7da", "color": "#721c24", "fontWeight": "bold"},
            },
        ]
    }

def create_review_table():
    """Create the AG Grid review table."""
    
    columnDefs = [
        {
            "headerName": "#", 
            "field": "line_number", 
            "width": 60, 
            "sortable": True,
            "filter": True
        },
        {
            "headerName": "Description", 
            "field": "description", 
            "editable": True, 
            "flex": 2,
            "filter": True
        },
        {
            "headerName": "TARIC", 
            "field": "taric_code", 
            "editable": True, 
            "width": 120,
            "cellEditor": "agTextCellEditor"
        },
        {
            "headerName": "Origin", 
            "field": "origin_country", 
            "editable": True, 
            "width": 90,
        },
        {
            "headerName": "Pref?", 
            "field": "preference_eligible", 
            "width": 90,
            "cellRenderer": "markdown" # Simplified or custom renderer
        },
        {
            "headerName": "Conf.", 
            "field": "classification_confidence", 
            "width": 100,
            "cellStyle": create_color_map()
        },
        {
            "headerName": "Value", 
            "field": "invoice_value", 
            "editable": True, 
            "width": 100,
            "valueFormatter": {"function": "d3.format(',.2f')(params.value)"}
        },
        {
            "headerName": "Duty Rate", 
            "field": "duty_rate", 
            "width": 100,
            "valueFormatter": {"function": "params.value == null ? 'N/A' : d3.format('.1f')(params.value) + '%'"}
        },
        {
            "headerName": "Duty €", 
            "field": "duty_amount", 
            "width": 100,
            "valueFormatter": {"function": "d3.format(',.2f')(params.value)"}
        },
        {
            "headerName": "Status", 
            "field": "status", 
            "width": 100,
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value == 'error' || params.value == 'ItemStatus.ERROR'", "style": {"backgroundColor": "#f8d7da", "color": "#721c24"}},
                    {"condition": "params.value == 'warning' || params.value == 'ItemStatus.WARNING'", "style": {"backgroundColor": "#fff3cd", "color": "#856404"}},
                    {"condition": "params.value == 'success' || params.value == 'ItemStatus.SUCCESS'", "style": {"backgroundColor": "#d4edda", "color": "#155724"}},
                    {"condition": "params.value == 'pending' || params.value == 'ItemStatus.PENDING'", "style": {"backgroundColor": "#e2e3e5", "color": "#383d41"}}
                ]
            }
        },
        {
            "headerName": "⚠️ Clarification Needed",
            "field": "clarification_needed",
            "editable": True,
            "flex": 1.5,
            "cellEditor": "agLargeTextCellEditor",
            "cellEditorParams": {"maxLength": 500, "rows": 3},
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value && params.value.length > 0", "style": {"backgroundColor": "#fff3cd", "color": "#856404"}},
                ]
            },
            "tooltipField": "clarification_needed",
            "wrapText": True,
            "autoHeight": True,
        },
    ]

    return html.Div([
        dag.AgGrid(
            id="batch-review-table",
            columnDefs=columnDefs,
            rowData=[], # Initial empty data
            className="ag-theme-alpine",
            columnSize="sizeToFit",
            dashGridOptions={
                "rowSelection": "single", 
                "animateRows": True,
                "tooltipShowDelay": 500,
            },
            style={"height": "600px", "width": "100%"},
        )
    ], id="table-container")
