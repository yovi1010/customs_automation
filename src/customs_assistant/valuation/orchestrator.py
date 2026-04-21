"""
Orchestrates the customs valuation process, handling:
1. Invoice analysis (LLM) to extract data and find missing fields.
2. Conversational data collection for missing fields.
3. Method hierarchy execution (Method A -> B -> C).
4. Fallback logic when primary methods fail.
"""

import logging
import json
from decimal import Decimal
from datetime import date, timedelta, datetime
from typing import Optional, List, Dict, Any, Union

from customs_assistant.core.models import (
    InvoiceAnalysis,
    ValuationResult,
    ConfidenceLevel,
    Item,
)
from customs_assistant.valuation.models import (
    ValuationInput,
    MethodNotApplicable,
    Additions,
    Deductions
)
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    IdenticalGoodsCriteria,
    SimilarGoodsCriteria,
    MethodBResult,
    MethodCResult
)
from customs_assistant.core.duty_service import TaricDutyService
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_valuation_config
from customs_assistant.valuation.prompts import (
    INVOICE_ANALYSIS_PROMPT,
    CLARIFICATION_PROMPT,
    RELATIONSHIP_ASSESSMENT_PROMPT,
    MISSING_DATA_EXTRACTION_PROMPT
)
from customs_assistant.valuation.models import TransportInvoiceExtraction

logger = logging.getLogger(__name__)


class ValuationOrchestrator:
    """
    Main orchestrator for customs valuation.
    """

    def __init__(
        self,
        calculator: Optional[ValuationCalculator] = None,
        historical_repo: Optional[HistoricalGoodsRepository] = None,
        duty_service: Optional[TaricDutyService] = None,
        llm_provider: Any = None
    ):
        self.calculator = calculator or ValuationCalculator()
        self.historical_repo = historical_repo or HistoricalGoodsRepository()
        self.duty_service = duty_service or TaricDutyService()
        self.incoterm_preprocessor = IncotermPreprocessor()
        
        # Initialize LLM provider lazily if not provided
        self._llm_provider = llm_provider
        self._config = get_valuation_config()

    @property
    def llm_provider(self):
        if not self._llm_provider:
            self._llm_provider = get_llm_provider(self._config)
        return self._llm_provider

    async def analyze_invoice(self, invoice_text: str) -> InvoiceAnalysis:
        """
        Analyze invoice text using LLM to extract structured data and Identify missing fields.
        """
        prompt = INVOICE_ANALYSIS_PROMPT.format(invoice_text=invoice_text[:15000]) # Truncate if too long
        
        try:
            response_json = await self.llm_provider.generate_json(prompt, temperature=0.0)
            # Normalize and validate JSON
            missing_fields = response_json.get("missing_fields", [])
            is_related = response_json.get("is_related_party", False)

            if is_related and "Relationship Justification" not in str(missing_fields):
                missing_fields.append("Relationship Justification (e.g. transfer pricing study, arm's length evidence)")

            return InvoiceAnalysis(
                base_price=response_json.get("base_price"),
                currency=response_json.get("currency"),
                invoice_date=response_json.get("invoice_date"),
                incoterm=response_json.get("incoterm"),
                detected_additions=response_json.get("detected_additions", {}),
                detected_deductions=response_json.get("detected_deductions", {}),
                is_related_party=is_related,
                quantity=response_json.get("quantity"),
                unit=response_json.get("unit"),
                missing_fields=missing_fields,
                confidence=ConfidenceLevel.HIGH if not missing_fields else ConfidenceLevel.MEDIUM
            )
        except Exception as e:
            logger.error(f"Invoice analysis failed: {e}")
            return InvoiceAnalysis(
                missing_fields=["Failed to analyze invoice"],
                confidence=ConfidenceLevel.LOW
            )

    async def assess_relationship_justification(self, user_justification: str) -> Dict[str, Any]:
        """
        Assess if the relationship is justified using LLM.
        """
        prompt = RELATIONSHIP_ASSESSMENT_PROMPT.format(user_response=user_justification)
        try:
            return await self.llm_provider.generate_json(prompt)
        except Exception as e:
            logger.error(f"Relationship assessment failed: {e}")
            return {
                "is_related": True,
                "influence_on_price": True,
                "method_1_applicable": False,
                "reasoning": "Assessment failed due to error."
            }

    async def generate_clarification_question(self, analysis: InvoiceAnalysis, context_summary: str = "") -> str:
        """
        Generate a conversational question to ask the user for missing information.
        """
        if not analysis.missing_fields:
            return ""
            
        prompt = CLARIFICATION_PROMPT.format(
            missing_fields=", ".join(analysis.missing_fields),
            context_summary=context_summary
        )
        
        try:
            return await self.llm_provider.generate(prompt, temperature=0.0)
        except Exception as e:
            logger.error(f"Clarification generation failed: {e}")
            return f"Please provide the following missing information: {', '.join(analysis.missing_fields)}"

    async def collect_missing_data(self, analysis: InvoiceAnalysis, user_response: str) -> ValuationInput:
        """
        Update analysis with data extracted from user's response.
        """
        prompt = MISSING_DATA_EXTRACTION_PROMPT.format(user_response=user_response)
        
        try:
            updates = await self.llm_provider.generate_json(prompt, temperature=0.0)
            
            # Prepare update dictionary
            update_data = {}
            for field in [
                "base_price", "currency", "invoice_date", "incoterm", "quantity",
                "unit", "is_related_party", "manual_customs_value", "manual_method_details"
            ]:
                if updates.get(field) is not None:
                    update_data[field] = updates[field]
            
            # Merge nested dictionaries (additions/deductions)
            if updates.get("detected_additions"):
                current_additions = analysis.detected_additions.copy()
                current_additions.update({k: v for k, v in updates["detected_additions"].items() if v is not None})
                update_data["detected_additions"] = current_additions

            if updates.get("detected_deductions"):
                current_deductions = analysis.detected_deductions.copy()
                current_deductions.update({k: v for k, v in updates["detected_deductions"].items() if v is not None})
                update_data["detected_deductions"] = current_deductions

            # Update analysis object (handle Pydantic v1/v2 compatibility)
            if hasattr(analysis, "model_copy"):
                updated_analysis = analysis.model_copy(update=update_data)
            else:
                updated_analysis = analysis.copy(update=update_data)

            # Convert to ValuationInput
            val_input = self._create_valuation_input(updated_analysis)

            # --- Related Party Assessment Logic ---
            if updated_analysis.is_related_party:
                logger.info("Assessing related party justification...")
                assessment = await self.assess_relationship_justification(user_response)

                is_related = assessment.get("is_related", True)
                method_1_applicable = assessment.get("method_1_applicable", False)
                reasoning = assessment.get("reasoning", "")

                val_input.buyer_seller_related = is_related

                # If relationship is confirmed, check justification
                if is_related:
                    val_input.relationship_justified = method_1_applicable
                    if not method_1_applicable:
                        val_input.warnings.append(f"Relationship assessment: {reasoning}")
                else:
                    # If assessment concludes they are not related (despite initial flag), justified is effectively true
                    val_input.relationship_justified = True
                    val_input.warnings.append(f"Relationship assessment: Determined not related ({reasoning})")

            if val_input.base_price <= 0:
                raise ValueError("BLOCKED: Invoice base price could not be determined from the document. Please provide the total invoice value manually.")

            return val_input

        except Exception as e:
            logger.error(f"Error collecting missing data: {e}")
            if "BLOCKED" in str(e):
                raise
            raise ValueError(f"Failed to process missing data: {str(e)}")

    def apply_transport_data(
        self,
        val_input: ValuationInput,
        transport: TransportInvoiceExtraction,
    ) -> ValuationInput:
        """
        Merge a TransportInvoiceExtraction into a ValuationInput.

        Rules (UCC Article 71/72):
        - freight_to_eu_border  → additions.transport_to_border (includable)
        - freight_internal_eu   → deductions.transport_internal_eu (deductible)

        Only overwrites freight fields if they are not already set on val_input,
        so that manually-provided values always take precedence.
        """
        if transport.freight_to_eu_border is not None and val_input.freight_to_eu_border is None:
            val_input.freight_to_eu_border = transport.freight_to_eu_border
        if transport.freight_internal_eu is not None and val_input.freight_internal_eu is None:
            val_input.freight_internal_eu = transport.freight_internal_eu
        if transport.freight_split_detected:
            val_input.freight_split_detected = True

        # If no split was detected but a total is present and no border freight set,
        # use the total conservatively (avoids undervaluation).
        if (
            not transport.freight_split_detected
            and transport.total_amount is not None
            and transport.total_amount > 0
            and val_input.freight_to_eu_border is None
        ):
            val_input.freight_to_eu_border = transport.total_amount
            val_input.warnings.append(
                "No freight split detected — full freight total applied to customs value. "
                "Manual review recommended if partial intra-EU leg exists."
            )

        return val_input

    async def calculate_from_reconciliation(
        self,
        reconciliation_result: "ReconciliationResult",  # noqa: F821
        analysis: InvoiceAnalysis,
        item_info: "Item",
    ) -> ValuationResult:
        """
        Full pipeline entry point when documents have been processed via
        process_shipment_documents().

        Merges transport invoice data (if present in ReconciliationResult)
        into the ValuationInput before running the valuation method hierarchy.

        Args:
            reconciliation_result: Output of process_shipment_documents()
            analysis:              InvoiceAnalysis from analyze_invoice()
            item_info:             Item with TARIC code and country of origin
        """
        val_input = self._create_valuation_input(analysis)

        if reconciliation_result.transport_data:
            try:
                transport = TransportInvoiceExtraction(**reconciliation_result.transport_data)
                val_input = self.apply_transport_data(val_input, transport)
                logger.info(
                    "Transport data merged: freight_to_eu_border=%s, "
                    "freight_internal_eu=%s, split_detected=%s",
                    transport.freight_to_eu_border,
                    transport.freight_internal_eu,
                    transport.freight_split_detected,
                )
            except Exception as e:
                logger.warning("Failed to merge transport data: %s — proceeding without it.", e)
                val_input.warnings.append(
                    f"Transport invoice data could not be applied: {e}"
                )

        return await self.calculate(val_input, item_info)

    def _create_valuation_input(self, analysis: InvoiceAnalysis) -> ValuationInput:
        """Construct ValuationInput from InvoiceAnalysis."""
        # Convert date string to date object
        inv_date = date.today()
        if analysis.invoice_date:
            try:
                if isinstance(analysis.invoice_date, str):
                    # Handle typical formats
                    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
                        try:
                            inv_date = datetime.strptime(analysis.invoice_date, fmt).date()
                            break
                        except ValueError:
                            continue
                elif isinstance(analysis.invoice_date, date):
                    inv_date = analysis.invoice_date
            except Exception as e:
                logger.warning(f"Failed to parse invoice date {analysis.invoice_date}: {e}")

        # Map additions
        # We start with empty Additions and populate based on detected dict
        additions = Additions()
        if analysis.detected_additions:
            for key, val in analysis.detected_additions.items():
                # Simple mapping: normalized key to attribute
                norm_key = key.lower().replace(" ", "_").replace("-", "_")
                if hasattr(additions, norm_key):
                    setattr(additions, norm_key, Decimal(str(val)))
        
        # Map deductions
        deductions = Deductions()
        if analysis.detected_deductions:
             for key, val in analysis.detected_deductions.items():
                norm_key = key.lower().replace(" ", "_").replace("-", "_")
                if hasattr(deductions, norm_key):
                    setattr(deductions, norm_key, Decimal(str(val)))
        
        # VAL-106: Block calculation when base price is missing, zero, or negative.
        # A zero/missing price silently produces a €0 customs declaration —
        # a compliance risk exposing importers to post-clearance recovery.
        raw_price = analysis.base_price
        if raw_price is None or float(raw_price) <= 0:
            raise ValueError(
                "BLOCKED: Invoice base price could not be determined from the document. "
                "Please provide the total invoice value manually."
            )

        return ValuationInput(
            base_price=Decimal(str(raw_price)),
            currency=analysis.currency or "EUR",
            invoice_date=inv_date,
            incoterm=analysis.incoterm,
            quantity=Decimal(str(analysis.quantity)) if analysis.quantity else None,
            unit=analysis.unit,
            additions=additions,
            deductions=deductions,
            buyer_seller_related=analysis.is_related_party or False,
            manual_customs_value=Decimal(str(analysis.manual_customs_value)) if analysis.manual_customs_value else None,
            manual_method_details=analysis.manual_method_details
        )

    async def calculate(
        self,
        input_data: Union[ValuationInput, InvoiceAnalysis],
        item_info: Item
    ) -> ValuationResult:
        """
        Execute the valuation method hierarchy (Method A -> B -> C).
        """
        # Convert InvoiceAnalysis to ValuationInput if needed
        if isinstance(input_data, InvoiceAnalysis):
            try:
                val_input = self._create_valuation_input(input_data)
            except ValueError as e:
                # VAL-106: base price missing/zero — cannot proceed.
                return self._create_failure_result(str(e))
        else:
            val_input = input_data

        # VAL-106: Guard against zero/negative base_price passed directly
        # (e.g. from batch flow or conversation handler)
        if val_input.base_price is not None and val_input.base_price <= 0:
            return self._create_failure_result(
                "BLOCKED: Invoice base price could not be determined from the document. "
                "Please provide the total invoice value manually."
            )
            
        # Enrich with Incoterm Preprocessor (adds freight/insurance based on Incoterm)
        val_input = self.incoterm_preprocessor.enrich(val_input)

        # VAL-106: Track whether the base price required human input
        price_manually_provided = val_input.requires_human_review

        # --- Method A: Transaction Value ---
        logger.info("Attempting Method A (Transaction Value)...")
        core_result = None

        try:
            result = await self.calculator.calculate(val_input)
            
            if isinstance(result, ValuationResult):
                core_result = result
                # Ensure notes are populated with extra info if needed
                if not core_result.notes:
                    core_result.notes = []
                
                # Add preprocessor warnings to notes
                for warning in val_input.warnings:
                    core_result.notes.append(f"WARNING: {warning}")
            elif isinstance(result, MethodNotApplicable):
                logger.info(f"Method A not applicable: {result.reason}")
                # Fall through to Method B
        except Exception as e:
            logger.error(f"Method A calculation error: {e}")
            # Fall through to Method B

        # --- Method B: Identical Goods ---
        if not core_result:
            logger.info("Attempting Method B (Identical Goods)...")
            # Ensure we have TARIC code and country from item
            taric_code = getattr(item_info, 'taric_code', None)
            
            if not taric_code:
                 logger.warning("Method B skipped: missing TARIC code.")
            else:
                # Use valid quantity if available, default to 1 if missing (failed extraction)
                qty = val_input.quantity or Decimal("1")

                method_b_result = await self.historical_repo.find_identical(IdenticalGoodsCriteria(
                    taric_code=taric_code,
                    country_of_origin=item_info.country_of_origin or "Unknown",
                    export_date_start=val_input.invoice_date - timedelta(days=90),
                    export_date_end=val_input.invoice_date + timedelta(days=90),
                    quantity=qty,
                    unit=val_input.unit,
                    commercial_level="wholesale" # Placeholder
                ))

                if method_b_result:
                     core_result = self._convert_historical_result(method_b_result, val_input.currency, val_input.invoice_date)

        # --- Method C: Similar Goods ---
        if not core_result:
            logger.info("Attempting Method C (Similar Goods)...")
            taric_code = getattr(item_info, 'taric_code', None)

            if taric_code:
                 qty = val_input.quantity or Decimal("1")
                 method_c_result = await self.historical_repo.find_similar(SimilarGoodsCriteria(
                    taric_code=taric_code,
                    country_of_origin=item_info.country_of_origin or "Unknown",
                    export_date_start=val_input.invoice_date - timedelta(days=90),
                    export_date_end=val_input.invoice_date + timedelta(days=90),
                    quantity=qty,
                    unit=val_input.unit,
                    commercial_level="wholesale" # Placeholder
                ))

                 if method_c_result:
                    core_result = self._convert_historical_result(method_c_result, val_input.currency, val_input.invoice_date)
        
        # --- Method D: Deductive Value (UCC Article 74(2)(a)) ---
        if not core_result:
            logger.info("Attempting Method D (Deductive Value)...")
            # Method D derives customs value from the unit price at which
            # imported goods (or identical/similar goods) are sold in the EU
            # in the greatest aggregate quantity, minus deductions for
            # commissions, transport within the EU, import duties, and profit.
            # TODO: Implement resale-price database lookup and deduction logic.
            logger.warning("Method D not yet implemented — skipping.")

        # --- Method E: Computed Value (UCC Article 74(2)(b)) ---
        if not core_result:
            logger.info("Attempting Method E (Computed Value)...")
            # Method E builds up the customs value from:
            #   (a) cost of materials and fabrication in the country of export
            #   (b) profit and general expenses equal to those of the exporting country
            #   (c) cost of transport/insurance to the EU border
            # Requires cooperation from the exporter; rarely used in practice.
            # TODO: Implement computed value data collection and calculation.
            logger.warning("Method E not yet implemented — skipping.")

        # --- Method F: Fall-back / Reasonable Means (UCC Article 74(3)) ---
        if not core_result:
            logger.info("Attempting Method F (Fall-back / Reasonable Means)...")

            # Priority 1: Manual Override
            if val_input.manual_customs_value is not None:
                logger.info("Using manual customs value override.")
                core_result = ValuationResult(
                    transaction_value=val_input.base_price,
                    currency=val_input.currency,
                    customs_value=val_input.manual_customs_value,
                    valuation_method="Method F - Manual Override",
                    notes=[f"Manual override applied: {val_input.manual_method_details or 'No details provided'}"]
                )

            # Priority 2: Flexible Method B (Identical Goods)
            if not core_result:
                taric_code = getattr(item_info, 'taric_code', None)
                if taric_code:
                    logger.info("Attempting Flexible Method B (Identical Goods)...")
                    qty = val_input.quantity or Decimal("1")
                    method_f_b_result = await self.historical_repo.find_identical(IdenticalGoodsCriteria(
                        taric_code=taric_code,
                        export_date_start=val_input.invoice_date - timedelta(days=180),
                        export_date_end=val_input.invoice_date + timedelta(days=180),
                        quantity=qty,
                        unit=val_input.unit,
                        country_of_origin=None # Flexible: any country
                    ))
                    if method_f_b_result:
                        core_result = self._convert_historical_result(method_f_b_result, val_input.currency, val_input.invoice_date)
                        core_result.valuation_method = "Method F - Flexible Identical Goods"
                        core_result.notes.append("Flexible application: Extended date range and any country of origin.")
                        self._append_origin_mismatch_warning(
                            core_result, method_f_b_result.matched_record, item_info
                        )

            # Priority 3: Flexible Method C (Similar Goods)
            if not core_result:
                taric_code = getattr(item_info, 'taric_code', None)
                if taric_code:
                    logger.info("Attempting Flexible Method C (Similar Goods)...")
                    qty = val_input.quantity or Decimal("1")
                    method_f_c_result = await self.historical_repo.find_similar(SimilarGoodsCriteria(
                        taric_code=taric_code,
                        export_date_start=val_input.invoice_date - timedelta(days=180),
                        export_date_end=val_input.invoice_date + timedelta(days=180),
                        quantity=qty,
                        unit=val_input.unit,
                        country_of_origin=None # Flexible: any country
                    ))
                    if method_f_c_result:
                        core_result = self._convert_historical_result(method_f_c_result, val_input.currency, val_input.invoice_date)
                        core_result.valuation_method = "Method F - Flexible Similar Goods"
                        core_result.notes.append("Flexible application: Extended date range and any country of origin.")
                        self._append_origin_mismatch_warning(
                            core_result, method_f_c_result.matched_record, item_info
                        )

        # --- Fallback ---
        if not core_result:
            core_result = self._create_failure_result(
                "All valuation methods (A through F) exhausted. "
                "Methods D (Deductive), E (Computed), and F (Fall-back) are not yet automated. "
                "Manual valuation is required per UCC Articles 74(2)-(3)."
            )

        # VAL-106: If the base price was manually provided after extraction failure,
        # flag the result for audit review.
        if price_manually_provided:
            core_result.notes.append(
                "WARNING: Base price was manually provided after automated extraction failed. "
                "Confidence level is LOW. Human validation required before declaration."
            )

        # Enrich with duty calculation
        return await self._enrich_with_duty(core_result, item_info)

    async def _enrich_with_duty(self, result: ValuationResult, item_info: Item) -> ValuationResult:
        """Enrich the valuation result with duty calculation."""
        if result.valuation_method == "Failed":
            return result

        taric_code = getattr(item_info, 'taric_code', None) or "0000000000"
        origin_country = getattr(item_info, 'country_of_origin', None)

        if not origin_country:
            result.duty_rate = None
            result.duty_amount = None
            result.total_landed_cost = None
            result.notes.append(
                "BLOCKED: Country of origin is required for duty calculation. "
                "Cannot produce a compliant calculation without it."
            )
            return result

        try:
            duty_rate_float = await self.duty_service.get_duty_rate(taric_code, origin_country)

            if duty_rate_float == -1.0:
                # Specific / compound duty detected — cannot auto-calculate, flag for manual review
                result.duty_rate = Decimal("-1")
                result.duty_amount = Decimal("0")
                result.total_landed_cost = result.customs_value
                result.notes.append(
                    f"WARNING: Non-percentage (specific) duty detected for TARIC {taric_code}, "
                    f"Origin {origin_country}. Manual duty calculation required."
                )
            elif duty_rate_float is not None:
                result.duty_rate = Decimal(str(duty_rate_float))
                result.duty_amount = result.customs_value * (result.duty_rate / Decimal("100"))
                result.total_landed_cost = result.customs_value + result.duty_amount
                result.notes.append(f"Duty Rate: {result.duty_rate}% (TARIC {taric_code}, Origin {origin_country})")
            else:
                result.duty_rate = None
                result.duty_amount = None
                result.total_landed_cost = None
                result.notes.append(
                    "BLOCKED: TARIC duty lookup returned no result. This may indicate a network "
                    "error, a non-declarable code, or a specific/compound duty that requires "
                    "manual determination. Cannot produce a compliant landed cost without a "
                    "confirmed duty rate."
                )

        except Exception as e:
            logger.warning(f"Failed to calculate duty: {e}")
            result.duty_rate = None
            result.duty_amount = None
            result.total_landed_cost = None
            result.notes.append(
                f"BLOCKED: Duty calculation failed due to an error ({e}). "
                "Cannot produce a compliant landed cost without a confirmed duty rate."
            )

        return result

    def _convert_historical_result(
        self, 
        historical_result: Union[MethodBResult, MethodCResult], 
        target_currency: str = "EUR",
        invoice_date: date = None
    ) -> ValuationResult:
        """Convert a historical finding into a valuation result, handling currency conversion."""
        
        # Historical value is in EUR
        value_eur = historical_result.adjusted_value_eur
        
        # Convert to target currency if needed
        final_value = value_eur
        if target_currency != "EUR" and invoice_date:
            try:
                final_value = self.calculator.currency_service.convert(
                    value_eur, "EUR", target_currency, invoice_date
                )
            except Exception as e:
                logger.warning(f"Failed to convert historical value to {target_currency}: {e}")
                # Fallback to EUR if conversion fails
                target_currency = "EUR"
        
        notes = [
            f"Based on historical record: {historical_result.matched_record.taric_code}",
            f"Record quantity: {historical_result.matched_record.quantity}, "
            f"Record value: {historical_result.matched_record.customs_value_eur} EUR",
        ]
        if historical_result.quantity_mismatch_warning:
            notes.append(historical_result.quantity_mismatch_warning)

        return ValuationResult(
            transaction_value=Decimal("0"), # Not applicable
            currency=target_currency,
            customs_value=final_value,
            valuation_method=historical_result.method,
            notes=notes,
            fallback_reason=None
        )

    def _append_origin_mismatch_warning(
        self,
        result: ValuationResult,
        matched_record: HistoricalGoodRecord,
        item_info: Item,
    ) -> None:
        """Append a warning if Method F matched a record from a different country of origin."""
        item_origin = getattr(item_info, 'country_of_origin', None)
        record_origin = matched_record.country_of_origin
        if item_origin and record_origin and item_origin != record_origin:
            result.notes.append(
                "Warning: Method F applied using historical goods from a different "
                "country of origin. This carries high audit risk. Human validation required."
            )

    def _create_failure_result(self, reason: str) -> ValuationResult:
        """Create a placeholder result when valuation fails completely."""
        return ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=Decimal("0"),
            valuation_method="Failed",
            fallback_reason=reason,
            notes=[reason]
        )

    async def generate_valuation_response(self, result: ValuationResult) -> str:
        """
        Generate a human-readable summary of the valuation result.
        """
        # Logic to format the result into a nice string message
        if result.valuation_method == "Failed":
             return f"⚠️ **Valuation Failed**\n\n{result.fallback_reason}\n\nPlease proceed with manual valuation."

        msg = f"""
**Customs Value Calculation**
Method: {result.valuation_method}

**Customs Value: {result.customs_value:,.2f} {result.currency}**

Breakdown:
- Transaction Value: {result.transaction_value:,.2f} {result.currency}
"""

        if result.notes:
            msg += "\n**Notes:**\n"
            for note in result.notes:
                msg += f"- {note}\n"
                
        return msg.strip()
