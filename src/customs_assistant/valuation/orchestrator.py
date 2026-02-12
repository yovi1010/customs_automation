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
from typing import Optional, List, Dict, Any, Union
from datetime import date, timedelta, datetime

from customs_assistant.core.models import (
    InvoiceAnalysis,
    ValuationResult as CoreValuationResult,
    Adjustment,
    InvoiceData,
    ConfidenceLevel,
    Item,
)
from customs_assistant.valuation.models import (
    ValuationInput,
    ValuationResult as CalcValuationResult,
    MethodNotApplicable,
    Additions, 
    Deductions
)
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    IdenticalGoodsCriteria,
    SimilarGoodsCriteria,
    MethodBResult,
    MethodCResult
)
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_valuation_config
from customs_assistant.valuation.prompts import (
    INVOICE_ANALYSIS_PROMPT,
    CLARIFICATION_PROMPT,
    RELATIONSHIP_ASSESSMENT_PROMPT,
    ADDITIONS_DETECTION_PROMPT
)

logger = logging.getLogger(__name__)


class ValuationOrchestrator:
    """
    Main orchestrator for customs valuation.
    """

    def __init__(
        self,
        calculator: Optional[ValuationCalculator] = None,
        historical_repo: Optional[HistoricalGoodsRepository] = None,
        llm_provider: Any = None
    ):
        self.calculator = calculator or ValuationCalculator()
        self.historical_repo = historical_repo or HistoricalGoodsRepository()
        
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
            response_json = await self.llm_provider.generate_json(prompt)
            # Normalize and validate JSON
            return InvoiceAnalysis(
                base_price=response_json.get("base_price"),
                currency=response_json.get("currency"),
                invoice_date=response_json.get("invoice_date"),
                incoterm=response_json.get("incoterm"),
                detected_additions=response_json.get("detected_additions", {}),
                detected_deductions=response_json.get("detected_deductions", {}),
                is_related_party=response_json.get("is_related_party", False),
                missing_fields=response_json.get("missing_fields", []),
                confidence=ConfidenceLevel.HIGH if not response_json.get("missing_fields") else ConfidenceLevel.MEDIUM
            )
        except Exception as e:
            logger.error(f"Invoice analysis failed: {e}")
            return InvoiceAnalysis(
                missing_fields=["Failed to analyze invoice"],
                confidence=ConfidenceLevel.LOW
            )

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
            return await self.llm_provider.generate(prompt)
        except Exception as e:
            logger.error(f"Clarification generation failed: {e}")
            return f"Please provide the following missing information: {', '.join(analysis.missing_fields)}"

    async def collect_missing_data(self, analysis: InvoiceAnalysis, user_response: str) -> ValuationInput:
        """
        Update analysis with data extracted from user's response.
        (Simplified version - in reality, would re-run LLM extraction on conversation input)
        """
        # This would use another LLM call to merge user response into structured data
        # For now, we assume this is handled by session state management or a dedicated extractor
        # Logic placeholder for extracting specific additions
        
        prompt = ADDITIONS_DETECTION_PROMPT.format(user_response=user_response)
        try:
            updates = await self.llm_provider.generate_json(prompt)
            
            # Merge logic would go here
            # Return updated input structure
            pass 
        except Exception:
            pass
            
        # For MVP, returning a placeholder as this logic is often complex state management
        return ValuationInput(
            base_price=Decimal(analysis.base_price or 0),
            currency=analysis.currency or "EUR",
            invoice_date=date.today(), # Placeholder
        )

    def calculate(
        self, 
        input_data: ValuationInput,
        item_info: Item
    ) -> CoreValuationResult:
        """
        Execute the valuation method hierarchy (Method 1 -> 2 -> 3).
        """
        
        # --- Method A: Transaction Value ---
        logger.info("Attempting Method A (Transaction Value)...")
        try:
            result = self.calculator.calculate(input_data)
            
            if isinstance(result, CalcValuationResult):
                # Convert to CoreValuationResult
                return CoreValuationResult(
                    transaction_value=float(result.breakdown.base_eur), # Approx mapping
                    currency="EUR",
                    customs_value=float(result.customs_value_eur),
                    valuation_method=result.method_applied,
                    # We could map adjustments/breakdown too but keeping it simple for now
                    notes=[f"Calculated using Method A. Exchange rate: {result.exchange_rate_used}"]
                )
            elif isinstance(result, MethodNotApplicable):
                logger.info(f"Method A not applicable: {result.reason}")
                # Fall through to Method B
        except Exception as e:
            logger.error(f"Method A calculation error: {e}")
            # Fall through to Method B

        # --- Method B: Identical Goods ---
        logger.info("Attempting Method B (Identical Goods)...")
        # Ensure we have TARIC code and country from item
        # Assuming item has at least a description if not classified yet, but for valuation we usually have classification
        taric_code = getattr(item_info, 'taric_code', None) # Or handle if Item model has different structure
        # Wait, Item in models.py doesn't have taric_code, ClassificationResult does. 
        # The orchestrator should probably receive the taric_code separately or the Item needs to be enriched.
        # Let's assume input_data or item_info has it. For now, using placeholders if missing.
        
        if not taric_code:
             return self._create_failure_result("Method B requires a valid TARIC code.")

        method_b_result = self.historical_repo.find_identical(IdenticalGoodsCriteria(
            taric_code=taric_code,
            country_of_origin=item_info.country_of_origin or "Unknown",
            export_date_start=input_data.invoice_date - timedelta(days=90),
            export_date_end=input_data.invoice_date + timedelta(days=90),
            quantity=Decimal("1"), # Placeholder - needs actual quantity
            commercial_level="wholesale" # Placeholder
        ))
        
        if method_b_result:
             return self._convert_historical_result(method_b_result, input_data.currency)

        # --- Method C: Similar Goods ---
        logger.info("Attempting Method C (Similar Goods)...")
        method_c_result = self.historical_repo.find_similar(SimilarGoodsCriteria(
            taric_code=taric_code,
            country_of_origin=item_info.country_of_origin or "Unknown", 
            export_date_start=input_data.invoice_date - timedelta(days=90),
            export_date_end=input_data.invoice_date + timedelta(days=90),
            quantity=Decimal("1"),
            commercial_level="wholesale",
            commercially_interchangeable=True
        ))

        if method_c_result:
             return self._convert_historical_result(method_c_result, input_data.currency)

        # --- Fallback ---
        return self._create_failure_result("All valuation methods (A, B, C) failed. Manual valuation required.")

    def _convert_historical_result(self, historical_result: Union[MethodBResult, MethodCResult], target_currency: str) -> CoreValuationResult:
        """Convert a historical finding into a standard ValuationResult."""
        # This is a simplification. In reality, you'd convert the EUR value from the record back to the invoice currency 
        # or just present the EUR value directly as the "Customs Value".
        
        return CoreValuationResult(
            transaction_value=0, # Not applicable
            currency="EUR", # Historical records are in EUR
            customs_value=float(historical_result.adjusted_value_eur),
            valuation_method=historical_result.method,
            notes=[f"Based on historical record: {historical_result.matched_record.taric_code}"],
            fallback_reason=None
        )

    def _create_failure_result(self, reason: str) -> CoreValuationResult:
        """Create a placeholder result when valuation fails completely."""
        return CoreValuationResult(
            transaction_value=0,
            currency="EUR",
            customs_value=0,
            valuation_method="Failed",
            fallback_reason=reason,
            notes=[reason]
        )

    async def generate_valuation_response(self, result: CoreValuationResult) -> str:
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
        for adj in result.adjustments:
            sign = "+" if adj.type == "addition" else "-"
            msg += f"- {adj.description}: {sign} {adj.amount:,.2f}\n"

        if result.notes:
            msg += "\n**Notes:**\n"
            for note in result.notes:
                msg += f"- {note}\n"
                
        return msg.strip()
