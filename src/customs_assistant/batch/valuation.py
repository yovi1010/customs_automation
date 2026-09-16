import json
import logging
import re
from contextlib import suppress
from datetime import date
from decimal import Decimal

from app.i18n import t
from customs_assistant.batch.classification import generate_clarification_prompt_llm
from customs_assistant.batch.duty_treatment import customs_union_duty_lookup_country
from customs_assistant.batch.models import (
    BatchJob,
    ConfidenceLevel,
    ItemStatus,
    ProcessedLineItem,
    SupportingDocContext,
)
from customs_assistant.batch.valuation_readiness import build_method_a_evidence_profile
from customs_assistant.core.config import get_valuation_config
from customs_assistant.core.fact_builders import ValuationCanonicalFacts
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import localized_message, prompt_response_instruction, taric_web_language
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import EvidenceProvenance, TaricMeasureRisk, ValuationCascadeReview, ValuationResult
from customs_assistant.core.money import parse_money_amount
from customs_assistant.core.services import ValuationService
from customs_assistant.core.services.valuation_service import ValuationCalculationEngine
from customs_assistant.core.utils import retry_async
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineInput,
    DeclarationValuationReviewerOverride,
    DeclarationValuationShipmentInput,
    apply_dap_no_separable_deduction_warning,
    apply_method_a_document_evidence,
    build_declaration_valuation_line_worksheet,
)
from customs_assistant.valuation.freight_policy import apply_unsplit_freight_policy
from customs_assistant.valuation.models import ValuationInput

logger = logging.getLogger(__name__)

_CANONICAL_ADDITION_FIELDS: set[str] = {
    "transport_to_border",
    "insurance",
    "loading_charges",
    "commissions",
    "brokerage_fees",
    "selling_commissions",
    "packaging",
    "assists",
    "royalties",
    "resale_proceeds",
}
_CANONICAL_DEDUCTION_FIELDS: set[str] = {
    "transport_internal_eu",
    "installation_costs",
    "interest_charges",
    "buying_commissions",
    "eu_duties_taxes",
}
_VALUATION_ADJUSTMENT_ALIASES: dict[str, str] = {
    "freight_to_eu_border": "transport_to_border",
    "freight_cost": "transport_to_border",
    "transport": "transport_to_border",
    "transport_cost": "transport_to_border",
    "insurance_cost": "insurance",
    "loading": "loading_charges",
    "loading_and_handling": "loading_charges",
    "handling_charges": "loading_charges",
    "brokerage": "brokerage_fees",
    "selling_commission": "selling_commissions",
    "packing": "packaging",
    "tooling": "assists",
    "assist": "assists",
    "moulds": "assists",
    "molds": "assists",
    "license_fees": "royalties",
    "licence_fees": "royalties",
    "license_fee": "royalties",
    "licence_fee": "royalties",
    "royalty": "royalties",
    "resale_proceed": "resale_proceeds",
    "freight_internal_eu": "transport_internal_eu",
    "internal_eu_freight": "transport_internal_eu",
    "post_import_installation": "installation_costs",
    "installation_after_import": "installation_costs",
    "installation": "installation_costs",
    "interest": "interest_charges",
    "buying_commission": "buying_commissions",
    "import_duties_taxes": "eu_duties_taxes",
    "duties_taxes": "eu_duties_taxes",
}


def _duty_treatment_country_for_item(
    item: ProcessedLineItem,
    job: BatchJob | None = None,
) -> str | None:
    """Return TARIC geography for customs-union lookup from proofs and dispatch.

    Geography is derived from A.TR + CU-partner dispatch, not from an already
    resolved ``duty_treatment_result.route``. Preferential and ordinary
    filings return ``None`` so callers look up by origin.
    """

    bundle = job.document_bundle if job is not None else None
    from customs_assistant.batch.decision_pipeline import duty_lookup_context

    dispatch_country, proof_types = duty_lookup_context(bundle=bundle, item=item)
    return customs_union_duty_lookup_country(
        dispatch_country=dispatch_country,
        proof_types=proof_types,
    )


def apply_pending_freight_review_to_item(
    item: ProcessedLineItem,
    job: BatchJob | None,
) -> bool:
    """Surface one extracted, unallocated freight charge for item review.

    The shipment worksheet retains unlinked freight as a review-required
    charge. Item-side recalculation must not collapse that evidence to
    ``not_applicable`` before a reviewer can include or reject it.

    Args:
        item: Processed declaration line whose cascade review is updated.
        job: Batch job containing the authoritative shipment worksheet.

    Returns:
        True when a single pending freight charge was projected to the item.
    """

    worksheet = job.declaration_valuation_worksheet if job is not None else None
    review = item.valuation_cascade_review
    if worksheet is None or review is None:
        return False

    pending_freight = [
        charge
        for charge in worksheet.shipment.charge_decisions
        if charge.section_key == "freight"
        and charge.amount > 0
        and (charge.customs_value_decision or charge.decision) == "review_required"
        and (charge.customs_value_review_required or charge.review_required)
        and charge.included_in_price != "included"
        and charge.inclusion_decision == "pending"
    ]
    if len(pending_freight) != 1:
        return False

    freight = pending_freight[0]
    transport = next(
        (
            adjustment
            for adjustment in review.additions
            if adjustment.key == "transport_to_border"
        ),
        None,
    )
    if transport is None:
        return False
    if transport.status == "present" or transport.source_state == "reviewer_override":
        return False

    transport.amount = freight.amount
    transport.currency = freight.currency or item.currency or "EUR"
    transport.eur_amount = freight.amount if transport.currency.upper() == "EUR" else None
    transport.status = "needs_review"
    transport.source = f"{freight.source_document}:{freight.source_field or 'valuation.freight_amount'}"
    transport.source_state = "document_extracted"
    transport.note = freight.customs_value_reason or freight.reason
    review.review_required = True

    line_worksheet = item.declaration_valuation_worksheet
    if line_worksheet is not None:
        line_worksheet.cascade_review = review
        line_worksheet.additions = list(review.additions)
        line_worksheet.valuation_result = line_worksheet.valuation_result.model_copy(
            update={"cascade_review": review},
            deep=True,
        )
    return True


def _insurance_text_is_insured_value_without_premium(value: str) -> bool:
    """Return whether legacy text describes coverage value, not insurance cost."""

    lowered = value.casefold()
    insured_value = bool(
        re.search(
            r"\b(?:insured\s+(?:value|amount|sum)|sum\s+insured|amount\s+insured)\b",
            lowered,
        )
    )
    premium = bool(
        re.search(
            r"\b(?:insurance\s+(?:premium|cost)|premium|cost\s+of\s+insurance)\b",
            lowered,
        )
    )
    return insured_value and not premium


def _taric_measures_url(taric_code: str | None, language: str | None = None) -> str | None:
    """Build a link to the EU TARIC measures page for a given code."""
    if not taric_code:
        return None
    clean = "".join(filter(str.isdigit, taric_code))
    if not clean:
        return None
    lang = taric_web_language(language)
    return (
        "https://ec.europa.eu/taxation_customs/dds2/taric/measures.jsp"
        f"?Taric={clean}&Lang={lang}&GoodsText=&Domain=TARIC&MeasType=&StartPub=&EndPub=&MeasExpr=&DatePicker="
    )


def _valuation_missing_fields_from_error(message: str) -> list[str]:
    """Return canonical valuation fields mentioned by a strict-mode error.

    Args:
        message: Human-readable strict valuation error.

    Returns:
        Canonical missing-field keys suitable for batch review queues.

    Raises:
        None.
    """

    lowered = message.casefold()
    fields: list[str] = []
    mappings = (
        ("freight_to_eu_border", ("freight_to_eu_border", "freight cost to the eu border", "freight to the eu border")),
        ("insurance_cost", ("insurance_cost", "insurance cost")),
        ("incoterm", ("incoterm",)),
        ("incoterm_named_place", ("incoterm_named_place", "incoterm named place", "destination port", "destination place")),
        ("country_of_origin", ("country_of_origin", "country of origin")),
        ("duty_rate", ("duty_rate", "duty rate")),
    )
    for field, tokens in mappings:
        if any(token in lowered for token in tokens):
            fields.append(field)
    return fields or ["valuation_explicit_costs"]


def _canonical_adjustment_field(raw_key: str, supported_fields: set[str]) -> str | None:
    """Return a canonical Article 71/72 adjustment field key."""

    normalized = _normalize_adjustment_key(raw_key)
    canonical = _VALUATION_ADJUSTMENT_ALIASES.get(normalized, normalized)
    if canonical in supported_fields:
        return canonical
    return None


def _normalize_adjustment_key(value: str) -> str:
    """Normalize loose supporting-document adjustment keys."""

    return (
        str(value or "")
        .strip()
        .casefold()
        .replace("-", "_")
        .replace(" ", "_")
        .replace("/", "_")
    )


def _royalty_condition_confirmed(value: str) -> bool:
    """Return whether royalty condition-of-sale treatment is confirmed."""

    lowered = value.casefold()
    positive_markers = (
        "condition of sale confirmed",
        "condition-of-sale confirmed",
        "condition of the sale confirmed",
        "reviewer confirmed",
        "reviewer confirmation",
        "confirmed by reviewer",
        "confirmed condition of sale",
        "confirmed condition-of-sale",
        "must be paid as a condition of sale",
        "payable as a condition of sale",
    )
    negative_markers = (
        "not confirmed",
        "unconfirmed",
        "verify if condition",
        "to be confirmed",
        "needs confirmation",
    )
    return any(marker in lowered for marker in positive_markers) and not any(
        marker in lowered for marker in negative_markers
    )


def _separately_evidenced(value: str) -> bool:
    """Return whether an Article 72 deduction is separately evidenced."""

    lowered = value.casefold()
    return any(
        marker in lowered
        for marker in (
            "separately evidenced",
            "separately stated",
            "separate line",
            "separate invoice",
            "itemized",
            "itemised",
        )
    )


def _adjustment_absent(field_key: str, value: str) -> bool:
    """Return whether a supporting-doc adjustment field explicitly says absent."""

    lowered = value.strip().casefold()
    if lowered in {"none", "n/a", "na", "not applicable", "not applicable."}:
        return True

    absence_markers: dict[str, tuple[str, ...]] = {
        "royalties": (
            "no royalties",
            "no royalty",
            "no licence fees",
            "no license fees",
            "royalties: none",
            "royalty: none",
        ),
        "assists": (
            "no assists",
            "no tooling",
            "no moulds",
            "no molds",
            "assists: none",
            "tooling: none",
        ),
        "installation_costs": (
            "no installation",
            "installation: none",
        ),
    }
    return any(marker in lowered for marker in absence_markers.get(field_key, ()))


def _string_dict(value: object) -> dict[str, str]:
    """Return a string-only mapping from loosely parsed JSON data."""

    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or raw is None:
            continue
        text = str(raw).strip()
        if text:
            result[key] = text
    return result


class BatchValuator:
    """Handles valuation, duty calculation, and clarification for batch items."""

    def __init__(self, valuation_orchestrator: ValuationCalculationEngine | ValuationService | None = None):
        if isinstance(valuation_orchestrator, ValuationService):
            self.valuation_service = valuation_orchestrator
        else:
            self.valuation_service = ValuationService(valuation_orchestrator)
        self.valuation_orchestrator = self.valuation_service.orchestrator

    @staticmethod
    def _shipment_named_place_prompt(language: str) -> str:
        """Return the shipment-level Incoterm named-place prompt."""

        if language == "bg":
            return (
                "Липсва мястото/пристанището по Incoterm на ниво пратка. "
                "Посочете го веднъж за пратката, за да се приложи към всички редове."
            )
        return (
            "Shipment-level Incoterm named place is missing. "
            "Provide the named port or place once for the shipment so it can be applied to all lines."
        )

    def _append_valuation_missing_information(
        self,
        item: ProcessedLineItem,
        fields: list[str],
        *,
        job: BatchJob | None,
        language: str,
    ) -> None:
        """Append valuation missing fields, consolidating shipment-level facts."""

        for field in fields:
            if field == "incoterm_named_place" and job is not None:
                self._append_shipment_named_place_blocker(item, job, language)
                continue
            if field not in item.missing_information:
                item.missing_information.append(field)

    def _append_shipment_named_place_blocker(
        self,
        item: ProcessedLineItem,
        job: BatchJob,
        language: str,
    ) -> None:
        """Record one shipment-level Incoterm named-place blocker per job."""

        marker = "shipment_incoterm_named_place"
        item.missing_information = [
            field for field in item.missing_information if field != "incoterm_named_place"
        ]
        has_existing_prompt = any(
            marker in candidate.missing_information
            for candidate in job.items
            if candidate is not item
        )
        prompt = self._shipment_named_place_prompt(language)
        if has_existing_prompt:
            item.error_message = prompt
            return
        if marker not in item.missing_information:
            item.missing_information.append(marker)
        item.error_message = prompt

    async def extract_supporting_context(
        self,
        additional_context_text: str,
        language: str = "en",
    ) -> SupportingDocContext:
        """
        One-time LLM extraction of structured metadata from all supporting documents.
        This runs once per job, before item processing begins.

        Legacy-only compatibility helper: extracted SupportingDocContext must not
        be used as classification evidence for DocumentBundle customs packs.
        Document packs carry their own DeclarationFactBundle evidence and must
        reach classification through BatchDecisionPipeline instead.
        """
        if not additional_context_text or len(additional_context_text.strip()) < 20:
            return SupportingDocContext(raw_summary=additional_context_text)

        config = get_valuation_config()
        provider = get_llm_provider(config)
        language_instruction = prompt_response_instruction(language)

        prompt = f"""Analyze these supporting documents from a customs declaration file.
Extract ALL relevant structured information.

SUPPORTING DOCUMENTS:
{additional_context_text[:8000]}

Return a JSON object with these fields (use null if not found):
{{
    "origin_certificates": [
        {{"country": "XX", "cert_type": "EUR.1|EUR-MED|REX|statement on origin|supplier declaration|LTSD|other", "details": "...", "number": "...", "citation": "page/section if available"}}
    ],
    "supplier_declarations": ["any supplier declaration, long-term supplier declaration, or manufacturing declaration found"],
    "seller_country": "seller country if shown, or null",
    "exporter_country": "exporter country if shown, or null",
    "manufacturer_country": "manufacturer country if shown, or null",
    "country_of_dispatch": "country goods are dispatched from, or null",
    "country_of_origin": "declared or claimed country of origin, or null",
    "claimed_origin_country": "claimed preferential origin country if shown, or null",
    "bom_components": [
        {{"component": "name", "country": "XX or blank", "hs_code": "6+ digit HS if shown", "value": "amount, percent, weight, or quantity if shown", "supplier": "...", "manufacturer": "...", "citation": "page/line if available"}}
    ],
    "input_hs_codes": ["HS codes of non-originating input materials if shown"],
    "exw_price": "EXW/ex-works price amount + currency if identifiable, or null",
    "origin_evidence": ["short origin-relevant evidence snippets, including proof statements and BOM lines"],
    "origin_citations": ["document/page/section references for origin evidence if available"],
    "shipping_route": "origin port -> destination port, carrier info if available",
    "direct_transport_hint": true/false/null,
    "direct_transport_evidence": ["bill of lading, route, through-transport, no-transhipment, or customs-control hints"],
    "material_specs": [
        {{"product": "product name/ref", "material": "composition details"}}
    ],
    "technical_details": ["any technical specs, dimensions, grades, standards"],
    "intended_use_notes": ["usage context from POs, emails, instructions"],
    "incoterm_mentioned": "CIF|FOB|EXW|etc or null",
    "incoterm_named_place": "named destination/place associated with the Incoterm, or null",
    "freight_to_eu_border": "freight amount to EU border + currency if identifiable, or null",
    "freight_internal_eu": "freight amount within EU + currency if identifiable, or null",
    "freight_total": "total freight amount + currency if mentioned, or null",
    "freight_split_detected": true/false,
    "insurance_cost": "amount + currency if mentioned, or null",
    "buyer_seller_related": true/false/null,
    "royalties_or_license_fees": "details if mentioned, or null",
    "assists_or_tooling": "details if buyer-supplied moulds/tooling/designs, or null",
    "valuation_additions": {{
        "transport_to_border": "amount + currency + citation if separately shown and not already in freight_to_eu_border",
        "insurance": "amount + currency + citation if separately shown and not already in insurance_cost",
        "loading_charges": "amount + currency + citation",
        "commissions": "amount + currency + citation",
        "brokerage_fees": "amount + currency + citation",
        "selling_commissions": "amount + currency + citation",
        "packaging": "amount + currency + citation",
        "assists": "buyer-supplied assist/tooling amount + currency + citation",
        "royalties": "royalty/licence fee amount + currency + condition-of-sale confirmation if present",
        "resale_proceeds": "amount + currency + citation"
    }},
    "valuation_deductions": {{
        "transport_internal_eu": "amount + currency + citation if separately shown and not already in freight_internal_eu",
        "installation_costs": "post-import installation amount + currency + separate-evidence citation",
        "interest_charges": "separately stated interest amount + currency + citation",
        "buying_commissions": "buying commission amount + currency + citation",
        "eu_duties_taxes": "EU duties/taxes amount + currency + citation"
    }}
}}

Language instruction: {language_instruction}
If the commercial invoice includes a line item or charge for transportation, freight, shipping, carriage, or delivery costs but no Incoterm is explicitly stated, return null in incoterm_mentioned. Do not infer CPT or any other Incoterm from freight alone.
If a valuation addition or deduction is mentioned without an amount, include the best evidence text in valuation_additions or valuation_deductions instead of dropping it.
JSON ONLY. No markdown."""

        try:
            response = await retry_async(provider.generate, prompt, json_mode=True)
            data = json.loads(response)
            ctx = SupportingDocContext(
                origin_certificates=data.get("origin_certificates") or [],
                supplier_declarations=data.get("supplier_declarations") or [],
                seller_country=data.get("seller_country"),
                exporter_country=data.get("exporter_country"),
                manufacturer_country=data.get("manufacturer_country"),
                country_of_dispatch=data.get("country_of_dispatch"),
                country_of_origin=data.get("country_of_origin"),
                claimed_origin_country=data.get("claimed_origin_country"),
                bom_components=data.get("bom_components") or [],
                input_hs_codes=data.get("input_hs_codes") or [],
                exw_price=data.get("exw_price"),
                origin_evidence=data.get("origin_evidence") or [],
                origin_citations=data.get("origin_citations") or [],
                shipping_route=data.get("shipping_route"),
                direct_transport_hint=data.get("direct_transport_hint"),
                direct_transport_evidence=data.get("direct_transport_evidence") or [],
                material_specs=data.get("material_specs") or [],
                technical_details=data.get("technical_details") or [],
                intended_use_notes=data.get("intended_use_notes") or [],
                incoterm_mentioned=data.get("incoterm_mentioned"),
                incoterm_named_place=data.get("incoterm_named_place"),
                freight_to_eu_border=data.get("freight_to_eu_border"),
                freight_internal_eu=data.get("freight_internal_eu"),
                freight_total=data.get("freight_total"),
                freight_split_detected=data.get("freight_split_detected", False),
                insurance_cost=data.get("insurance_cost"),
                buyer_seller_related=data.get("buyer_seller_related"),
                royalties_or_license_fees=data.get("royalties_or_license_fees"),
                assists_or_tooling=data.get("assists_or_tooling"),
                valuation_additions=_string_dict(data.get("valuation_additions")),
                valuation_deductions=_string_dict(data.get("valuation_deductions")),
                raw_summary=additional_context_text[:3000],
            )
            logger.info(f"Extracted supporting context: {len(ctx.origin_certificates)} origin certs, "
                        f"{len(ctx.material_specs)} material specs, "
                        f"incoterm={ctx.incoterm_mentioned}, related={ctx.buyer_seller_related}")
            return ctx
        except Exception as e:
            log_safe_event(
                logger,
                logging.WARNING,
                "batch.supporting_context_extraction_failed",
                error=e,
            )
            return SupportingDocContext(raw_summary=additional_context_text[:3000])

    def _generate_duty_breakdown(self, val_result, item: ProcessedLineItem, language: str = "en") -> str:
        """Generate markdown string explaining duty calculation with full audit trail."""
        lines = []
        ccy = val_result.currency  # almost always "EUR"
        duty_override = item.duty_amount_override

        # ── Itemized steps from the calculator ──────────────────────────
        breakdown = getattr(val_result, "breakdown", None)
        has_steps = breakdown and getattr(breakdown, "steps", None)

        if has_steps:
            for step in breakdown.steps:
                cat = step.category

                if cat == "base":
                    # Show original amount + conversion if different currency
                    if step.original_currency and step.original_currency != ccy:
                        lines.append(
                            f"**{t('breakdown.base_value', language)}**: "
                            f"{step.original_amount:,.2f} {step.original_currency} "
                            f"= {step.eur_amount:,.2f} {ccy}"
                        )
                    else:
                        lines.append(
                            f"**{t('breakdown.base_value', language)}**: "
                            f"{step.eur_amount:,.2f} {ccy}"
                        )

                elif cat == "conversion":
                    lines.append(f"  ↳ {step.label}")

                elif cat == "addition":
                    sign = "+"
                    if step.original_currency and step.original_currency != ccy:
                        lines.append(
                            f"  {sign} {step.label}: "
                            f"{step.original_amount:,.2f} {step.original_currency} "
                            f"= {step.eur_amount:,.2f} {ccy}"
                        )
                    else:
                        lines.append(
                            f"  {sign} {step.label}: "
                            f"{step.eur_amount:,.2f} {ccy}"
                        )

                elif cat == "deduction":
                    sign = "-"
                    if step.original_currency and step.original_currency != ccy:
                        lines.append(
                            f"  {sign} {step.label}: "
                            f"{step.original_amount:,.2f} {step.original_currency} "
                            f"= {step.eur_amount:,.2f} {ccy}"
                        )
                    else:
                        lines.append(
                            f"  {sign} {step.label}: "
                            f"{step.eur_amount:,.2f} {ccy}"
                        )

                elif cat == "subtotal":
                    lines.append("---")
                    lines.append(
                        f"**{t('breakdown.customs_value', language)}**: "
                        f"{step.eur_amount:,.2f} {ccy}"
                    )
        else:
            # Fallback: no steps available (e.g. Method B/C results)
            lines.append(f"**{t('breakdown.base_value', language)}**: {val_result.transaction_value:,.2f} {ccy}")
            adjustments = val_result.customs_value - val_result.transaction_value
            if abs(adjustments) > 0.01:
                lines.append(f"**{t('breakdown.adjustments', language)}**: {adjustments:+,.2f} {ccy}")
            else:
                lines.append(f"**{t('breakdown.adjustments', language)}**: 0.00 {ccy}")
            lines.append(f"**{t('breakdown.customs_value', language)}**: {val_result.customs_value:,.2f} {ccy}")

        lines.append("---")

        # ── Valuation method ──────────────────────────────────────────────
        if item.valuation_method_used and item.valuation_method_used not in ("Failed",):
            lines.append(f"**Method used**: {item.valuation_method_used}")

        # ── Duty calculation ────────────────────────────────────────────
        if item.preference_eligible:
            lines.append(f"**{t('breakdown.duty_rate', language)}**: 0.0% ({t('breakdown.preferential', language)}: {item.preference_agreement})")
            if duty_override is not None:
                lines.append(f"**Calculated duty amount before reviewer override**: 0.00 {ccy}")
                lines.append(
                    f"**{t('breakdown.duty_amount', language)}**: "
                    f"Reviewer override applied = **{item.duty_amount or 0.0:,.2f} {ccy}**"
                )
            else:
                lines.append(f"**{t('breakdown.duty_amount', language)}**: 0.00 {ccy}")
        elif item.duty_rate is None:
            lines.append(f"**{t('breakdown.duty_rate', language)}**: ⚠️ Pending — Duty Rate Unavailable")
            if duty_override is not None:
                lines.append(
                    f"**{t('breakdown.duty_amount', language)}**: "
                    f"Reviewer override applied = **{item.duty_amount or 0.0:,.2f} {ccy}**"
                )
            else:
                lines.append(f"**{t('breakdown.duty_amount', language)}**: ⚠️ Pending — Duty Rate Unavailable")
        elif float(item.duty_rate) == -1.0:
            lines.append(f"**{t('breakdown.duty_rate', language)}**: Specific or compound duty")
            if duty_override is not None:
                lines.append(
                    f"**{t('breakdown.duty_amount', language)}**: "
                    f"Reviewer override applied = **{item.duty_amount or 0.0:,.2f} {ccy}**"
                )
            else:
                lines.append(f"**{t('breakdown.duty_amount', language)}**: ⚠️ Manual calculation required")
        else:
            rate = item.duty_rate
            amount = item.duty_amount or 0.0
            lines.append(f"**{t('breakdown.duty_rate', language)}**: {rate:.2f}%")
            if duty_override is not None:
                calculated_amount = getattr(val_result, "duty_amount", None)
                if calculated_amount is not None:
                    lines.append(
                        f"**Calculated duty amount before reviewer override**: "
                        f"{val_result.customs_value:,.2f} x {rate/100:.4f} = "
                        f"{float(calculated_amount):,.2f} {ccy}"
                    )
                lines.append(
                    f"**{t('breakdown.duty_amount', language)}**: "
                    f"Reviewer override applied = **{amount:,.2f} {ccy}**"
                )
            else:
                lines.append(
                    f"**{t('breakdown.duty_amount', language)}**: "
                    f"{val_result.customs_value:,.2f} x {rate/100:.4f} = **{amount:,.2f} {ccy}**"
                )

        # AUDIT-005: Warning when OCR may have missed a proof document for a preference-eligible country
        if item.requires_proof_review:
            lines.append(
                "⚠️ **Proof review recommended:** No certificate of origin was detected in the "
                "uploaded documents, but a preferential trade agreement exists with the country of "
                "origin. If a valid proof of origin is available, the duty rate may be 0%. "
                "Please verify with your supplier."
            )

        if item.regulatory_warnings:
            lines.append("")
            lines.append("**Regulatory measures:**")
            for idx, warning in enumerate(item.regulatory_warnings):
                lines.append(f"- {warning}")
                if idx < len(item.regulatory_citations):
                    lines.append(f"  Source: {item.regulatory_citations[idx]}")

        # AUDIT-008: ECJ rulings attached to this item
        if item.ecj_rulings:
            lines.append("")
            lines.append("**📜 Relevant ECJ Rulings:**")
            for ruling in item.ecj_rulings[:3]:
                lines.append(f"- **{ruling.case_number}**: {ruling.summary[:200]}")

        return "\n\n".join(lines)

    def _extract_regulatory_context(
        self,
        val_result: object,
        item: ProcessedLineItem,
        language: str = "en",
    ) -> tuple[list[str], list[str]]:
        """Build user-facing warning and citation strings from valuation results."""

        warnings_out: list[str] = []
        citations_out: list[str] = []
        measure_type_ids: list[int] = []
        taric_url = _taric_measures_url(item.taric_code, language=language)
        item.measure_risks = self._extract_measure_risks(val_result)

        for warning in getattr(val_result, "regulatory_warnings", []) or []:
            if not item.measure_risks and hasattr(warning, "to_measure_risk"):
                try:
                    item.measure_risks.append(warning.to_measure_risk())
                except Exception:
                    logger.debug(
                        "Could not convert regulatory warning to measure risk",
                        exc_info=True,
                    )
            measure_type_id = getattr(warning, "measure_type_id", None)
            label = getattr(warning, "label", None) or "Regulatory measure"
            oj_ref = getattr(warning, "regulation_oj_ref", None)
            manufacturer_required = bool(getattr(warning, "manufacturer_required", False))
            additional_code_required = bool(getattr(warning, "additional_code_required", False)) or manufacturer_required
            additional_code = getattr(warning, "additional_code", None)
            quota_order_number = getattr(warning, "quota_order_number", None)
            licence_required = bool(getattr(warning, "licence_required", False))
            document_code = getattr(warning, "document_code", None)
            document_description = getattr(warning, "document_description", None)
            manual_signoff_required = bool(getattr(warning, "manual_signoff_required", False))
            review_fields = list(getattr(warning, "review_fields", []) or [])
            if not review_fields:
                if manufacturer_required:
                    review_fields.append("manufacturer")
                if additional_code_required:
                    review_fields.append("additional_taric_code")
                if quota_order_number:
                    review_fields.append("quota_claim")
                if licence_required:
                    review_fields.append("proof_or_licence")
                if manual_signoff_required or manufacturer_required or additional_code_required or licence_required:
                    review_fields.append("manual_signoff")

            if additional_code and not item.additional_taric_code:
                item.additional_taric_code = str(additional_code)
            if manual_signoff_required or manufacturer_required or additional_code_required or licence_required:
                item.manual_signoff_required = True

            missing_labels = {
                "manufacturer": "manufacturer",
                "additional_taric_code": "additional TARIC code",
                "quota_claim": "quota claim",
                "proof_or_licence": "proof/licence",
                "manual_signoff": "manual signoff",
            }
            for field in review_fields:
                label_text = missing_labels.get(str(field), str(field).replace("_", " "))
                if label_text not in item.missing_information:
                    item.missing_information.append(label_text)

            detail_parts = [label]
            if measure_type_id is not None:
                detail_parts.append(f"(measure type {measure_type_id})")
                with suppress(TypeError, ValueError):
                    measure_type_ids.append(int(measure_type_id))
            if manufacturer_required:
                detail_parts.append("manufacturer-specific review required")
            if additional_code_required:
                detail_parts.append("additional TARIC code review required")
            if quota_order_number:
                detail_parts.append(f"quota order {quota_order_number}")
            if licence_required:
                detail_parts.append("proof/licence check required")
            if document_code:
                detail_parts.append(f"document {document_code}")
            if document_description:
                detail_parts.append(f"({document_description})")
            warnings_out.append(" ".join(detail_parts))

            citation_parts = [label]
            if oj_ref:
                citation_parts.append(oj_ref)
            if quota_order_number:
                citation_parts.append(f"Quota order {quota_order_number}")
            if document_code:
                citation_parts.append(f"Document {document_code}")
            if taric_url:
                citation_parts.append(taric_url)
            citations_out.append(" | ".join(citation_parts))

        item.regulatory_measure_type_ids = measure_type_ids
        return warnings_out, citations_out

    def _extract_measure_risks(self, val_result: object) -> list[TaricMeasureRisk]:
        """Return structured TARIC measure risks from a valuation result.

        Args:
            val_result: Valuation result or compatible test double.

        Returns:
            Validated TARIC measure risk contracts.
        """

        risks: list[TaricMeasureRisk] = []
        for raw_risk in getattr(val_result, "measure_risks", []) or []:
            if isinstance(raw_risk, TaricMeasureRisk):
                risks.append(raw_risk)
                continue
            if isinstance(raw_risk, dict):
                try:
                    risks.append(TaricMeasureRisk.model_validate(raw_risk))
                except Exception:
                    logger.debug("Ignoring invalid TARIC measure risk payload", exc_info=True)
        return risks

    def _extract_cascade_review(self, val_result: object) -> ValuationCascadeReview | None:
        """Return a structured valuation cascade review from a valuation result.

        Args:
            val_result: Valuation result or compatible test double.

        Returns:
            Validated cascade review contract, or None when unavailable.
        """

        raw_review = getattr(val_result, "cascade_review", None)
        if isinstance(raw_review, ValuationCascadeReview):
            return raw_review
        if isinstance(raw_review, dict):
            try:
                return ValuationCascadeReview.model_validate(raw_review)
            except Exception:
                logger.debug("Ignoring invalid valuation cascade review payload", exc_info=True)
        return None

    def _attach_declaration_valuation_worksheet(
        self,
        item: ProcessedLineItem,
        job: BatchJob | None,
        val_input: ValuationInput,
        val_result: object,
    ) -> None:
        """Attach a declaration valuation worksheet to a processed line.

        Args:
            item: Batch line item to mutate.
            job: Optional batch job for shipment context.
            val_input: Valuation input used by the orchestrator.
            val_result: Valuation result returned by the orchestrator.

        Returns:
            None.
        """

        if not isinstance(val_result, ValuationResult):
            return

        try:
            shipment = DeclarationValuationShipmentInput(
                shipment_id=job.job_id if job else f"batch-line-{item.line_number}",
                invoice_date=val_input.invoice_date,
                currency=val_input.currency,
                incoterm=val_input.incoterm,
                incoterm_named_place=val_input.incoterm_named_place,
                freight_to_eu_border=val_input.freight_to_eu_border,
                freight_internal_eu=val_input.freight_internal_eu,
                freight_split_detected=val_input.freight_split_detected,
                insurance_cost=val_input.insurance_cost,
                buyer_seller_related=val_input.buyer_seller_related,
                relationship_justified=val_input.relationship_justified,
                reverse_d_e=val_input.reverse_d_e,
            )
            line_id = f"batch-line-{item.line_number:03d}"
            duty_amount_override = (
                Decimal(str(item.duty_amount_override))
                if item.duty_amount_override is not None
                else None
            )
            duty_rate_override = (
                Decimal(str(item.duty_rate_override))
                if item.duty_rate_override is not None
                else None
            )
            reviewer_overrides: list[DeclarationValuationReviewerOverride] = []
            if duty_rate_override is not None:
                reviewer_overrides.append(
                    DeclarationValuationReviewerOverride(
                        override_id=f"{line_id}:duty_rate_override",
                        scope="line",
                        field_path="duty_rate_override",
                        value=float(duty_rate_override),
                        line_id=line_id,
                        reason="Reviewer duty rate override from batch valuation panel.",
                        reviewer="batch_reviewer",
                    )
                )
            if duty_amount_override is not None:
                reviewer_overrides.append(
                    DeclarationValuationReviewerOverride(
                        override_id=f"{line_id}:duty_amount_override",
                        scope="line",
                        field_path="duty_amount_override",
                        value=float(duty_amount_override),
                        line_id=line_id,
                        reason="Reviewer duty amount override from batch valuation panel.",
                        reviewer="batch_reviewer",
                    )
                )
            line = DeclarationValuationLineInput(
                line_id=line_id,
                description=item.description,
                invoice_value=Decimal(str(item.invoice_value or 0)),
                currency=item.currency or val_input.currency,
                invoice_date=val_input.invoice_date,
                quantity=Decimal(str(item.quantity)) if item.quantity is not None else None,
                unit=item.unit,
                taric_code=item.taric_code,
                origin_country=item.origin_country,
                incoterm=val_input.incoterm,
                incoterm_named_place=val_input.incoterm_named_place,
                duty_rate_override=duty_rate_override,
                duty_amount_override=duty_amount_override,
                source_references=list(item.declaration_evidence_ids),
            )
            item.declaration_valuation_worksheet = build_declaration_valuation_line_worksheet(
                line,
                shipment,
                valuation_input=val_input,
                result=val_result,
                reviewer_overrides=reviewer_overrides,
            )
            item.valuation_cascade_review = item.declaration_valuation_worksheet.cascade_review
            apply_pending_freight_review_to_item(item, job)
        except Exception:
            logger.debug("Could not attach declaration valuation worksheet", exc_info=True)

    async def _parse_supporting_money(
        self,
        raw_value: str | None,
        field_key: str,
        invoice_currency: str,
        invoice_date: date,
    ) -> tuple[Decimal | None, str | None]:
        """Parse and normalize a supporting-document money field.

        Args:
            raw_value: Raw supporting-document amount.
            field_key: Field key used for missing-information reporting.
            invoice_currency: Target invoice currency for valuation input.
            invoice_date: Customs valuation reference date.

        Returns:
            Tuple of parsed amount in invoice currency and optional blocker key.

        Raises:
            None.
        """

        if not raw_value:
            return None, None

        parsed = parse_money_amount(raw_value, default_currency=invoice_currency)
        if parsed is None:
            logger.warning("Could not parse supporting-document money field %s", field_key)
            return None, f"{field_key}_amount"

        if not parsed.currency:
            logger.warning("Supporting-document money field %s has ambiguous currency", field_key)
            return None, f"{field_key}_currency"

        source_currency = parsed.currency.upper()
        target_currency = invoice_currency.upper()
        if source_currency == target_currency:
            return parsed.amount, None

        try:
            converted = await self.valuation_service.convert_amount(
                parsed.amount,
                source_currency,
                target_currency,
                invoice_date,
            )
        except Exception as exc:
            log_safe_event(
                logger,
                logging.WARNING,
                "valuation.supporting_money_conversion_failed",
                content=f"{field_key}|{source_currency}",
                error=exc,
            )
            return None, f"{field_key}_currency"

        return converted, None

    async def _apply_supporting_adjustments(
        self,
        item: ProcessedLineItem,
        sup: SupportingDocContext,
        val_input: ValuationInput,
        *,
        invoice_currency: str,
        invoice_date: date,
        language: str,
    ) -> ProcessedLineItem | None:
        """Map supporting-document Article 71/72 facts into valuation input.

        Args:
            item: Batch line item being valued.
            sup: Supporting-document context extracted for the job.
            val_input: Canonical valuation input to mutate.
            invoice_currency: Currency of the commercial invoice.
            invoice_date: Invoice date used for currency conversion.
            language: UI language for blocker messages.

        Returns:
            ``None`` when mapping succeeds, otherwise the blocked item.

        Raises:
            None.
        """

        legacy_additions = self._legacy_additions(sup)
        legacy_deductions = self._legacy_deductions(sup)
        applied_additions: set[str] = set()
        for field_key, raw_value in [*sup.valuation_additions.items(), *legacy_additions.items()]:
            canonical = _canonical_adjustment_field(field_key, _CANONICAL_ADDITION_FIELDS)
            if canonical is None:
                continue
            if _adjustment_absent(canonical, raw_value):
                continue
            if canonical in applied_additions:
                continue
            applied_additions.add(canonical)
            if canonical == "transport_to_border" and val_input.freight_to_eu_border is not None:
                continue
            if canonical == "insurance" and val_input.insurance_cost is not None:
                continue
            blocked = await self._apply_supporting_adjustment_amount(
                item,
                val_input,
                category="additions",
                field_key=canonical,
                raw_value=raw_value,
                invoice_currency=invoice_currency,
                invoice_date=invoice_date,
                language=language,
            )
            if blocked is not None:
                return blocked

        applied_deductions: set[str] = set()
        for field_key, raw_value in [*sup.valuation_deductions.items(), *legacy_deductions.items()]:
            canonical = _canonical_adjustment_field(field_key, _CANONICAL_DEDUCTION_FIELDS)
            if canonical is None:
                continue
            if _adjustment_absent(canonical, raw_value):
                continue
            if canonical in applied_deductions:
                continue
            applied_deductions.add(canonical)
            if canonical == "transport_internal_eu" and val_input.freight_internal_eu is not None:
                continue
            if canonical == "installation_costs" and not _separately_evidenced(raw_value):
                return self._block_valuation_for_adjustment_review(
                    item,
                    "installation_costs_separate_evidence",
                    language,
                )
            blocked = await self._apply_supporting_adjustment_amount(
                item,
                val_input,
                category="deductions",
                field_key=canonical,
                raw_value=raw_value,
                invoice_currency=invoice_currency,
                invoice_date=invoice_date,
                language=language,
            )
            if blocked is not None:
                return blocked

        return None

    async def _apply_supporting_adjustment_amount(
        self,
        item: ProcessedLineItem,
        val_input: ValuationInput,
        *,
        category: str,
        field_key: str,
        raw_value: str,
        invoice_currency: str,
        invoice_date: date,
        language: str,
    ) -> ProcessedLineItem | None:
        """Parse and apply one supporting-document valuation adjustment.

        Args:
            item: Batch line item being valued.
            val_input: Canonical valuation input to mutate.
            category: ``additions`` or ``deductions``.
            field_key: Canonical adjustment field key.
            raw_value: Source text containing the adjustment amount.
            invoice_currency: Currency of the commercial invoice.
            invoice_date: Invoice date used for conversion.
            language: UI language for blocker messages.

        Returns:
            ``None`` when applied, otherwise the blocked item.

        Raises:
            None.
        """

        if field_key == "royalties" and not _royalty_condition_confirmed(raw_value):
            return self._block_valuation_for_adjustment_review(
                item,
                "royalties_condition_of_sale",
                language,
            )

        amount, blocker = await self._parse_supporting_money(
            raw_value,
            field_key,
            invoice_currency,
            invoice_date,
        )
        if blocker or amount is None:
            return self._block_valuation_for_adjustment_review(
                item,
                blocker or f"{field_key}_amount",
                language,
            )

        target = val_input.additions if category == "additions" else val_input.deductions
        current = getattr(target, field_key)
        setattr(target, field_key, current + amount)
        val_input.source_provenance.append(
            EvidenceProvenance(
                source_type="supporting_document",
                field_path=f"valuation.{category}.{field_key}",
                excerpt=raw_value,
                confidence=0.8,
            )
        )
        return None

    @staticmethod
    def _legacy_additions(sup: SupportingDocContext) -> dict[str, str]:
        """Return legacy supporting-context additions keyed canonically."""

        additions: dict[str, str] = {}
        if sup.assists_or_tooling:
            additions["assists"] = sup.assists_or_tooling
        if sup.royalties_or_license_fees:
            additions["royalties"] = sup.royalties_or_license_fees
        return additions

    @staticmethod
    def _legacy_deductions(sup: SupportingDocContext) -> dict[str, str]:
        """Return legacy supporting-context deductions keyed canonically."""

        deductions: dict[str, str] = {}
        installation_text = getattr(sup, "installation_after_import", None)
        if isinstance(installation_text, str) and installation_text.strip():
            deductions["installation_costs"] = installation_text
        elif sup.raw_summary and "installation" in sup.raw_summary.casefold():
            deductions["installation_costs"] = sup.raw_summary
        return deductions

    @staticmethod
    def _attach_valuation_review_assumptions(
        item: ProcessedLineItem,
        val_input: ValuationInput,
    ) -> None:
        """Carry valuation review assumptions from canonical input to batch line.

        Args:
            item: Batch line item being valued.
            val_input: Canonical valuation input after shared policy handling.

        Returns:
            None.

        Raises:
            None.
        """

        assumptions = [
            *item.valuation_review_required_assumptions,
            *val_input.review_required_assumptions,
        ]
        item.valuation_review_required_assumptions = list(dict.fromkeys(assumptions))

    @staticmethod
    def _block_valuation_for_missing_money(
        item: ProcessedLineItem,
        missing_field: str,
        language: str,
    ) -> ProcessedLineItem:
        """Mark valuation as requiring reviewer input for a money parsing blocker."""

        item.status = ItemStatus.REQUIRES_INPUT
        item.error_message = localized_message("valuation.currency_blocked", language)
        item.valuation_confidence = ConfidenceLevel.LOW
        item.customs_value = None
        if missing_field not in item.missing_information:
            item.missing_information.append(missing_field)
        return item

    @staticmethod
    def _block_valuation_for_adjustment_review(
        item: ProcessedLineItem,
        missing_field: str,
        language: str,
    ) -> ProcessedLineItem:
        """Mark valuation as requiring reviewer input for an adjustment blocker."""

        item.status = ItemStatus.REQUIRES_INPUT
        item.error_message = localized_message("valuation.currency_blocked", language)
        item.valuation_confidence = ConfidenceLevel.LOW
        item.customs_value = None
        if missing_field not in item.missing_information:
            item.missing_information.append(missing_field)
        return item

    @staticmethod
    def _confidence_for_valuation_result(val_result: object) -> ConfidenceLevel:
        """Return batch confidence calibrated to the valuation method cascade."""

        valuation_method = str(getattr(val_result, "valuation_method", "") or "")
        finality = getattr(val_result, "finality", None)
        next_required_method = getattr(val_result, "next_required_method", None)
        if valuation_method == "Failed" or next_required_method is not None:
            return ConfidenceLevel.LOW
        if finality not in {None, "final"}:
            return ConfidenceLevel.LOW

        method_text = valuation_method.casefold()
        if "method a" in method_text or "transaction value" in method_text:
            return ConfidenceLevel.HIGH
        return ConfidenceLevel.MEDIUM

    @staticmethod
    def _valuation_result_blocks_batch_finalisation(val_result: object) -> bool:
        """Return whether valuation result lacks a usable customs value.

        Args:
            val_result: Valuation result or compatible test double.

        Returns:
            True when missing facts, calculation blockers, or Method D/E
            handoff prevent a reviewable batch customs value.
        """

        finality = getattr(val_result, "finality", None)
        if finality == "blocked":
            return True
        if getattr(val_result, "next_required_method", None) is not None:
            return True
        has_reviewable_value = BatchValuator._valuation_result_has_reviewable_customs_value(val_result)
        if finality == "requires_input" and not has_reviewable_value:
            return True
        missing = getattr(val_result, "missing_information", []) or []
        blockers = getattr(val_result, "calculation_blockers", []) or []
        return bool(missing or blockers) and not has_reviewable_value

    @staticmethod
    def _valuation_result_has_reviewable_customs_value(val_result: object) -> bool:
        """Return whether a result can show a provisional customs value."""

        try:
            customs_value = Decimal(str(getattr(val_result, "customs_value", "0") or "0"))
        except Exception:
            return False
        valuation_method = str(getattr(val_result, "valuation_method", "") or "")
        return customs_value > 0 and valuation_method != "Failed"

    async def valuate_item(self, item: ProcessedLineItem, job: BatchJob | None = None, language: str | None = None) -> ProcessedLineItem:
        """Process valuation natively for a classified item."""
        lang = language or (job.language if job else "en")
        sup = job.supporting_context if job else None

        # VAL-106: Block valuation when invoice value is missing or zero.
        # A zero base_price would silently produce a €0 customs declaration.
        if not item.invoice_value or item.invoice_value <= 0:
            item.status = ItemStatus.ERROR
            item.error_message = localized_message("valuation.base_price_blocked", lang)
            item.valuation_confidence = ConfidenceLevel.LOW
            logger.error(f"Item {item.line_number}: Missing/zero invoice value — marking as ERROR to prevent 0-value declaration")
            return item

        val_incoterm = item.incoterm
        val_incoterm_named_place = None
        val_freight_to_eu = None
        val_freight_internal = None
        val_freight_total = None
        val_freight_split = False
        val_insurance = None
        val_related = False

        if job is None or job.invoice_date is None:
            item.status = ItemStatus.REQUIRES_INPUT
            item.error_message = localized_message("valuation.invoice_date_blocked", lang)
            item.valuation_confidence = ConfidenceLevel.LOW
            if "invoice_date" not in item.missing_information:
                item.missing_information.append("invoice_date")
            logger.error(
                "Item %s: Missing invoice date; blocking valuation instead of "
                "using runtime date",
                item.line_number,
            )
            return item

        if not item.currency:
            item.status = ItemStatus.REQUIRES_INPUT
            item.error_message = localized_message("valuation.currency_blocked", lang)
            item.valuation_confidence = ConfidenceLevel.LOW
            if "currency" not in item.missing_information:
                item.missing_information.append("currency")
            logger.error(
                "Item %s: Missing invoice currency; blocking valuation instead of "
                "defaulting to EUR",
                item.line_number,
            )
            return item

        if sup:
            if not val_incoterm and sup.incoterm_mentioned:
                val_incoterm = sup.incoterm_mentioned
            if sup.incoterm_named_place:
                val_incoterm_named_place = sup.incoterm_named_place

            # Parse split freight fields
            if sup.freight_to_eu_border:
                val_freight_to_eu, blocker = await self._parse_supporting_money(
                    sup.freight_to_eu_border,
                    "freight_to_eu_border",
                    item.currency,
                    job.invoice_date,
                )
                if blocker:
                    return self._block_valuation_for_missing_money(item, blocker, lang)
            if sup.freight_internal_eu:
                val_freight_internal, blocker = await self._parse_supporting_money(
                    sup.freight_internal_eu,
                    "freight_internal_eu",
                    item.currency,
                    job.invoice_date,
                )
                if blocker:
                    return self._block_valuation_for_missing_money(item, blocker, lang)
            val_freight_split = sup.freight_split_detected

            if sup.freight_total:
                val_freight_total, blocker = await self._parse_supporting_money(
                    sup.freight_total,
                    "freight_total",
                    item.currency,
                    job.invoice_date,
                )
                if blocker:
                    return self._block_valuation_for_missing_money(item, blocker, lang)

            if sup.insurance_cost:
                if _insurance_text_is_insured_value_without_premium(sup.insurance_cost):
                    return self._block_valuation_for_missing_money(
                        item,
                        "insurance_premium_or_cost",
                        lang,
                    )
                val_insurance, blocker = await self._parse_supporting_money(
                    sup.insurance_cost,
                    "insurance_cost",
                    item.currency,
                    job.invoice_date,
                )
                if blocker:
                    return self._block_valuation_for_missing_money(item, blocker, lang)
            if sup.buyer_seller_related is True:
                val_related = True
            if sup.royalties_or_license_fees:
                item.clarification_needed = (item.clarification_needed or "") + f"; Royalties/license fees detected in supporting docs: {sup.royalties_or_license_fees} — verify if condition of sale"
            if sup.assists_or_tooling:
                item.clarification_needed = (item.clarification_needed or "") + f"; Assists/tooling detected: {sup.assists_or_tooling} — value must be added to customs value"

        val_input = ValuationCanonicalFacts(
            base_price=Decimal(str(item.invoice_value or 0)),
            currency=item.currency,
            invoice_date=job.invoice_date,
            incoterm=val_incoterm,
            incoterm_named_place=val_incoterm_named_place,
            freight_to_eu_border=val_freight_to_eu,
            freight_internal_eu=val_freight_internal,
            freight_split_detected=val_freight_split,
            insurance_cost=val_insurance,
            allow_insurance_estimate=False,
            buyer_seller_related=val_related,
            quantity=Decimal(str(item.quantity)) if item.quantity is not None else None,
            unit=item.unit,
        ).to_input()
        val_input.valuation_execution_mode = "batch_filing"
        method_a_evidence = build_method_a_evidence_profile(item=item, job=job)
        if method_a_evidence is not None:
            apply_method_a_document_evidence(val_input, method_a_evidence)
        apply_dap_no_separable_deduction_warning(val_input)
        freight_policy = apply_unsplit_freight_policy(
            freight_to_eu_border=val_input.freight_to_eu_border,
            freight_internal_eu=val_input.freight_internal_eu,
            freight_split_detected=val_input.freight_split_detected,
            freight_total=val_freight_total,
        )
        val_input.freight_to_eu_border = freight_policy.freight_to_eu_border
        val_input.freight_internal_eu = freight_policy.freight_internal_eu
        if freight_policy.freight_split_detected:
            val_input.freight_split_detected = True
        for warning in freight_policy.warnings:
            if warning not in val_input.warnings:
                val_input.warnings.append(warning)
        if freight_policy.requires_review:
            val_input.requires_human_review = True
            logger.info("No freight split detected; using total freight as freight_to_eu_border")
        if (
            freight_policy.assumption_code
            and freight_policy.assumption_code not in val_input.review_required_assumptions
        ):
            val_input.review_required_assumptions.append(freight_policy.assumption_code)

        # Merge transport invoice data if available on the job
        if job and job.transport_data:
            try:
                val_input = self.valuation_service.apply_transport_data(
                    val_input,
                    job.transport_data,
                )
                logger.info("Transport data merged into batch valuation input")
            except Exception as e:
                log_safe_event(logger, logging.WARNING, "batch.valuation_transport_merge_failed", error=e)

        if sup:
            blocked = await self._apply_supporting_adjustments(
                item,
                sup,
                val_input,
                invoice_currency=item.currency,
                invoice_date=job.invoice_date,
                language=lang,
            )
            if blocked is not None:
                return blocked

        self._attach_valuation_review_assumptions(item, val_input)

        class BatchItemWrapper:
            def __init__(self, i):
                self.taric_code = i.taric_code
                self.country_of_origin = i.origin_country
                self.duty_treatment_country = _duty_treatment_country_for_item(i, job)
                self.preference_eligible = i.preference_eligible
                self.description = i.description
                self.language = lang

        try:
            val_result = await self.valuation_service.calculate(
                val_input,
                BatchItemWrapper(item),
                strict_missing_data=True,
            )
        except ValueError as exc:
            item.status = ItemStatus.REQUIRES_INPUT
            item.error_message = str(exc)
            item.customs_value = None
            item.valuation_method_used = None
            item.valuation_confidence = ConfidenceLevel.LOW
            self._append_valuation_missing_information(
                item,
                _valuation_missing_fields_from_error(str(exc)),
                job=job,
                language=lang,
            )
            logger.warning(
                "Item %s: strict batch valuation requires additional explicit cost data",
                item.line_number,
            )
            return item
        self._attach_declaration_valuation_worksheet(item, job, val_input, val_result)

        if val_result.finality in {"blocked", "requires_input", "requires_review"}:
            self._append_valuation_missing_information(
                item,
                list(val_result.missing_information),
                job=job,
                language=lang,
            )
            for blocker in val_result.calculation_blockers:
                if job is not None and (
                    "incoterm_named_place" in blocker.casefold()
                    or "named place" in blocker.casefold()
                ):
                    self._append_shipment_named_place_blocker(item, job, lang)
                    continue
                if blocker not in item.missing_information:
                    item.missing_information.append(blocker)

        if val_result.valuation_method == "Failed" or val_result.finality == "blocked":
            item.status = ItemStatus.ERROR
            item.error_message = val_result.fallback_reason or t("valuation.failed", lang=lang)
            if "shipment_incoterm_named_place" in item.missing_information:
                item.error_message = self._shipment_named_place_prompt(lang)
            item.customs_value = None
            item.valuation_method_used = val_result.valuation_method
            item.valuation_confidence = ConfidenceLevel.LOW
            item.valuation_decision_id = val_result.decision_id
            item.valuation_model_provider = val_result.model_provider
            item.valuation_model_id = val_result.model_id
            item.valuation_prompt_sha = val_result.prompt_sha
            item.valuation_taric_version = val_result.taric_version
            item.valuation_decided_at = val_result.decided_at
            item.valuation_correlation_id = val_result.correlation_id
            item.valuation_cascade_review = self._extract_cascade_review(val_result)
            apply_pending_freight_review_to_item(item, job)
            logger.error(f"Item {item.line_number}: All valuation methods (A-F) exhausted — marking as ERROR to prevent 0-duty declaration")
            return item

        if self._valuation_result_blocks_batch_finalisation(val_result):
            item.status = ItemStatus.REQUIRES_INPUT
            item.error_message = val_result.fallback_reason or "; ".join(val_result.calculation_blockers)
            if "shipment_incoterm_named_place" in item.missing_information:
                item.error_message = self._shipment_named_place_prompt(lang)
            item.customs_value = None
            item.valuation_method_used = val_result.valuation_method
            item.valuation_confidence = ConfidenceLevel.LOW
            item.valuation_decision_id = val_result.decision_id
            item.valuation_model_provider = val_result.model_provider
            item.valuation_model_id = val_result.model_id
            item.valuation_prompt_sha = val_result.prompt_sha
            item.valuation_taric_version = val_result.taric_version
            item.valuation_decided_at = val_result.decided_at
            item.valuation_correlation_id = val_result.correlation_id
            item.valuation_cascade_review = self._extract_cascade_review(val_result)
            apply_pending_freight_review_to_item(item, job)
            log_safe_event(
                logger,
                logging.WARNING,
                "valuation.item_requires_review",
                content=item.error_message or "",
                metrics={"line_number": item.line_number},
            )
            return item

        item.customs_value = float(val_result.customs_value)
        item.valuation_method_used = val_result.valuation_method
        item.valuation_confidence = self._confidence_for_valuation_result(val_result)
        if (
            val_result.finality == "requires_input"
            or getattr(val_result, "calculation_blockers", None)
        ):
            item.status = ItemStatus.REQUIRES_INPUT
            item.error_message = val_result.fallback_reason or "; ".join(val_result.calculation_blockers)
        elif val_result.finality == "requires_review" or getattr(val_result, "review_required", False) is True:
            item.status = ItemStatus.WARNING
        item.valuation_decision_id = val_result.decision_id
        item.valuation_model_provider = val_result.model_provider
        item.valuation_model_id = val_result.model_id
        item.valuation_prompt_sha = val_result.prompt_sha
        item.valuation_taric_version = val_result.taric_version
        item.valuation_decided_at = val_result.decided_at
        item.valuation_correlation_id = val_result.correlation_id
        item.valuation_cascade_review = self._extract_cascade_review(val_result)
        apply_pending_freight_review_to_item(item, job)
        item.regulatory_warnings, item.regulatory_citations = self._extract_regulatory_context(
            val_result,
            item,
            language=lang,
        )

        if item.preference_eligible:
            item.duty_rate = 0.0
            item.duty_amount = 0.0
        elif val_result.duty_rate is not None and float(val_result.duty_rate) == -1.0:
            # Specific (non-%) duty — check for structured duty expression
            item.duty_rate = -1.0
            item.duty_amount = None
            if val_result.duty_expression:
                from customs_assistant.core.duty_expression import display_duty_expression
                display = display_duty_expression(val_result.duty_expression)
                msg = f"Specific duty applies: {display} — please calculate manually"
            else:
                msg = "Specific duty applies — please calculate manually (duty is not a simple % of customs value)"
            existing = item.clarification_needed or ""
            sep = "; " if existing else ""
            item.clarification_needed = existing + sep + msg
        elif val_result.duty_rate is None:
            item.duty_rate = None
            item.duty_amount = None
            existing = item.clarification_needed or ""
            sep = "; " if existing else ""
            item.clarification_needed = existing + sep + "TARIC duty lookup returned no result — duty rate must be determined manually before declaration"
        else:
            item.duty_rate = float(val_result.duty_rate)
            item.duty_amount = float(val_result.duty_amount) if val_result.duty_amount is not None else None

        if item.duty_amount_override is not None:
            item.duty_amount = float(item.duty_amount_override)
        elif item.duty_rate_override is not None:
            item.duty_rate = float(item.duty_rate_override)
            duty_base = item.customs_value
            if duty_base is None and (item.currency or "").upper() == "EUR":
                duty_base = item.invoice_value
            if duty_base is not None:
                item.duty_amount = round(
                    float(duty_base) * float(item.duty_rate_override) / 100,
                    2,
                )

        item.duty_breakdown = self._generate_duty_breakdown(val_result, item, language=lang)

        if item.is_reclassification:
            if item.classification_confidence != ConfidenceLevel.LOW and item.origin_confidence != ConfidenceLevel.LOW:
                item.clarification_needed = ""
        else:
            if item.classification_confidence == ConfidenceLevel.LOW or item.origin_confidence == ConfidenceLevel.LOW:
                item.clarification_needed = await generate_clarification_prompt_llm(item)

        return item
