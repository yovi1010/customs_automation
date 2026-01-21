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
            "width": 55, 
            "sortable": True,
            "filter": True,
            "pinned": "left",
            "lockPinned": True
        },
        {
            "headerName": "Description", 
            "field": "description", 
            "editable": True, 
            "minWidth": 180,
            "flex": 2,
            "filter": True,
            "pinned": "left",
            "lockPinned": True
        },
        {
            "headerName": "TARIC", 
            "field": "taric_code", 
            "editable": True, 
            "width": 115,
            "cellEditor": "agTextCellEditor",
            "pinned": "left"
        },
        {
            "headerName": "Conf.", 
            "field": "classification_confidence", 
            "width": 90,
            "cellStyle": create_color_map()
        },
        {
            "headerName": "Origin", 
            "field": "origin_country", 
            "editable": True, 
            "width": 80,
        },
        {
            "headerName": "Pref?", 
            "field": "preference_eligible", 
            "width": 75,
            "valueFormatter": {"function": "params.value ? '✓ Yes' : '✗ No'"}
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
            "width": 110,
            "valueFormatter": {"function": """
                const v = params.value || '';
                const status = v.replace('ItemStatus.', '').toLowerCase();
                const icons = {success: '✓', error: '✗', warning: '⚠', pending: '○'};
                const labels = {success: 'Success', error: 'Error', warning: 'Warning', pending: 'Pending'};
                return (icons[status] || '') + ' ' + (labels[status] || status);
            """},
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value && (params.value == 'error' || params.value.includes('ERROR'))", "style": {"backgroundColor": "#f8d7da", "color": "#721c24", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'warning' || params.value.includes('WARNING'))", "style": {"backgroundColor": "#fff3cd", "color": "#856404", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'success' || params.value.includes('SUCCESS'))", "style": {"backgroundColor": "#d4edda", "color": "#155724", "fontWeight": "500"}},
                    {"condition": "params.value && (params.value == 'pending' || params.value.includes('PENDING'))", "style": {"backgroundColor": "#e2e3e5", "color": "#383d41"}}
                ]
            }
        },
        {
            "headerName": "⚠️ Clarification Needed",
            "field": "clarification_needed",
            "editable": True,
            "flex": 1.5,
            "minWidth": 180,
            "cellEditor": "agLargeTextCellEditor",
            "cellEditorParams": {"maxLength": 500, "rows": 3},
            "cellStyle": {
                "styleConditions": [
                    {"condition": "params.value && params.value.length > 0", "style": {"backgroundColor": "#fff3cd", "color": "#856404", "whiteSpace": "nowrap", "overflow": "hidden", "textOverflow": "ellipsis"}},
                ],
                "defaultStyle": {"whiteSpace": "nowrap", "overflow": "hidden", "textOverflow": "ellipsis"}
            },
            "tooltipField": "clarification_needed",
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
                "animateRows": False,  # Disable to prevent layout shifts
                "tooltipShowDelay": 500,
                "suppressRowHoverHighlight": False,
            },
            style={"height": "600px", "width": "100%"},
        )
    ], id="table-container")
