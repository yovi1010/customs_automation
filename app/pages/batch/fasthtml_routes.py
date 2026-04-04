from fasthtml.common import *
from app.i18n import t

# Bootstrap Helper Components
Card = lambda *c, **kwargs: Div(*c, cls=f"card {kwargs.get('cls', '')}", **{k: v for k, v in kwargs.items() if k != 'cls'})
CardHeader = lambda *c, **kwargs: Div(*c, cls=f"card-header {kwargs.get('cls', '')}", **{k: v for k, v in kwargs.items() if k != 'cls'})
CardBody = lambda *c, **kwargs: Div(*c, cls=f"card-body {kwargs.get('cls', '')}", **{k: v for k, v in kwargs.items() if k != 'cls'})

# Database for batch files
db = database('data/batch_files.db')
batch_files = db.t.batch_files
if batch_files not in db.t:
    batch_files.create(
        id=int, 
        filename=str, 
        content=bytes, 
        is_primary=bool, 
        pk='id'
    )

def get_file_icon(filename: str) -> str:
    ext = filename.split('.')[-1].lower() if '.' in filename else ''
    icons = {
        'pdf': '📄', 'xlsx': '📊', 'xls': '📊', 'csv': '📋',
        'png': '🖼️', 'jpg': '🖼️', 'jpeg': '🖼️', 'gif': '🖼️', 'webp': '🖼️'
    }
    return icons.get(ext, '📎')

def ReviewTable(job_id, items, filter_mode="all"):
    """HTML table version of the Dash AG Grid review table."""
    def ConfidenceClass(conf):
        if conf == "high": return "bg-success text-white"
        if conf == "medium": return "bg-warning text-dark"
        if conf == "low": return "bg-danger text-white"
        return "bg-secondary text-white"

    if not items:
        return Div()

def ConfidenceSummary(items):
    high = sum(1 for i in items if getattr(i, 'classification_confidence', None) == "high" or (isinstance(i, dict) and i.get('classification_confidence') == "high"))
    medium = sum(1 for i in items if getattr(i, 'classification_confidence', None) == "medium" or (isinstance(i, dict) and i.get('classification_confidence') == "medium"))
    low = sum(1 for i in items if getattr(i, 'classification_confidence', None) == "low" or (isinstance(i, dict) and i.get('classification_confidence') == "low"))
    total = len(items)
    
    return Div(
        Div(
            H6("📊 Processing Summary", cls="mb-2"),
            Div(
                Span(f"✅ High {high}", cls="badge bg-success me-2"),
                Span(f"⚠️ Medium {medium}", cls="badge bg-warning text-dark me-2"),
                Span(f"❌ Low {low}", cls="badge bg-danger me-2"),
                cls="d-flex"
            ),
            cls="card card-body bg-light mb-3"
        ),
        Div(
            Button(f"All ({total})", cls="btn btn-outline-secondary btn-sm me-1 active"),
            Button(f"✅ High ({high})", cls="btn btn-outline-success btn-sm me-1"),
            Button(f"⚠️ Medium ({medium})", cls="btn btn-outline-warning btn-sm me-1"),
            Button(f"❌ Low ({low})", cls="btn btn-outline-danger btn-sm me-1"),
            cls="btn-group mb-3"
        )
    )

def ReviewTable(job_id, items, filter_mode="all"):
    """HTML table version of the Dash AG Grid review table."""
    def ConfidenceClass(conf):
        if conf == "high": return "bg-success text-white"
        if conf == "medium": return "bg-warning text-dark"
        if conf == "low": return "bg-danger text-white"
        return "bg-secondary text-white"

    if not items:
        return Div()

    rows = []
    for idx, item in enumerate(items):
        # Provide fallback extraction
        d = item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
        conf = d.get('classification_confidence', 'N/A')
        if hasattr(conf, 'value'): conf = conf.value
        
        # Filter logic
        if filter_mode != "all" and filter_mode != conf:
            continue
            
        # highlight row if low confidence
        row_cls = "table-danger" if conf == "low" else "table-warning" if conf == "medium" else ""
            
        rows.append(Tr(
            Td(d.get('line_number', '')),
            Td(d.get('description', ''), cls="text-truncate", style="max-width: 200px;"),
            Td(d.get('taric_code', ''), style="font-family: monospace;"),
            Td(Span(conf.upper(), cls=f"badge {ConfidenceClass(conf)}")),
            Td(d.get('origin_country', '')),
            Td(d.get('invoice_value', '')),
            cls=row_cls,
            hx_get=f"/batch/item/{job_id}/{idx}/detail",
            hx_target="#detail-panel-container",
            style="cursor: pointer;"
        ))
    
    return Div(
        ConfidenceSummary(items),
        Small(I(cls="bi bi-info-circle me-1"), "Tip: Click a row to open the sliding details panel", cls="text-muted d-block mb-2"),
        Table(
            Thead(
                Tr(
                    Th("#"), Th("Description"), Th("TARIC Code"), 
                    Th("Confidence"), Th("Origin"), Th("Value")
                )
            ),
            Tbody(*rows),
            cls="table table-hover border bg-white shadow-sm"
        ),
        # Export Actions
        Div(
            A("Export CSV", href=f"/batch/export/{job_id}/csv", download="results.csv", cls="btn btn-outline-success btn-sm me-2"),
            A("Export XML", href=f"/batch/export/{job_id}/xml", download="results.xml", cls="btn btn-outline-primary btn-sm"),
            cls="mt-3 text-end"
        ),
        
        # Container for the sliding offcanvas detail panel
        Div(id="detail-panel-container"),
        
        id="review-section",
        cls="mt-4"
    )

def OcrVerificationPanel(file, extracted_text=""):
    """Side-by-side view: Original document + Editable OCR text."""
    ext = file['filename'].split('.')[-1].lower()
    if ext == 'pdf':
        left_preview = Iframe(src=f"/batch/file/{file['id']}/stream#toolbar=1", style="width: 100%; height: 800px; border: none;")
    else:
        left_preview = Img(src=f"/batch/file/{file['id']}/stream", style="max-width: 100%; max-height: 800px; object-fit: contain;")
        
    return Div(
        Div(
            H4(I(cls="bi bi-files me-2"), f"Verify OCR: {file['filename']}", cls="fw-bold mb-0"),
            Button(
                I(cls="bi bi-check-lg me-1"), "Confirm & Process",
                hx_post=f"/batch/process/confirmed", hx_target="#batch-view",
                hx_include="[name='ocr_text']",
                cls="btn btn-success"
            ),
            cls="d-flex justify-content-between align-items-center mb-4 pb-2 border-bottom"
        ),
        Div(
            Div(
                Div(
                    H6(I(cls="bi bi-file-pdf me-2"), "Original Document", cls="mb-3"),
                    left_preview,
                    cls="h-100 p-3 border rounded bg-light shadow-sm"
                ),
                cls="col-md-6"
            ),
            Div(
                Div(
                    H6(I(cls="bi bi-body-text me-2"), "Extracted Text (Editable)", cls="mb-3"),
                    Textarea(extracted_text, name="ocr_text", style="height: 800px; font-family: monospace; font-size: 13px;", cls="form-control shadow-sm"),
                    cls="h-100 p-3 border rounded bg-light shadow-sm"
                ),
                cls="col-md-6"
            ),
            cls="row g-3"
        ),
        id="batch-view",
        cls="container-fluid px-4"
    )

def OcrLoadingContainer():
    return Div(
        Div(
            Span(cls="spinner-border text-primary", style="width: 3rem; height: 3rem;"),
            H4("Extracting Document Text...", cls="mt-3"),
            P("Please wait while our AI engines parse the document...", cls="text-muted"),
            cls="text-center py-5"
        ),
        hx_get="/batch/ocr/run",
        hx_trigger="load",
        hx_swap="outerHTML"
    )


def UploadProgressContainer(job_id, progress=0, status_text="Starting...", completed=False):
    """Component to show background processing progress via polling."""
    # We poll /batch/status/{job_id} until completed
    poll_attrs = {"hx_get": f"/batch/status/{job_id}", "hx_trigger": "every 1s", "hx_swap": "outerHTML"} if not completed else {}
    
    return Div(
        Div(
            Div(
                Strong(status_text),
                Span(cls="spinner-border spinner-border-sm text-primary ms-2") if not completed else I(cls="bi bi-check-circle-fill text-success ms-2"),
                cls="d-flex align-items-center mb-2"
            ),
            Div(
                Div(cls=f"progress-bar {'progress-bar-striped progress-bar-animated' if not completed else 'bg-success'}", 
                    role="progressbar", style=f"width: {progress}%"),
                cls="progress mb-2"
            ),
            cls="p-3 border rounded bg-light"
        ),
        id="upload-progress-container",
        **poll_attrs
    )


def FileQueueItem(f):
    """Component for a single file in the queue."""
    icon = get_file_icon(f['filename'])
    is_primary = f['is_primary']
    
    badge_cls = "bg-primary" if is_primary else "bg-secondary"
    badge_text = "📋 " + t('upload.primary_invoice') if is_primary else "📎 " + t('upload.supporting_doc')
    
    return Div(
        # Left side
        Div(
            Span(icon, style="font-size: 18px", cls="me-2"),
            Div(
                Span(f['filename'], cls="text-truncate d-block", style="max-width: 180px; font-size: 13px;"),
                Span(badge_text, cls=f"badge {badge_cls} me-2", style="font-size: 10px;"),
            ),
            cls="d-flex align-items-center", style="flex: 1;"
        ),
        # Right side
        Div(
            Button(
                t('upload.set_primary'),
                cls="btn btn-sm me-2 btn-" + ("primary" if is_primary else "outline-primary"),
                style="font-size: 11px;",
                disabled=is_primary,
                hx_post=f"/batch/file/{f['id']}/primary",
                hx_target="#file-queue-container"
            ),
            Button(
                "✕",
                cls="btn btn-link btn-sm text-danger p-0",
                style="font-size: 16px;",
                hx_delete=f"/batch/file/{f['id']}/delete",
                hx_target="#file-queue-container"
            ),
            cls="d-flex align-items-center"
        ),
        cls="d-flex justify-content-between align-items-center p-2 border rounded mb-2 bg-white",
        id=f"file-item-{f['id']}"
    )

def FileQueueList():
    """Component rendering the entire queue of uploaded files."""
    files = list(batch_files())
    # Button is disabled if no files
    submit_disabled = len(files) == 0
    
    return Div(
        Div(*[FileQueueItem(f) for f in files], id="file-queue-list", cls="mb-2 mt-3"),
        Small(f"{len(files)} files queued", cls="text-muted d-block mb-3") if files else None,
        
        # Additional context input (always visible for simplicity)
        Div(
            Label(t("upload.add_context"), cls="text-muted small mb-1"),
            Textarea(
                id="batch-context-input",
                name="context",
                placeholder=t("upload.placeholder_context"),
                style="height: 100px; resize: vertical;",
                maxlength="2000",
                cls="form-control mb-1"
            ),
            Small(t("upload.chars_count"), cls="text-muted"),
            cls="mb-3",
        ) if files else None,
        
        # Submit Button
        Div(
            Button(
                I(cls="bi bi-play-fill me-2"), t("upload.start_processing"),
                id="batch-submit-btn",
                cls="btn btn-success btn-lg w-100",
                disabled=submit_disabled,
                hx_post="/batch/process",  # Placeholder for Ticket 6
                hx_target="#batch-view"
            ),
            id="submit-section"
        ) if files else None,
        id="file-queue-container"
    )

def UploadZone():
    """The main Drag & Drop style upload Form."""
    return Form(
        Div(
            Div("📂", style="font-size: 40px; margin-bottom: 10px;"),
            H5(t("upload.drag_drop")),
            P(t("upload.supports_formats"), cls="text-muted small"),
            # Actual file input
            # In FastHTML, file inputs must be submitted. We use onchange to trigger the HTMX POST instantly.
            Input(
                type="file", name="files", multiple=True, 
                cls="form-control mt-2", 
                style="max-width: 250px; margin: 0 auto;",
                onchange="this.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))"
            )
        ),
        style="""
            width: 100%; min-height: 180px; 
            border: 2px dashed #dee2e6; border-radius: 10px; 
            text-align: center; display: flex; flex-direction: column; 
            justify-content: center; align-items: center; 
            background-color: #f8f9fa; cursor: pointer;
        """,
        hx_post="/batch/upload",
        hx_encoding="multipart/form-data",
        hx_target="#file-queue-container",
        hx_swap="outerHTML"
    )

def render_batch_page():
    return Div(
        # Back button
        A(I(cls="bi bi-arrow-left me-2"), t("chat.back"), href="/", cls="btn btn-link text-decoration-none mb-3"),
        
        H4(t("landing.process_export"), cls="mb-3"),
        
        # Upload Section
        Div(
            UploadZone(),
            id="upload-section"
        ),
        
        # Dynamic Queue Container
        FileQueueList(),
        
        id="batch-view",
        cls="p-3 container-fluid", style="max-width: 1400px; margin: 0 auto;"
    )
