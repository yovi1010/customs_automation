"""
Document Ingestion Pipeline for Customs Valuation
Uses Mistral OCR for document processing and extraction.
"""

import asyncio
import base64
import json
import logging
from pathlib import Path
from typing import Optional
from pydantic import BaseModel, Field

from mistralai import Mistral
import os

from customs_assistant.valuation.models import TransportInvoiceExtraction, TransportLeg
from customs_assistant.valuation.document_models import (
    CMRExtraction,
    BillOfLadingExtraction,
    AirWaybillExtraction,
    OriginCertificateExtraction,
    CertificateOfOriginExtraction,
    PhytosanitaryExtraction,
    InsuranceCertificateExtraction,
    OtherDocumentExtraction,
)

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
# Transport Invoice JSON Schema for Mistral Extraction
# ============================================================================

TRANSPORT_INVOICE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "transport_invoice_data",
        "schema": {
            "type": "object",
            "properties": {
                "transportInvoiceNumber": {"type": "string"},
                "transportInvoiceDate": {"type": "string"},
                "carrierName": {"type": "string"},
                "currency": {"type": "string"},
                "legs": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "origin": {"type": "string"},
                            "destination": {"type": "string"},
                            "amount": {"type": "number"},
                            "currency": {"type": "string"},
                            "is_pre_eu_entry": {
                                "type": ["boolean", "null"],
                                "description": (
                                    "true if leg ends at/before EU entry point, "
                                    "false if leg starts at/after EU entry, "
                                    "null if undetermined"
                                )
                            },
                            "description": {
                                "type": "string",
                                "description": "Raw text describing this leg (e.g. 'Pre-carriage', 'Main carriage', 'On-carriage')"
                            }
                        },
                        "required": ["origin", "destination", "amount"]
                    }
                },
                "totalAmount": {"type": "number"},
                "freightToEuBorder": {
                    "type": ["number", "null"],
                    "description": "Sum of costs for legs up to and including the EU entry point. null if not determinable."
                },
                "freightInternalEu": {
                    "type": ["number", "null"],
                    "description": "Sum of costs for legs from the EU entry point to the final destination. null if not determinable."
                },
                "freightSplitDetected": {
                    "type": "boolean",
                    "description": "true if the invoice contains separate cost lines for pre-EU and intra-EU segments"
                },
                "euEntryPoint": {
                    "type": ["string", "null"],
                    "description": "The EU port/border crossing identified as the entry point (e.g. Rotterdam, Hamburg, Piraeus)"
                },
                "originLocation": {
                    "type": ["string", "null"],
                    "description": "Shipment origin location"
                },
                "finalDestination": {
                    "type": ["string", "null"],
                    "description": "Final delivery destination"
                }
            },
            "required": ["totalAmount", "freightSplitDetected"]
        }
    }
}


class TransportIngestionResult(BaseModel):
    """Complete result from transport document ingestion."""
    raw_markdown: str
    extracted_data: Optional["TransportInvoiceExtraction"] = None
    pages_processed: int
    validation_issues: list[str] = Field(default_factory=list)
    requires_human_review: bool = False


# EU member state ports and border crossings commonly seen on transport invoices.
# Used for validation heuristics — not exhaustive, but covers the major entry points.
EU_ENTRY_POINTS = {
    # Major container ports
    "rotterdam", "antwerp", "hamburg", "bremerhaven", "le havre",
    "piraeus", "algeciras", "valencia", "barcelona", "genoa", "gioia tauro",
    "felixstowe", "gdansk", "koper", "constanta", "thessaloniki",
    "marseille", "lisbon", "sines", "trieste", "ravenna", "livorno",
    # Major airports (freight)
    "frankfurt", "amsterdam schiphol", "paris cdg", "liege", "luxembourg",
    "leipzig", "cologne", "brussels", "vienna", "warsaw",
    # Road/rail border crossings
    "kapitan andreevo", "kulata", "svilengrad",  # Bulgaria
    "calais", "dunkirk",  # France
    "halkali", "kapikule",  # Turkey-EU border
}

# Countries that are EU member states (ISO 3166-1 alpha-2)
EU_COUNTRIES = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR",
    "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL",
    "PL", "PT", "RO", "SK", "SI", "ES", "SE",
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
    
    async def ocr_document(self, file_path: str) -> tuple[str, int, list[str]]:
        """
        Run OCR on document and return markdown content with tables embedded.
        
        Returns:
            tuple: (markdown_content, pages_processed, per_page_markdowns)
                - markdown_content: all pages joined into a single string
                - pages_processed: number of pages processed by OCR
                - per_page_markdowns: list of markdown strings, one per page
        """
        logger.info(f"Processing document: {file_path}")
        
        document = self._get_document_payload(file_path)
        
        response = await asyncio.to_thread(
            self.client.ocr.process,
            model="mistral-ocr-latest",
            document=document,
            table_format="html",
            include_image_base64=False,
            extract_header=True,
            extract_footer=True
        )
        
        # Build markdown with tables embedded, keeping per-page results
        per_page_markdowns = []
        for page in response.pages:
            # Prepend header / append footer (extract_header/extract_footer
            # remove them from page.markdown and place them in separate fields)
            header = getattr(page, 'header', None) or ""
            footer = getattr(page, 'footer', None) or ""
            page_md = f"{header}\n\n{page.markdown}" if header else page.markdown
            if footer:
                page_md = f"{page_md}\n\n{footer}"
            
            # Replace table placeholders with actual table content
            if page.tables:
                for table in page.tables:
                    placeholder = f"[{table.id}]({table.id})"
                    # Convert HTML table to markdown-friendly format or keep as HTML
                    table_content = f"\n\n<!-- TABLE: {table.id} -->\n{table.content}\n<!-- END TABLE -->\n\n"
                    page_md = page_md.replace(placeholder, table_content)
            
            per_page_markdowns.append(page_md)
        
        markdown = "\n\n".join(per_page_markdowns)
        pages = response.usage_info.pages_processed
        
        logger.info(f"OCR complete: {pages} pages processed")
        return markdown, pages, per_page_markdowns
    
    async def extract_invoice_data(self, markdown: str) -> dict:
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
        
        response = await asyncio.to_thread(
            self.client.chat.complete,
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
                issues.append(f"MISSING_FREIGHT: Freight cost required for {incoterm} terms but not found")
        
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
    
    async def ingest(self, file_path: str) -> IngestionResult:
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
        markdown, pages, _per_page = await self.ocr_document(file_path)
        
        # Step 2: Extract
        extracted = await self.extract_invoice_data(markdown)
        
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

    # ====================================================================
    # Transport Invoice Extraction
    # ====================================================================

    async def extract_transport_data(self, markdown: str) -> dict:
        """
        Extract structured transport/freight invoice data from markdown using LLM.

        The prompt is tuned to detect:
        - Multi-leg cost breakdowns (pre-carriage, main carriage, on-carriage)
        - EU entry point identification
        - Lump-sum vs split freight invoices
        """
        extraction_prompt = f"""You are a customs valuation specialist analyzing a transport/freight invoice.

Your task is to extract structured data about shipping costs and route legs for customs duty purposes.

CRITICAL CONTEXT:
Under EU customs law (UCC Article 71), only transport costs up to the EU point of entry
are included in the customs value. Transport costs WITHIN the EU (from the entry port to
the final destination) must be separated and excluded.

EXTRACTION RULES:
1. **Legs**: Extract each separately priced transport segment as a "leg" with origin, destination, and cost.
   - Common labels: "pre-carriage", "main carriage", "on-carriage", "inland haulage",
     "ocean freight", "destination charges", "delivery", "last mile"
   - A leg from a non-EU origin to an EU port is pre-EU entry (is_pre_eu_entry = true)
   - A leg from an EU location to another EU location is intra-EU (is_pre_eu_entry = false)
   - If you cannot determine, set is_pre_eu_entry to null

2. **EU entry point**: Identify the first EU port/border crossing in the route.
   Common EU entry ports: Rotterdam, Antwerp, Hamburg, Bremerhaven, Le Havre, Piraeus,
   Algeciras, Valencia, Barcelona, Genoa, Felixstowe, Gdansk, Koper, Constanta, Trieste.

3. **Split detection**:
   - Set freightSplitDetected = true if costs are broken down by route segment
   - Set freightSplitDetected = false if only a single total freight amount is shown

4. **Totals**:
   - freightToEuBorder: sum of all leg costs up to and including the EU entry point
   - freightInternalEu: sum of all leg costs from the EU entry point onward
   - If split not detected, set both to null and only populate totalAmount

5. **Missing fields**: Use empty string "" for text, 0 for numbers, null for nullable fields

STRICT FREIGHT SPLIT RULE (UCC IA Art. 138 — costs must be actual and evidenced):
DO NOT guess or calculate freight splits based on distance. If the document shows a single
lump-sum cost for a journey spanning outside and inside the EU, and does not explicitly
itemize the split, return the ENTIRE amount as `freightToEuBorder` and set
`freightInternalEu` to null. Never apportion costs by estimating relative distances,
travel times, or any other heuristic — only itemised, document-backed splits are acceptable.

Document content:
{markdown}
"""

        from customs_assistant.core.llm_providers import get_llm_provider
        from customs_assistant.core.config import get_valuation_config

        config = get_valuation_config()
        provider = get_llm_provider(config)
        response = await provider.generate(extraction_prompt, json_mode=True)
        cleaned = response.replace("```json", "").replace("```", "").strip()
        return json.loads(cleaned)

    def validate_transport_extraction(
        self, extracted: dict, markdown: str
    ) -> tuple[list[str], bool]:
        """
        Validate extracted transport data and identify issues for human review.

        Checks:
        - Leg amounts sum to total
        - EU entry point is recognized
        - Split consistency (legs classified vs totals)
        - Missing critical fields

        Returns:
            tuple: (list of issues, requires_human_review flag)
        """
        issues = []
        legs = extracted.get("legs", [])
        total = extracted.get("totalAmount", 0)
        split_detected = extracted.get("freightSplitDetected", False)
        to_border = extracted.get("freightToEuBorder")
        internal = extracted.get("freightInternalEu")
        eu_entry = extracted.get("euEntryPoint")

        # --- Total amount ---
        if not total or total <= 0:
            issues.append(
                "MISSING_TOTAL: Transport invoice total amount is zero or missing"
            )

        # --- Leg-level checks ---
        if legs:
            leg_sum = sum(leg.get("amount", 0) for leg in legs)
            if total > 0 and abs(leg_sum - total) > 0.01 * total:
                issues.append(
                    f"LEG_SUM_MISMATCH: Leg amounts sum to {leg_sum:.2f} "
                    f"but total is {total:.2f}"
                )

            # Check for unclassified legs
            unclassified = [
                leg for leg in legs if leg.get("is_pre_eu_entry") is None
            ]
            if unclassified:
                descs = [
                    f"{leg.get('origin', '?')}→{leg.get('destination', '?')}"
                    for leg in unclassified
                ]
                issues.append(
                    f"UNCLASSIFIED_LEGS: Could not determine EU entry status for: "
                    f"{', '.join(descs)}"
                )

        # --- Split consistency ---
        if split_detected:
            if to_border is None and internal is None:
                issues.append(
                    "SPLIT_INCONSISTENCY: freightSplitDetected=true but neither "
                    "freightToEuBorder nor freightInternalEu is populated"
                )
            elif to_border is not None and internal is not None and total > 0:
                split_sum = (to_border or 0) + (internal or 0)
                if abs(split_sum - total) > 0.01 * total:
                    issues.append(
                        f"SPLIT_SUM_MISMATCH: EU border ({to_border:.2f}) + "
                        f"internal ({internal:.2f}) = {split_sum:.2f}, "
                        f"but total is {total:.2f}"
                    )
        else:
            # No split: warn if total exists but we can't break it down
            if total > 0 and to_border is None:
                issues.append(
                    "NO_SPLIT_DETECTED: Single lump-sum freight — cannot separate "
                    "pre-EU and intra-EU portions. Full amount will be used as "
                    "freight to EU border (conservative approach). Provide a "
                    "breakdown or transport contract for accurate apportionment."
                )

        # --- EU entry point ---
        if eu_entry:
            if eu_entry.lower().strip() not in EU_ENTRY_POINTS:
                issues.append(
                    f"UNKNOWN_EU_ENTRY_POINT: '{eu_entry}' is not in the recognized "
                    f"list of EU entry points — verify manually"
                )
        elif split_detected:
            issues.append(
                "MISSING_EU_ENTRY_POINT: Split detected but no EU entry point "
                "identified — needed to verify leg classification"
            )

        # --- Invoice metadata ---
        if not extracted.get("transportInvoiceNumber"):
            issues.append(
                "MISSING_TRANSPORT_INVOICE_NUMBER: No transport invoice number found"
            )

        if not extracted.get("carrierName"):
            issues.append("MISSING_CARRIER: Carrier/forwarder name not found")

        requires_review = len(issues) > 0
        return issues, requires_review

    # ====================================================================
    # CMR Extraction
    # ====================================================================

    async def extract_cmr_data(self, markdown: str) -> dict:
        """Extract structured data from a CMR road consignment note."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this CMR
(Convention relative au contrat de transport international de Marchandises par Route).

CMR boxes reference:
- Box 1: Sender  - Box 2: Consignee  - Box 3: Place of delivery
- Box 4: Place/date of loading  - Box 6: Goods description
- Box 8: Number of packages  - Box 11: Gross weight (kg)
- Box 16: Carrier  - Box 18: Vehicle registration
- Box 21: Border crossing points

CRITICAL: Identify the EU entry point — the first border crossing into EU territory.
EU member states: AT, BE, BG, HR, CY, CZ, DK, EE, FI, FR, DE, GR, HU, IE, IT, LV, LT, LU, MT, NL, PL, PT, RO, SK, SI, ES, SE.

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Bill of Lading Extraction
    # ====================================================================

    async def extract_bill_of_lading_data(self, markdown: str) -> dict:
        """Extract structured data from a Bill of Lading."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this Bill of Lading.

CRITICAL: Identify the EU entry port — typically the port of discharge if it is in the EU.
EU member states: AT, BE, BG, HR, CY, CZ, DK, EE, FI, FR, DE, GR, HU, IE, IT, LV, LT, LU, MT, NL, PL, PT, RO, SK, SI, ES, SE.

Extract: bl_number, shipper, consignee, notify_party, port_of_loading, port_of_discharge,
place_of_delivery, vessel_name, voyage_number, container_numbers (list), seal_numbers (list),
goods_description, gross_weight_kg, number_of_packages, date_of_issue (YYYY-MM-DD),
freight_payable_at ("ORIGIN" or "DESTINATION"), declared_value_for_customs (if present),
eu_entry_port, eu_entry_country (2-letter ISO code).

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Air Waybill Extraction
    # ====================================================================

    async def extract_air_waybill_data(self, markdown: str) -> dict:
        """Extract structured data from an Air Waybill."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this Air Waybill.

CRITICAL: Identify the EU entry airport — typically the airport of destination if in the EU.
EU member states: AT, BE, BG, HR, CY, CZ, DK, EE, FI, FR, DE, GR, HU, IE, IT, LV, LT, LU, MT, NL, PL, PT, RO, SK, SI, ES, SE.

Extract: awb_number, shipper, consignee, airport_of_departure, airport_of_destination,
carrier, flight_date (YYYY-MM-DD), goods_description, gross_weight_kg, chargeable_weight_kg,
number_of_pieces, declared_value_for_customs (if present), declared_value_currency,
date_of_issue (YYYY-MM-DD), eu_entry_airport, eu_entry_country (2-letter ISO code).

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Origin Certificate (EUR.1 / Form A / REX) Extraction
    # ====================================================================

    async def extract_origin_certificate_data(self, markdown: str) -> dict:
        """Extract structured data from a preferential origin certificate."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this
preferential origin certificate (EUR.1, Form A, REX, or EUR-MED).

Extract: certificate_type ("EUR.1", "FORM_A", "REX", "EUR-MED"),
certificate_number, exporter_name, exporter_country (2-letter ISO), consignee_name,
consignee_country (2-letter ISO), country_of_origin (2-letter ISO), destination_country,
goods_description, hs_codes (list of HS codes mentioned), issuing_authority,
date_of_issue (YYYY-MM-DD), validity_end_date (YYYY-MM-DD if stated),
trade_agreement (name of the trade agreement/arrangement referenced).

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Certificate of Origin (non-preferential) Extraction
    # ====================================================================

    async def extract_certificate_of_origin_data(self, markdown: str) -> dict:
        """Extract structured data from a non-preferential certificate of origin."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this
non-preferential certificate of origin.

Extract: certificate_number, exporter_name, exporter_country (2-letter ISO),
consignee_name, consignee_country (2-letter ISO), country_of_origin (2-letter ISO),
goods_description, issuing_authority, date_of_issue (YYYY-MM-DD).

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Phytosanitary / Health Certificate Extraction
    # ====================================================================

    async def extract_phytosanitary_data(self, markdown: str) -> dict:
        """Extract structured data from a phytosanitary or health certificate."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this
phytosanitary, health, or veterinary certificate.

Extract: certificate_type ("PHYTOSANITARY", "HEALTH", "VETERINARY"),
certificate_number, issuing_authority, issuing_country (2-letter ISO),
country_of_origin (2-letter ISO), place_of_origin, goods_description,
botanical_name (for phytosanitary — Latin name if present), quantity (e.g. "1200 boxes"),
treatment_applied (any treatment mentioned), date_of_issue (YYYY-MM-DD),
date_of_inspection (YYYY-MM-DD), port_of_entry, expiry_date (YYYY-MM-DD if stated).

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Insurance Certificate Extraction
    # ====================================================================

    async def extract_insurance_data(self, markdown: str) -> dict:
        """Extract structured data from a cargo insurance certificate."""
        prompt = f"""You are a customs documentation expert. Extract structured data from this
cargo/transport insurance certificate or policy.

CRITICAL for customs valuation: The premium_amount feeds into customs value calculation
(UCC Article 71§1(e)). Identify whether coverage extends beyond the EU entry point
(if so, the premium may need to be split similarly to freight).

Extract: policy_number, insurer_name, insured_party, coverage_amount, coverage_currency,
premium_amount (the cost of the insurance), premium_currency, voyage_from, voyage_to,
goods_description, risks_covered (e.g. "All Risks", "ICC(A)", "ICC(C)"),
date_of_issue (YYYY-MM-DD), covers_intra_eu (true if coverage explicitly extends
to a destination inside the EU, beyond the EU entry point; false otherwise).

Document content:
{markdown}
"""
        response = await asyncio.to_thread(
            self.client.chat.complete,
            model="mistral-small-latest",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(response.choices[0].message.content)

    # ====================================================================
    # Generic document extraction dispatch
    # ====================================================================

    async def extract_document_by_type(self, doc_type: str, markdown: str) -> dict:
        """
        Route extraction to the appropriate method based on document type.

        Args:
            doc_type: string value from DocumentType enum
            markdown: OCR'd text content

        Returns:
            dict of extracted fields (keys match the corresponding Pydantic model)
        """
        _EXTRACTORS = {
            "cmr": self.extract_cmr_data,
            "bill_of_lading": self.extract_bill_of_lading_data,
            "air_waybill": self.extract_air_waybill_data,
            "origin_certificate": self.extract_origin_certificate_data,
            "certificate_of_origin": self.extract_certificate_of_origin_data,
            "phytosanitary": self.extract_phytosanitary_data,
            "insurance_certificate": self.extract_insurance_data,
            "transport_invoice": self.extract_transport_data,
            "invoice": self.extract_invoice_data,
        }
        extractor = _EXTRACTORS.get(doc_type)
        if extractor:
            return await extractor(markdown)
        # OTHER / UNKNOWN — return minimal extraction
        return {
            "document_title": "",
            "raw_text_summary": markdown[:500],
            "possible_type": doc_type,
        }

    async def ingest_transport(self, file_path: str) -> TransportIngestionResult:
        """
        Complete transport document ingestion pipeline.

        Steps:
        1. OCR document → markdown
        2. Extract structured transport data via LLM
        3. Validate and flag issues
        4. Build TransportInvoiceExtraction model

        Returns:
            TransportIngestionResult with extracted data and validation status
        """
        from decimal import Decimal

        # Step 1: OCR
        markdown, pages, _per_page = await self.ocr_document(file_path)

        # Step 2: Extract
        extracted = await self.extract_transport_data(markdown)

        # Step 3: Validate
        issues, requires_review = self.validate_transport_extraction(
            extracted, markdown
        )

        # Step 4: Build the domain model
        legs = [
            TransportLeg(
                origin=leg.get("origin", ""),
                destination=leg.get("destination", ""),
                amount=Decimal(str(leg.get("amount", 0))),
                currency=leg.get("currency", extracted.get("currency", "EUR")),
                is_pre_eu_entry=leg.get("is_pre_eu_entry"),
                description=leg.get("description", ""),
            )
            for leg in extracted.get("legs", [])
        ]

        to_border_raw = extracted.get("freightToEuBorder")
        internal_raw = extracted.get("freightInternalEu")

        extraction_model = TransportInvoiceExtraction(
            transport_invoice_number=extracted.get("transportInvoiceNumber", ""),
            transport_invoice_date=extracted.get("transportInvoiceDate", ""),
            carrier_name=extracted.get("carrierName", ""),
            currency=extracted.get("currency", "EUR"),
            legs=legs,
            total_amount=Decimal(str(extracted.get("totalAmount", 0))),
            freight_to_eu_border=(
                Decimal(str(to_border_raw)) if to_border_raw is not None else None
            ),
            freight_internal_eu=(
                Decimal(str(internal_raw)) if internal_raw is not None else None
            ),
            freight_split_detected=extracted.get("freightSplitDetected", False),
            eu_entry_point=extracted.get("euEntryPoint"),
            origin_location=extracted.get("originLocation"),
            final_destination=extracted.get("finalDestination"),
            validation_issues=issues,
            requires_human_review=requires_review,
        )

        return TransportIngestionResult(
            raw_markdown=markdown,
            extracted_data=extraction_model,
            pages_processed=pages,
            validation_issues=issues,
            requires_human_review=requires_review,
        )


# ============================================================================
# Convenience Functions
# ============================================================================

async def ingest_invoice(file_path: str, api_key: Optional[str] = None) -> IngestionResult:
    """
    Convenience function for invoice ingestion.
    
    Args:
        file_path: Path to PDF or image file
        api_key: Mistral API key (defaults to MISTRAL_API_KEY env var)
    
    Returns:
        IngestionResult with extracted data and validation flags
    
    Example:
        result = await ingest_invoice("invoice.pdf")
        print(result.extracted_data.header.invoiceNumber)
        print(result.validation_issues)
        if result.requires_human_review:
            print("Manual review needed!")
    """
    ingestion = DocumentIngestion(api_key=api_key)
    return await ingestion.ingest(file_path)


async def ingest_transport_invoice(
    file_path: str, api_key: Optional[str] = None
) -> TransportIngestionResult:
    """
    Convenience function for transport/freight invoice ingestion.

    Args:
        file_path: Path to PDF or image file
        api_key: Mistral API key (defaults to MISTRAL_API_KEY env var)

    Returns:
        TransportIngestionResult with extracted data and validation flags

    Example:
        result = await ingest_transport_invoice("freight_invoice.pdf")
        print(result.extracted_data.freight_split_detected)
        print(result.extracted_data.freight_to_eu_border)
        if result.requires_human_review:
            print("Manual review needed!", result.validation_issues)
    """
    ingestion = DocumentIngestion(api_key=api_key)
    return await ingestion.ingest_transport(file_path)
