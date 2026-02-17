"""
Document Ingestion Pipeline for Customs Valuation
Uses Mistral OCR for document processing and extraction.
"""

import base64
import json
import logging
from pathlib import Path
from typing import Optional
from pydantic import BaseModel, Field

from mistralai import Mistral
import os

logger = logging.getLogger(__name__)


# ============================================================================
# Pydantic Models for Extraction
# ============================================================================

class PartyInfo(BaseModel):
    """Buyer or seller information."""
    name: str = ""
    country: str = ""
    vatNumber: str = ""


class InvoiceHeader(BaseModel):
    """Invoice header information."""
    invoiceNumber: str = ""
    invoiceDate: str = ""
    currency: str = ""
    incoterm: str = ""  # "NOT_FOUND" if missing
    receiver: Optional[PartyInfo] = None
    issuer: Optional[PartyInfo] = None


class LineItem(BaseModel):
    """Invoice line item."""
    description: str = ""
    quantity: float = 0
    unitPrice: float = 0
    totalAmount: float = 0


class InvoiceTotals(BaseModel):
    """Invoice totals and costs."""
    subtotal: float = 0
    vat: float = 0
    total: float = 0
    freightCost: float = -1  # -1 means unknown (not zero)
    insuranceCost: float = -1  # -1 means unknown (not zero)


class ExtractedInvoice(BaseModel):
    """Complete extracted invoice data."""
    header: InvoiceHeader
    items: list[LineItem] = Field(default_factory=list)
    totals: InvoiceTotals


class IngestionResult(BaseModel):
    """Complete result from document ingestion."""
    raw_markdown: str
    extracted_data: ExtractedInvoice
    pages_processed: int
    validation_issues: list[str] = Field(default_factory=list)
    requires_human_review: bool = False


# ============================================================================
# JSON Schema for Mistral Extraction
# ============================================================================

INVOICE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "invoice_data",
        "schema": {
            "type": "object",
            "properties": {
                "header": {
                    "type": "object",
                    "properties": {
                        "invoiceNumber": {"type": "string"},
                        "invoiceDate": {"type": "string"},
                        "currency": {"type": "string"},
                        "incoterm": {"type": "string"},
                        "receiver": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "country": {
                                    "type": "string",
                                    "description": "2-letter ISO country code (e.g., CA, US, BG, DE). Extract from address if not explicitly stated."
                                },
                                "vatNumber": {"type": "string"}
                            },
                            "required": ["country"]
                        },
                        "issuer": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "country": {
                                    "type": "string",
                                    "description": "2-letter ISO country code (e.g., CA, US, BG, DE). Extract from address if not explicitly stated."
                                },
                                "vatNumber": {"type": "string"}
                            },
                            "required": ["country"]
                        }
                    },
                    "required": ["invoiceNumber", "invoiceDate"]
                },
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "description": {"type": "string"},
                            "quantity": {"type": "number"},
                            "unitPrice": {"type": "number"},
                            "totalAmount": {"type": "number"}
                        }
                    }
                },
                "totals": {
                    "type": "object",
                    "properties": {
                        "subtotal": {"type": "number"},
                        "vat": {"type": "number"},
                        "total": {"type": "number"},
                        "freightCost": {"type": "number"},
                        "insuranceCost": {"type": "number"}
                    },
                    "required": ["total"]
                }
            },
            "required": ["header", "items", "totals"]
        }
    }
}


# ============================================================================
# Document Ingestion Class
# ============================================================================

class DocumentIngestion:
    """
    Document ingestion pipeline using Mistral OCR.
    
    Two-pass extraction:
    1. OCR → markdown (preserves raw content for audit)
    2. LLM → structured JSON (with validation)
    """
    
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("MISTRAL_API_KEY")
        if not self.api_key:
            raise ValueError("MISTRAL_API_KEY required")
        self.client = Mistral(api_key=self.api_key)
    
    def _get_document_payload(self, file_path: str) -> dict:
        """Create document payload for Mistral OCR based on file type."""
        path = Path(file_path)
        ext = path.suffix.lower().lstrip('.')
        
        with open(file_path, "rb") as f:
            base64_data = base64.b64encode(f.read()).decode('utf-8')
        
        if ext == 'pdf':
            return {
                "type": "document_url",
                "document_url": f"data:application/pdf;base64,{base64_data}"
            }
        elif ext in ('png', 'jpg', 'jpeg'):
            mime = "image/png" if ext == "png" else "image/jpeg"
            return {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{base64_data}"}
            }
        else:
            raise ValueError(f"Unsupported file type: {ext}. Use PDF, PNG, or JPEG.")
    
    def ocr_document(self, file_path: str) -> tuple[str, int]:
        """
        Run OCR on document and return markdown content with tables embedded.
        
        Returns:
            tuple: (markdown_content, pages_processed)
        """
        logger.info(f"Processing document: {file_path}")
        
        document = self._get_document_payload(file_path)
        
        response = self.client.ocr.process(
            model="mistral-ocr-latest",
            document=document,
            table_format="html"
        )
        
        # Build markdown with tables embedded
        full_markdown_parts = []
        for page in response.pages:
            page_md = page.markdown
            
            # Replace table placeholders with actual table content
            if page.tables:
                for table in page.tables:
                    placeholder = f"[{table.id}]({table.id})"
                    # Convert HTML table to markdown-friendly format or keep as HTML
                    table_content = f"\n\n<!-- TABLE: {table.id} -->\n{table.content}\n<!-- END TABLE -->\n\n"
                    page_md = page_md.replace(placeholder, table_content)
            
            full_markdown_parts.append(page_md)
        
        markdown = "\n\n".join(full_markdown_parts)
        pages = response.usage_info.pages_processed
        
        logger.info(f"OCR complete: {pages} pages processed")
        return markdown, pages
    
    def extract_invoice_data(self, markdown: str) -> dict:
        """
        Extract structured invoice data from markdown using LLM.
        
        Uses careful prompting to handle missing fields properly.
        """
        extraction_prompt = f"""Extract invoice data from this document for customs valuation purposes.

IMPORTANT RULES:
- For text fields not found in the document, use empty string ""
- For numeric fields not found, use 0
- For incoterm: only extract if explicitly stated (e.g., EXW, FOB, CIF, DAP, DDP). If not found, use "NOT_FOUND"
- For freightCost/insuranceCost: only extract if explicitly listed as separate line items. Use -1 to indicate "unknown/not found" (this is different from 0 which means "confirmed zero cost")
- Extract ALL line items with their descriptions, quantities, and prices
- Verify that line item totals sum correctly where possible

Document content:
{markdown}
"""
        
        response = self.client.chat.complete(
            model="mistral-small-latest",
            messages=[{"role": "user", "content": extraction_prompt}],
            response_format=INVOICE_SCHEMA
        )
        
        return json.loads(response.choices[0].message.content)
    
    def validate_extraction(self, extracted: dict, markdown: str) -> tuple[list[str], bool]:
        """
        Validate extracted data and identify issues for human review.
        
        Returns:
            tuple: (list of issues, requires_human_review flag)
        """
        issues = []
        
        header = extracted.get("header", {})
        totals = extracted.get("totals", {})
        items = extracted.get("items", [])
        
        # Check required header fields
        if not header.get("invoiceNumber"):
            issues.append("MISSING_INVOICE_NUMBER: Could not extract invoice number")
        
        if not header.get("invoiceDate"):
            issues.append("MISSING_INVOICE_DATE: Could not extract invoice date")
        
        if not header.get("currency"):
            issues.append("MISSING_CURRENCY: Currency not found - required for valuation")
        
        # Check incoterm (critical for CIF calculation)
        incoterm = header.get("incoterm", "")
        if incoterm in ("", "NOT_FOUND"):
            issues.append("MISSING_INCOTERM: Delivery terms not found - required for customs value calculation")
        elif incoterm not in ("EXW", "FCA", "CPT", "CIP", "DAP", "DPU", "DDP", "FAS", "FOB", "CFR", "CIF"):
            issues.append(f"INVALID_INCOTERM: '{incoterm}' is not a recognized Incoterm")
        
        # Check freight and insurance (needed for non-CIF terms)
        if totals.get("freightCost", -1) == -1:
            if incoterm in ("EXW", "FCA", "FAS", "FOB"):
                issues.append("MISSING_FREIGHT: Freight cost required for EXW/FOB terms but not found")
        
        if totals.get("insuranceCost", -1) == -1:
            if incoterm in ("EXW", "FCA", "FAS", "FOB", "CFR", "CPT"):
                issues.append("MISSING_INSURANCE: Insurance cost may be needed but not found")
        
        # Verify line item math
        if items:
            calculated_subtotal = sum(item.get("totalAmount", 0) for item in items)
            reported_subtotal = totals.get("subtotal", 0)
            
            if reported_subtotal > 0 and abs(calculated_subtotal - reported_subtotal) > 0.01:
                issues.append(
                    f"SUBTOTAL_MISMATCH: Line items sum to {calculated_subtotal:.2f}, "
                    f"but document shows {reported_subtotal:.2f}"
                )
        
        # Check seller/buyer countries (needed for origin/preference)
        issuer = header.get("issuer", {})
        receiver = header.get("receiver", {})
        
        if not issuer.get("country"):
            issues.append("MISSING_SELLER_COUNTRY: Seller country not found - needed for origin determination")
        
        if not receiver.get("country"):
            issues.append("MISSING_BUYER_COUNTRY: Buyer country not found")
        
        requires_review = len(issues) > 0
        return issues, requires_review
    
    def ingest(self, file_path: str) -> IngestionResult:
        """
        Complete document ingestion pipeline.
        
        Steps:
        1. OCR document → markdown
        2. Extract structured data via LLM
        3. Validate and flag issues
        
        Returns:
            IngestionResult with extracted data and validation status
        """
        # Step 1: OCR
        markdown, pages = self.ocr_document(file_path)
        
        # Step 2: Extract
        extracted = self.extract_invoice_data(markdown)
        
        # Step 3: Validate
        issues, requires_review = self.validate_extraction(extracted, markdown)
        
        # Build result
        return IngestionResult(
            raw_markdown=markdown,
            extracted_data=ExtractedInvoice(**extracted),
            pages_processed=pages,
            validation_issues=issues,
            requires_human_review=requires_review
        )


# ============================================================================
# Convenience Function
# ============================================================================

def ingest_invoice(file_path: str, api_key: Optional[str] = None) -> IngestionResult:
    """
    Convenience function for invoice ingestion.
    
    Args:
        file_path: Path to PDF or image file
        api_key: Mistral API key (defaults to MISTRAL_API_KEY env var)
    
    Returns:
        IngestionResult with extracted data and validation flags
    
    Example:
        result = ingest_invoice("invoice.pdf")
        print(result.extracted_data.header.invoiceNumber)
        print(result.validation_issues)
        if result.requires_human_review:
            print("Manual review needed!")
    """
    ingestion = DocumentIngestion(api_key=api_key)
    return ingestion.ingest(file_path)
