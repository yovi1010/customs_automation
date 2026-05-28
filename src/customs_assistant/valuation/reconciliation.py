"""
Multi-Document Reconciliation for Customs Valuation
Handles invoice + packing list matching and merging.
"""

import json
import logging
import os
from difflib import SequenceMatcher
from enum import Enum
from typing import Protocol

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class _MistralChatResource(Protocol):
    """Subset of the Mistral chat client used for reconciliation."""

    def complete(self, *args: object, **kwargs: object) -> object:
        """Complete a chat request."""


class _MistralClient(Protocol):
    """Mistral client surface required by this module."""

    chat: _MistralChatResource


class _MistralClientFactory(Protocol):
    """Callable that builds a Mistral client."""

    def __call__(self, *, api_key: str) -> _MistralClient:
        """Create a client from an API key."""


Mistral: _MistralClientFactory | None = None
_client: _MistralClient | None = None


def _get_mistral_client_factory() -> _MistralClientFactory:
    """Import and cache the Mistral client factory on first use."""

    global Mistral
    if Mistral is None:
        from mistralai import Mistral as imported_mistral

        Mistral = imported_mistral
    return Mistral


def _get_client() -> _MistralClient:
    """Lazy-initialize Mistral client. Raises if API key is not set."""
    global _client
    if _client is None:
        api_key = os.environ.get("MISTRAL_API_KEY")
        if not api_key:
            raise RuntimeError("MISTRAL_API_KEY environment variable is not set")
        _client = _get_mistral_client_factory()(api_key=api_key)
    return _client


# ============================================================================
# High-Level Pipeline
# ============================================================================

async def process_shipment_documents(file_paths: list[str]) -> "ReconciliationResult":
    """
    Process multiple documents for a single shipment.
    Automatically classifies, extracts, and reconciles.
    
    Args:
        file_paths: List of paths to invoice and/or packing list files
        
    Returns:
        ReconciliationResult with merged data and any issues
    """
    import asyncio

    from customs_assistant.valuation.ingestion import DocumentIngestion

    ingestion = DocumentIngestion()
    invoice_data = None
    packing_data = None
    transport_data = None
    issues = []

    for path in file_paths:
        # First pass: OCR + classify
        markdown, _pages, _per_page = await ingestion.ocr_document(path)
        doc_type = await asyncio.to_thread(classify_document, markdown)

        if doc_type == DocumentType.INVOICE:
            if invoice_data is not None:
                issues.append(f"Multiple invoices detected - using first one, ignoring {path}")
            else:
                extracted = await ingestion.extract_invoice_data(markdown)
                inv_issues, _ = ingestion.validate_extraction(extracted, markdown)
                issues.extend(inv_issues)
                invoice_data = extracted
        elif doc_type == DocumentType.PACKING_LIST:
            if packing_data is not None:
                issues.append(f"Multiple packing lists detected - using first one, ignoring {path}")
            else:
                packing_data = await extract_packing_list(markdown)
        elif doc_type == DocumentType.TRANSPORT_INVOICE:
            if transport_data is not None:
                issues.append(f"Multiple transport invoices detected - using first one, ignoring {path}")
            else:
                transport_extracted = await ingestion.extract_transport_data(markdown)
                transport_issues, _ = ingestion.validate_transport_extraction(
                    transport_extracted, markdown
                )
                issues.extend(transport_issues)
                transport_data = transport_extracted
        else:
            issues.append(f"Could not classify document: {path}")

    if invoice_data is None:
        return ReconciliationResult(
            mergedItems=[],
            invoiceTotal=0,
            totalNetWeight=0,
            totalGrossWeight=0,
            issues=["No invoice found in uploaded documents"]
        )

    result = reconcile_documents(invoice_data, packing_data, additional_issues=issues)

    # Attach transport data to the result if available
    if transport_data is not None:
        result.transport_data = transport_data

    return result


# ============================================================================
# Enums & Models
# ============================================================================

class DocumentType(str, Enum):
    INVOICE = "invoice"
    PACKING_LIST = "packing_list"
    TRANSPORT_INVOICE = "transport_invoice"
    CMR = "cmr"
    BILL_OF_LADING = "bill_of_lading"
    AIR_WAYBILL = "air_waybill"
    ORIGIN_CERTIFICATE = "origin_certificate"          # EUR.1, Form A, REX
    CERTIFICATE_OF_ORIGIN = "certificate_of_origin"    # Non-preferential
    PHYTOSANITARY = "phytosanitary"
    INSURANCE_CERTIFICATE = "insurance_certificate"
    OTHER = "other"
    UNKNOWN = "unknown"


class PackingItem(BaseModel):
    """Single item from packing list."""
    description: str = ""
    quantity: float = 0.0
    netWeight: float = 0.0  # kg
    grossWeight: float = 0.0  # kg
    dimensions: str = ""  # e.g., "30x20x10 cm"
    packageCount: int = 0


class PackingListData(BaseModel):
    """Extracted packing list data."""
    documentNumber: str = ""
    documentDate: str = ""
    invoiceReference: str = ""  # linked invoice number if present
    shipper: str = ""
    consignee: str = ""
    items: list[PackingItem] = Field(default_factory=list)
    totalNetWeight: float = 0.0
    totalGrossWeight: float = 0.0
    totalPackages: int = 0


class MergedLineItem(BaseModel):
    """Combined data from invoice + packing list."""
    description: str = ""
    quantity: float = 0.0
    unitPrice: float = 0.0
    totalValue: float = 0.0
    netWeight: float = 0.0
    grossWeight: float = 0.0
    currency: str = ""
    matchConfidence: float = 0.0  # 0-1, how confident we are in the match


class ReconciliationResult(BaseModel):
    """Result of reconciling invoice with packing list (and optionally transport invoice)."""
    invoiceNumber: str = ""
    packingListNumber: str = ""
    mergedItems: list[MergedLineItem] = Field(default_factory=list)
    unmatchedInvoiceItems: list[dict] = Field(default_factory=list)
    unmatchedPackingItems: list[dict] = Field(default_factory=list)
    totalValue: float = 0.0
    totalNetWeight: float = 0.0
    totalGrossWeight: float = 0.0
    currency: str = ""
    issues: list[str] = Field(default_factory=list)
    transport_data: dict | None = Field(
        default=None,
        description="Extracted transport invoice data (raw dict from LLM extraction), if a transport document was provided"
    )


# ============================================================================
# Document Classification
# ============================================================================

CLASSIFICATION_PROMPT = """Analyze this document and determine its type.

CLASSIFICATION RULES (in order of priority):

1. **CMR** — Road consignment note.
   Signals: "CMR" header/watermark, "INTERNATIONALER FRACHTBRIEF", "LETTRE DE VOITURE",
   numbered box layout (boxes 1–24), sender/carrier/consignee structure.
   NOTE: A CMR is NOT a transport invoice — it proves the route, not the cost.

2. **BILL_OF_LADING** — Sea freight consignment note.
   Signals: "BILL OF LADING", "B/L", "OCEAN BILL OF LADING", vessel/voyage references,
   container numbers, port of loading/discharge, shipping line logos.

3. **AIR_WAYBILL** — Air freight consignment note.
   Signals: "AIR WAYBILL", "AWB", IATA format, 11-digit AWB number, airline codes,
   airport of departure/destination, chargeable weight.

4. **TRANSPORT_INVOICE** — Invoice for freight/shipping costs.
   Signals: "FREIGHT INVOICE", "TRANSPORT INVOICE", "SHIPPING INVOICE",
   freight charges with amounts, route/leg cost breakdowns, carrier billing.
   Must contain COSTS/PRICES for transport services — not just route info.

5. **ORIGIN_CERTIFICATE** — Preferential origin certificate (EUR.1, Form A, REX).
   Signals: "EUR.1", "MOVEMENT CERTIFICATE", "FORM A", "REX", "GSP",
   references to trade agreements or tariff preferences, customs authority stamps.

6. **CERTIFICATE_OF_ORIGIN** — Non-preferential origin certificate.
   Signals: "CERTIFICATE OF ORIGIN" WITHOUT preference/trade agreement language,
   Chamber of Commerce stamps, country of manufacture declaration.

7. **PHYTOSANITARY** — Health/sanitary/veterinary certificate.
   Signals: "PHYTOSANITARY CERTIFICATE", "HEALTH CERTIFICATE", "VETERINARY CERTIFICATE",
   "SANITARY CERTIFICATE", IPPC logo, government ministry stamps,
   inspection references, botanical/species names.

8. **INSURANCE_CERTIFICATE** — Cargo/transport insurance document.
   Signals: "CERTIFICATE OF INSURANCE", "INSURANCE POLICY", "CARGO INSURANCE",
   insurer name, policy number, coverage amount, premium, risks covered.

9. **INVOICE** — Commercial invoice for goods.
   Signals: "COMMERCIAL INVOICE", "PROFORMA INVOICE", "FATURA", "FACTURA", "RECHNUNG",
   "FACTURE", product line items with Unit Price/Amount/Total, buyer/seller details.

10. **PACKING_LIST** — Shipping document with package details.
    Signals: "PACKING LIST", weight columns (Net Weight, Gross Weight, kg),
    dimensions, package counts, carton/box references.

11. **OTHER** — Recognizable document but not one of the above types.

IMPORTANT:
- Packing lists and transport documents often REFERENCE a commercial invoice number
  — this does NOT make them commercial invoices.
- Documents may be in any language (English, Turkish, German, French, Bulgarian, etc.)
  — classify by STRUCTURE and CONTENT, not just keywords.
- A CMR with a "CMR" watermark is ALWAYS a CMR, even if it references freight amounts.

Document content:
{markdown}

Respond with ONLY one of these exact words:
INVOICE, PACKING_LIST, TRANSPORT_INVOICE, CMR, BILL_OF_LADING, AIR_WAYBILL,
ORIGIN_CERTIFICATE, CERTIFICATE_OF_ORIGIN, PHYTOSANITARY, INSURANCE_CERTIFICATE, OTHER
"""


def classify_document(markdown: str) -> DocumentType:
    """Classify a document (or single page) by its content."""
    response = _get_client().chat.complete(
        model="mistral-small-latest",
        messages=[{"role": "user", "content": CLASSIFICATION_PROMPT.format(markdown=markdown[:3000])}],
        max_tokens=20
    )

    result = response.choices[0].message.content.strip().upper().replace(" ", "_")
    logger.debug("Classification LLM raw response: '%s' (from %d chars of input)", result, min(len(markdown), 3000))

    # Check most specific types first (order matters for substring matches)
    _TYPE_MAP = [
        ("TRANSPORT_INVOICE", DocumentType.TRANSPORT_INVOICE),
        ("BILL_OF_LADING", DocumentType.BILL_OF_LADING),
        ("AIR_WAYBILL", DocumentType.AIR_WAYBILL),
        ("CMR", DocumentType.CMR),
        ("ORIGIN_CERTIFICATE", DocumentType.ORIGIN_CERTIFICATE),
        ("CERTIFICATE_OF_ORIGIN", DocumentType.CERTIFICATE_OF_ORIGIN),
        ("PHYTOSANITARY", DocumentType.PHYTOSANITARY),
        ("INSURANCE_CERTIFICATE", DocumentType.INSURANCE_CERTIFICATE),
        ("PACKING", DocumentType.PACKING_LIST),
        ("INVOICE", DocumentType.INVOICE),
        ("OTHER", DocumentType.OTHER),
    ]
    for keyword, doc_type in _TYPE_MAP:
        if keyword in result:
            return doc_type
    return DocumentType.UNKNOWN


_INVOICE_RECHECK_PROMPT = """A document was initially classified as a COMMERCIAL INVOICE. Your job is to verify this.

Determine which of these three categories best describes it:

1. INVOICE — A genuine commercial invoice for goods being imported.
   Signals: product descriptions, quantities, unit prices, total goods value, seller/buyer info.

2. TRANSPORT_INVOICE — A freight or transport cost invoice covering the movement of goods,
   with at least one leg originating outside the EU.
   Signals: freight charges, route descriptions, carrier info, vehicle/vessel references,
   origin and destination locations, no product line items with unit prices.

3. DISCARD — An invoice related to activities entirely within the EU (e.g. local haulage from
   EU port to warehouse, EU storage fees, EU-internal services), or any other document that
   is not relevant to the customs value of the imported goods.
   Signals: both origin and destination are within the EU, service invoices for EU-based work,
   no reference to non-EU origins.

Document content:
{markdown}

Respond with ONLY one of: INVOICE, TRANSPORT_INVOICE, DISCARD
"""


def _recheck_invoice(markdown: str) -> DocumentType:
    """Second-pass: verify a page classified as INVOICE is not a transport invoice or discardable doc."""
    response = _get_client().chat.complete(
        model="mistral-small-latest",
        messages=[{"role": "user", "content": _INVOICE_RECHECK_PROMPT.format(markdown=markdown[:3000])}],
        max_tokens=10
    )
    result = response.choices[0].message.content.strip().upper()
    logger.debug("Invoice recheck LLM raw response: '%s'", result)
    if "TRANSPORT" in result:
        return DocumentType.TRANSPORT_INVOICE
    if "DISCARD" in result:
        return DocumentType.OTHER
    return DocumentType.INVOICE


async def classify_pages(per_page_markdowns: list[str]) -> list[tuple[DocumentType, list[int], str]]:
    """
    Classify each page individually and group consecutive pages of the same type.

    Args:
        per_page_markdowns: list of markdown strings, one per page (from ocr_document)

    Returns:
        List of (doc_type, page_indices, combined_markdown) tuples.
        Consecutive pages with the same classification are merged into one group.
        Example for a 4-page PDF [INVOICE, INVOICE, TRANSPORT_INVOICE, INVOICE]:
          [(INVOICE, [0,1], "..."), (TRANSPORT_INVOICE, [2], "..."), (INVOICE, [3], "...")]
    """
    if not per_page_markdowns:
        return []

    import asyncio

    # Pass 1: Classify each page
    page_types = []
    for i, page_md in enumerate(per_page_markdowns):
        logger.debug(f"Page {i+1}/{len(per_page_markdowns)} OCR preview: {page_md[:200]!r}")
        doc_type = await asyncio.to_thread(classify_document, page_md)
        logger.debug(f"Page {i+1}/{len(per_page_markdowns)} classified as {doc_type.value}")
        page_types.append(doc_type)

    # Pass 2: Recheck pages classified as INVOICE — they might be transport invoices
    for i, (doc_type, page_md) in enumerate(zip(page_types, per_page_markdowns)):
        if doc_type == DocumentType.INVOICE and page_md.strip():
            rechecked = await asyncio.to_thread(_recheck_invoice, page_md)
            if rechecked != doc_type:
                logger.info(f"Page {i+1}/{len(per_page_markdowns)} reclassified: {doc_type.value} → {rechecked.value}")
                page_types[i] = rechecked

    # Group consecutive pages of the same type
    groups: list[tuple[DocumentType, list[int], str]] = []
    current_type = page_types[0]
    current_indices = [0]

    for i in range(1, len(page_types)):
        if page_types[i] == current_type:
            current_indices.append(i)
        else:
            combined_md = "\n\n".join(per_page_markdowns[j] for j in current_indices)
            groups.append((current_type, current_indices, combined_md))
            current_type = page_types[i]
            current_indices = [i]

    # Don't forget the last group
    combined_md = "\n\n".join(per_page_markdowns[j] for j in current_indices)
    groups.append((current_type, current_indices, combined_md))

    logger.info(
        f"Page classification: {len(per_page_markdowns)} pages -> "
        f"{len(groups)} groups: {[(g[0].value, g[1]) for g in groups]}"
    )
    return groups


# ============================================================================
# Packing List Extraction
# ============================================================================

PACKING_LIST_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "packing_list_data",
        "schema": {
            "type": "object",
            "properties": {
                "documentNumber": {"type": "string"},
                "documentDate": {"type": "string"},
                "invoiceReference": {"type": "string"},
                "shipper": {"type": "string"},
                "consignee": {"type": "string"},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "description": {"type": "string"},
                            "quantity": {"type": "number"},
                            "netWeight": {"type": "number"},
                            "grossWeight": {"type": "number"},
                            "dimensions": {"type": "string"},
                            "packageCount": {"type": "integer"}
                        }
                    }
                },
                "totalNetWeight": {"type": "number"},
                "totalGrossWeight": {"type": "number"},
                "totalPackages": {"type": "integer"}
            },
            "required": ["items"]
        }
    }
}


async def extract_packing_list(markdown: str) -> PackingListData:
    """Extract structured data from packing list markdown."""
    import asyncio
    prompt = f"""Extract packing list data from this document.

RULES:
- For missing fields, use empty string "" or 0
- Weights should be in kilograms (kg)
- If weights are in other units, convert to kg

Document:
{markdown}
"""

    response = await asyncio.to_thread(
        _get_client().chat.complete,
        model="mistral-small-latest",
        messages=[{"role": "user", "content": prompt}],
        response_format=PACKING_LIST_SCHEMA
    )

    data = json.loads(response.choices[0].message.content)
    return PackingListData(**data)


# ============================================================================
# Reconciliation Logic
# ============================================================================

def similarity_score(s1: str, s2: str) -> float:
    """Calculate similarity between two strings (0-1)."""
    if not s1 or not s2:
        return 0.0
    return SequenceMatcher(None, s1.lower(), s2.lower()).ratio()


def reconcile_documents(
    invoice_data: dict,
    packing_data: PackingListData | None = None,
    match_threshold: float = 0.5,
    additional_issues: list[str] = None
) -> ReconciliationResult:
    """
    Match invoice line items with packing list items.
    Uses fuzzy string matching on descriptions.
    """
    result = ReconciliationResult(
        invoiceNumber=invoice_data.get("header", {}).get("invoiceNumber", ""),
        packingListNumber=packing_data.documentNumber if packing_data else "",
        currency=invoice_data.get("header", {}).get("currency", "")
    )

    if additional_issues:
        result.issues.extend(additional_issues)

    # If no packing list, return invoice data only with warning
    if packing_data is None:
        invoice_items = invoice_data.get("items", [])
        for inv_item in invoice_items:
            result.mergedItems.append(MergedLineItem(
                description=inv_item.get("description", ""),
                quantity=inv_item.get("quantity", 0),
                unitPrice=inv_item.get("unitPrice", 0),
                totalValue=inv_item.get("totalAmount", 0),
                netWeight=0,
                grossWeight=0,
                currency=result.currency,
                matchConfidence=1.0
            ))
        result.totalValue = sum(item.totalValue for item in result.mergedItems)
        result.issues.append("No packing list provided - weight data missing")
        return result

    invoice_items = invoice_data.get("items", [])
    packing_items = list(packing_data.items)  # copy to track unmatched

    matched_packing_indices = set()

    for inv_item in invoice_items:
        inv_desc = inv_item.get("description", "")
        best_match = None
        best_score = 0.0
        best_idx = -1

        # Find best matching packing item
        for idx, pack_item in enumerate(packing_items):
            if idx in matched_packing_indices:
                continue

            score = similarity_score(inv_desc, pack_item.description)
            if score > best_score:
                best_score = score
                best_match = pack_item
                best_idx = idx

        if best_score >= match_threshold and best_match:
            # Matched!
            matched_packing_indices.add(best_idx)
            result.mergedItems.append(MergedLineItem(
                description=inv_desc,
                quantity=inv_item.get("quantity", 0),
                unitPrice=inv_item.get("unitPrice", 0),
                totalValue=inv_item.get("totalAmount", 0),
                netWeight=best_match.netWeight,
                grossWeight=best_match.grossWeight,
                currency=result.currency,
                matchConfidence=best_score
            ))
        else:
            # No match found
            result.unmatchedInvoiceItems.append(inv_item)
            if best_score > 0:
                result.issues.append(
                    f"Low confidence match ({best_score:.0%}) for '{inv_desc}'"
                )

    # Find unmatched packing items
    for idx, pack_item in enumerate(packing_items):
        if idx not in matched_packing_indices:
            result.unmatchedPackingItems.append(pack_item.model_dump())

    # Calculate totals
    result.totalValue = sum(item.totalValue for item in result.mergedItems)
    result.totalNetWeight = sum(item.netWeight for item in result.mergedItems)
    result.totalGrossWeight = sum(item.grossWeight for item in result.mergedItems)

    # Add warnings
    if result.unmatchedInvoiceItems:
        result.issues.append(
            f"{len(result.unmatchedInvoiceItems)} invoice item(s) have no matching weight data"
        )
    if result.unmatchedPackingItems:
        result.issues.append(
            f"{len(result.unmatchedPackingItems)} packing list item(s) have no matching value data"
        )

    return result
