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
import re
from decimal import Decimal

from pydantic import BaseModel, Field

from customs_assistant.core.countries import normalize_country_code, normalize_country_name
from customs_assistant.core.fact_builders import OriginCanonicalFacts
from customs_assistant.core.models import (
    OriginEvidence,
    OriginEvidenceBundle,
    OriginFlowResult,
    OriginRequest,
)
from customs_assistant.core.services.origin_service import OriginDeterminationEngine, OriginService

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

    seller_country: str | None = None
    exporter_country: str | None = None
    manufacturer_country: str | None = None
    country_of_dispatch: str | None = None
    claimed_origin_country: str | None = None
    proof_type_detected: str | None = None  # "EUR.1", "EUR-MED", "REX", "Form A", etc.
    proof_subtype: str | None = None
    legal_function: str | None = None
    movement_evidence: list[str] = Field(default_factory=list)
    origin_country_evidence: list[str] = Field(default_factory=list)
    invoice_description: str | None = None
    manufacturing_notes: str | None = None
    bom_component_list: dict[str, dict[str, str] | str] | None = None
    incoterm_exw_price: Decimal | None = None
    hs_code: str | None = None
    input_hs_codes: list[str] = Field(default_factory=list)
    direct_transport: bool | None = None
    direct_transport_evidence: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# OCR → OriginRequest field mapping
# ---------------------------------------------------------------------------

# Maps OriginRequest field names to their OCR source field names,
# in priority order. partner_country is flow-aware and handled by
# _select_partner_country() to avoid dispatch-origin contamination.
OCR_FIELD_PRIORITY: dict[str, list[str]] = {
    "partner_country": ["claimed_origin_country", "manufacturer_country"],
    "manufacturing_description": ["manufacturing_notes", "invoice_description"],
    "bom_provided": ["bom_component_list"],
    "input_hs_codes": ["input_hs_codes", "bom_component_list"],
    "exw_price": ["incoterm_exw_price"],
    "proof_of_origin_type": ["proof_type_detected"],
    "direct_transport": ["direct_transport"],
}


def _canonical_country_text(value: str | None) -> str:
    """Return an ISO-2 country code when known, otherwise the original text."""

    country_code = normalize_country_code(value)
    return country_code or (value or "")


def _select_partner_country(ocr_fields: "OcrDocumentFields", trade_direction: str) -> str:
    """Select the flow-aware country used for agreement/origin determination.

    Args:
        ocr_fields: OCR-derived origin facts.
        trade_direction: Import/export direction.

    Returns:
        Partner country text for ``OriginRequest``.

    Raises:
        None.
    """

    if trade_direction == "import":
        value = ocr_fields.claimed_origin_country or ocr_fields.manufacturer_country
    else:
        value = (
            ocr_fields.country_of_dispatch
            or ocr_fields.claimed_origin_country
            or ocr_fields.exporter_country
            or ocr_fields.seller_country
            or ocr_fields.manufacturer_country
        )
    return _canonical_country_text(value)


def _proof_evidence_type(proof_type: str | None) -> str:
    """Return the canonical OriginEvidence type for an OCR proof label."""
    normalized = (proof_type or "").lower().replace(".", "").replace("-", "_").replace(" ", "_")
    proof_types: dict[str, str] = {
        "eur1": "eur1",
        "eur_1": "eur1",
        "eur_med": "eur_med",
        "rex": "rex",
        "form_a": "other",
        "statement_on_origin": "statement_on_origin",
        "origin_declaration": "statement_on_origin",
        "ltsd": "long_term_supplier_declaration",
        "supplier_declaration": "supplier_declaration",
    }
    return proof_types.get(normalized, "other")


def _component_evidence_from_bom(
    component_key: str,
    component: dict[str, str] | str,
) -> OriginEvidence:
    """Build structured origin evidence for one BOM component.

    Args:
        component_key: BOM dictionary key, often an HS code or component name.
        component: Component details extracted from supporting documents.

    Returns:
        Structured BOM component evidence.
    """
    if isinstance(component, dict):
        hs_code = _normalise_hs_code(
            component.get("hs_code")
            or component.get("input_hs_code")
            or component.get("taric_code")
            or component_key
        )
        description = _first_text(
            component.get("component"),
            component.get("name"),
            component.get("description"),
            component_key,
        )
        country = _first_text(component.get("country"), component.get("origin_country"))
        value = _parse_decimal_amount(component.get("exw_value") or component.get("value"))
        citation_text = _clean_text(component.get("citation"))
        return OriginEvidence(
            evidence_type="bom_component",
            status="present",
            value=description,
            country=country,
            document_reference=citation_text,
            hs_code=hs_code,
            component_description=description,
            exw_value=value,
            notes="BOM/component evidence extracted from supporting documents.",
        )

    text = _clean_text(component) or component_key
    return OriginEvidence(
        evidence_type="bom_component",
        status="present",
        value=text,
        hs_code=_normalise_hs_code(component_key) or _normalise_hs_code(text),
        component_description=text,
        notes="BOM/component evidence extracted from supporting documents.",
    )


def _build_origin_evidence_bundle(
    ocr_fields: OcrDocumentFields,
    trade_direction: str,
) -> OriginEvidenceBundle:
    """Build an OriginEvidenceBundle from OCR/supporting-document fields.

    Args:
        ocr_fields: OCR-extracted fields for the batch line item.
        trade_direction: Import or export flow using the evidence.

    Returns:
        Structured origin evidence with deterministic missing-evidence flags.
    """
    bundle = OriginEvidenceBundle()
    proof_country = (
        ocr_fields.claimed_origin_country
        or ocr_fields.country_of_dispatch
        or ocr_fields.exporter_country
        or ocr_fields.seller_country
        or ocr_fields.manufacturer_country
    )

    if ocr_fields.proof_type_detected:
        bundle.proofs.append(
            OriginEvidence(
                evidence_type=_proof_evidence_type(ocr_fields.proof_type_detected),
                status="present",
                value=ocr_fields.proof_type_detected,
                country=proof_country,
                document_reference=ocr_fields.citations[0] if ocr_fields.citations else None,
                notes="Proof of origin detected in supporting documents.",
            )
        )

    if ocr_fields.proof_subtype == "A.TR" or ocr_fields.movement_evidence:
        movement_notes = "; ".join(ocr_fields.movement_evidence)
        bundle.movement_evidence.append(
            OriginEvidence(
                evidence_type="atr",
                status="present",
                value=ocr_fields.proof_subtype or "A.TR",
                country=ocr_fields.country_of_dispatch or ocr_fields.exporter_country,
                document_reference=ocr_fields.citations[0] if ocr_fields.citations else None,
                notes=movement_notes
                or ocr_fields.legal_function
                or "A.TR movement/free-circulation evidence.",
            )
        )

    if ocr_fields.bom_component_list:
        for key, component in ocr_fields.bom_component_list.items():
            bundle.bom_components.append(_component_evidence_from_bom(key, component))

    for note in (ocr_fields.invoice_description, ocr_fields.manufacturing_notes):
        text = _clean_text(note)
        if text:
            bundle.manufacturing_notes.append(
                OriginEvidence(
                    evidence_type="manufacturing_statement",
                    status="present",
                    value=text,
                    country=ocr_fields.manufacturer_country or proof_country,
                    notes="Manufacturing evidence extracted from invoice or supporting documents.",
                )
            )

    direct_transport_text = "; ".join(ocr_fields.direct_transport_evidence)
    if ocr_fields.direct_transport is not None or direct_transport_text:
        bundle.direct_transport = OriginEvidence(
            evidence_type="direct_transport",
            status="present" if ocr_fields.direct_transport is True else "needs_review",
            value=direct_transport_text or str(ocr_fields.direct_transport),
            document_reference=ocr_fields.citations[0] if ocr_fields.citations else None,
            notes=(
                "Direct transport evidence supports the route."
                if ocr_fields.direct_transport is True
                else "Transport evidence requires reviewer confirmation."
            ),
        )

    missing: list[str] = []
    if not bundle.proofs:
        missing.append("proof_or_licence_present")
    if trade_direction == "export" and not bundle.bom_components:
        missing.append("bom_components")
    if trade_direction == "import" and bundle.proofs and bundle.direct_transport is None:
        missing.append("direct_transport")

    bundle.missing_evidence = missing
    bundle.review_required = bool(missing)
    return bundle


def _mark_missing_evidence(
    evidence: OriginEvidenceBundle | None,
    missing_field: str,
) -> OriginEvidenceBundle:
    """Add a missing evidence marker to an evidence bundle.

    Args:
        evidence: Existing structured evidence, if any.
        missing_field: OriginRequest or review field key that could not be filled.

    Returns:
        Evidence bundle marked review-required for the missing field.
    """
    bundle = evidence or OriginEvidenceBundle()
    field_map = {
        "bom_provided": "bom_components",
        "proof_of_origin_available": "proof_or_licence_present",
        "proof_of_origin_type": "proof_or_licence_present",
        "direct_transport": "direct_transport",
        "manufacturing_description": "manufacturing_notes",
    }
    evidence_key = field_map.get(missing_field, missing_field)
    if evidence_key not in bundle.missing_evidence:
        bundle.missing_evidence.append(evidence_key)
    bundle.review_required = True
    return bundle


def _attach_evidence_to_origin_result(
    flow_result: OriginFlowResult,
    evidence: OriginEvidenceBundle | None,
) -> None:
    """Propagate batch evidence into nested OriginResult when available.

    Args:
        flow_result: Flow result returned by the origin engine.
        evidence: Evidence bundle built from batch/supporting documents.
    """
    if flow_result.origin_result is not None and flow_result.origin_result.evidence is None:
        flow_result.origin_result.evidence = evidence


def _append_unique_text(values: list[str], text: str | None) -> None:
    """Append non-empty text to a list once.

    Args:
        values: Mutable string list.
        text: Candidate text to append.
    """

    cleaned = _clean_text(text)
    if cleaned and cleaned not in values:
        values.append(cleaned)


def _coverage_status_text(flow_result: OriginFlowResult) -> str | None:
    """Return batch-facing origin corpus coverage text.

    Args:
        flow_result: Result returned by the origin engine.

    Returns:
        Human-readable corpus coverage status when available.
    """

    origin_result = flow_result.origin_result
    if origin_result is None or origin_result.agreement_coverage is None:
        return None

    coverage = origin_result.agreement_coverage
    agreement = coverage.display_name or coverage.agreement_slug
    version = (
        f"; corpus {coverage.content_manifest_version}"
        if coverage.content_manifest_version
        else ""
    )
    if coverage.status == "full":
        status_label = "authoritative"
    elif coverage.status == "partial":
        status_label = "partial"
    else:
        status_label = "preliminary"

    missing = (
        f"; missing {', '.join(coverage.missing_categories)}"
        if coverage.missing_categories
        else ""
    )
    return f"Origin corpus status: {status_label} ({agreement}{version}{missing})."


def _attach_flow_diagnostics_to_ocr_fields(
    flow_result: OriginFlowResult,
    ocr_fields: OcrDocumentFields,
) -> None:
    """Preserve origin diagnostics in batch evidence/citation output.

    Args:
        flow_result: Result returned by the origin engine.
        ocr_fields: OCR fields that classification maps onto batch line items.
    """

    _append_unique_text(ocr_fields.evidence, _coverage_status_text(flow_result))
    for warning in flow_result.warnings:
        _append_unique_text(ocr_fields.evidence, f"Origin diagnostic: {warning}")
    non_pref_result = flow_result.non_preferential_result
    if non_pref_result is not None and non_pref_result.annex_22_01_warning:
        _append_unique_text(
            ocr_fields.evidence,
            f"Origin diagnostic: {non_pref_result.annex_22_01_warning}",
        )
        if non_pref_result.manual_review_required:
            _append_unique_text(
                ocr_fields.evidence,
                "Origin diagnostic: Annex 22-01 list-rule review is required before finalising non-preferential origin.",
            )
    if non_pref_result is not None and non_pref_result.certificate_warning:
        _append_unique_text(
            ocr_fields.evidence,
            f"Origin diagnostic: {non_pref_result.certificate_warning}",
        )
    if flow_result.origin_result and flow_result.origin_result.is_preliminary:
        _append_unique_text(
            ocr_fields.evidence,
            "Origin diagnostic: preferential origin assessment is preliminary.",
        )

    coverage = (
        flow_result.origin_result.agreement_coverage
        if flow_result.origin_result is not None
        else None
    )
    if coverage is None:
        return
    for citation in coverage.citations:
        parts = [
            citation.title,
            citation.citation,
            citation.url_or_path,
        ]
        _append_unique_text(
            ocr_fields.citations,
            " | ".join(part for part in parts if part),
        )


def _annex_22_01_missing_information(flow_result: OriginFlowResult) -> list[str]:
    """Return batch missing-info markers for Annex 22-01 manual review.

    Args:
        flow_result: Result returned by the origin engine.

    Returns:
        Missing-information keys required for downstream review surfaces.
    """
    non_pref_result = flow_result.non_preferential_result
    if non_pref_result is None or not non_pref_result.manual_review_required:
        return []
    return ["annex_22_01_list_rule"]


def map_ocr_to_origin_request(
    ocr_fields: OcrDocumentFields,
    trade_direction: str,
    hs_code: str,
    agreement_slug: str | None = None,
    language: str | None = None,
) -> OriginRequest:
    """Map OCR-extracted document fields to an OriginRequest.

    For import flows, ``partner_country`` is populated only from explicit
    origin/manufacturing evidence. Dispatch and route countries remain direct
    transport evidence and are not treated as country of origin.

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
    partner_country = _select_partner_country(ocr_fields, trade_direction)

    # proof_of_origin_available:
    #   True  = proof document detected in OCR
    #   False = no proof document found in OCR (verified absent)
    #   None  = not yet known (should not happen after OCR mapping)
    proof_available: bool | None = None
    proof_type: str | None = None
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
    evidence_bundle = _build_origin_evidence_bundle(ocr_fields, trade_direction)

    request = OriginCanonicalFacts(
        trade_direction=trade_direction,
        hs_code=effective_hs_code,
        partner_country=partner_country,
        agreement_slug=agreement_slug,
        proof_of_origin_available=proof_available,
        proof_of_origin_type=proof_type,
        manufacturing_description=manufacturing_description,
        bom_provided=bom_provided,
        exw_price=exw_price,
        direct_transport=ocr_fields.direct_transport,
        evidence=evidence_bundle,
        language=language or "en",  # ORIG-018: Pass language from batch config (default "en")
    ).to_request()
    if ocr_fields.input_hs_codes:
        request.input_hs_codes = ocr_fields.input_hs_codes
    return request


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

    def __init__(self, service: OriginDeterminationEngine | None = None):
        self.service = service or OriginService()

    async def process_item(
        self,
        ocr_fields: OcrDocumentFields,
        trade_direction: str,
        hs_code: str,
        agreement_slug: str | None = None,
        language: str | None = None,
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
        language: str | None = None,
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
        flow_result: OriginFlowResult | None = None

        while iterations < self.MAX_ITERATIONS:
            iterations += 1
            flow_result = await self.service.determine_origin(request)

            # --- Final statuses (done) ---
            if flow_result.status in (
                "preferential",
                "non_preferential",
                "no_agreement",
                "conditions_not_met",
            ):
                _attach_evidence_to_origin_result(flow_result, request.evidence)
                _attach_flow_diagnostics_to_ocr_fields(flow_result, ocr_fields)
                annex_missing = _annex_22_01_missing_information(flow_result)
                # AUDIT-005: Flag if no proof in OCR but a preference agreement exists
                proof_ocr_uncertainty = (
                    flow_result.status == "non_preferential"
                    and not ocr_fields.proof_type_detected
                    and bool(flow_result.agreement)
                )
                return OriginBatchItemResult(
                    flow_result=flow_result,
                    ocr_fields_used=ocr_fields,
                    auto_resolved=not annex_missing,
                    missing_information=annex_missing,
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
                    missing_information.append("proof_of_origin_available")
                    request.evidence = _mark_missing_evidence(
                        request.evidence,
                        "proof_of_origin_available",
                    )
                    break
                continue

            # --- Intermediate: direct_transport_required (import flow) ---
            if flow_result.status == "direct_transport_required":
                next_field = flow_result.next_field or "direct_transport"
                filled = self._try_fill_field(request, next_field, ocr_fields)
                if filled:
                    continue
                missing_information.append(next_field)
                request.evidence = _mark_missing_evidence(request.evidence, next_field)
                break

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
                    request.evidence = _mark_missing_evidence(request.evidence, next_field)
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

        auto_resolved = not missing_information and flow_result.status in (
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
        _attach_evidence_to_origin_result(flow_result, request.evidence)
        _attach_flow_diagnostics_to_ocr_fields(flow_result, ocr_fields)
        for missing_key in _annex_22_01_missing_information(flow_result):
            if missing_key not in missing_information:
                missing_information.append(missing_key)
        auto_resolved = auto_resolved and not missing_information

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
            value = _select_partner_country(ocr_fields, request.trade_direction)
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
            if ocr_fields.input_hs_codes:
                request.input_hs_codes = ocr_fields.input_hs_codes
                return True
            # input_hs_codes can sometimes be derived from BOM component keys
            if ocr_fields.bom_component_list:
                codes = [
                    k
                    for k in ocr_fields.bom_component_list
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

        if field_name == "direct_transport":
            if ocr_fields.direct_transport is not None:
                request.direct_transport = ocr_fields.direct_transport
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

PROOF_TYPE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("EUR-MED", r"\bEUR[\s.-]?MED\b"),
    ("EUR.1", r"\bEUR[\s.-]?1\b"),
    ("REX", r"\bREX\b|registered\s+exporter"),
    ("Form A", r"\bFORM\s+A\b|\bGSP\s+CERTIFICATE\b"),
    ("Statement on Origin", r"statement\s+on\s+origin|origin\s+declaration"),
    ("LTSD", r"\bLTSD\b"),
    ("Supplier Declaration", r"supplier'?s?\s+declaration|long[-\s]?term\s+supplier"),
)

ATR_LEGAL_FUNCTION = "movement/free-circulation/customs-union evidence"
CERTIFICATE_OF_ORIGIN_LEGAL_FUNCTION = "origin-country evidence"
NON_PREFERENTIAL_CERTIFICATE_TYPES = {
    "certificate_of_origin",
    "certificate of origin",
    "certificat_origin",
}


def _clean_text(value: object) -> str | None:
    """Return a stripped string, or None when the value is empty."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _first_text(*values: object) -> str | None:
    """Return the first non-empty text value."""
    for value in values:
        text = _clean_text(value)
        if text:
            return text
    return None


def _normalise_token(value: object) -> str:
    """Normalize a document/proof token for semantic comparisons."""

    text = _clean_text(value) or ""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _origin_certificate_text(certificate: dict[str, object]) -> str:
    """Return searchable certificate identity text."""

    return " ".join(
        text
        for text in (
            _clean_text(certificate.get("cert_type")),
            _clean_text(certificate.get("type")),
            _clean_text(certificate.get("proof_type")),
            _clean_text(certificate.get("document_type")),
            _clean_text(certificate.get("details")),
        )
        if text
    )


def _is_atr_certificate(certificate: dict[str, object]) -> bool:
    """Return whether a certificate record represents A.TR movement evidence."""

    identity_text = _origin_certificate_text(certificate)
    normalized_identity = _normalise_token(identity_text)
    normalized_document_type = _normalise_token(certificate.get("document_type"))
    return (
        normalized_document_type == "atr_movement_certificate"
        or bool(re.search(r"\bA\.?\s*T\.?\s*R\.?\b", identity_text, re.IGNORECASE))
        or "atr_movement_certificate" in normalized_identity
    )


def _is_certificate_of_origin(certificate: dict[str, object]) -> bool:
    """Return whether a certificate record is non-preferential COO evidence."""

    identity_text = _origin_certificate_text(certificate)
    normalized_identity = _normalise_token(identity_text)
    normalized_document_type = _normalise_token(certificate.get("document_type"))
    return (
        normalized_document_type in NON_PREFERENTIAL_CERTIFICATE_TYPES
        or normalized_identity in NON_PREFERENTIAL_CERTIFICATE_TYPES
        or "certificate_of_origin" in normalized_identity
    )


def _origin_certificate_subtype(certificate: dict[str, object]) -> str | None:
    """Return the origin evidence subtype, preserving A.TR and COO labels."""

    if _is_atr_certificate(certificate):
        return "A.TR"
    if _is_certificate_of_origin(certificate):
        return "Certificate of Origin"
    return _first_text(
        certificate.get("proof_subtype"),
        certificate.get("cert_type"),
        certificate.get("proof_type"),
        certificate.get("document_type"),
    )


def _origin_certificate_legal_function(certificate: dict[str, object]) -> str | None:
    """Return a reviewer-facing legal function for origin evidence."""

    explicit = _clean_text(certificate.get("legal_function"))
    if explicit:
        return explicit
    if _is_atr_certificate(certificate):
        return ATR_LEGAL_FUNCTION
    if _is_certificate_of_origin(certificate):
        return CERTIFICATE_OF_ORIGIN_LEGAL_FUNCTION
    return None


def _parse_origin_country_from_text(value: object) -> str | None:
    """Extract an origin-country value from a certificate detail line."""

    text = _clean_text(value)
    if not text:
        return None
    match = re.search(
        r"\bcountry\s+of\s+origin\b\s*(?:is|states|:|-)?\s*(?P<country>[A-Z][A-Za-z .'-]+)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    country = re.split(
        r"\b(?:issued|certificate|chamber|authority|stamp|no\.?)\b|[.;,\n]",
        match.group("country"),
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return _clean_text(country)


def _origin_country_from_certificate(certificate: dict[str, object]) -> str | None:
    """Return country-of-origin evidence from eligible certificate records."""

    if not _is_certificate_of_origin(certificate):
        return None
    return _first_text(
        certificate.get("country"),
        certificate.get("origin_country"),
        certificate.get("country_of_origin"),
        certificate.get("claimed_origin_country"),
        _parse_origin_country_from_text(certificate.get("details")),
    )


_ORIGIN_COUNTRY_LABELS = (
    "country of origin",
    "origin country",
    "claimed origin",
    "declared origin",
    "origin",
    "ursprungsland",
    "pays d'origine",
    "pays d origine",
    "origine",
)
_EU_ONLY_ORIGIN_VALUES = {"eu", "e u", "european union"}


def _normalize_origin_country_value(value: object) -> str | None:
    """Return a filing-safe ISO origin country code.

    Args:
        value: Raw OCR or structured country value.

    Returns:
        ISO-2 country code when a supported country is explicit. EU-only or
        invalid values return ``None``.
    """

    text = _clean_text(value)
    if not text:
        return None
    stripped = _strip_origin_label(text)
    if stripped != text:
        return _normalize_origin_country_value(stripped)
    if _origin_key(text) in _EU_ONLY_ORIGIN_VALUES:
        return None
    direct = normalize_country_code(text)
    if direct:
        return direct
    for parenthetical in reversed(re.findall(r"\(([^()]+)\)", text)):
        normalized = _normalize_origin_country_value(parenthetical)
        if normalized:
            return normalized
    for token in re.split(r"[/,;|]", text):
        normalized = normalize_country_code(token.strip())
        if normalized:
            return normalized
    return None


def _strip_origin_label(value: str) -> str:
    text = re.sub(r"\s+", " ", value).strip(" |,.;:-")
    for label in sorted(_ORIGIN_COUNTRY_LABELS, key=len, reverse=True):
        text = re.sub(
            rf"^(?:[-:/|]\s*)?{re.escape(label)}\s*[:#-]?\s*",
            "",
            text,
            flags=re.IGNORECASE,
        ).strip(" |,.;:-")
    return text


def _origin_key(value: str) -> str:
    return " ".join(value.casefold().replace(".", " ").split()).strip(" |,.;:-")


def _normalized_origin_country_from_certificate(certificate: dict[str, object]) -> str | None:
    """Return normalized country-of-origin evidence from an eligible certificate."""

    return _normalize_origin_country_value(_origin_country_from_certificate(certificate))


def _origin_certificate_entries(supporting_context: dict | None) -> list[dict[str, object]]:
    """Return structured origin certificate entries from supporting context."""

    if not supporting_context:
        return []
    certs = supporting_context.get("origin_certificates")
    if not isinstance(certs, list):
        return []
    entries: list[dict[str, object]] = []
    for certificate in certs:
        if isinstance(certificate, dict):
            entries.append(certificate)
        else:
            text = _clean_text(certificate)
            if text:
                entries.append({"cert_type": text})
    return entries


def _as_text_list(value: object) -> list[str]:
    """Return list-like text values as stripped strings."""
    if not isinstance(value, list):
        return []
    texts: list[str] = []
    for item in value:
        text = _clean_text(item)
        if text:
            texts.append(text)
    return texts


def _coerce_direct_transport(value: object) -> bool | None:
    """Coerce structured or textual transport evidence to a direct-transport hint."""
    if isinstance(value, bool):
        return value
    text = _clean_text(value)
    if not text:
        return None
    lowered = text.lower()
    negative_markers = (
        "not direct",
        "not transported directly",
        "entered free circulation",
        "released for free circulation",
        "non-direct",
    )
    if any(marker in lowered for marker in negative_markers):
        return False
    positive_markers = (
        "direct transport",
        "transported directly",
        "shipped directly",
        "no transhipment",
        "no transshipment",
        "single transport document",
        "through bill of lading",
        "under customs control",
        "remained under customs control",
    )
    if any(marker in lowered for marker in positive_markers):
        return True
    transhipment_markers = ("transhipment", "transshipment", "via ")
    if any(marker in lowered for marker in transhipment_markers):
        return False
    return None


def _normalise_hs_code(value: object) -> str | None:
    """Normalize an HS code to digits, preserving 6 to 10 digit codes."""
    text = _clean_text(value)
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    if 6 <= len(digits) <= 10:
        return digits
    return None


def _extract_input_hs_codes(values: list[object]) -> list[str]:
    """Extract unique 6-10 digit HS codes from structured values or text."""
    codes: list[str] = []
    for value in values:
        if isinstance(value, dict):
            for key in ("hs_code", "input_hs_code", "taric_code", "code"):
                code = _normalise_hs_code(value.get(key))
                if code and code not in codes:
                    codes.append(code)
            continue
        text = _clean_text(value)
        if not text:
            continue
        for match in re.findall(r"\b\d{4}[.\s-]?\d{2}(?:[.\s-]?\d{2})?(?:[.\s-]?\d{2})?\b", text):
            code = _normalise_hs_code(match)
            if code and code not in codes:
                codes.append(code)
    return codes


def _parse_decimal_amount(value: object) -> Decimal | None:
    """Parse the first decimal-looking amount from text."""
    text = _clean_text(value)
    if not text:
        return None
    match = re.search(r"[-+]?\d[\d\s,]*(?:[.]\d+)?", text)
    if not match:
        return None
    normalized = match.group(0).replace(" ", "").replace(",", "")
    try:
        return Decimal(normalized)
    except Exception:
        return None


def _detect_proof_type(supporting_context: dict | None) -> str | None:
    """Detect proof type from certificate fields, declarations, evidence, or raw text."""
    if not supporting_context:
        return None
    for cert in _origin_certificate_entries(supporting_context):
        if _is_atr_certificate(cert) or _is_certificate_of_origin(cert):
            continue
        proof = _first_text(
            cert.get("cert_type"),
            cert.get("type"),
            cert.get("proof_type"),
            cert.get("document_type"),
            cert.get("details"),
        )
        if proof:
            for canonical, pattern in PROOF_TYPE_PATTERNS:
                if re.search(pattern, proof, re.IGNORECASE):
                    return canonical
            return proof

    text_parts: list[str] = []
    for key in (
        "supplier_declarations",
        "origin_evidence",
        "origin_citations",
        "direct_transport_evidence",
    ):
        values = supporting_context.get(key)
        if isinstance(values, list):
            text_parts.extend(str(v) for v in values if v)
    raw_summary = supporting_context.get("raw_summary")
    if raw_summary:
        text_parts.append(str(raw_summary))
    search_text = "\n".join(text_parts)
    for canonical, pattern in PROOF_TYPE_PATTERNS:
        if re.search(pattern, search_text, re.IGNORECASE):
            return canonical
    return None


def _build_bom_component_map(supporting_context: dict | None) -> dict | None:
    """Build OriginRequest BOM data from component lines and supplier declarations."""
    if not supporting_context:
        return None
    components = supporting_context.get("bom_components") or []
    bom: dict[str, dict[str, str] | str] = {}
    if isinstance(components, list):
        for idx, component in enumerate(components, 1):
            if isinstance(component, dict):
                code = _normalise_hs_code(
                    component.get("hs_code")
                    or component.get("input_hs_code")
                    or component.get("taric_code")
                )
                name = _first_text(
                    component.get("component"),
                    component.get("name"),
                    component.get("description"),
                ) or f"component_{idx}"
                key = code or name
                bom[key] = {
                    k: str(v)
                    for k, v in component.items()
                    if v is not None and str(v).strip()
                }
            else:
                text = _clean_text(component)
                if text:
                    code = _normalise_hs_code(text)
                    bom[code or f"component_{idx}"] = text

    for idx, declaration in enumerate(supporting_context.get("supplier_declarations") or [], 1):
        text = _clean_text(declaration)
        if text and any(word in text.lower() for word in ("component", "material", "bom", "input")):
            bom.setdefault(f"supplier_declaration_{idx}", text)

    return bom or None

def build_ocr_fields_from_context(
    origin_country: str | None = None,
    invoice_header: dict | None = None,
    supporting_context: dict | None = None,
    description: str | None = None,
    hs_code: str | None = None,
    incoterm: str | None = None,
    invoice_value: float | None = None,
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
    # Explicit line-level origin is origin evidence, not seller/dispatch evidence.
    explicit_origin_country_raw = _clean_text(origin_country)
    explicit_origin_country = _normalize_origin_country_value(explicit_origin_country_raw)
    invalid_origin_values: list[str] = []
    if explicit_origin_country_raw and not explicit_origin_country:
        invalid_origin_values.append(explicit_origin_country_raw)
    seller_country = ""
    country_of_dispatch = None
    if invoice_header:
        seller_country = seller_country or invoice_header.get("seller_country", "")
    if supporting_context:
        seller_country = seller_country or _clean_text(
            supporting_context.get("seller_country")
        ) or ""
        country_of_dispatch = (
            _clean_text(supporting_context.get("country_of_dispatch"))
            or _clean_text(supporting_context.get("dispatch_country"))
            or country_of_dispatch
        )
    exporter_country = _clean_text(supporting_context.get("exporter_country")) if supporting_context else None
    manufacturer_country = _clean_text(supporting_context.get("manufacturer_country")) if supporting_context else None
    claimed_origin_country = explicit_origin_country
    certificate_entries = _origin_certificate_entries(supporting_context)
    if supporting_context:
        supporting_origin_raw = _first_text(
            supporting_context.get("claimed_origin_country"),
            supporting_context.get("country_of_origin"),
        )
        supporting_origin_country = _normalize_origin_country_value(supporting_origin_raw)
        if supporting_origin_raw and not supporting_origin_country:
            invalid_origin_values.append(supporting_origin_raw)
        claimed_origin_country = claimed_origin_country or supporting_origin_country
    for certificate in certificate_entries:
        claimed_origin_country = claimed_origin_country or _normalized_origin_country_from_certificate(
            certificate
        )

    proof_type_detected = _detect_proof_type(supporting_context)
    proof_subtype = None
    legal_functions: list[str] = []
    movement_evidence: list[str] = []
    origin_country_evidence: list[str] = []
    for certificate in certificate_entries:
        subtype = _origin_certificate_subtype(certificate)
        legal_function = _origin_certificate_legal_function(certificate)
        if subtype and proof_subtype is None:
            proof_subtype = subtype
        if legal_function and legal_function not in legal_functions:
            legal_functions.append(legal_function)
        details = _first_text(
            certificate.get("details"),
            certificate.get("cert_type"),
            certificate.get("number"),
        )
        if _is_atr_certificate(certificate):
            movement_text = " - ".join(
                part for part in (subtype, legal_function, details) if part
            )
            if movement_text and movement_text not in movement_evidence:
                movement_evidence.append(movement_text)
        certificate_origin_raw = _origin_country_from_certificate(certificate)
        certificate_origin_country = _normalize_origin_country_value(certificate_origin_raw)
        if certificate_origin_raw and not certificate_origin_country:
            invalid_origin_values.append(certificate_origin_raw)
        if certificate_origin_country:
            country_text = " - ".join(
                part
                for part in (
                    subtype,
                    legal_function,
                    f"country {certificate_origin_country}",
                )
                if part
            )
            if country_text and country_text not in origin_country_evidence:
                origin_country_evidence.append(country_text)

    # Manufacturing description from description + supporting context
    invoice_description = description or None
    manufacturing_notes = None
    if supporting_context:
        note_parts: list[str] = []
        for key in (
            "technical_details",
            "origin_evidence",
            "supplier_declarations",
            "direct_transport_evidence",
        ):
            values = supporting_context.get(key, [])
            if isinstance(values, list):
                note_parts.extend(str(v) for v in values if v)
        manufacturing_notes = "; ".join(note_parts) if note_parts else None

    bom_component_list = _build_bom_component_map(supporting_context)
    input_hs_codes = _extract_input_hs_codes(
        [
            *(supporting_context.get("input_hs_codes", []) if supporting_context else []),
            *(supporting_context.get("bom_components", []) if supporting_context else []),
            *(supporting_context.get("supplier_declarations", []) if supporting_context else []),
            *(supporting_context.get("origin_evidence", []) if supporting_context else []),
        ]
    )

    # EXW price: only set if incoterm is EXW
    exw_price = None
    if incoterm and incoterm.upper().startswith("EXW") and invoice_value:
        exw_price = Decimal(str(invoice_value))
    if not exw_price and supporting_context:
        exw_price = _parse_decimal_amount(supporting_context.get("exw_price"))
        if not exw_price:
            incoterm_mentioned = supporting_context.get("incoterm_mentioned")
            if _clean_text(incoterm_mentioned) and str(incoterm_mentioned).upper().startswith("EXW") and invoice_value:
                exw_price = Decimal(str(invoice_value))
        if not exw_price:
            raw_summary = _clean_text(supporting_context.get("raw_summary"))
            if raw_summary and re.search(r"\bEXW\b|ex[-\s]?works", raw_summary, re.IGNORECASE):
                exw_price = _parse_decimal_amount(raw_summary)

    direct_transport: bool | None = None
    direct_transport_evidence: list[str] = []
    if supporting_context:
        direct_transport = _coerce_direct_transport(
            supporting_context.get("direct_transport_hint")
        )
        direct_transport_evidence.extend(
            _as_text_list(supporting_context.get("direct_transport_evidence"))
        )
        if supporting_context.get("shipping_route"):
            route = _clean_text(supporting_context.get("shipping_route"))
            if route:
                direct_transport_evidence.append(route)
        if direct_transport is None:
            direct_transport = _coerce_direct_transport(
                "\n".join(
                    [
                        *direct_transport_evidence,
                        _clean_text(supporting_context.get("raw_summary")) or "",
                    ]
                )
            )

    evidence: list[str] = []
    citations: list[str] = []
    if supporting_context:
        def add_evidence(text: str | None) -> None:
            cleaned = _clean_text(text)
            if cleaned and cleaned not in evidence:
                evidence.append(cleaned)

        add_evidence(
            f"Claimed origin country: {claimed_origin_country}"
            if claimed_origin_country
            else None
        )
        for invalid_origin in invalid_origin_values:
            add_evidence(
                f"Invalid origin country OCR value ignored: {invalid_origin}"
            )
        add_evidence(
            f"Country of dispatch: {country_of_dispatch}"
            if country_of_dispatch
            else None
        )
        add_evidence(
            f"Exporter country: {exporter_country}"
            if exporter_country
            else None
        )
        add_evidence(
            f"Manufacturer country: {manufacturer_country}"
            if manufacturer_country
            else None
        )
        add_evidence(
            f"Proof type detected: {proof_type_detected}"
            if proof_type_detected
            else None
        )
        if direct_transport is not None:
            add_evidence(
                "Direct transport evidence: "
                + ("supported" if direct_transport else "not confirmed")
            )
        for value in direct_transport_evidence:
            add_evidence(f"Direct transport hint: {value}")
        for value in supporting_context.get("origin_evidence", []) or []:
            text = _clean_text(value)
            if text:
                add_evidence(text)
        for value in supporting_context.get("origin_citations", []) or []:
            text = _clean_text(value)
            if text:
                citations.append(text)
        for value in supporting_context.get("excluded_supporting_documents", []) or []:
            text = _clean_text(value)
            if text:
                add_evidence(f"Excluded supporting document: {text}")
        for cert in certificate_entries:
            subtype = _origin_certificate_subtype(cert)
            legal_function = _origin_certificate_legal_function(cert)
            details = _first_text(
                cert.get("details"),
                cert.get("cert_type"),
                cert.get("number"),
            )
            certificate_country_raw = _origin_country_from_certificate(cert)
            certificate_country = _normalize_origin_country_value(certificate_country_raw)
            if certificate_country_raw and not certificate_country:
                add_evidence(
                    f"Invalid certificate origin country ignored: {certificate_country_raw}"
                )
            if subtype or legal_function:
                add_evidence(
                    " - ".join(
                        part
                        for part in (
                            subtype,
                            legal_function,
                            f"country {certificate_country}"
                            if certificate_country
                            else None,
                        )
                        if part
                    )
                )
            if details:
                add_evidence(details)
            citation = _clean_text(cert.get("citation"))
            if citation:
                citations.append(citation)
        for component in supporting_context.get("bom_components", []) or []:
            if isinstance(component, dict):
                name = _first_text(
                    component.get("component"),
                    component.get("name"),
                    component.get("description"),
                )
                code = _normalise_hs_code(
                    component.get("hs_code")
                    or component.get("input_hs_code")
                    or component.get("taric_code")
                )
                country = _first_text(
                    component.get("country"),
                    component.get("origin_country"),
                )
                value = _first_text(component.get("value"), component.get("exw_value"))
                parts = [
                    f"BOM component: {name}" if name else "BOM component",
                    f"HS {code}" if code else None,
                    f"country {country}" if country else None,
                    f"value {value}" if value else None,
                ]
                add_evidence(" ".join(part for part in parts if part))
                citation = _clean_text(component.get("citation"))
                if citation:
                    citations.append(citation)

    if invalid_origin_values and not supporting_context:
        for invalid_origin in invalid_origin_values:
            note = f"Invalid origin country OCR value ignored: {invalid_origin}"
            if note not in evidence:
                evidence.append(note)

    return OcrDocumentFields(
        seller_country=seller_country or None,
        exporter_country=exporter_country,
        manufacturer_country=manufacturer_country,
        country_of_dispatch=country_of_dispatch,
        claimed_origin_country=claimed_origin_country,
        proof_type_detected=proof_type_detected,
        proof_subtype=proof_subtype,
        legal_function="; ".join(legal_functions) if legal_functions else None,
        movement_evidence=movement_evidence,
        origin_country_evidence=origin_country_evidence,
        invoice_description=invoice_description,
        manufacturing_notes=manufacturing_notes,
        bom_component_list=bom_component_list,
        incoterm_exw_price=exw_price,
        hs_code=hs_code,
        input_hs_codes=input_hs_codes,
        direct_transport=direct_transport,
        direct_transport_evidence=direct_transport_evidence,
        evidence=evidence,
        citations=citations,
    )
