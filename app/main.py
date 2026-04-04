
import os
import sys
import logging
from pathlib import Path

# Add project root and src to sys.path to ensure imports work correctly
ROOT_DIR = Path(__file__).parent.parent
SRC_DIR = ROOT_DIR / "src"

paths_to_add = [str(ROOT_DIR), str(SRC_DIR)]
for p in paths_to_add:
    if p not in sys.path:
        sys.path.insert(0, p)

from fasthtml.common import *
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.staticfiles import StaticFiles
from customs_assistant.core.logging_config import setup_logging
from app.i18n import t, set_lang, get_lang
from app.state import assistant, batch_processor
from customs_assistant.batch.models import UploadedInvoice
from app.pages.landing.routes import render_landing
from app.pages.chat.fasthtml_routes import render_chat_page, ChatMessage, messages
from app.pages.batch.fasthtml_routes import render_batch_page, FileQueueList, batch_files, UploadProgressContainer, ReviewTable, OcrVerificationPanel, OcrLoadingContainer
import datetime
import asyncio
from starlette.datastructures import UploadFile
from starlette.responses import PlainTextResponse, Response, RedirectResponse

# -- Language Detection Hook --
async def set_lang_hook(session):
    """FastHTML before-ware to set language from session."""
    lang = session.get('lang', 'bg')
    set_lang(lang)

# Initialize logging
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"Customs Assistant FastHTML starting - logs: {log_file}")

# -- Header and Styling --
# Include standard Bootstrap 5, Icons, and our custom styles
hdrs = (
    Link(rel="stylesheet", href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css"),
    Script(src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"),
    Link(rel="stylesheet", href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css"),
    Link(rel="stylesheet", href="/assets/styles.css"),
    Link(rel="stylesheet", href="/assets/custom.css"),
    Title("Customs Assistant")
)

# Initialize FastHTML app
# Using secret_key for session stability and before=set_lang_hook for i18n
app, rt = fast_app(
    hdrs=hdrs, 
    live=True, 
    static_path="app", 
    before=Beforeware(set_lang_hook),
    secret_key=os.environ.get("SESSION_SECRET", "customs-assistant-dev-secret")
)

def create_header():
    """Recreate the Dash application header using FastHTML's tags."""
    # current_lang = get_lang()  # Already available via context from set_lang_hook
    
    return Header(
        Nav(
            Div(
                # Navbar Brand
                A(f"🛃 {t('header.title')}", cls="navbar-brand ms-2", href="/"),
                
                # App navigation items
                Div(
                    Ul(
                        # Language Switcher Dropdown (Standard Bootstrap Dropdown logic)
                        Li(
                            A(f"Language / {t('header.lang_switch')}", cls="nav-link dropdown-toggle", href="#", role="button", data_bs_toggle="dropdown", aria_expanded="false"),
                            Ul(
                                Li(A("English", cls="dropdown-item", id="lang-en", href="#", hx_post="/i18n/switch/en", hx_target="body", hx_push_url="true")),
                                Li(A("Български", cls="dropdown-item", id="lang-bg", href="#", hx_post="/i18n/switch/bg", hx_target="body", hx_push_url="true")),
                                cls="dropdown-menu"
                            ),
                            cls="nav-item dropdown me-2"
                        ),
                        # Session Stage info
                        # ... other items ...
                        Li(
                            Button(I(cls="bi bi-geo-alt-fill"), cls="btn btn-info btn-sm me-2", title="Origin configured", id="session-stage"),
                            cls="nav-item d-flex align-items-center"
                        ),
                        # New Session (HTMX reset)
                        Li(
                            Button(t("header.new_session"), 
                                   cls="btn btn-secondary btn-sm", 
                                   id="btn-new-session", 
                                   hx_post="/session/clear", 
                                   hx_target="body", 
                                   hx_push_url="true",
                                   hx_confirm="Are you sure you want to clear your current progress and start a new session?"),
                            cls="nav-item d-flex align-items-center"
                        ),
                        cls="navbar-nav ms-auto mb-2 mb-lg-0"
                    ),
                    cls="collapse navbar-collapse",
                    id="navbarContent"
                ),
                cls="container-fluid"
            ),
            cls="navbar navbar-expand-lg navbar-dark bg-dark mb-3"
        )
    )

def layout(*c):
    """Base layout function that wraps all page content."""
    return Main(
        create_header(),
        Div(*c, id="main-content"),
        cls="container-fluid p-0",
        style="min-height: 100vh; background-color: #f8f9fa;"
    )

# -- Routes --

@rt("/i18n/switch/{lang}")
async def post(request, lang: str, session):
    session['lang'] = lang
    set_lang(lang)
    # Redirect back to where we came from, or home
    referer = request.headers.get('referer', '/')
    return RedirectResponse(url=referer, status_code=303)

@rt("/session/clear")
async def post():
    # Clear Chat History DB
    messages.delete_where()
    
    # Clear Batch Files DB
    batch_files.delete_where()
    
    # Clear memory-based batch jobs
    batch_processor.clear_jobs()
    
    # Reset Assistant/Chat Session if specific to this instance
    if hasattr(app, "chat_session_id"):
        del app.chat_session_id
        
    # Redirect back to home
    return RedirectResponse(url="/", status_code=303)

@rt("/")
async def get():
    return layout(render_landing())

@rt("/chat")
async def get_chat():
    return layout(render_chat_page())

@rt("/chat/message")
async def post(content: str):
    if not content or not content.strip():
        return ""
    
    # Store user message in DB
    user_msg = messages.insert(
        role="user", 
        content=content, 
        timestamp=datetime.datetime.now().strftime("%H:%M:%S")
    )
    user_bubble = ChatMessage(user_msg)
    
    # Ensure a session exists
    session_id = getattr(app, "chat_session_id", None)
    if not session_id:
        session_id = assistant.create_session()
        app.chat_session_id = session_id
        
    # Process message via Assistant LLM
    try:
        response = await assistant.process_message(
            session_id=session_id,
            message=content,
            image_base64=None,
            language=get_lang()
        )
        assistant_text = response.message
        if response.input_prompt and not response.message:
            assistant_text = response.input_prompt
    except Exception as e:
        assistant_text = f"Error processing message: {str(e)}"
        
    # Store assistant message in DB
    assistant_msg = messages.insert(
        role="assistant", 
        content=assistant_text, 
        timestamp=datetime.datetime.now().strftime("%H:%M:%S")
    )
    assistant_bubble = ChatMessage(assistant_msg)
    
    # Return both bubbles for HTMX to append to the chat history
    return user_bubble, assistant_bubble

@rt("/batch")
async def get_batch():
    return layout(render_batch_page())

@rt("/batch/upload")
async def post(files: list[UploadFile]):
    for f in files:
        if f.filename:
            content = await f.read()
            # Make it primary if it's the first file
            is_first = len(list(batch_files())) == 0
            batch_files.insert(
                filename=f.filename,
                content=content,
                is_primary=is_first
            )
    return FileQueueList()

@rt("/batch/file/{id}/delete")
def delete(id: int):
    batch_files.delete(id)
    # Check if primary was deleted, and if so, make the next first file primary
    remaining = list(batch_files())
    if remaining and not any(f['is_primary'] for f in remaining):
        batch_files.update({'is_primary': True}, remaining[0]['id'])
    return FileQueueList()

@rt("/batch/file/{id}/primary")
def post(id: int):
    # Set all files to False
    for f in batch_files():
        batch_files.update({'is_primary': False}, f['id'])
    # Set chosen file to True
    batch_files.update({'is_primary': True}, id)
    return FileQueueList()

@rt("/batch/process")
async def post():
    files = list(batch_files())
    if not files:
        return "No files in queue"
        
    primary_file = next((f for f in files if f['is_primary']), files[0])
    
    ext = primary_file['filename'].split('.')[-1].lower()
    needs_ocr = ext in ('pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp')
    if needs_ocr:
        # Show elegant pulsing loading container which auto triggers /batch/ocr/run
        return OcrLoadingContainer()
    
    invoice = UploadedInvoice(
        filename=primary_file['filename'],
        file_type=ext,
        raw_content=primary_file['content'],
        additional_context="Processed via FastHTML Batch"
    )
    
    job_id = batch_processor.submit_job(invoice, origin_config={"check_origin": False}, language=get_lang())
    
    # Replace the batch view content with the progress container
    return UploadProgressContainer(job_id)

@rt("/batch/ocr/run")
async def get():
    files = list(batch_files())
    if not files: return "No files in queue"
    primary_file = next((f for f in files if f['is_primary']), files[0])
    
    # Extract text using actual Mistral Vision/OCR API
    try:
        from customs_assistant.valuation.ingestion import DocumentIngestion
        import tempfile, os
        ext = primary_file['filename'].split('.')[-1].lower()
        with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
            tmp.write(primary_file['content'])
            tmp_name = tmp.name
        
        ingestion = DocumentIngestion()
        text_data, _, _ = await ingestion.ocr_document(tmp_name)
        os.unlink(tmp_name)
    except Exception as e:
        text_data = f"Failed extracting text natively: {e}\n\n[You may still edit this manually based on the PDF view to the left.]"
        
    return OcrVerificationPanel(primary_file, extracted_text=text_data)

@rt("/batch/process/confirmed")
async def post(ocr_text: str = ""):
    # After user hits "Confirm & Process" on OCR screen
    files = list(batch_files())
    primary_file = next((f for f in files if f['is_primary']), files[0])
    ext = primary_file['filename'].split('.')[-1].lower()
    
    # Ensure ocr_text from <textarea> overriding is included when simulating extraction downstream
    # We prefix it with === Verified Docs === to simulate callbacks_ocr behavior.
    context_text = f"=== Verified Docs ===\n--- {primary_file['filename']} ---\n{ocr_text}"
    
    invoice = UploadedInvoice(
        filename=primary_file['filename'],
        file_type=ext,
        raw_content=primary_file['content'],
        additional_context=context_text,
        ocr_verified=True
    )
    
    job_id = batch_processor.submit_job(invoice, origin_config={"check_origin": False}, language=get_lang())
    return UploadProgressContainer(job_id)

@rt("/batch/file/{id}/stream")
def get(id: int):
    # stream raw bytes into the PDF iframe
    f = batch_files.get(id)
    if not f: return "Not found"
    mime = "application/pdf" if f['filename'].endswith(".pdf") else "image/png"
    return Response(content=f['content'], media_type=mime)

@rt("/batch/status/{job_id}")
def get(job_id: str):
    job = batch_processor.get_job(job_id)
    if not job:
        return UploadProgressContainer(job_id, status_text="Job not found...", completed=True)
        
    if job.status == "complete":
        items = job.items
        return Div(
            UploadProgressContainer(job_id, progress=100, status_text="Complete!", completed=True),
            ReviewTable(job_id, items)
        )
    elif job.status == "error":
        return UploadProgressContainer(job_id, status_text=f"Error: {job.error}", completed=True)
        
    progress = int((job.processed_items / max(job.total_items, 1)) * 100)
    status_text = f"Processing item {job.processed_items} of {job.total_items}..."
    return UploadProgressContainer(job_id, progress=progress, status_text=status_text)

from starlette.responses import PlainTextResponse

@rt("/batch/export/{job_id}/csv")
def get(job_id: str):
    job = batch_processor.get_job(job_id)
    if not job: return "Job not found"
    csv_data = "line_number,description,taric_code,confidence,origin_country,invoice_value\n"
    for item in job.items:
        d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
        conf = d.get('classification_confidence', 'N/A')
        if hasattr(conf, 'value'): conf = conf.value
        csv_data += f"{d.get('line_number','')},{d.get('description','')},{d.get('taric_code','')},{conf},{d.get('origin_country','')},{d.get('invoice_value', '')}\n"
    return PlainTextResponse(content=csv_data, media_type="text/csv", headers={'Content-Disposition': f'attachment; filename="results_{job_id}.csv"'})

@rt("/batch/export/{job_id}/xml")
def get(job_id: str):
    # Stub for XML
    return PlainTextResponse(content="<results>Coming Soon</results>", media_type="application/xml", headers={'Content-Disposition': f'attachment; filename="results_{job_id}.xml"'})

@rt("/batch/item/clear-detail")
def get():
    """Returns empty content to clear the detail panel container."""
    return ""

@rt("/batch/item/{job_id}/{idx}/detail")
def get(job_id: str, idx: int):
    job = batch_processor.get_job(job_id)
    if not job or idx >= len(job.items): return ""
    item = job.items[idx]
    d = item.model_dump() if hasattr(item, "model_dump") else item.dict()
    
    return Div(
        Div(
            Div(
                H5(f"Item Details: {d.get('description', '')}", cls="offcanvas-title"),
                Button(type="button", cls="btn-close", 
                       hx_get="/batch/item/clear-detail", 
                       hx_target="#detail-panel-container"),
                cls="offcanvas-header"
            ),
            Div(
                # Alert for low conf
                Div(
                    H6(I(cls="bi bi-exclamation-triangle me-2"), "Needs Clarification"),
                    P(d.get('clarification_needed', 'Low confidence item requires human review.'), cls="small mb-0"),
                    cls="alert alert-warning mb-3"
                ) if str(getattr(d.get('classification_confidence', ''), 'value', d.get('classification_confidence', ''))) in ('low', 'medium') else None,
                
                H6("Classification Logic"),
                P(d.get('confidence_reasoning', 'No reasoning provided.'), cls="small"),
                Hr(),
                H6("Valuation & Duty"),
                Ul(
                    Li(f"Invoice Value: {d.get('invoice_value', '0')}"),
                    Li(f"Duty Rate: {d.get('duty_rate', '0')}%"),
                    Li(f"Duty Amount: {d.get('duty_amount', '0')}"),
                    cls="small"
                ),
                Button("Mark Reviewed", cls="btn btn-success w-100 mt-4", 
                       hx_get="/batch/item/clear-detail", 
                       hx_target="#detail-panel-container"),
                cls="offcanvas-body"
            ),
            cls="offcanvas offcanvas-end show", style="visibility: visible;", tabindex="-1"
        ),
        # Required backdrop div - also clear on click
        Div(cls="offcanvas-backdrop fade show", 
            hx_get="/batch/item/clear-detail", 
            hx_target="#detail-panel-container"),
        id="detail-panel-wrapper"
    )


# -- Server Entry Point --


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 5001))
    print(f"Starting FastHTML server on port {port}...")
    uvicorn.run(app, host="0.0.0.0", port=port)
