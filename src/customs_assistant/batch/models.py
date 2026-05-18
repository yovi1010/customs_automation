"""
Pydantic models for batch processing.
"""

from datetime import date, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from customs_assistant.core.models import Alternative, ConfidenceLevel, ECJRuling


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
    origin_certificates: list[dict[str, Any]] = Field(default_factory=list, description="e.g. [{country: 'CN', cert_type: 'EUR.1', details: '...'}]")
    supplier_declarations: list[str] = Field(default_factory=list)
    country_of_dispatch: str | None = None
    country_of_origin: str | None = None
    bom_components: list[dict[str, str]] = Field(default_factory=list)
    input_hs_codes: list[str] = Field(default_factory=list)
    exw_price: str | None = None
    origin_evidence: list[str] = Field(default_factory=list)
    origin_citations: list[str] = Field(default_factory=list)
    shipping_route: str | None = None  # From Bill of Lading

    # Material & technical info
    material_specs: list[dict[str, str]] = Field(default_factory=list, description="e.g. [{product: '...', material: '95% polyester, 5% elastane'}]")
    technical_details: list[str] = Field(default_factory=list, description="Technical data sheet info")
    intended_use_notes: list[str] = Field(default_factory=list, description="Usage context from POs, emails")

    # Valuation-relevant
    incoterm_mentioned: str | None = None
    freight_to_eu_border: str | None = None
    freight_internal_eu: str | None = None
    freight_total: str | None = None
    freight_split_detected: bool = False
    insurance_cost: str | None = None
    buyer_seller_related: bool | None = None
    royalties_or_license_fees: str | None = None
    assists_or_tooling: str | None = None

    # Raw summary for fallback injection
    raw_summary: str | None = None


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
    pages: list[PageInfo]      # The pages in this chunk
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
    header: InvoiceHeader | None = None
    items: list[dict] = Field(default_factory=list)
    raw_response: str = ""     # For debugging: the raw LLM output


class UploadedInvoice(BaseModel):
    """Represents an uploaded invoice file."""
    filename: str
    file_type: str  # pdf, csv, xlsx, image
    raw_content: bytes
    additional_context: str | None = None  # User-provided context (emails, instructions)
    supporting_docs_context: str | None = None  # Full context incl. transport/other docs (for supporting context extraction)
    upload_timestamp: datetime = Field(default_factory=datetime.now)
    ocr_verified: bool = False  # Whether OCR text was verified by user
    transport_data: dict[str, Any] | None = None  # Extracted transport invoice data (from Layer 2 ingestion)

class ProcessedLineItem(BaseModel):
    """A single line item from an invoice with processing results."""
    line_number: int
    description: str

    # Classification
    taric_code: str | None = None
    taric_description: str | None = None
    classification_reasoning: str | None = None
    confidence_reasoning: str | None = None  # Why this confidence level was chosen
    classification_confidence: ConfidenceLevel | None = None
    legal_notes: list[str] = Field(default_factory=list)
    alternatives: list[Alternative] = Field(default_factory=list)
    ecj_rulings: list[ECJRuling] = Field(default_factory=list)  # AUDIT-008: Relevant ECJ court rulings
    classification_decision_id: str | None = None
    classification_model_provider: str | None = None
    classification_model_id: str | None = None
    classification_prompt_sha: str | None = None
    classification_taric_version: str | None = None
    classification_decided_at: datetime | None = None
    classification_correlation_id: str | None = None

    # Origin
    origin_country: str | None = None
    preference_eligible: bool | None = None
    preference_agreement: str | None = None
    origin_rule: str | None = None
    origin_reasoning: str | None = None
    required_documents: list[str] = Field(default_factory=list)
    origin_confidence: ConfidenceLevel | None = None
    origin_flow_status: str | None = None  # OriginFlowResult.status from batch adapter (ORIG-013)
    missing_information: list[str] = Field(default_factory=list)  # Fields needing human review
    requires_proof_review: bool = False  # AUDIT-005: True when OCR missed proof but preference may apply
    origin_review_required: bool = False  # True when missing origin evidence blocks determination
    origin_evidence: list[str] = Field(default_factory=list)
    origin_citations: list[str] = Field(default_factory=list)
    origin_decision_id: str | None = None
    origin_model_provider: str | None = None
    origin_model_id: str | None = None
    origin_prompt_sha: str | None = None
    origin_taric_version: str | None = None
    origin_agreement_version: str | None = None
    origin_decided_at: datetime | None = None
    origin_correlation_id: str | None = None

    # Valuation
    invoice_value: float | None = None
    currency: str = "EUR"
    quantity: float | None = None
    unit: str | None = None
    incoterm: str | None = None
    customs_value: float | None = None
    duty_rate: float | None = None
    duty_amount: float | None = None
    duty_breakdown: str | None = None  # Markdown string explaining calculation
    regulatory_warnings: list[str] = Field(default_factory=list)
    regulatory_citations: list[str] = Field(default_factory=list)
    manufacturer_name: str | None = None
    additional_taric_code: str | None = None
    proof_or_licence_present: bool | None = None
    quota_claim: bool | None = None
    manual_signoff_required: bool = False
    manual_signoff_completed: bool = False
    manual_signoff_comment: str | None = None
    valuation_confidence: ConfidenceLevel | None = None
    valuation_method_used: str | None = None  # AUDIT-007: e.g. "A", "B", "C", "D", "E", "F"
    valuation_decision_id: str | None = None
    valuation_model_provider: str | None = None
    valuation_model_id: str | None = None
    valuation_prompt_sha: str | None = None
    valuation_taric_version: str | None = None
    valuation_decided_at: datetime | None = None
    valuation_correlation_id: str | None = None

    # Overall status
    status: ItemStatus = ItemStatus.PENDING
    error_message: str | None = None

    # Clarification for low-confidence items
    clarification_needed: str | None = None

    # Structured additional context (for reclassification)
    material_info: str | None = None
    intended_use_info: str | None = None

    # Edit tracking
    user_edited: bool = False
    is_reclassification: bool = False  # Flag to distinguish initial vs reclassification
    reviewed_at: datetime | None = None  # Timestamp when user marked as reviewed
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
    items: list[ProcessedLineItem] = Field(default_factory=list)
    error: str | None = None

    # Invoice metadata (extracted from document)
    invoice_date: date | None = None  # Extracted invoice date for FX rate lookup

    # Structured context from supporting documents (extracted once by LLM)
    supporting_context: SupportingDocContext | None = None

    # Transport invoice data (extracted via Layer 2 ingestion pipeline)
    transport_data: dict[str, Any] | None = None

    # Origin context (collected from user before processing)
    check_origin: bool = False
    target_market: str | None = None
    trade_agreement: str | None = None
    manufacturing_location: str | None = None
    trade_direction: Literal["import", "export"] | None = None  # Defaults to "import" if None and check_origin is True (see classify_item)

    # Timing for ETA calculation
    processing_start_time: datetime | None = None
    estimated_completion_time: datetime | None = None

    # ECJ rulings (AUDIT-008): include in output; disable for perf-sensitive runs
    include_ecj_rulings: bool = True
