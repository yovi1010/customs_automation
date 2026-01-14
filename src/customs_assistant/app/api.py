"""
FastAPI REST API for Customs Assistant.
"""

import logging
from typing import Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from customs_assistant.core.models import (
    Item, ClassificationResult, OriginResult, ECJRuling, AssistantResponse
)
from customs_assistant.batch.models import ProcessedLineItem, BatchJob
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.export import generate_csv
from customs_assistant.batch.models import UploadedInvoice
from fastapi import UploadFile, File, Response
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.logging_config import setup_logging

# Initialize logging
log_file = setup_logging()
logger = logging.getLogger(__name__)
logger.info(f"API starting - logs: {log_file}")

# Global assistant instance
assistant: CustomsAssistant = None
batch_processor: BatchProcessor = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize assistant on startup."""
    global assistant, batch_processor
    assistant = CustomsAssistant()
    batch_processor = BatchProcessor()
    logger.info("Customs Assistant initialized")
    yield
    logger.info("Customs Assistant shutdown")


app = FastAPI(
    title="Customs Assistant API",
    description="AI-powered TARIC classification, origin determination, and customs valuation",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================================
# Request/Response Models
# ============================================================================

class ClassifyRequest(BaseModel):
    description: str
    material: Optional[str] = None
    intended_use: Optional[str] = None
    image_base64: Optional[str] = None


class ECJSearchRequest(BaseModel):
    taric_code: str
    product_description: str
    max_results: int = 5


class OriginRequest(BaseModel):
    hs_code: str
    question: str


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    image_base64: Optional[str] = None


class SessionResponse(BaseModel):
    session_id: str


# ============================================================================
# Endpoints
# ============================================================================

@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy", "version": "0.1.0"}


@app.post("/session", response_model=SessionResponse)
async def create_session():
    """Create a new conversation session."""
    session_id = assistant.create_session()
    return SessionResponse(session_id=session_id)


@app.post("/chat", response_model=AssistantResponse)
async def chat(request: ChatRequest):
    """
    Main chat endpoint. Handles the full workflow:
    1. Classification → 2. ECJ Search → 3. Origin → 4. Valuation
    """
    session_id = request.session_id
    if not session_id:
        session_id = assistant.create_session()
    
    response = await assistant.process_message(
        session_id=session_id,
        message=request.message,
        image_base64=request.image_base64,
    )
    return response


@app.post("/classify", response_model=ClassificationResult)
async def classify(request: ClassifyRequest):
    """
    Direct classification endpoint (no session management).
    Classifies an item into a 10-digit TARIC code.
    """
    result = await assistant.classify(
        description=request.description,
        material=request.material,
        intended_use=request.intended_use,
        image_base64=request.image_base64,
    )
    return result


@app.post("/ecj-search", response_model=list[ECJRuling])
async def search_ecj(request: ECJSearchRequest):
    """
    Search for relevant ECJ rulings for a TARIC code.
    """
    rulings = await assistant.search_ecj(
        taric_code=request.taric_code,
        product_description=request.product_description,
    )
    return rulings[:request.max_results]


@app.post("/origin", response_model=OriginResult)
async def determine_origin(request: OriginRequest):
    """
    Determine preferential origin eligibility.
    """
    result = await assistant.determine_origin(
        hs_code=request.hs_code,
        question=request.question,
    )
    return result


@app.get("/session/{session_id}")
async def get_session(session_id: str):
    """Get session state."""
    session = assistant.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


@app.post("/batch/upload")
async def batch_upload(file: UploadFile = File(...)):
    """Upload an invoice for batch processing."""
    content = await file.read()
    
    # Determine type from extension
    ext = file.filename.split('.')[-1].lower() if '.' in file.filename else "txt"
    if ext in ["xls", "xlsx"]:
        file_type = "xlsx"
    elif ext == "csv":
        file_type = "csv"
    elif ext in ["pdf"]:
        file_type = "pdf"
    elif ext in ["png", "jpg", "jpeg"]:
        file_type = ext
    else:
        file_type = "txt"
        
    invoice = UploadedInvoice(
        filename=file.filename,
        file_type=file_type,
        raw_content=content
    )
    
    job_id = batch_processor.submit_job(invoice)
    return {"job_id": job_id, "status": "processing"}


@app.get("/batch/status/{job_id}")
async def get_batch_status(job_id: str):
    """Get status of a batch job."""
    job = batch_processor.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    return {
        "status": job.status,
        "processed": job.processed_items,
        "total": job.total_items,
        "error": job.error
    }


@app.get("/batch/results/{job_id}", response_model=dict)
async def get_batch_results(job_id: str):
    """Get results for a batch job."""
    job = batch_processor.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    return {"items": job.items}


@app.put("/batch/item/{job_id}/{line_number}")
async def update_batch_item(job_id: str, line_number: int, updates: dict):
    """Update a specific line item."""
    success = batch_processor.update_item(job_id, line_number, updates)
    if not success:
        raise HTTPException(status_code=404, detail="Item not found")
    return {"success": True}


@app.get("/batch/export/{job_id}")
async def export_batch_csv(job_id: str):
    """Export batch results as CSV."""
    job = batch_processor.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    csv_content = generate_csv(job.items)
    
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=export_{job_id}.csv"}
    )


# ============================================================================
# Run server
# ============================================================================

def main():
    """Run the API server."""
    import uvicorn
    uvicorn.run(
        "customs_assistant.app.api:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
    )


if __name__ == "__main__":
    main()
