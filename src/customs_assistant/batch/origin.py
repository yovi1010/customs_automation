"""
ORIG-013: Batch Adapter — Document-Driven Flow

Provides OriginBatchProcessor, which maps OCR-extracted document fields
to OriginRequest and runs the origin determination flow in a loop,
auto-resolving fields where possible.

Decision tree for batch:
- Import + proof detected → preferential (no PSR needed)
- Import + no proof → auto-decline consult → non_preferential
- Export + proof detected → still run PSR first (proof only relevant after conditions met)
- Any direction + missing data → try auto-fill from OCR → flag for human review if unavailable
"""

import logging
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field

from customs_assistant.core.models import (
    OriginFlowResult,
    OriginRequest,
    OriginResult,
)
from customs_assistant.origin.engine import OriginEngine

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# OCR Document Fields Model
# ---------------------------------------------------------------------------

class OcrDocumentFields(BaseModel):
    """OCR-extracted document fields that map to OriginRequest.

    Populated by the OCR layer from invoices, packing lists, and certificates.
    All fields are optional — the batch processor will use what's available
    and auto-resolve the rest where possible.

    Field mapping (per ORIG-013 ticket):

    | OCR Field                              | Maps to OriginRequest field    |
    |----------------------------------------|--------------------------------|
    | Seller country / country of dispatch   | partner_country                |
    | EUR.1 / EUR-MED / REX / Form A        | proof_of_origin_available,     |
    |                                        | proof_of_origin_type           |
    | Invoice description / manufacturing    | manufacturing_description      |
    | BOM / component list                   | bom_provided                   |
    | Incoterm line (EXW price)              | exw_price                      |
    """

    seller_country: Optional[str] = None
    country_of_dispatch: Optional[str] = None
    proof_type_detected: Optional[str] = None  # "EUR.1", "EUR-MED", "REX", "Form A", etc.
    invoice_description: Optional[str] = None
    manufacturing_notes: Optional[str] = None
    bom_component_list: Optional[dict] = None
    incoterm_exw_price: Optional[Decimal] = None
    hs_code: Optional[str] = None


# ---------------------------------------------------------------------------
# OCR → OriginRequest field mapping
# ---------------------------------------------------------------------------

# Maps OriginRequest field names to their OCR source field names,
# in priority order. Used by _try_fill_field() for auto-resolve.
OCR_FIELD_PRIORITY: dict[str, list[str]] = {
    "partner_country": ["country_of_dispatch", "seller_country"],
    "manufacturing_description": ["manufacturing_notes", "invoice_description"],
    "bom_provided": ["bom_component_list"],
    "exw_price": ["incoterm_exw_price"],
    "proof_of_origin_type": ["proof_type_detected"],
}


def map_ocr_to_origin_request(
    ocr_fields: OcrDocumentFields,
    trade_direction: str,
    hs_code: str,
    agreement_slug: Optional[str] = None,
    language: Optional[str] = None,
) -> OriginRequest:
    """Map OCR-extracted document fields to an OriginRequest.

    For ``partner_country``, prefers ``country_of_dispatch`` (more specific
    for origin determination) over ``seller_country``.

    For ``manufacturing_description``, concatenates ``invoice_description``
    and ``manufacturing_notes`` if both are present.

    For proof documents: if ``proof_type_detected`` is set, maps to
    ``proof_of_origin_available=True`` and ``proof_of_origin_type`` to the
    detected type.

    Args:
        ocr_fields: OCR-extracted document fields
        trade_direction: "import" or "export"
        hs_code: HS/TARIC code for the product
        agreement_slug: Optional explicit agreement override
        language: Optional language code for PSR analysis (defaults to "en")
    """
    # partner_country: prefer country_of_dispatch (more specific for origin)
    partner_country = ocr_fields.country_of_dispatch or ocr_fields.seller_country or ""

    # proof_of_origin_available:
    #   True  = proof document detected in OCR
    #   False = no proof document found in OCR (verified absent)
    #   None  = not yet known (should not happen after OCR mapping)
    proof_available: Optional[bool] = None
    proof_type: Optional[str] = None
    if ocr_fields.proof_type_detected:
        proof_available = True
        proof_type = ocr_fields.proof_type_detected
    else:
        proof_available = False

    # manufacturing_description: concatenate description + notes
    manufacturing_parts = []
    if ocr_fields.invoice_description:
        manufacturing_parts.append(ocr_fields.invoice_description)
    if ocr_fields.manufacturing_notes:
        manufacturing_parts.append(ocr_fields.manufacturing_notes)
    manufacturing_description = "; ".join(manufacturing_parts) if manufacturing_parts else None

    # bom_provided: direct mapping
    bom_provided = ocr_fields.bom_component_list or None

    # exw_price: direct mapping
    exw_price = ocr_fields.incoterm_exw_price or None

    # hs_code: prefer OCR-detected, fall back to provided
    effective_hs_code = ocr_fields.hs_code or hs_code

    return OriginRequest(
        trade_direction=trade_direction,
        hs_code=effective_hs_code,
        partner_country=partner_country,
        agreement_slug=agreement_slug,
        proof_of_origin_available=proof_available,
        proof_of_origin_type=proof_type,
        manufacturing_description=manufacturing_description,
        bom_provided=bom_provided,
        exw_price=exw_price,
        language=language or "en",  # ORIG-018: Pass language from batch config (default "en")
    )


# ---------------------------------------------------------------------------
# Batch origin result
# ---------------------------------------------------------------------------

class OriginBatchItemResult(BaseModel):
    """Result of batch origin determination for a single item."""

    flow_result: OriginFlowResult
    ocr_fields_used: OcrDocumentFields
    auto_resolved: bool = False  # Whether the auto-resolve loop completed to a final state
    missing_information: list[str] = Field(default_factory=list)  # Fields still needed for human review
    iterations: int = 0  # Number of determine_origin() calls made
    proof_ocr_uncertainty: bool = False  # AUDIT-005: True when no proof in OCR but a preference agreement exists


# ---------------------------------------------------------------------------
# OriginBatchProcessor
# ---------------------------------------------------------------------------

class OriginBatchProcessor:
    """Process origin determination for batch items using OCR-extracted document fields.

    The processor:
    1. Maps OCR document fields to OriginRequest fields
    2. Calls determine_origin() with all available fields
    3. If status="requires_more_info", checks if the next_field is available
       in OCR data and calls again
    4. If next_field is not available, flags as incomplete for human review

    Import-specific behaviour:
    - When no proof document is detected, auto-declines consult (no human
      available to answer), resulting in non_preferential.

    Export-specific behaviour:
    - Proof detected by OCR still runs PSR first (proof is only relevant
      after conditions are met), per ticket requirement #4.
    """

    MAX_ITERATIONS = 5  # Safety limit for auto-resolve loop

    def __init__(self, engine: OriginEngine):
        self.engine = engine

    async def process_item(
        self,
        ocr_fields: OcrDocumentFields,
        trade_direction: str,
        hs_code: str,
        agreement_slug: Optional[str] = None,
        language: Optional[str] = None,
    ) -> OriginBatchItemResult:
        """Process a single batch item through the origin determination flow.

        Args:
            ocr_fields: OCR-extracted document fields
            trade_direction: "import" or "export"
            hs_code: HS/TARIC code for the product
            agreement_slug: Optional explicit agreement override
            language: Optional language code for PSR analysis (defaults to "en")

        Returns:
            OriginBatchItemResult with the final determination and metadata
        """
        initial_request = map_ocr_to_origin_request(
            ocr_fields=ocr_fields,
            trade_direction=trade_direction,
            hs_code=hs_code,
            agreement_slug=agreement_slug,
            language=language,
        )

        result = await self._auto_resolve_loop(
            initial_request=initial_request,
            ocr_fields=ocr_fields,
        )

        return result

    async def process_batch(
        self,
        items: list[tuple[OcrDocumentFields, str, str]],
        trade_direction: str,
        language: Optional[str] = None,
    ) -> list[OriginBatchItemResult]:
        """Process multiple batch items.

        Each item gets an independent OriginFlowResult (ORIG-013 Test #5).

        Args:
            items: List of (ocr_fields, hs_code, agreement_slug_or_empty) tuples
            trade_direction: "import" or "export" for the entire batch
            language: Optional language code for PSR analysis (defaults to "en")

        Returns:
            List of OriginBatchItemResult, one per item
        """
        results = []
        for ocr_fields, hs_code, agreement_slug in items:
            result = await self.process_item(
                ocr_fields=ocr_fields,
                trade_direction=trade_direction,
                hs_code=hs_code,
                agreement_slug=agreement_slug or None,
                language=language,
            )
            results.append(result)
        return results

    # ------------------------------------------------------------------
    # Auto-resolve loop
    # ------------------------------------------------------------------

    async def _auto_resolve_loop(
        self,
        initial_request: OriginRequest,
        ocr_fields: OcrDocumentFields,
    ) -> OriginBatchItemResult:
        """Run the auto-resolve loop: call determine_origin(), check for
        requires_more_info, fill in from OCR data if possible, repeat.

        Import-specific: if status is ``consult_offered`` and no human is
        available, auto-decline (``consult_if_no_proof=False``) to get a
        final determination.

        Export-specific: if proof is detected, PSR still runs first.
        (The engine handles this via ``_export_flow``.)
        """
        request = initial_request.model_copy(deep=True)
        iterations = 0
        missing_information: list[str] = []
        flow_result: Optional[OriginFlowResult] = None

        while iterations < self.MAX_ITERATIONS:
            iterations += 1
            flow_result = await self.engine.determine_origin(request)

            # --- Final statuses (done) ---
            if flow_result.status in (
                "preferential",
                "non_preferential",
                "no_agreement",
                "conditions_not_met",
            ):
                # AUDIT-005: Flag if no proof in OCR but a preference agreement exists
                proof_ocr_uncertainty = (
                    flow_result.status == "non_preferential"
                    and not ocr_fields.proof_type_detected
                    and bool(flow_result.agreement)
                )
                return OriginBatchItemResult(
                    flow_result=flow_result,
                    ocr_fields_used=ocr_fields,
                    auto_resolved=True,
                    missing_information=[],
                    iterations=iterations,
                    proof_ocr_uncertainty=proof_ocr_uncertainty,
                )

            # --- Intermediate: proof_required (import flow) ---
            if flow_result.status == "proof_required":
                # We already set proof_of_origin_available from OCR if detected.
                # If it's None here, OCR didn't find a proof document.
                # For batch, we can't ask a human — treat as no proof.
                request.proof_of_origin_available = False
                continue

            # --- Intermediate: consult_offered (import flow) ---
            if flow_result.status == "consult_offered":
                # Batch mode: no human to answer. Auto-decline.
                request.consult_if_no_proof = False
                continue

            # --- Intermediate: conditions_met_need_proof (export flow) ---
            if flow_result.status == "conditions_met_need_proof":
                # Check OCR data for proof info
                if ocr_fields.proof_type_detected:
                    request.proof_of_origin_available = True
                    request.proof_of_origin_type = ocr_fields.proof_type_detected
                else:
                    # No proof in OCR data — treat as no proof available
                    request.proof_of_origin_available = False
                continue

            # --- Intermediate: requires_more_info ---
            if flow_result.status == "requires_more_info":
                next_field = flow_result.next_field
                if not next_field:
                    # No next_field specified — can't auto-resolve
                    missing_information.append("unspecified field")
                    break

                # Try to fill the next_field from OCR data
                filled = self._try_fill_field(request, next_field, ocr_fields)
                if filled:
                    # Field was available in OCR data — loop again
                    continue
                else:
                    # Field not available in OCR data — flag for human review
                    missing_information.append(next_field)
                    break

            # Unknown status — break out
            logger.warning(f"Unknown origin flow status: {flow_result.status}")
            break

        # If we exited the loop without reaching a final status
        if flow_result is None:
            flow_result = OriginFlowResult(
                status="requires_more_info",
                trade_direction=request.trade_direction,
                next_field=missing_information[0] if missing_information else None,
                explanation="Batch auto-resolve loop did not produce a result.",
            )

        auto_resolved = flow_result.status in (
            "preferential",
            "non_preferential",
            "no_agreement",
            "conditions_not_met",
            "conditions_met_need_proof",
        )

        # AUDIT-005: Flag if the final result is non_preferential with an agreement
        # but no proof was detected in OCR
        proof_ocr_uncertainty = (
            flow_result.status == "non_preferential"
            and not request.proof_of_origin_available
            and bool(flow_result.agreement)
        )

        return OriginBatchItemResult(
            flow_result=flow_result,
            ocr_fields_used=ocr_fields,
            auto_resolved=auto_resolved,
            missing_information=missing_information,
            iterations=iterations,
            proof_ocr_uncertainty=proof_ocr_uncertainty,
        )

    # ------------------------------------------------------------------
    # Field auto-fill from OCR data
    # ------------------------------------------------------------------

    def _try_fill_field(
        self,
        request: OriginRequest,
        field_name: str,
        ocr_fields: OcrDocumentFields,
    ) -> bool:
        """Try to fill a missing OriginRequest field from OCR data.

        Returns True if the field was filled, False if the data isn't available.
        """
        if field_name == "partner_country":
            value = ocr_fields.country_of_dispatch or ocr_fields.seller_country
            if value:
                request.partner_country = value
                return True
            return False

        if field_name == "proof_of_origin_available":
            if ocr_fields.proof_type_detected:
                request.proof_of_origin_available = True
                request.proof_of_origin_type = ocr_fields.proof_type_detected
                return True
            # No proof detected in OCR — treat as no proof for batch
            request.proof_of_origin_available = False
            return True

        if field_name == "proof_of_origin_type":
            if ocr_fields.proof_type_detected:
                request.proof_of_origin_type = ocr_fields.proof_type_detected
                return True
            return False

        if field_name == "manufacturing_description":
            parts = []
            if ocr_fields.manufacturing_notes:
                parts.append(ocr_fields.manufacturing_notes)
            if ocr_fields.invoice_description:
                parts.append(ocr_fields.invoice_description)
            if parts:
                request.manufacturing_description = "; ".join(parts)
                return True
            return False

        if field_name == "bom_provided":
            if ocr_fields.bom_component_list:
                request.bom_provided = ocr_fields.bom_component_list
                return True
            return False

        if field_name == "input_hs_codes":
            # input_hs_codes can sometimes be derived from BOM component keys
            if ocr_fields.bom_component_list:
                codes = [
                    k
                    for k in ocr_fields.bom_component_list.keys()
                    if len(k) >= 6 and k.replace(".", "").replace(" ", "").isdigit()
                ]
                if codes:
                    request.input_hs_codes = codes
                    return True
            return False

        if field_name == "exw_price":
            if ocr_fields.incoterm_exw_price:
                request.exw_price = ocr_fields.incoterm_exw_price
                return True
            return False

        if field_name == "consult_if_no_proof":
            # In batch mode, auto-decline consult
            request.consult_if_no_proof = False
            return True

        # Unknown field — can't auto-fill
        logger.debug(f"Unknown field '{field_name}' — cannot auto-fill from OCR data")
        return False


# ---------------------------------------------------------------------------
# Helper: Build OcrDocumentFields from batch context
# ---------------------------------------------------------------------------

def build_ocr_fields_from_context(
    origin_country: Optional[str] = None,
    invoice_header: Optional[dict] = None,
    supporting_context: Optional[dict] = None,
    description: Optional[str] = None,
    hs_code: Optional[str] = None,
    incoterm: Optional[str] = None,
    invoice_value: Optional[float] = None,
) -> OcrDocumentFields:
    """Build OcrDocumentFields from existing batch processing data.

    This bridges the gap between the existing batch pipeline data structures
    (InvoiceHeader, SupportingDocContext, ProcessedLineItem) and the new
    OcrDocumentFields model required by OriginBatchProcessor.

    Args:
        origin_country: Country extracted from invoice (seller/dispatch country)
        invoice_header: Dict representation of InvoiceHeader fields
        supporting_context: Dict representation of SupportingDocContext fields
        description: Item description from invoice
        hs_code: Classified HS code
        incoterm: Incoterm from invoice (e.g., "EXW", "CIF")
        invoice_value: Invoice value (used as EXW price if incoterm is EXW)

    Returns:
        OcrDocumentFields populated from available data
    """
    # Seller country: prefer explicit origin_country, then header
    seller_country = origin_country or ""
    country_of_dispatch = None
    if invoice_header:
        seller_country = seller_country or invoice_header.get("seller_country", "")
        country_of_dispatch = invoice_header.get("seller_country") or None

    # Proof type detection from supporting context certificates
    proof_type_detected = None
    if supporting_context and supporting_context.get("origin_certificates"):
        certs = supporting_context["origin_certificates"]
        if isinstance(certs, list) and len(certs) > 0:
            # Take the first detected certificate type
            first_cert = certs[0]
            if isinstance(first_cert, dict):
                proof_type_detected = first_cert.get("cert_type")
            elif isinstance(first_cert, str):
                proof_type_detected = first_cert

    # Manufacturing description from description + supporting context
    invoice_description = description or None
    manufacturing_notes = None
    if supporting_context:
        tech_details = supporting_context.get("technical_details", [])
        if isinstance(tech_details, list) and tech_details:
            manufacturing_notes = "; ".join(tech_details)

    # EXW price: only set if incoterm is EXW
    exw_price = None
    if incoterm and incoterm.upper().startswith("EXW") and invoice_value:
        exw_price = Decimal(str(invoice_value))

    return OcrDocumentFields(
        seller_country=seller_country or None,
        country_of_dispatch=country_of_dispatch,
        proof_type_detected=proof_type_detected,
        invoice_description=invoice_description,
        manufacturing_notes=manufacturing_notes,
        bom_component_list=None,  # Not currently extracted by OCR pipeline
        incoterm_exw_price=exw_price,
        hs_code=hs_code,
    )