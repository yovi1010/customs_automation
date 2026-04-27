"""
Pydantic models for batch processing.
"""

from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date
from enum import Enum
from pydantic import BaseModel, Field

from customs_assistant.core.models import ConfidenceLevel, ClassificationResult, OriginResult, Alternative, ECJRuling

class JobStatus(str, Enum):
    PROCESSING = "processing"
    COMPLETE = "complete"
    ERROR = "error"

class ItemStatus(str, Enum):
    """Processing status for individual line items."""
    PENDING = "pending"
    SUCCESS = "success"
    WARNING = "warning"  # Processed with issues (e.g. placeholder TARIC code)
    ERROR = "error"      # Failed to process
    REVIEWED = "reviewed"  # Manually reviewed and confirmed by user
    REQUIRES_INPUT = "requires_input"  # AUDIT-007: Needs human-provided data (e.g. Methods D/E)

class SupportingDocContext(BaseModel):
    """Structured metadata extracted from supporting documents (one-time LLM extraction)."""
    # Origin evidence
    origin_certificates: List[Dict[str, Any]] = Field(default_factory=list, description="e.g. [{country: 'CN', cert_type: 'EUR.1', details: '...'}]")
    supplier_declarations: List[str] = Field(default_factory=list)
    shipping_route: Optional[str] = None  # From Bill of Lading

    # Material & technical info
    material_specs: List[Dict[str, str]] = Field(default_factory=list, description="e.g. [{product: '...', material: '95% polyester, 5% elastane'}]")
    technical_details: List[str] = Field(default_factory=list, description="Technical data sheet info")
    intended_use_notes: List[str] = Field(default_factory=list, description="Usage context from POs, emails")

    # Valuation-relevant
    incoterm_mentioned: Optional[str] = None
    freight_to_eu_border: Optional[str] = None
    freight_internal_eu: Optional[str] = None
    freight_total: Optional[str] = None
    freight_split_detected: bool = False
    insurance_cost: Optional[str] = None
    buyer_seller_related: Optional[bool] = None
    royalties_or_license_fees: Optional[str] = None
    assists_or_tooling: Optional[str] = None

    # Raw summary for fallback injection
    raw_summary: Optional[str] = None


class PageInfo(BaseModel):
    """A single page extracted from a document."""
    page_num: int              # 1-based page number
    text: str                  # Full text content of this page
    char_count: int            # len(text), precomputed for chunking math
    source: str                # "mistral_ocr", "pypdf", "excel", "csv"


class DocumentChunk(BaseModel):
    """A group of consecutive pages to be processed as one unit."""
    chunk_index: int           # 0-based position in chunk sequence
    total_chunks: int          # Total number of chunks (set after all chunks created)
    pages: List[PageInfo]      # The pages in this chunk
    start_page: int            # First page number (1-based)
    end_page: int              # Last page number (1-based)
    is_overlap_start: bool     # True if first page(s) are overlap from previous chunk
    is_overlap_end: bool       # True if last page(s) are overlap into next chunk
    
    @property
    def text(self) -> str:
        """Concatenated text of all pages"""
        return "\n\n".join(p.text for p in self.pages)

    @property
    def char_count(self) -> int:
        """Total chars in this chunk"""
        return sum(p.char_count for p in self.pages)


class InvoiceHeader(BaseModel):
    """Invoice-level metadata, extracted per-chunk and merged."""
    invoice_number: str = ""
    invoice_date: str = ""        # DD-MM-YYYY
    currency: str = ""            # ISO code
    incoterm: str = ""            # CIF, FOB, etc.
    seller_name: str = ""
    seller_country: str = ""
    buyer_name: str = ""
    buyer_country: str = ""

    def completeness_score(self) -> int:
        """Count of non-empty fields. Used to pick the best header across chunks."""
        return sum(1 for f in self.model_fields if getattr(self, f, ""))


class ChunkResult(BaseModel):
    """Result from a single chunk extraction."""
    chunk_index: int
    header: Optional[InvoiceHeader] = None
    items: List[Dict] = Field(default_factory=list)
    raw_response: str = ""     # For debugging: the raw LLM output


class UploadedInvoice(BaseModel):
    """Represents an uploaded invoice file."""
    filename: str
    file_type: str  # pdf, csv, xlsx, image
    raw_content: bytes
    additional_context: Optional[str] = None  # User-provided context (emails, instructions)
    supporting_docs_context: Optional[str] = None  # Full context incl. transport/other docs (for supporting context extraction)
    upload_timestamp: datetime = Field(default_factory=datetime.now)
    ocr_verified: bool = False  # Whether OCR text was verified by user
    transport_data: Optional[Dict[str, Any]] = None  # Extracted transport invoice data (from Layer 2 ingestion)

class ProcessedLineItem(BaseModel):
    """A single line item from an invoice with processing results."""
    line_number: int
    description: str
    
    # Classification
    taric_code: Optional[str] = None
    taric_description: Optional[str] = None
    classification_reasoning: Optional[str] = None
    confidence_reasoning: Optional[str] = None  # Why this confidence level was chosen
    classification_confidence: Optional[ConfidenceLevel] = None
    legal_notes: List[str] = Field(default_factory=list)
    alternatives: List[Alternative] = Field(default_factory=list)
    ecj_rulings: List[ECJRuling] = Field(default_factory=list)  # AUDIT-008: Relevant ECJ court rulings
    
    # Origin
    origin_country: Optional[str] = None
    preference_eligible: Optional[bool] = None
    preference_agreement: Optional[str] = None
    origin_rule: Optional[str] = None
    origin_reasoning: Optional[str] = None
    required_documents: List[str] = Field(default_factory=list)
    origin_confidence: Optional[ConfidenceLevel] = None
    origin_flow_status: Optional[str] = None  # OriginFlowResult.status from batch adapter (ORIG-013)
    missing_information: List[str] = Field(default_factory=list)  # Fields needing human review
    requires_proof_review: bool = False  # AUDIT-005: True when OCR missed proof but preference may apply
    
    # Valuation
    invoice_value: Optional[float] = None
    currency: str = "EUR"
    quantity: Optional[float] = None
    unit: Optional[str] = None
    incoterm: Optional[str] = None
    customs_value: Optional[float] = None
    duty_rate: Optional[float] = None
    duty_amount: Optional[float] = None
    duty_breakdown: Optional[str] = None  # Markdown string explaining calculation
    valuation_confidence: Optional[ConfidenceLevel] = None
    valuation_method_used: Optional[str] = None  # AUDIT-007: e.g. "A", "B", "C", "D", "E", "F"
    
    # Overall status
    status: ItemStatus = ItemStatus.PENDING
    error_message: Optional[str] = None
    
    # Clarification for low-confidence items
    clarification_needed: Optional[str] = None
    
    # Structured additional context (for reclassification)
    material_info: Optional[str] = None
    intended_use_info: Optional[str] = None
    
    # Edit tracking
    user_edited: bool = False
    is_reclassification: bool = False  # Flag to distinguish initial vs reclassification
    reviewed_at: Optional[datetime] = None  # Timestamp when user marked as reviewed
    approved: bool = False  # Explicitly approved by user via approval workflow

class BatchJob(BaseModel):
    """A batch processing job.

    Origin checking behaviour (when check_origin=True):
    All items are routed through OriginBatchProcessor (ORIG-013 state-machine
    flow). If trade_direction is not set at job creation, classify_item()
    defaults it to "import" and logs a warning. Setting trade_direction
    explicitly is recommended to avoid this fallback.
    """
    job_id: str
    status: JobStatus = JobStatus.PROCESSING
    language: str = "en"
    upload_timestamp: datetime = Field(default_factory=datetime.now)
    last_accessed: datetime = Field(default_factory=datetime.now)
    total_items: int = 0
    processed_items: int = 0
    items: List[ProcessedLineItem] = Field(default_factory=list)
    error: Optional[str] = None

    # Invoice metadata (extracted from document)
    invoice_date: Optional[date] = None  # Extracted invoice date for FX rate lookup

    # Structured context from supporting documents (extracted once by LLM)
    supporting_context: Optional[SupportingDocContext] = None

    # Transport invoice data (extracted via Layer 2 ingestion pipeline)
    transport_data: Optional[Dict[str, Any]] = None

    # Origin context (collected from user before processing)
    check_origin: bool = False
    target_market: Optional[str] = None
    trade_agreement: Optional[str] = None
    manufacturing_location: Optional[str] = None
    trade_direction: Optional[Literal["import", "export"]] = None  # Defaults to "import" if None and check_origin is True (see classify_item)

    # Timing for ETA calculation
    processing_start_time: Optional[datetime] = None
    estimated_completion_time: Optional[datetime] = None

    # ECJ rulings (AUDIT-008): include in output; disable for perf-sensitive runs
    include_ecj_rulings: bool = True
