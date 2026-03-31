"""
OCR Verification Component for Batch Processing.
Side-by-side view: Original document + Editable OCR text.
Supports multiple files with tabbed interface.
Allows users to verify and correct OCR results before processing.
"""

from dash import html, dcc
import dash_bootstrap_components as dbc
from customs_assistant.app.i18n import t


def create_ocr_verification_panel():
    """
    Create the OCR verification panel with side-by-side view.
    Supports multiple files with tabbed navigation.
    
    Left: Original document (PDF viewer / image)
    Right: Editable OCR result (markdown/text)
    """
    return html.Div([
        # Header with file info and actions
        html.Div([
            html.Div([
                html.I(className="bi bi-files me-2"),
                html.Span(t("ocr.verify_docs"), id="ocr-header-title", className="fw-bold"),
                dbc.Badge("0/0", color="primary", className="ms-2", id="ocr-file-counter"),
            ], className="d-flex align-items-center"),
            html.Div([
                dbc.Button(
                    [html.I(className="bi bi-arrow-left me-1"), t("ocr.back")],
                    id="btn-ocr-back",
                    color="link",
                    size="sm",
                ),
                dbc.Button(
                    [html.I(className="bi bi-check-lg me-1"), t("ocr.confirm_all")],
                    id="btn-ocr-confirm",
                    color="success",
                    size="sm",
                    className="ms-2",
                ),
            ]),
        ], className="d-flex justify-content-between align-items-center mb-3 pb-2 border-bottom"),
        
        # File tabs (for multiple documents)
        html.Div([
            dbc.Tabs(
                id="ocr-file-tabs",
                active_tab="tab-0",
                children=[],  # Will be populated dynamically
                className="mb-3",
            ),
        ], id="ocr-tabs-container"),
        
        # View mode toggle
        html.Div([
            dbc.RadioItems(
                id="ocr-view-mode",
                options=[
                    {"label": f" {t('ocr.side_by_side')}", "value": "split"},
                    {"label": f" {t('ocr.doc_only')}", "value": "document"},
                    {"label": f" {t('ocr.text_only')}", "value": "text"},
                ],
                value="split",
                inline=True,
                className="mb-3",
            ),
        ]),
        
        # Current file name display
        html.Div([
            html.I(className="bi bi-file-earmark-text me-2"),
            html.Span("", id="ocr-verify-filename", className="fw-semibold"),
            dbc.Badge(t("ocr.complete"), color="success", className="ms-2", id="ocr-status-badge"),
        ], className="d-flex align-items-center mb-2"),
        
        # Main content: Side-by-side panels
        dbc.Row([
            # Left Panel: Original Document
            dbc.Col([
                html.Div([
                    html.Div([
                        html.I(className="bi bi-file-pdf me-2"),
                        html.Span(t("ocr.orig_doc"), className="fw-semibold"),
                    ], className="d-flex align-items-center mb-2"),
                    
                    # Document viewer container
                    html.Div([
                        html.Div(
                            id="ocr-document-viewer",
                            children=[
                                # Placeholder shown before any upload
                                html.Div([
                                    html.I(className="bi bi-file-earmark", style={"fontSize": "48px"}),
                                    html.P(t("ocr.upload_preview"), className="text-muted mt-2"),
                                ], id="ocr-placeholder", className="text-center text-muted py-5"),
                                # PDF iframe — src set by clientside callback via Blob URL
                                html.Iframe(
                                    id="ocr-pdf-iframe",
                                    style={
                                        "width": "100%",
                                        "height": "100%",
                                        "border": "none",
                                        "display": "none",
                                    },
                                ),
                                # Image preview
                                html.Img(
                                    id="ocr-img-viewer",
                                    style={
                                        "maxWidth": "100%",
                                        "maxHeight": "100%",
                                        "objectFit": "contain",
                                        "display": "none",
                                    },
                                ),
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
                        html.Span(t("ocr.extracted_text"), className="fw-semibold"),
                        dbc.Badge(t("ocr.editable"), color="info", className="ms-2", style={"fontSize": "10px"}),
                    ], className="d-flex align-items-center mb-2"),
                    
                    dbc.Alert(
                        [
                            html.I(className="bi bi-info-circle-fill me-2"),
                            html.Span(t("ocr.info_box")),
                        ],
                        color="info",
                        className="mb-2 p-2 small",
                    ),

                    # Editable text area
                    dbc.Textarea(
                        id="ocr-text-editor",
                        placeholder=t("ocr.placeholder"),
                        readonly=False,
                        style={
                            "height": "600px",
                            "fontFamily": "monospace",
                            "fontSize": "13px",
                            "resize": "none",
                            "whiteSpace": "pre-wrap",
                            "backgroundColor": "#ffffff",
                        },
                        className="mb-2",
                    ),
                    
                    # Character count and tips
                    html.Div([
                        html.Small("", id="ocr-char-count", className="text-muted"),
                        html.Small(" • ", className="text-muted"),
                        html.Small(t("ocr.edit_tip"), className="text-muted"),
                    ]),
                ], className="h-100"),
            ], md=6, id="ocr-text-col"),
        ], className="g-3"),
        
        # Validation warnings (if any)
        html.Div(id="ocr-validation-warnings", className="mt-3"),
        
        # Stores for multi-file support
        dcc.Store(id="ocr-all-results", data=[]),  # List of all OCR results: [{filename, text, doc_data, file_type, issues}, ...]
        dcc.Store(id="ocr-current-file-idx", data=0),  # Currently selected file index
        dcc.Store(id="ocr-raw-text", data=""),  # Original OCR text for current file (for reset)
        dcc.Store(id="ocr-current-page", data=1),
        dcc.Store(id="ocr-total-pages", data=1),
        dcc.Store(id="ocr-document-data", data=None),  # Base64 document data for current file
        dcc.Store(id="ocr-file-type", data=""),  # pdf, image, etc.
        dcc.Store(id="ocr-preview-dummy", data=""),  # Dummy output for clientside preview callback
        
    ], id="ocr-verification-panel", style={"display": "none"}, className="p-3")


def create_file_tab(index: int, filename: str, status: str = "success") -> dbc.Tab:
    """
    Create a tab for a single file in the multi-file verification view.
    
    Args:
        index: File index
        filename: Name of the file
        status: 'success', 'warning', or 'error'
    
    Returns:
        dbc.Tab component
    """
    icon_class = {
        "success": "bi-check-circle-fill text-success",
        "warning": "bi-exclamation-triangle-fill text-warning", 
        "error": "bi-x-circle-fill text-danger",
    }.get(status, "bi-circle text-muted")
    
    # Truncate long filenames
    display_name = filename if len(filename) <= 20 else filename[:17] + "..."
    
    return dbc.Tab(
        label=display_name,
        tab_id=f"tab-{index}",
        label_style={"fontSize": "13px"},
        children=[],  # Content is managed separately
    )


def create_ocr_loading_state():
    """Create loading indicator for OCR processing."""
    return html.Div([
        html.Div([
            dbc.Spinner(color="primary", size="lg"),
            html.H5(t("ocr.processing"), className="mt-3"),
            html.P(t("ocr.running"), className="text-muted", id="ocr-loading-status"),
            dbc.Progress(id="ocr-loading-progress", value=0, striped=True, animated=True, className="mt-3", style={"width": "300px"}),
            dcc.Interval(id="ocr-process-interval", interval=500, n_intervals=0, max_intervals=1, disabled=True),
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
            html.Strong(t("ocr.issues")),
        ], className="d-flex align-items-center mb-2"),
        html.Ul(warning_items, className="mb-0 ps-3"),
        html.Small(
            t("ocr.review_tip"),
            className="text-muted d-block mt-2"
        ),
    ], color="warning", dismissable=True)
