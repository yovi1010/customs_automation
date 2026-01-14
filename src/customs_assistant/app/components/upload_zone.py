"""
Upload zone component for batch processing.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc

def create_upload_zone():
    """Create the file upload area."""
    return html.Div([
        dcc.Upload(
            id="batch-upload",
            children=html.Div([
                html.Div("📂", style={"fontSize": "40px", "marginBottom": "10px"}),
                html.H5("Drag and Drop Invoice"),
                html.P("Supports PDF, Excel, CSV, or Image (relying on OCR)", className="text-muted"),
                dbc.Button("Select File", color="primary", outline=True, className="mt-2"),
            ]),
            style={
                "width": "100%",
                "height": "250px",
                "lineHeight": "normal",
                "borderWidth": "2px",
                "borderStyle": "dashed",
                "borderRadius": "10px",
                "textAlign": "center",
                "display": "flex",
                "flexDirection": "column",
                "justifyContent": "center",
                "alignItems": "center",
                "borderColor": "#dee2e6",
                "backgroundColor": "#f8f9fa",
                "cursor": "pointer",
            },
            # Allow multiple files? No, single invoice for now
            multiple=False
        ),
        
        # Progress section (hidden initially)
        html.Div(id="upload-progress-container", children=[
            html.Div([
                html.Strong(id="upload-filename"),
                dbc.Progress(id="batch-progress", value=0, label="0%", striped=True, animated=True, className="mt-2"),
                html.P(id="batch-status-text", className="text-muted small mt-1"),
            ], className="mt-3 p-3 border rounded bg-light")
        ], style={"display": "none"}),
        
        # Store for job ID
        dcc.Store(id="batch-job-id"),
        dcc.Interval(id="batch-poll-interval", interval=2000, disabled=True),
        
    ], className="mb-4")
