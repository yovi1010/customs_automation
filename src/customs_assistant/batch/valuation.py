import json
import logging
import re
from datetime import date
from decimal import Decimal

from app.i18n import t
from customs_assistant.batch.classification import generate_clarification_prompt_llm
from customs_assistant.batch.models import (
    BatchJob,
    ConfidenceLevel,
    ItemStatus,
    ProcessedLineItem,
    SupportingDocContext,
)
from customs_assistant.core.config import get_valuation_config
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.utils import retry_async
from customs_assistant.valuation.models import TransportInvoiceExtraction, ValuationInput
from customs_assistant.valuation.orchestrator import METHOD_AWAITING_D, METHOD_AWAITING_E, ValuationOrchestrator

logger = logging.getLogger(__name__)


class BatchValuator:
    """Handles valuation, duty calculation, and clarification for batch items."""

    def __init__(self, valuation_orchestrator: ValuationOrchestrator | None = None):
        self.valuation_orchestrator = valuation_orchestrator or ValuationOrchestrator()

    async def extract_supporting_context(self, additional_context_text: str) -> SupportingDocContext:
        """
        One-time LLM extraction of structured metadata from all supporting documents.
        This runs once per job, before item processing begins.
        """
        if not additional_context_text or len(additional_context_text.strip()) < 20:
            return SupportingDocContext(raw_summary=additional_context_text)

        config = get_valuation_config()
        provider = get_llm_provider(config)

        prompt = f"""Analyze these supporting documents from a customs declaration file.
Extract ALL relevant structured information.

SUPPORTING DOCUMENTS:
{additional_context_text[:8000]}

Return a JSON object with these fields (use null if not found):
{{
    "origin_certificates": [
        {{"country": "XX", "cert_type": "EUR.1|Form A|supplier declaration|other", "details": "..."}}
    ],
    "supplier_declarations": ["any origin/manufacturing declarations found"],
    "shipping_route": "origin port -> destination port, carrier info if available",
    "material_specs": [
        {{"product": "product name/ref", "material": "composition details"}}
    ],
    "technical_details": ["any technical specs, dimensions, grades, standards"],
    "intended_use_notes": ["usage context from POs, emails, instructions"],
    "incoterm_mentioned": "CIF|FOB|EXW|etc or null",
    "freight_to_eu_border": "freight amount to EU border + currency if identifiable, or null",
    "freight_internal_eu": "freight amount within EU + currency if identifiable, or null",
    "freight_total": "total freight amount + currency if mentioned, or null",
    "freight_split_detected": true/false,
    "insurance_cost": "amount + currency if mentioned, or null",
    "buyer_seller_related": true/false/null,
    "royalties_or_license_fees": "details if mentioned, or null",
    "assists_or_tooling": "details if buyer-supplied moulds/tooling/designs, or null"
}}

JSON ONLY. No markdown."""

        try:
            response = await retry_async(provider.generate, prompt, json_mode=True)
            data = json.loads(response)
            ctx = SupportingDocContext(
                origin_certificates=data.get("origin_certificates", []),
                supplier_declarations=data.get("supplier_declarations", []),
                shipping_route=data.get("shipping_route"),
                material_specs=data.get("material_specs", []),
                technical_details=data.get("technical_details", []),
                intended_use_notes=data.get("intended_use_notes", []),
                incoterm_mentioned=data.get("incoterm_mentioned"),
                freight_to_eu_border=data.get("freight_to_eu_border"),
                freight_internal_eu=data.get("freight_internal_eu"),
                freight_total=data.get("freight_total"),
                freight_split_detected=data.get("freight_split_detected", False),
                insurance_cost=data.get("insurance_cost"),
                buyer_seller_related=data.get("buyer_seller_related"),
                royalties_or_license_fees=data.get("royalties_or_license_fees"),
                assists_or_tooling=data.get("assists_or_tooling"),
                raw_summary=additional_context_text[:3000],
            )
            logger.info(f"Extracted supporting context: {len(ctx.origin_certificates)} origin certs, "
                        f"{len(ctx.material_specs)} material specs, "
                        f"incoterm={ctx.incoterm_mentioned}, related={ctx.buyer_seller_related}")
            return ctx
        except Exception as e:
            logger.warning(f"Supporting context extraction failed: {e}, using raw text fallback")
            return SupportingDocContext(raw_summary=additional_context_text[:3000])

    def _generate_duty_breakdown(self, val_result, item: ProcessedLineItem, language: str = "en") -> str:
        """Generate markdown string explaining duty calculation with full audit trail."""
        lines = []
        ccy = val_result.currency  # almost always "EUR"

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
                    sign = "−"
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
            lines.append(f"**{t('breakdown.duty_amount', language)}**: 0.00 {ccy}")
        elif item.duty_rate is None:
            lines.append(f"**{t('breakdown.duty_rate', language)}**: ⚠️ Pending — Duty Rate Unavailable")
            lines.append(f"**{t('breakdown.duty_amount', language)}**: ⚠️ Pending — Duty Rate Unavailable")
        else:
            rate = item.duty_rate
            amount = item.duty_amount or 0.0
            lines.append(f"**{t('breakdown.duty_rate', language)}**: {rate:.2f}%")
            lines.append(
                f"**{t('breakdown.duty_amount', language)}**: "
                f"{val_result.customs_value:,.2f} × {rate/100:.4f} = **{amount:,.2f} {ccy}**"
            )

        # AUDIT-005: Warning when OCR may have missed a proof document for a preference-eligible country
        if item.requires_proof_review:
            lines.append(
                "⚠️ **Proof review recommended:** No certificate of origin was detected in the "
                "uploaded documents, but a preferential trade agreement exists with the country of "
                "origin. If a valid proof of origin is available, the duty rate may be 0%. "
                "Please verify with your supplier."
            )

        # AUDIT-008: ECJ rulings attached to this item
        if item.ecj_rulings:
            lines.append("")
            lines.append("**📜 Relevant ECJ Rulings:**")
            for ruling in item.ecj_rulings[:3]:
                lines.append(f"- **{ruling.case_number}**: {ruling.summary[:200]}")

        return "\n\n".join(lines)

    async def valuate_item(self, item: ProcessedLineItem, job: BatchJob | None = None, language: str | None = None) -> ProcessedLineItem:
        """Process valuation natively for a classified item."""
        lang = language or (job.language if job else "en")
        sup = job.supporting_context if job else None

        # VAL-106: Block valuation when invoice value is missing or zero.
        # A zero base_price would silently produce a €0 customs declaration.
        if not item.invoice_value or item.invoice_value <= 0:
            item.status = ItemStatus.ERROR
            item.error_message = "BLOCKED: Invoice base price could not be determined from the document. Please provide the total invoice value manually."
            item.valuation_confidence = ConfidenceLevel.LOW
            logger.error(f"Item {item.line_number}: Missing/zero invoice value — marking as ERROR to prevent 0-value declaration")
            return item

        val_incoterm = item.incoterm
        val_freight_to_eu = None
        val_freight_internal = None
        val_freight_split = False
        val_insurance = None
        val_related = False

        if sup:
            if not val_incoterm and sup.incoterm_mentioned:
                val_incoterm = sup.incoterm_mentioned

            # Parse split freight fields
            if sup.freight_to_eu_border:
                try:
                    val_freight_to_eu = Decimal(re.sub(r'[^\d.]', '', sup.freight_to_eu_border))
                except Exception:
                    logger.warning(f"Could not parse freight_to_eu_border: {sup.freight_to_eu_border}")
            if sup.freight_internal_eu:
                try:
                    val_freight_internal = Decimal(re.sub(r'[^\d.]', '', sup.freight_internal_eu))
                except Exception:
                    logger.warning(f"Could not parse freight_internal_eu: {sup.freight_internal_eu}")
            val_freight_split = sup.freight_split_detected

            # Fallback: if no split detected but a total freight was extracted,
            # treat the entire amount as freight to EU border (conservative approach
            # that may overstate customs value but avoids undervaluation risk)
            if val_freight_to_eu is None and not val_freight_split and sup.freight_total:
                try:
                    val_freight_to_eu = Decimal(re.sub(r'[^\d.]', '', sup.freight_total))
                    logger.info("No freight split detected — using total freight as freight_to_eu_border")
                except Exception:
                    logger.warning(f"Could not parse freight_total: {sup.freight_total}")

            if sup.insurance_cost:
                try:
                    val_insurance = Decimal(re.sub(r'[^\d.]', '', sup.insurance_cost))
                except Exception:
                    logger.warning(f"Could not parse insurance cost: {sup.insurance_cost}")
            if sup.buyer_seller_related is True:
                val_related = True
            if sup.royalties_or_license_fees:
                item.clarification_needed = (item.clarification_needed or "") + f"; Royalties/license fees detected in supporting docs: {sup.royalties_or_license_fees} — verify if condition of sale"
            if sup.assists_or_tooling:
                item.clarification_needed = (item.clarification_needed or "") + f"; Assists/tooling detected: {sup.assists_or_tooling} — value must be added to customs value"

        val_input = ValuationInput(
            base_price=Decimal(str(item.invoice_value or 0)),
            currency=item.currency or "EUR",
            invoice_date=job.invoice_date if job and job.invoice_date else date.today(),
            incoterm=val_incoterm,
            freight_to_eu_border=val_freight_to_eu,
            freight_internal_eu=val_freight_internal,
            freight_split_detected=val_freight_split,
            insurance_cost=val_insurance,
            buyer_seller_related=val_related,
            quantity=Decimal(str(item.quantity)) if item.quantity is not None else None,
            unit=item.unit
        )

        # Merge transport invoice data if available on the job
        if job and job.transport_data:
            try:
                transport = TransportInvoiceExtraction(**job.transport_data)
                val_input = self.valuation_orchestrator.apply_transport_data(val_input, transport)
                logger.info("Transport data merged into batch valuation input")
            except Exception as e:
                logger.warning(f"Failed to merge transport data in batch: {e}")

        class BatchItemWrapper:
            def __init__(self, i):
                self.taric_code = i.taric_code
                self.country_of_origin = i.origin_country
                self.description = i.description

        val_result = await self.valuation_orchestrator.calculate(
            val_input,
            BatchItemWrapper(item)
        )

        if val_result.valuation_method == "Failed":
            item.status = ItemStatus.ERROR
            item.error_message = t("valuation.failed", lang=lang)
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
            logger.error(f"Item {item.line_number}: All valuation methods (A-F) exhausted — marking as ERROR to prevent 0-duty declaration")
            return item

        item.customs_value = float(val_result.customs_value)
        item.valuation_method_used = val_result.valuation_method
        item.valuation_confidence = ConfidenceLevel.HIGH if val_result.valuation_method not in ("Failed", METHOD_AWAITING_D, METHOD_AWAITING_E) else ConfidenceLevel.LOW
        item.valuation_decision_id = val_result.decision_id
        item.valuation_model_provider = val_result.model_provider
        item.valuation_model_id = val_result.model_id
        item.valuation_prompt_sha = val_result.prompt_sha
        item.valuation_taric_version = val_result.taric_version
        item.valuation_decided_at = val_result.decided_at
        item.valuation_correlation_id = val_result.correlation_id

        # AUDIT-007: Methods D/E require data not available in batch — flag for human input
        if val_result.valuation_method in (METHOD_AWAITING_D, METHOD_AWAITING_E):
            item.status = ItemStatus.REQUIRES_INPUT
            item.error_message = val_result.fallback_reason
            item.customs_value = None
            logger.warning(
                f"Item {item.line_number}: {val_result.valuation_method} — "
                f"Methods A/B/C exhausted, but D/E data not available in batch context. "
                f"Flagged for human review."
            )
            return item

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

        item.duty_breakdown = self._generate_duty_breakdown(val_result, item, language=lang)

        if item.is_reclassification:
            if item.classification_confidence != ConfidenceLevel.LOW and item.origin_confidence != ConfidenceLevel.LOW:
                item.clarification_needed = ""
        else:
            if item.classification_confidence == ConfidenceLevel.LOW or item.origin_confidence == ConfidenceLevel.LOW:
                item.clarification_needed = await generate_clarification_prompt_llm(item)

        return item
