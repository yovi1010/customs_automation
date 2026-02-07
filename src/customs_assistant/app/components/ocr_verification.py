"""
OCR Verification Component for Batch Processing.
Side-by-side view: Original document + Editable OCR text.
Allows users to verify and correct OCR results before processing.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc


def create_ocr_verification_panel():
    """
    Create the OCR verification panel with side-by-side view.
    
    Left: Original document (PDF viewer / image)
    Right: Editable OCR result (markdown/text)
    """
    return html.Div([
        # Header with file info and actions
        html.Div([
            html.Div([
                html.I(className="bi bi-file-earmark-text me-2"),
                html.Span("", id="ocr-verify-filename", className="fw-bold"),
                dbc.Badge("OCR Complete", color="success", className="ms-2", id="ocr-status-badge"),
            ], className="d-flex align-items-center"),
            html.Div([
                dbc.Button(
                    [html.I(className="bi bi-arrow-left me-1"), "Back"],
                    id="btn-ocr-back",
                    color="link",
                    size="sm",
                ),
                dbc.Button(
                    [html.I(className="bi bi-check-lg me-1"), "Confirm & Process"],
                    id="btn-ocr-confirm",
                    color="success",
                    size="sm",
                    className="ms-2",
                ),
            ]),
        ], className="d-flex justify-content-between align-items-center mb-3 pb-2 border-bottom"),
        
        # View mode toggle
        html.Div([
            dbc.RadioItems(
                id="ocr-view-mode",
                options=[
                    {"label": " Side by Side", "value": "split"},
                    {"label": " Document Only", "value": "document"},
                    {"label": " Text Only", "value": "text"},
                ],
                value="split",
                inline=True,
                className="mb-3",
            ),
        ]),
        
        # Main content: Side-by-side panels
        dbc.Row([
            # Left Panel: Original Document
            dbc.Col([
                html.Div([
                    html.Div([
                        html.I(className="bi bi-file-pdf me-2"),
                        html.Span("Original Document", className="fw-semibold"),
                    ], className="d-flex align-items-center mb-2"),
                    
                    # Document viewer container
                    html.Div([
                        # PDF embed or image display
                        html.Div(
                            id="ocr-document-viewer",
                            children=[
                                html.Div([
                                    html.I(className="bi bi-file-earmark", style={"fontSize": "48px"}),
                                    html.P("Upload a document to preview", className="text-muted mt-2"),
                                ], className="text-center text-muted py-5")
                            ],
                            style={
                                "height": "600px",
                                "overflow": "auto",
                                "border": "1px solid #dee2e6",
                                "borderRadius": "8px",
                                "backgroundColor": "#f8f9fa",
                            }
                        ),
                        
                        # Page navigation (for multi-page docs)
                        html.Div([
                            dbc.ButtonGroup([
                                dbc.Button(html.I(className="bi bi-chevron-left"), id="btn-prev-page", size="sm", outline=True),
                                html.Span("Page 1 of 1", id="ocr-page-indicator", className="mx-3 align-self-center small"),
                                dbc.Button(html.I(className="bi bi-chevron-right"), id="btn-next-page", size="sm", outline=True),
                            ], className="mt-2"),
                        ], id="page-nav-container", className="text-center", style={"display": "none"}),
                    ]),
                ], className="h-100"),
            ], md=6, id="ocr-document-col"),
            
            # Right Panel: OCR Text (Editable)
            dbc.Col([
                html.Div([
                    html.Div([
                        html.I(className="bi bi-body-text me-2"),
                        html.Span("Extracted Text", className="fw-semibold"),
                        dbc.Badge("Editable", color="info", className="ms-2", style={"fontSize": "10px"}),
                    ], className="d-flex align-items-center mb-2"),
                    
                    # Editable text area
                    dbc.Textarea(
                        id="ocr-text-editor",
                        placeholder="OCR text will appear here...",
                        style={
                            "height": "600px",
                            "fontFamily": "monospace",
                            "fontSize": "13px",
                            "resize": "none",
                            "whiteSpace": "pre-wrap",
                        },
                        className="mb-2",
                    ),
                    
                    # Character count and tips
                    html.Div([
                        html.Small("", id="ocr-char-count", className="text-muted"),
                        html.Small(" • ", className="text-muted"),
                        html.Small("Edit directly to correct OCR errors", className="text-muted"),
                    ]),
                ], className="h-100"),
            ], md=6, id="ocr-text-col"),
        ], className="g-3"),
        
        # Validation warnings (if any)
        html.Div(id="ocr-validation-warnings", className="mt-3"),
        
        # Stores
        dcc.Store(id="ocr-raw-text", data=""),  # Original OCR text (for reset)
        dcc.Store(id="ocr-current-page", data=1),
        dcc.Store(id="ocr-total-pages", data=1),
        dcc.Store(id="ocr-document-data", data=None),  # Base64 document data
        dcc.Store(id="ocr-file-type", data=""),  # pdf, image, etc.
        
    ], id="ocr-verification-panel", style={"display": "none"}, className="p-3")


def create_ocr_loading_state():
    """Create loading indicator for OCR processing."""
    return html.Div([
        html.Div([
            dbc.Spinner(color="primary", size="lg"),
            html.H5("Processing document...", className="mt-3"),
            html.P("Running OCR to extract text", className="text-muted", id="ocr-loading-status"),
            dbc.Progress(id="ocr-loading-progress", value=0, striped=True, animated=True, className="mt-3", style={"width": "300px"}),
        ], className="text-center py-5"),
    ], id="ocr-loading-container", style={"display": "none"})


def create_document_preview(file_content: str, file_type: str, filename: str) -> html.Div:
    """
    Create appropriate preview based on file type.
    
    Args:
        file_content: Base64 encoded file content
        file_type: 'pdf' or 'image'
        filename: Original filename
    
    Returns:
        Dash component for document preview
    """
    if file_type == "pdf":
        # Embed PDF viewer
        return html.Iframe(
            src=f"data:application/pdf;base64,{file_content}",
            style={
                "width": "100%",
                "height": "100%",
                "border": "none",
            }
        )
    elif file_type in ("png", "jpg", "jpeg", "gif", "webp"):
        # Image preview
        mime_type = "image/png" if file_type == "png" else f"image/{file_type}"
        return html.Img(
            src=f"data:{mime_type};base64,{file_content}",
            style={
                "maxWidth": "100%",
                "maxHeight": "100%",
                "objectFit": "contain",
            }
        )
    else:
        # Unsupported type
        return html.Div([
            html.I(className="bi bi-file-earmark-x", style={"fontSize": "48px"}),
            html.P(f"Preview not available for {file_type} files", className="text-muted mt-2"),
        ], className="text-center text-muted py-5")


def create_validation_warning(issues: list[str]) -> html.Div:
    """
    Create validation warning alerts for OCR issues.
    
    Args:
        issues: List of validation issue strings
    
    Returns:
        Alert component with warnings
    """
    if not issues:
        return html.Div()
    
    warning_items = [
        html.Li(issue, className="small") for issue in issues
    ]
    
    return dbc.Alert([
        html.Div([
            html.I(className="bi bi-exclamation-triangle me-2"),
            html.Strong("Potential Issues Detected"),
        ], className="d-flex align-items-center mb-2"),
        html.Ul(warning_items, className="mb-0 ps-3"),
        html.Small(
            "Please review and correct the extracted text if needed.",
            className="text-muted d-block mt-2"
        ),
    ], color="warning", dismissable=True)
