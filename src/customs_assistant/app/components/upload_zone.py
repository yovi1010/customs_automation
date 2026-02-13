"""
Upload zone component for batch processing.
Multi-file upload with preview, removal, and optional text context.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc
from ..i18n import t


def _get_file_icon(filename: str) -> str:
    """Return emoji icon based on file type."""
    ext = filename.split('.')[-1].lower() if '.' in filename else ''
    icons = {
        'pdf': '📄', 'xlsx': '📊', 'xls': '📊', 'csv': '📋',
        'png': '🖼️', 'jpg': '🖼️', 'jpeg': '🖼️', 'gif': '🖼️', 'webp': '🖼️'
    }
    return icons.get(ext, '📎')


def create_upload_zone():
    """Create the file upload area with multi-file support and preview."""
    return html.Div([
        # Upload Area
        html.Div([
            dcc.Upload(
                id="batch-upload",
                children=html.Div([
                    html.Div("📂", style={"fontSize": "40px", "marginBottom": "10px"}),
                    html.H5(t("upload.drag_drop")),
                    html.P(t("upload.supports_formats"), className="text-muted small"),
                    dbc.Button(t("upload.select_files"), color="primary", outline=True, className="mt-2"),
                ]),
                style={
                    "width": "100%",
                    "minHeight": "180px",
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
                multiple=True  # Enable multi-file upload
            ),
        ]),
        
        # File Queue/Preview (hidden initially)
        html.Div(id="file-queue-container", children=[
            html.Div(id="file-queue-list", children=[], className="mb-2 mt-3"),
            html.Small(id="file-queue-count", className="text-muted"),
        ], style={"display": "none"}),
        
        # Store for queued files (list of {filename, content, preview})
        dcc.Store(id="queued-files-store", data=[]),
        
        # Additional Context (collapsible)
        html.Div([
            dbc.Collapse([
                html.Label(t("upload.add_context"), className="text-muted small mb-1"),
                dbc.Textarea(
                    id="batch-context-input",
                    placeholder=t("upload.placeholder_context"),
                    style={"height": "100px", "resize": "vertical"},
                    maxLength=2000,
                    className="mb-1"
                ),
                html.Small(t("upload.chars_count"), id="context-char-count", className="text-muted"),
            ], id="context-collapse", is_open=True),
        ], id="context-section", style={"display": "none"}),
        
        # Submit Button (hidden until files queued)
        html.Div([
            dbc.Button(
                [html.I(className="bi bi-play-fill me-2"), t("upload.start_processing")],
                id="batch-submit-btn",
                color="success",
                size="lg",
                className="w-100",
                disabled=True
            ),
        ], id="submit-section", style={"display": "none"}),
        
    ], className="mb-4")


def create_batch_progress_section():
    """Create the progress section for batch processing."""
    return html.Div([
        # Progress section (hidden initially)
        html.Div(id="upload-progress-container", children=[
            html.Div([
                html.Div([
                    html.Strong(
                        id="upload-filename",
                        style={"flex": "1", "minWidth": "0", "overflow": "hidden", "textOverflow": "ellipsis", "whiteSpace": "nowrap"}
                    ),
                    html.Span(
                        dbc.Spinner(size="sm", color="primary"),
                        id="progress-spinner",
                        style={"flexShrink": "0", "marginLeft": "12px"}
                    ),
                ], className="d-flex align-items-center", style={"gap": "8px"}),
                dbc.Progress(id="batch-progress", value=0, label="0%", striped=True, animated=True, className="mt-2"),
                html.P(id="batch-status-text", className="text-muted small mt-1"),
            ], className="mt-3 p-3 border rounded bg-light")
        ], style={"display": "none"}),
        
        # Store for job ID
        dcc.Store(id="batch-job-id"),
        dcc.Interval(id="batch-poll-interval", interval=1000, disabled=True),  # Faster polling for streaming
        
    ], className="mb-4")


def create_file_queue_item(filename: str, file_index: int, is_primary: bool = False, preview_src: str = None) -> html.Div:
    """Create a single file queue item with primary toggle, preview, and remove button."""
    icon = _get_file_icon(filename)
    
    # Preview thumbnail for images
    preview_content = []
    if preview_src:
        preview_content = [
            html.Img(
                src=preview_src,
                style={"width": "40px", "height": "40px", "objectFit": "cover", "borderRadius": "4px"},
                className="me-2"
            )
        ]
    
    # Document type badge
    doc_type_badge = dbc.Badge(
        f"📋 {t('upload.primary_invoice')}" if is_primary else f"📎 {t('upload.supporting_doc')}",
        color="primary" if is_primary else "secondary",
        className="me-2",
        style={"fontSize": "10px"}
    )
    
    return html.Div([
        # Left: Preview + filename
        html.Div([
            *preview_content,
            html.Span(icon, style={"fontSize": "18px"}, className="me-2") if not preview_src else None,
            html.Div([
                html.Span(filename, className="text-truncate d-block", style={"maxWidth": "180px", "fontSize": "13px"}),
                doc_type_badge,
            ]),
        ], className="d-flex align-items-center", style={"flex": "1"}),
        
        # Right: Primary toggle + remove
        html.Div([
            dbc.Button(
                t("upload.set_primary"),
                id={"type": "set-primary-btn", "index": file_index},
                color="outline-primary" if not is_primary else "primary",
                size="sm",
                className="me-2",
                style={"fontSize": "11px"},
                disabled=is_primary
            ),
            dbc.Button(
                "✕",
                id={"type": "remove-file-btn", "index": file_index},
                color="link",
                size="sm",
                className="text-danger p-0",
                style={"fontSize": "16px"}
            ),
        ], className="d-flex align-items-center"),
    ], className="d-flex justify-content-between align-items-center p-2 border rounded mb-2 bg-white")
