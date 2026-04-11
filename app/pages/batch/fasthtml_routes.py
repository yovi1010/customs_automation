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

def WorkflowHeader(active_step="upload"):
    steps = [("upload", "Upload Docs"), ("verify", "OCR Verify"), ("review", "Result Review")]
    step_elements = []
    for i, (key, label) in enumerate(steps):
        is_active = key == active_step
        # Use more distinct active/pending states
        dot_cls = "vibe-step-dot-active" if is_active else "vibe-step-dot-pending"
        text_cls = "vibe-step-text-active" if is_active else "vibe-step-text-pending"
        
        step_elements.append(
            Div(
                Span(str(i+1), cls=f"vibe-step-num {dot_cls}"),
                Span(label, cls=f"vibe-step-label {text_cls}"),
                cls="d-flex align-items-center gap-2"
            )
        )
        if i < len(steps) - 1:
            step_elements.append(Div(cls="vibe-step-line"))
            
    return Div(
        # Back button & Title
        Div(
            A(I(cls="bi bi-arrow-left me-2"), t("chat.back"), href="/", cls="vibe-back-link"),
            cls="me-5"
        ),
        # Steps
        Div(*step_elements, cls="vibe-stepper"),
        id="workflow-header",
        hx_swap_oob="true",
        cls="d-flex align-items-center mb-8"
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
        if conf == "high": return "bg-green-100 text-green-800"
        if conf == "medium": return "bg-yellow-100 text-yellow-800"
        if conf == "low": return "bg-red-100 text-red-800"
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
            Span(I(cls="bi bi-check-circle me-1"), f"HIGH {high}", cls="summary-badge summary-high"),
            Span(I(cls="bi bi-exclamation-triangle me-1"), f"MEDIUM {medium}", cls="summary-badge summary-medium"),
            Span(I(cls="bi bi-x-circle me-1"), f"LOW {low}", cls="summary-badge summary-low"),
            Span(f"NEEDS EDIT {total}", cls="summary-badge summary-edit"),
            cls="d-flex gap-2 flex-wrap"
        ),
        cls="d-flex align-items-center gap-3"
    )

def ReviewTable(job_id, items, filter_mode="all"):
    """Modern version of the review table."""
    def ConfidencePill(conf):
        cls = f"conf-pill conf-{conf}" if conf in ["high", "medium", "low"] else "badge bg-secondary"
        return Span(conf.upper(), cls=cls)

    if not items:
        return Div()

    rows = []
    for idx, item in enumerate(items):
        d = item if isinstance(item, dict) else (item.model_dump() if hasattr(item, "model_dump") else item.dict())
        conf = d.get('classification_confidence', 'medium')
        if hasattr(conf, 'name'): conf = conf.name.lower()
        elif hasattr(conf, 'value'): conf = conf.value.lower()
        
        rows.append(Tr(
            Td(Input(type="checkbox", cls="form-check-input")),
            Td(d.get('description', ''), cls="text-truncate", style="max-width: 250px; font-weight: 500;"),
            Td(d.get('taric_code', ''), style="font-family: monospace; color: #4b5563;"),
            Td(d.get('clarification', 'No clarification needed'), cls="text-amber-600 text-truncate", style="max-width: 300px; color: #d97706; font-size: 0.75rem;"),
            Td(ConfidencePill(conf)),
            Td(d.get('origin_country', 'CA')),
            Td(str(d.get('invoice_value', '2,100.00')), cls="text-end"),
            Td(str(d.get('duty_amount', '140.45')), cls="text-end", style="font-weight: 600;"),
            hx_get=f"/batch/item/{job_id}/{idx}/detail",
            hx_target="#detail-panel-container",
            style="cursor: pointer;"
        ))
    
    return Div(
        WorkflowHeader("review"),
        Div(
            Div(
                Div(
                    H3(f"{len(items)} docs processed", cls="h5 font-semibold mb-1"),
                    Div(Span(I(cls="bi bi-check-circle me-1"), "Processing Complete!", cls="text-green-800 fw-medium small")),
                    cls="mb-3 d-flex justify-content-between align-items-center"
                ),
                Div(Div(cls="progress-bar-fill w-100", style="height: 8px;"), cls="progress-bar-container w-100 mb-0"),
                cls="p-4 border-bottom bg-slate-50/50"
            ),
            Div(
                Div(
                    Div(Span("Summary:", cls="small fw-bold text-slate-700 me-2"), ConfidenceSummary(items), cls="d-flex align-items-center"),
                    Div(
                        Button(I(cls="bi bi-download me-1"), "CSV", cls="btn btn-outline-secondary btn-sm"),
                        Button(I(cls="bi bi-download me-1"), "Excel", cls="btn btn-outline-secondary btn-sm"),
                        Button(I(cls="bi bi-download me-1"), "XML", cls="btn btn-outline-secondary btn-sm"),
                        cls="d-flex gap-2"
                    ),
                    cls="d-flex justify-content-between align-items-center px-4 py-3 border-bottom"
                ),
                Div(
                    Table(
                        Thead(
                            Tr(
                                Th(Input(type="checkbox", cls="form-check-input"), cls="w-10"),
                                Th("Description"), Th("TARIC"), Th("Clarification Needed"),
                                Th("Conf."), Th("Origin"), Th("Value", cls="text-end"), Th("Duty €", cls="text-end")
                            )
                        ),
                        Tbody(*rows),
                        cls="review-table"
                    ),
                    cls="flex-1 overflow-auto"
                ),
                cls="review-table-card animate-in"
            ),
            cls="mt-4"
        ),
        Div(id="detail-panel-container")
    )

def OcrVerificationPanel(file, extracted_text=""):
    """Modern version of the side-by-side verification panel."""
    ext = file['filename'].split('.')[-1].lower()
    
    # Mock PDF view for demo if it's the expected demo file
    is_demo = file['filename'] == 'inv_1.pdf'
    
    if is_demo:
        document_view = Div(
            Div(
                Div(Span("inv_1.pdf"), Span("1 / 1"), Div(Span("-"), Span("75%"), Span("+"), cls="d-flex gap-3"), cls="pdf-viewer-bar"),
                Div(
                    Div(
                        Div(
                            Div(
                                H6("Bill to Party", cls="fw-bold small mb-2"),
                                P("REBEL IMPEX\n1 Belmeken Str, apt. 15\nContact: Daniel Angelov\nTel: +359889557908\nBULSTAT: 205472494", cls="small text-muted", style="white-space: pre-line;"),
                                cls="col-6"
                            ),
                            Div(
                                H6("SELLER:", cls="fw-bold small mb-2 text-end"),
                                P("9378-6135 QUEBEC INC\n4880 rue Berthiaume\nPierrefonds, QC H9J3R9", cls="small text-muted text-end", style="white-space: pre-line;"),
                                cls="col-6"
                            ),
                            cls="row mb-5"
                        ),
                        Div("ORIGINAL INVOICE", cls="watermark"),
                        cls="pdf-mock-page"
                    ),
                    cls="p-4"
                ),
                cls="h-100"
            )
        )
    else:
        if ext == 'pdf':
            document_view = Iframe(src=f"/batch/file/{file['id']}/stream#toolbar=1", style="width: 100%; height: 100%; border: none;")
        else:
            document_view = Div(Img(src=f"/batch/file/{file['id']}/stream", style="max-width: 100%; max-height: 100%; object-fit: contain;"), cls="d-flex justify-content-center align-items-center h-100")

    return Div(
        WorkflowHeader("verify"),
        Div(
            Div(
                Div(
                    H3("Verify Documents", cls="h5 font-semibold mb-0"),
                    Span("1/1", cls="badge bg-blue-100 text-primary ms-2 fw-bold"),
                    cls="d-flex align-items-center"
                ),
                Button(
                    I(cls="bi bi-check-circle me-2"), "Confirm & Process",
                    hx_post=f"/batch/process/confirmed", hx_target="#batch-view",
                    hx_include="[name='ocr_text']",
                    cls="btn btn-success fw-semibold"
                ),
                cls="verification-header"
            ),
            # Tabs for files (dummy for now)
            Div(
                Button(file['filename'], cls="btn btn-link text-decoration-none border-bottom border-primary border-2 rounded-0 py-2 px-0 text-primary fw-medium"),
                cls="px-4 border-bottom bg-slate-50/50"
            ),
            # Toolbar
            Div(
                Div(
                    Label(Input(type="radio", name="view", checked=True, cls="form-check-input me-2"), "Side by Side", cls="me-4 cursor-pointer"),
                    Label(Input(type="radio", name="view", cls="form-check-input me-2"), "Document Only", cls="me-4 cursor-pointer"),
                    Label(Input(type="radio", name="view", cls="form-check-input me-2"), "Text Only", cls="cursor-pointer"),
                    cls="d-flex align-items-center small fw-medium text-slate-700"
                ),
                Div(
                    Span(I(cls="bi bi-check-circle-fill me-1"), "OCR Complete", cls="badge bg-green-100 text-green-800"),
                    cls="ms-auto"
                ),
                cls="verification-toolbar"
            ),
            # Split View
            Div(
                Div(document_view, cls="verification-left"),
                Div(
                    Div(
                        Span(I(cls="bi bi-file-text me-2"), "EXTRACTED TEXT", cls="fw-bold small text-slate-500"),
                        Span("EDITABLE", cls="badge bg-blue-100 text-primary small"),
                        cls="extracted-text-header"
                    ),
                    Textarea(extracted_text or "Loading extracted text...", name="ocr_text", cls="extracted-text-area"),
                    cls="verification-right"
                ),
                cls="verification-split"
            ),
            cls="verification-container animate-in"
        ),
        id="batch-view"
    )

def OcrLoadingContainer():
    return Div(
        WorkflowHeader("verify"),
        Div(
            Div(cls="spinner-ring"),
            H3("Processing documents...", cls="h4 font-semibold mb-2"),
            P("Running OCR and AI classification models", cls="text-slate-500 mb-5"),
            Div(Div(cls="progress-bar-fill", style="width: 66%;"), cls="progress-bar-container"),
            cls="processing-card animate-in"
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
                Div(cls=f"progress-bar {'progress-bar-striped progress-bar-animated' if not completed else 'bg-green-600'}",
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
    
    badge_cls = "file-badge-primary" if is_primary else "file-badge-supporting"
    badge_text = t('upload.primary_invoice') if is_primary else t('upload.supporting_doc')
    
    return Div(
        Div(
            Div(icon, cls="file-icon"),
            Div(
                Div(f['filename'], cls="fw-medium text-slate-900 small"),
                Div(
                    Span(badge_text, cls=f"file-badge {badge_cls} me-2"),
                    Span("2.4 MB", cls="text-muted small"),
                    cls="d-flex align-items-center mt-1"
                ),
            ),
            cls="file-info"
        ),
        Div(
            Button(
                t('upload.set_primary'),
                cls="btn btn-sm text-blue-600 bg-blue-50 border-0 fw-medium px-3 py-1 me-2",
                disabled=is_primary,
                style="display: none;" if is_primary else "",
                hx_post=f"/batch/file/{f['id']}/primary",
                hx_target="#file-queue-container"
            ),
            Button(
                "✕",
                cls="btn btn-link text-slate-400 p-1 hover-red",
                hx_delete=f"/batch/file/{f['id']}/delete",
                hx_target="#file-queue-container"
            ),
            cls="d-flex align-items-center"
        ),
        cls="file-item",
        id=f"file-item-{f['id']}"
    )

def FileQueueList():
    """Component rendering the entire queue of uploaded files."""
    files = list(batch_files())
    submit_disabled = len(files) == 0
    
    if not files:
        return Div(id="file-queue-container")

    return Div(
        Div(
            Div(
                Div(
                    H4("Uploaded Files", cls="h6 font-bold mb-0 text-slate-900"),
                    Span(f"1 invoice + {len(files)-1} supporting doc(s)" if len(files) > 1 else "1 invoice", cls="small text-slate-500"),
                    cls="file-list-header"
                ),
                Div(*[FileQueueItem(f) for f in files], id="file-queue-list"),
                # Additional context
                Div(
                    Label(t("upload.add_context"), cls="small fw-bold text-slate-700 mb-2"),
                    Textarea(
                        id="batch-context-input",
                        name="context",
                        placeholder="Add any specific instructions or context for these documents...",
                        cls="form-control rounded-3 border-slate-300",
                        style="min-height: 100px; font-size: 0.875rem;",
                        defaultValue="This is additional text plus multiple documents for extra usage"
                    ),
                    Div(
                        Button(
                            t("upload.start_processing"), I(cls="bi bi-arrow-right ms-2"),
                            id="batch-submit-btn",
                            cls="vibe-btn-primary mt-4 ms-auto",
                            style="padding: 1rem 2.5rem; font-size: 1.125rem; width: auto !important;",
                            disabled=submit_disabled,
                            hx_post="/batch/process",
                            hx_target="#batch-view"
                        ),
                        cls="d-flex"
                    ),
                    cls="p-4 bg-slate-50/50 border-top mt-0"
                ),
                cls="file-list-card animate-in"
            ),
            cls="mt-4"
        ),
        id="file-queue-container"
    )

def UploadZone():
    """The main Drag & Drop style upload Form."""
    return Form(
        Input(
            type="file", name="files", id="file-input", multiple=True, 
            cls="d-none",
            onchange="this.form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }))"
        ),
        Label(
            Div(
                Div(I(cls="bi bi-cloud-upload", style="font-size: 2rem;"), cls="upload-icon-wrapper"),
                H3(t("upload.drag_drop"), cls="h5 font-bold mb-2 text-slate-900"),
                P(t("upload.supports_formats"), cls="text-slate-500 small mb-5"),
                Span("Select Files", cls="vibe-btn-primary px-6 py-3"),
                cls="w-100 p-10"
            ),
            for_="file-input",
            cls="upload-zone w-100 mb-0"
        ),
        hx_post="/batch/upload",
        hx_encoding="multipart/form-data",
        hx_target="#file-queue-container",
        hx_swap="outerHTML"
    )

def render_batch_page():
    return Div(
        WorkflowHeader("upload"),
        
        # Content Section
        Div(
            # Upload Section
            Div(UploadZone(), id="upload-section"),
            # Dynamic Queue Container
            FileQueueList(),
            id="batch-view"
        ),
        
        cls="batch-container animate-in"
    )
