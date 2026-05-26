"""
Orchestrates the customs valuation process, handling:
1. Invoice analysis (LLM) to extract data and find missing fields.
2. Conversational data collection for missing fields.
3. Method hierarchy execution (Method A -> B -> C).
4. Fallback logic when primary methods fail.
"""

import hashlib
import logging
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from customs_assistant.core.config import get_config, get_valuation_config
from customs_assistant.core.duty_expression import display_duty_expression
from customs_assistant.core.duty_service import (
    TARIC_WEB_URL_TEMPLATE,
    DutyResult,
    TaricDutyService,
)
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.models import (
    ConfidenceLevel,
    DutyExpressionParsingReport,
    DutyRateSourceReport,
    ExchangeRateSourceReport,
    InvoiceAnalysis,
    Item,
    LandedCostConfidence,
    QuotaAssumptionReport,
    RateChoiceReport,
    TaxExclusionReport,
    ValuationBreakdown,
    ValuationResult,
    ValuationStep,
)
from customs_assistant.valuation.apportionment import (
    ApportionmentLine,
    apportion_auto,
)
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.cascade_review import attach_valuation_cascade_review
from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    IdenticalGoodsCriteria,
    MethodBResult,
    MethodCResult,
    SimilarGoodsCriteria,
)
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.valuation.method_d import select_greatest_aggregate_quantity
from customs_assistant.valuation.models import (
    Additions,
    ComputedValueInput,
    Deductions,
    DeductiveValueInput,
    MethodNotApplicable,
    TransferPricingRequiredError,
    TransportInvoiceExtraction,
    ValuationInput,
)
from customs_assistant.valuation.prompts import (
    CLARIFICATION_PROMPT,
    INVOICE_ANALYSIS_PROMPT,
    METHOD_D_EXTRACTION_PROMPT,
    METHOD_E_EXTRACTION_PROMPT,
    MISSING_DATA_EXTRACTION_PROMPT,
    RELATIONSHIP_ASSESSMENT_PROMPT,
    TRANSFER_PRICING_USER_PROMPT,
)
from customs_assistant.valuation.unit_normalizer import normalize_unit

logger = logging.getLogger(__name__)

# Sentinel valuation_method values indicating the orchestrator needs
# interactive data collection for Methods D or E.
METHOD_AWAITING_D = "Awaiting Method D Data"
METHOD_AWAITING_E = "Awaiting Method E Data"
_DUTY_VALUATION_INPUT: ContextVar[ValuationInput | None] = ContextVar(
    "duty_valuation_input",
    default=None,
)
_MONEY = Decimal("0.01")
_MISSING_METHOD_B_C_ORIGIN = (
    "REQUIRES_MORE_INFO: country_of_origin is required before Methods B/C can "
    "search same-country identical or similar goods under UCC Article 74(2)."
)


def _lineage_text(value: object) -> str | None:
    """Return a text value only when it is a concrete item fact."""
    if isinstance(value, str):
        return value
    return None


def _item_text(item_info: object, attr_name: str) -> str | None:
    """Return a stripped item attribute only when it is concrete text."""
    value = getattr(item_info, attr_name, None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _normalize_country_of_origin(value: object) -> str | None:
    """Return a normalized country of origin or None for missing placeholders."""

    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized or normalized.lower() in {"unknown", "none", "null", "n/a", "na"}:
        return None
    return normalized.upper() if len(normalized) == 2 else normalized


def _money(value: Decimal) -> Decimal:
    """Round a Decimal amount to cents for audit-facing money values."""

    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def _item_bool(item_info: object, attr_name: str) -> bool:
    """Return a bool item attribute without treating mocks as truthy."""
    value = getattr(item_info, attr_name, None)
    return value if isinstance(value, bool) else False


def _lower_confidence(
    current: ConfidenceLevel | None,
    candidate: ConfidenceLevel,
) -> ConfidenceLevel:
    """Return the lower-confidence value from two confidence levels."""
    if current is None:
        return candidate
    current_level = ConfidenceLevel(current)
    rank = {
        ConfidenceLevel.LOW: 0,
        ConfidenceLevel.MEDIUM: 1,
        ConfidenceLevel.HIGH: 2,
    }
    return current_level if rank[current_level] <= rank[candidate] else candidate


def _ecb_customs_reference_date(invoice_date: date) -> date:
    """Return the ECB customs reference date for an invoice date."""
    first_day_of_current_month = invoice_date.replace(day=1)
    current_day = first_day_of_current_month - timedelta(days=1)
    wednesdays: list[date] = []

    while current_day.month == (first_day_of_current_month - timedelta(days=1)).month:
        if current_day.weekday() == 2:
            wednesdays.append(current_day)
        current_day -= timedelta(days=1)

    if len(wednesdays) >= 2:
        return wednesdays[1]
    if wednesdays:
        return wednesdays[0]
    raise ValueError("No Wednesday found in previous month for ECB customs reference date.")


class ValuationOrchestrator:
    """
    Main orchestrator for customs valuation.
    """

    def __init__(
        self,
        calculator: ValuationCalculator | None = None,
        historical_repo: HistoricalGoodsRepository | None = None,
        duty_service: TaricDutyService | None = None,
        llm_provider: Any = None,
    ):
        self.calculator = calculator or ValuationCalculator()
        self.historical_repo = historical_repo or HistoricalGoodsRepository()
        self.duty_service = duty_service or TaricDutyService()
        self.incoterm_preprocessor = IncotermPreprocessor()

        # Initialize LLM provider lazily if not provided
        self._llm_provider = llm_provider
        self._config = get_valuation_config()
        self._app_config = get_config()
        self._model_provider = self._config.provider.value
        self._model_id = self._config.model
        self._taric_version = self._app_config.taric_version
        self._prompt_sha = hashlib.sha256(INVOICE_ANALYSIS_PROMPT.encode("utf-8")).hexdigest()[:12]

    @property
    def llm_provider(self):
        if not self._llm_provider:
            self._llm_provider = get_llm_provider(self._config)
        return self._llm_provider

    async def analyze_invoice(self, invoice_text: str) -> InvoiceAnalysis:
        """
        Analyze invoice text using LLM to extract structured data and Identify missing fields.
        """
        prompt = INVOICE_ANALYSIS_PROMPT.format(invoice_text=invoice_text[:15000])  # Truncate if too long

        try:
            response_json = await self.llm_provider.generate_json(prompt, temperature=0.0)
            # Normalize and validate JSON
            missing_fields = response_json.get("missing_fields", [])
            is_related = response_json.get("is_related_party", False)

            if is_related and "Relationship Justification" not in str(missing_fields):
                missing_fields.append("Relationship Justification (e.g. transfer pricing study, arm's length evidence)")

            # VAL-306: Validate invoice_date extraction (None or unparseable → missing)
            invoice_date_raw = response_json.get("invoice_date")
            if not invoice_date_raw:
                if "Invoice Date" not in missing_fields:
                    missing_fields.append("Invoice Date")
                invoice_date_raw = None
            else:
                _parsed = self._try_parse_date(str(invoice_date_raw))
                if not _parsed:
                    if "Invoice Date" not in missing_fields:
                        missing_fields.append("Invoice Date")
                    invoice_date_raw = None

            return InvoiceAnalysis(
                base_price=response_json.get("base_price"),
                currency=response_json.get("currency"),
                invoice_date=invoice_date_raw,
                incoterm=response_json.get("incoterm"),
                incoterm_named_place=response_json.get("incoterm_named_place"),
                detected_additions=response_json.get("detected_additions", {}),
                detected_deductions=response_json.get("detected_deductions", {}),
                is_related_party=is_related,
                quantity=response_json.get("quantity"),
                unit=response_json.get("unit"),
                commercial_level=response_json.get("commercial_level"),
                missing_fields=missing_fields,
                confidence=ConfidenceLevel.HIGH if not missing_fields else ConfidenceLevel.MEDIUM,
            )
        except Exception as e:
            logger.error(f"Invoice analysis failed: {e}")
            return InvoiceAnalysis(missing_fields=["Failed to analyze invoice"], confidence=ConfidenceLevel.LOW)

    @staticmethod
    def _try_parse_date(date_str: str) -> date | None:
        """Attempt to parse a date string in common formats."""
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                return datetime.strptime(date_str, fmt).date()
            except ValueError:
                continue
        return None

    async def assess_relationship_justification(self, user_justification: str) -> dict[str, Any]:
        """
        Assess whether a related-party relationship EXISTS using LLM.

        Per VAL-302: The LLM only classifies whether a relationship exists (subsidiaries,
        shared directors, etc.). It does NOT judge whether the relationship influenced the
        price — that legal determination rests on the user's Yes/No response regarding a
        transfer pricing study.
        """
        prompt = RELATIONSHIP_ASSESSMENT_PROMPT.format(user_response=user_justification)
        try:
            return await self.llm_provider.generate_json(prompt)
        except Exception as e:
            logger.error(f"Relationship assessment failed: {e}")
            return {
                "is_related": True,
                "confidence": "low",
                "relationship_type": "unknown",
                "reasoning": "Assessment failed due to error. Assuming related as a precaution.",
            }

    async def generate_clarification_question(self, analysis: InvoiceAnalysis, context_summary: str = "") -> str:
        """
        Generate a conversational question to ask the user for missing information.
        """
        if not analysis.missing_fields:
            return ""

        prompt = CLARIFICATION_PROMPT.format(
            missing_fields=", ".join(analysis.missing_fields), context_summary=context_summary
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
                "base_price",
                "currency",
                "invoice_date",
                "incoterm",
                "quantity",
                "unit",
                "is_related_party",
                "manual_customs_value",
                "manual_method_details",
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

            # VAL-306: Flag user-supplied invoice date
            if "invoice_date" in update_data:
                _parsed = self._try_parse_date(str(update_data["invoice_date"]))
                if _parsed and _parsed == val_input.invoice_date:
                    val_input.invoice_date_user_supplied = True
                    val_input.warnings.append(
                        f"Invoice date provided manually ({_parsed}). "
                        "Exchange rate and historical search window based on user input."
                    )

            # --- Related Party Assessment Logic ---
            # VAL-302: The LLM only classifies whether a relationship EXISTS.
            # If one exists, we pause and ask the user for a transfer pricing study.
            # The legal burden is on the user's Yes/No, not on the LLM's assessment.
            if updated_analysis.is_related_party:
                logger.info("Classifying related-party relationship...")
                assessment = await self.assess_relationship_justification(user_response)

                is_related = assessment.get("is_related", True)
                reasoning = assessment.get("reasoning", "")
                relationship_type = assessment.get("relationship_type", "unknown")

                val_input.buyer_seller_related = is_related

                if is_related:
                    val_input.relationship_justified = False
                    val_input.warnings.append(
                        f"Related-party relationship detected ({relationship_type}): {reasoning}. "
                        f"Transfer pricing justification required from user."
                    )
                    raise TransferPricingRequiredError(
                        TRANSFER_PRICING_USER_PROMPT,
                        valuation_input=val_input,
                    )
                else:
                    val_input.relationship_justified = True
                    val_input.warnings.append(f"Relationship classification: Determined not related ({reasoning})")

            if val_input.base_price <= 0:
                raise ValueError(
                    "BLOCKED: Invoice base price could not be determined from the document. Please provide the total invoice value manually."
                )

            return val_input

        except Exception as e:
            logger.error(f"Error collecting missing data: {e}")
            if "BLOCKED" in str(e) or isinstance(e, TransferPricingRequiredError):
                raise
            raise ValueError(f"Failed to process missing data: {e!s}") from e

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
                    "Transport data merged: freight_to_eu_border=%s, freight_internal_eu=%s, split_detected=%s",
                    transport.freight_to_eu_border,
                    transport.freight_internal_eu,
                    transport.freight_split_detected,
                )
            except Exception as e:
                logger.warning("Failed to merge transport data: %s — proceeding without it.", e)
                val_input.warnings.append(f"Transport invoice data could not be applied: {e}")

        return await self.calculate(val_input, item_info)

    def _create_valuation_input(self, analysis: InvoiceAnalysis) -> ValuationInput:
        """Construct ValuationInput from InvoiceAnalysis."""
        # Convert date string to date object
        inv_date: date | None = None
        if analysis.invoice_date:
            parsed = ValuationOrchestrator._try_parse_date(str(analysis.invoice_date))
            if parsed is not None:
                inv_date = parsed

        # VAL-306: If invoice_date is missing or unparseable, block calculation.
        if inv_date is None:
            raise ValueError(
                "BLOCKED: Invoice date could not be determined. "
                "Please provide the invoice date (YYYY-MM-DD). "
                "This is required for exchange rate determination and historical value matching."
            )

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
            incoterm_named_place=analysis.incoterm_named_place,
            quantity=Decimal(str(analysis.quantity)) if analysis.quantity else None,
            unit=analysis.unit,
            additions=additions,
            deductions=deductions,
            buyer_seller_related=analysis.is_related_party or False,
            commercial_level=analysis.commercial_level,
            manual_customs_value=Decimal(str(analysis.manual_customs_value)) if analysis.manual_customs_value else None,
            manual_method_details=analysis.manual_method_details,
        )

    async def calculate(self, input_data: ValuationInput | InvoiceAnalysis, item_info: Item) -> ValuationResult:
        """
        Execute the valuation method hierarchy (Method A -> B -> C).
        """
        # Convert InvoiceAnalysis to ValuationInput if needed
        if isinstance(input_data, InvoiceAnalysis):
            try:
                val_input = self._create_valuation_input(input_data)
            except ValueError as e:
                result = self._create_failure_result(str(e))
                self._attach_landed_cost_confidence(
                    result,
                    item_info,
                    None,
                    duty_lookup_attempted=False,
                )
                self._stamp_result(result, input_data, item_info)
                return result
        else:
            val_input = input_data

        # VAL-106: Guard against zero/negative base_price passed directly
        # (e.g. from batch flow or conversation handler)
        if val_input.base_price is not None and val_input.base_price <= 0:
            result = self._create_failure_result(
                "BLOCKED: Invoice base price could not be determined from the document. "
                "Please provide the total invoice value manually."
            )
            attach_valuation_cascade_review(result, val_input, item_info=item_info)
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            self._stamp_result(result, val_input, item_info)
            return result

        # Enrich with Incoterm Preprocessor (adds freight/insurance based on Incoterm)
        val_input = self.incoterm_preprocessor.enrich(val_input)

        ddp_result = await self._maybe_calculate_ddp_reverse_value(val_input, item_info)
        if ddp_result is not None:
            attach_valuation_cascade_review(ddp_result, val_input, item_info=item_info)
            self._stamp_result(ddp_result, val_input, item_info)
            return ddp_result

        # MVP-202: Multi-line apportionment (UCC IA Art. 138)
        # When >1 line item, apportion freight/insurance/loading/brokerage
        # proportionally instead of applying the full amount to each line.
        apportioned_share: Decimal | None = None
        if val_input.line_items and len(val_input.line_items) > 1:
            apportioned_share, method = self._apportion_costs_for_line(val_input, line_index=0)
            val_input.apportionment_method = method
            if apportioned_share is not None:
                # Redistribute additions to this line's share
                total_additions = (
                    val_input.additions.transport_to_border
                    + val_input.additions.insurance
                    + val_input.additions.loading_charges
                    + val_input.additions.brokerage_fees
                )
                # Replace total costs with this line's proportionate share
                if total_additions > 0:
                    val_input.additions.transport_to_border = (
                        apportioned_share * (val_input.additions.transport_to_border / total_additions)
                        if total_additions > 0 and val_input.additions.transport_to_border > 0
                        else Decimal("0")
                    )
                    val_input.additions.insurance = (
                        apportioned_share * (val_input.additions.insurance / total_additions)
                        if total_additions > 0 and val_input.additions.insurance > 0
                        else Decimal("0")
                    )
                    val_input.additions.loading_charges = (
                        apportioned_share * (val_input.additions.loading_charges / total_additions)
                        if total_additions > 0 and val_input.additions.loading_charges > 0
                        else Decimal("0")
                    )
                    val_input.additions.brokerage_fees = (
                        apportioned_share * (val_input.additions.brokerage_fees / total_additions)
                        if total_additions > 0 and val_input.additions.brokerage_fees > 0
                        else Decimal("0")
                    )
                val_input.warnings.append(
                    f"Apportionment applied: {method} method — costs distributed "
                    f"across {len(val_input.line_items)} line items per UCC IA Art. 138."
                )

        # VAL-301: DDP without eu_duties_taxes deduction → lower confidence
        ddp_deduction_pending = val_input.ddp_deduction_pending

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
        method_b_c_missing_origin = False
        if not core_result:
            logger.info("Attempting Method B (Identical Goods)...")
            # Ensure we have TARIC code and country from item
            taric_code = getattr(item_info, "taric_code", None)
            origin_country = _normalize_country_of_origin(getattr(item_info, "country_of_origin", None))

            if not taric_code:
                logger.warning("Method B skipped: missing TARIC code.")
            elif not origin_country:
                method_b_c_missing_origin = True
                logger.warning("Method B skipped: missing country_of_origin.")
            else:
                # Use valid quantity if available, default to 1 if missing (failed extraction)
                qty = val_input.quantity or Decimal("1")
                method_b_c_days = self._app_config.method_b_c_days
                commercial_level = val_input.commercial_level

                method_b_result = await self.historical_repo.find_identical(
                    IdenticalGoodsCriteria(
                        taric_code=taric_code,
                        country_of_origin=origin_country,
                        export_date_start=val_input.invoice_date - timedelta(days=method_b_c_days),
                        export_date_end=val_input.invoice_date + timedelta(days=method_b_c_days),
                        quantity=qty,
                        unit=val_input.unit,
                        commercial_level=commercial_level,
                    )
                )

                if method_b_result:
                    core_result = self._convert_historical_result(
                        method_b_result,
                        val_input.currency,
                        val_input.invoice_date,
                        query_qty=qty,
                        query_unit=val_input.unit,
                    )
                    core_result.notes.append(
                        f"Method B/C search window used: ±{method_b_c_days} days from invoice date."
                    )
                    if commercial_level is None:
                        core_result.notes.append(
                            "WARNING: Commercial level could not be determined from the invoice. "
                            "Historical match was not filtered by commercial level (wholesale/retail/distributor/end_user). "
                            "UCC compliance requires commercial level comparability."
                        )

        # --- Method C: Similar Goods ---
        if not core_result:
            logger.info("Attempting Method C (Similar Goods)...")
            taric_code = getattr(item_info, "taric_code", None)
            origin_country = _normalize_country_of_origin(getattr(item_info, "country_of_origin", None))

            if taric_code and origin_country:
                qty = val_input.quantity or Decimal("1")
                method_b_c_days = self._app_config.method_b_c_days
                commercial_level = val_input.commercial_level

                method_c_result = await self.historical_repo.find_similar(
                    SimilarGoodsCriteria(
                        taric_code=taric_code,
                        country_of_origin=origin_country,
                        export_date_start=val_input.invoice_date - timedelta(days=method_b_c_days),
                        export_date_end=val_input.invoice_date + timedelta(days=method_b_c_days),
                        quantity=qty,
                        unit=val_input.unit,
                        commercial_level=commercial_level,
                    )
                )

                if method_c_result:
                    core_result = self._convert_historical_result(
                        method_c_result,
                        val_input.currency,
                        val_input.invoice_date,
                        query_qty=qty,
                        query_unit=val_input.unit,
                    )
                    core_result.notes.append(
                        f"Method B/C search window used: ±{method_b_c_days} days from invoice date."
                    )
                    if commercial_level is None:
                        core_result.notes.append(
                            "WARNING: Commercial level could not be determined from the invoice. "
                            "Historical match was not filtered by commercial level (wholesale/retail/distributor/end_user). "
                            "UCC compliance requires commercial level comparability."
                        )
            elif taric_code and not origin_country:
                method_b_c_missing_origin = True
                logger.warning("Method C skipped: missing country_of_origin.")

        # --- Method D/E: Determine order per UCC Art. 74(1) ---
        # When Methods A/B/C fail, the orchestrator signals which method
        # data is needed next. The conversation handler detects the sentinel
        # and prompts the user accordingly.
        if not core_result:
            if val_input.reverse_d_e:
                logger.info("Method order: E applied before D per declarant request (UCC Art. 74(1)).")
                core_result = ValuationResult(
                    transaction_value=Decimal("0"),
                    currency=val_input.currency,
                    customs_value=Decimal("0"),
                    valuation_method=METHOD_AWAITING_E,
                    fallback_reason=(
                        "Methods A, B, and C did not produce a result. "
                        "Method E (Computed Value) is being applied before Method D "
                        "per your request under UCC Article 74(1). "
                        "Please provide: cost of materials, fabrication cost, "
                        "profit & general expenses, and transport/insurance to the EU border."
                    ),
                    notes=[
                        "Method order: E applied before D per declarant request (UCC Art. 74(1)).",
                        *([_MISSING_METHOD_B_C_ORIGIN] if method_b_c_missing_origin else []),
                    ],
                    model_provider=self._model_provider,
                    model_id=self._model_id,
                    prompt_sha=self._prompt_sha,
                    taric_version=self._taric_version,
                    decided_at=datetime.now(UTC),
                )
            else:
                core_result = ValuationResult(
                    transaction_value=Decimal("0"),
                    currency=val_input.currency,
                    customs_value=Decimal("0"),
                    valuation_method=METHOD_AWAITING_D,
                    fallback_reason=(
                        "Methods A, B, and C did not produce a result. "
                        "Method D (Deductive Value) requires additional data: "
                        "EU resale price, commissions, transport within the EU, "
                        "and import duties. Please provide this information "
                        "or type 'skip' to try Method E."
                    ),
                    notes=[_MISSING_METHOD_B_C_ORIGIN] if method_b_c_missing_origin else [],
                    model_provider=self._model_provider,
                    model_id=self._model_id,
                    prompt_sha=self._prompt_sha,
                    taric_version=self._taric_version,
                    decided_at=datetime.now(UTC),
                )

        # --- Method F: Fall-back / Reasonable Means (UCC Article 74(3)) ---
        # Only reached if core_result is still None (i.e., when a sentinel
        # D/E result is not treated as a final result by the caller).
        # The conversation handler intercepts sentinel results and calls
        # calculate_method_f() directly when D/E are declined.
        if not core_result:
            core_result = await self.calculate_method_f(val_input, item_info)

        # --- Fallback ---
        if not core_result:
            core_result = self._create_failure_result(
                "All valuation methods (A through F) exhausted. "
                "Manual valuation is required per UCC Articles 74(2)-(3)."
            )

        # VAL-106: If the base price was manually provided after extraction failure,
        # flag the result for audit review.
        if price_manually_provided:
            core_result.confidence = ConfidenceLevel.LOW
            core_result.notes.append(
                "WARNING: Base price was manually provided after automated extraction failed. "
                "Confidence level is LOW. Human validation required before declaration."
            )

        # VAL-301: DDP without eu_duties_taxes deduction → lower confidence to LOW
        if ddp_deduction_pending:
            core_result.confidence = ConfidenceLevel.LOW
            core_result.notes.append(
                "WARNING: DDP term detected without EU duties/taxes deduction. "
                "Customs value likely overstates the dutiable amount (Art. 72(e)). "
                "Confidence level is LOW. Provide the duty/tax amount for deduction."
            )

        # MVP-202: Insert apportionment audit step into breakdown if applicable
        if apportioned_share is not None and core_result and core_result.breakdown:
            core_result.breakdown.steps.insert(
                0,
                ValuationStep(
                    label=f"Freight apportionment ({method} method, {len(val_input.line_items)} lines)",
                    category="apportionment_method",
                    eur_amount=apportioned_share,
                    running_total=core_result.breakdown.base_eur,
                ),
            )

        # VAL-306: User-supplied invoice date → cap confidence at MEDIUM
        if val_input.invoice_date_user_supplied and core_result.confidence == ConfidenceLevel.HIGH:
            core_result.confidence = ConfidenceLevel.MEDIUM

        # Enrich with duty calculation before stamping so the ID covers final result fields.
        core_result = await self._enrich_with_duty_for_input(core_result, item_info, val_input)
        attach_valuation_cascade_review(core_result, val_input, item_info=item_info)
        self._stamp_result(core_result, val_input, item_info)
        return core_result

    async def _maybe_calculate_ddp_reverse_value(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> ValuationResult | None:
        """Return a DDP reverse-calculation result when DDP facts require it.

        Args:
            val_input: Valuation input after Incoterm preprocessing.
            item_info: Item facts used for duty lookup.

        Returns:
            DDP reverse-calculated result, review-required result, or None for
            non-DDP/explicit-deduction paths.

        Raises:
            None.
        """

        incoterm = val_input.incoterm.upper() if val_input.incoterm else ""
        if incoterm != "DDP" or val_input.deductions.eu_duties_taxes > 0:
            return None

        missing_fields: list[str] = []
        if val_input.ddp_price_includes_import_vat is None:
            missing_fields.append("ddp_price_includes_import_vat")
        if val_input.ddp_price_includes_import_vat is True and val_input.import_vat_rate is None:
            missing_fields.append("import_vat_rate")

        origin_country = _normalize_country_of_origin(getattr(item_info, "country_of_origin", None))
        taric_code = _item_text(item_info, "taric_code") or "0000000000"
        if val_input.ddp_duty_rate is None and not origin_country:
            missing_fields.append("country_of_origin")

        if missing_fields:
            return self._create_ddp_review_result(
                val_input,
                item_info,
                missing_fields=missing_fields,
                reason=(
                    "REQUIRES_MORE_INFO: DDP reverse calculation needs confirmed "
                    "import-VAT inclusion facts, VAT rate when VAT is included, "
                    "and an ad valorem duty rate."
                ),
            )

        duty_result: DutyResult | None = None
        duty_lookup_attempted = False
        duty_rate = val_input.ddp_duty_rate
        if duty_rate is None:
            try:
                duty_lookup_attempted = True
                duty_result = await self.duty_service.get_duty_rate_with_warnings(taric_code, origin_country or "")
                if not isinstance(duty_result, DutyResult):
                    raise TypeError("Duty service returned an invalid duty result.")
            except Exception as exc:
                logger.warning("DDP duty lookup failed: %s", exc)
                return self._create_ddp_review_result(
                    val_input,
                    item_info,
                    missing_fields=["ddp_duty_rate"],
                    reason=(
                        "REQUIRES_MORE_INFO: DDP reverse calculation requires a "
                        f"confirmed ad valorem duty rate; duty lookup failed ({exc})."
                    ),
                )

            if duty_result.rate is None:
                return self._create_ddp_review_result(
                    val_input,
                    item_info,
                    missing_fields=["ddp_duty_rate"],
                    reason="REQUIRES_MORE_INFO: DDP reverse calculation requires a confirmed ad valorem duty rate.",
                    duty_result=duty_result,
                    duty_lookup_attempted=True,
                )
            if duty_result.rate == -1.0 or (
                duty_result.duty_expression is not None and str(duty_result.duty_expression.duty_type) != "ad_valorem"
            ):
                return self._create_ddp_review_result(
                    val_input,
                    item_info,
                    missing_fields=["ddp_specific_or_compound_duty_calculation"],
                    reason=(
                        "REQUIRES_MORE_INFO: DDP reverse calculation cannot apply the "
                        "percentage formula to a specific or compound duty expression. "
                        "Calculate the non-ad-valorem duty separately."
                    ),
                    duty_result=duty_result,
                    duty_lookup_attempted=True,
                )
            duty_rate = Decimal(str(duty_result.rate))

        vat_included = val_input.ddp_price_includes_import_vat is True
        vat_rate = val_input.import_vat_rate if vat_included else Decimal("0")
        duty_factor = Decimal("1") + (duty_rate / Decimal("100"))
        vat_factor = Decimal("1") + (vat_rate / Decimal("100"))
        divisor = duty_factor * vat_factor
        customs_value = _money(val_input.base_price / divisor)
        duty_amount = _money(customs_value * (duty_rate / Decimal("100")))
        vat_amount = (
            _money((customs_value + duty_amount) * (vat_rate / Decimal("100"))) if vat_included else Decimal("0")
        )
        total_landed_cost = customs_value + duty_amount

        steps = [
            ValuationStep(
                label="DDP invoice price including destination duties/taxes",
                category="base",
                original_amount=val_input.base_price,
                original_currency=val_input.currency,
                eur_amount=val_input.base_price,
                running_total=val_input.base_price,
            ),
            ValuationStep(
                label="DDP reverse duty/VAT formula",
                category="deduction",
                original_amount=val_input.base_price - customs_value,
                original_currency=val_input.currency,
                eur_amount=val_input.base_price - customs_value,
                running_total=customs_value,
            ),
            ValuationStep(
                label="Customs value (DDP reverse calculation)",
                category="subtotal",
                eur_amount=customs_value,
                running_total=customs_value,
            ),
        ]
        notes = [
            (
                "DDP reverse calculation applied: customs_value = "
                f"{val_input.base_price} / ((1 + {duty_rate}% duty) * "
                f"(1 + {vat_rate}% VAT)) = {customs_value}."
                if vat_included
                else (
                    "DDP reverse calculation applied without VAT deduction because "
                    "the DDP facts state import VAT is not included: customs_value = "
                    f"{val_input.base_price} / (1 + {duty_rate}% duty) = {customs_value}."
                )
            ),
            f"DDP reverse calculation inputs: duty_rate={duty_rate}%, vat_rate={vat_rate}%, vat_included={vat_included}.",
        ]
        if vat_included:
            notes.append(
                f"Reverse-calculated VAT component excluded from customs value: {vat_amount} {val_input.currency}."
            )

        result = ValuationResult(
            transaction_value=val_input.base_price,
            currency=val_input.currency,
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value (DDP reverse calculation)",
            duty_rate=duty_rate,
            duty_amount=duty_amount,
            total_landed_cost=total_landed_cost,
            exchange_rate_used=Decimal("1.0") if val_input.currency == "EUR" else None,
            breakdown=ValuationBreakdown(
                base_eur=val_input.base_price,
                additions_eur=Decimal("0"),
                deductions_eur=val_input.base_price - customs_value,
                total_eur=customs_value,
                steps=steps,
            ),
            notes=notes,
            model_provider=self._model_provider,
            model_id=self._model_id,
            prompt_sha=self._prompt_sha,
            taric_version=self._taric_version,
            decided_at=datetime.now(UTC),
        )
        if duty_result and duty_result.warnings:
            result.regulatory_warnings = duty_result.warnings
            result.measure_risks = duty_result.measure_risks or [
                warning.to_measure_risk() for warning in duty_result.warnings
            ]
        self._attach_landed_cost_confidence(
            result,
            item_info,
            val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )
        return result

    def _create_ddp_review_result(
        self,
        val_input: ValuationInput,
        item_info: Item,
        *,
        missing_fields: list[str],
        reason: str,
        duty_result: DutyResult | None = None,
        duty_lookup_attempted: bool = False,
    ) -> ValuationResult:
        """Create a review-required result for incomplete DDP reverse inputs.

        Args:
            val_input: DDP valuation input.
            item_info: Item facts used for confidence metadata.
            missing_fields: Stable missing DDP input fields.
            reason: Reviewer-facing reason.
            duty_result: Duty lookup result, when available.
            duty_lookup_attempted: Whether duty lookup was attempted.

        Returns:
            A low-confidence valuation result that requests more information.

        Raises:
            None.
        """

        result = ValuationResult(
            transaction_value=val_input.base_price,
            currency=val_input.currency,
            customs_value=Decimal("0"),
            valuation_method="Method A - DDP Requires More Info",
            fallback_reason=reason,
            confidence=ConfidenceLevel.LOW,
            notes=[
                reason,
                f"REQUIRES_MORE_INFO fields: {', '.join(missing_fields)}.",
                "WARNING: DDP term detected without a complete EU duty/VAT reverse calculation under Art. 72(e). Confidence level is LOW.",
            ],
            model_provider=self._model_provider,
            model_id=self._model_id,
            prompt_sha=self._prompt_sha,
            taric_version=self._taric_version,
            decided_at=datetime.now(UTC),
        )
        self._attach_landed_cost_confidence(
            result,
            item_info,
            val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )
        return result

    async def calculate_method_d(
        self,
        val_input: ValuationInput,
        deductive_input: DeductiveValueInput,
        item_info: Item,
    ) -> ValuationResult:
        """
        Calculate customs value using Method D - Deductive Value (UCC Article 74(2)(a)).

        Formula: EU Unit Selling Price - Commissions - Transport within EU
                 - Insurance within EU - Import Duties and Taxes
        """
        logger.info("Calculating Method D (Deductive Value)...")
        currency = deductive_input.currency or val_input.currency
        invoice_date = val_input.invoice_date
        selection = select_greatest_aggregate_quantity(deductive_input)
        if selection.requires_more_info or selection.selected_unit_price is None:
            result = ValuationResult(
                transaction_value=Decimal("0"),
                currency=val_input.currency,
                customs_value=Decimal("0"),
                valuation_method=METHOD_AWAITING_D,
                fallback_reason=selection.reason,
                confidence=ConfidenceLevel.LOW,
                notes=[
                    selection.reason,
                    "Method D cannot use a single unqualified retail price; provide an EU resale table.",
                ],
                model_provider=self._model_provider,
                model_id=self._model_id,
                prompt_sha=self._prompt_sha,
                taric_version=self._taric_version,
                decided_at=datetime.now(UTC),
            )
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            attach_valuation_cascade_review(
                result,
                val_input,
                item_info=item_info,
                deductive_input=deductive_input,
            )
            self._stamp_result(result, val_input, item_info)
            return result

        deductive_input.eu_unit_selling_price = selection.selected_unit_price

        selling_price_eur = await self._convert_to_eur(deductive_input.eu_unit_selling_price, currency, invoice_date)
        commissions_eur = await self._convert_to_eur(deductive_input.commissions, currency, invoice_date)
        transport_eu_eur = await self._convert_to_eur(deductive_input.transport_internal_eu, currency, invoice_date)
        insurance_eu_eur = await self._convert_to_eur(deductive_input.insurance_internal_eu, currency, invoice_date)
        duties_eur = await self._convert_to_eur(deductive_input.import_duties_taxes, currency, invoice_date)

        total_deductions = commissions_eur + transport_eu_eur + insurance_eu_eur + duties_eur
        customs_value = selling_price_eur - total_deductions

        if customs_value < 0:
            result = self._create_failure_result(
                "Method D calculation resulted in a negative customs value. "
                "Deductions exceed the resale price. "
                "Please verify the data and try Method E or F."
            )
            attach_valuation_cascade_review(
                result,
                val_input,
                item_info=item_info,
                deductive_input=deductive_input,
            )
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            self._stamp_result(result, val_input, item_info)
            return result

        steps = [
            ValuationStep(
                label="EU unit selling price (greatest aggregate quantity)",
                category="base",
                original_amount=deductive_input.eu_unit_selling_price,
                original_currency=currency,
                eur_amount=selling_price_eur,
                running_total=selling_price_eur,
            ),
            ValuationStep(
                label="Commissions (Art. 74(2)(a)(i))",
                category="deduction",
                original_amount=deductive_input.commissions,
                original_currency=currency,
                eur_amount=commissions_eur,
                running_total=selling_price_eur - commissions_eur,
            ),
            ValuationStep(
                label="Transport within EU (Art. 74(2)(a)(ii))",
                category="deduction",
                original_amount=deductive_input.transport_internal_eu,
                original_currency=currency,
                eur_amount=transport_eu_eur,
                running_total=selling_price_eur - commissions_eur - transport_eu_eur,
            ),
            ValuationStep(
                label="Insurance within EU",
                category="deduction",
                original_amount=deductive_input.insurance_internal_eu,
                original_currency=currency,
                eur_amount=insurance_eu_eur,
                running_total=selling_price_eur - commissions_eur - transport_eu_eur - insurance_eu_eur,
            ),
            ValuationStep(
                label="Import duties & taxes (Art. 74(2)(a)(iii))",
                category="deduction",
                original_amount=deductive_input.import_duties_taxes,
                original_currency=currency,
                eur_amount=duties_eur,
                running_total=customs_value,
            ),
        ]

        result = ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method D - Deductive Value",
            breakdown=ValuationBreakdown(
                base_eur=selling_price_eur,
                additions_eur=Decimal("0"),
                deductions_eur=total_deductions,
                total_eur=customs_value,
                steps=steps,
            ),
            notes=[
                "Method D applied: Customs value derived from EU resale price less deductions.",
                (
                    "Method D greatest aggregate quantity selected "
                    f"{selection.selected_unit_price} from aggregate quantity "
                    f"{selection.selected_aggregate_quantity}."
                ),
                selection.reason,
            ],
        )

        result = await self._enrich_with_duty_for_input(result, item_info, val_input)
        attach_valuation_cascade_review(
            result,
            val_input,
            item_info=item_info,
            deductive_input=deductive_input,
        )
        self._stamp_result(result, val_input, item_info)
        return result

    async def calculate_method_e(
        self,
        val_input: ValuationInput,
        computed_input: ComputedValueInput,
        item_info: Item,
    ) -> ValuationResult:
        """
        Calculate customs value using Method E - Computed Value (UCC Article 74(2)(b)).

        Formula: Cost of Materials + Fabrication Cost + Profit & General Expenses
                 + Transport to EU Border + Insurance to EU Border
        """
        logger.info("Calculating Method E (Computed Value)...")
        currency = computed_input.currency or val_input.currency
        invoice_date = val_input.invoice_date

        materials_eur = await self._convert_to_eur(computed_input.cost_of_materials, currency, invoice_date)
        fabrication_eur = await self._convert_to_eur(computed_input.cost_of_fabrication, currency, invoice_date)

        # Handle percentage-based profit & general expenses
        if computed_input.profit_general_expenses_pct is not None and computed_input.profit_general_expenses == Decimal(
            "0"
        ):
            profit_general_eur = (materials_eur + fabrication_eur) * (
                computed_input.profit_general_expenses_pct / Decimal("100")
            )
        else:
            profit_general_eur = await self._convert_to_eur(
                computed_input.profit_general_expenses, currency, invoice_date
            )

        transport_eur = await self._convert_to_eur(computed_input.transport_to_eu_border, currency, invoice_date)
        insurance_eur = await self._convert_to_eur(computed_input.insurance_to_eu_border, currency, invoice_date)

        customs_value = materials_eur + fabrication_eur + profit_general_eur + transport_eur + insurance_eur

        steps = [
            ValuationStep(
                label="Cost of materials",
                category="addition",
                original_amount=computed_input.cost_of_materials,
                original_currency=currency,
                eur_amount=materials_eur,
                running_total=materials_eur,
            ),
            ValuationStep(
                label="Cost of fabrication",
                category="addition",
                original_amount=computed_input.cost_of_fabrication,
                original_currency=currency,
                eur_amount=fabrication_eur,
                running_total=materials_eur + fabrication_eur,
            ),
            ValuationStep(
                label="Profit & general expenses (Art. 74(2)(b)(ii))",
                category="addition",
                eur_amount=profit_general_eur,
                running_total=materials_eur + fabrication_eur + profit_general_eur,
            ),
            ValuationStep(
                label="Transport to EU border (Art. 74(2)(b)(iii))",
                category="addition",
                original_amount=computed_input.transport_to_eu_border,
                original_currency=currency,
                eur_amount=transport_eur,
                running_total=materials_eur + fabrication_eur + profit_general_eur + transport_eur,
            ),
            ValuationStep(
                label="Insurance to EU border",
                category="addition",
                original_amount=computed_input.insurance_to_eu_border,
                original_currency=currency,
                eur_amount=insurance_eur,
                running_total=customs_value,
            ),
        ]

        result = ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method E - Computed Value",
            breakdown=ValuationBreakdown(
                base_eur=materials_eur + fabrication_eur,
                additions_eur=profit_general_eur + transport_eur + insurance_eur,
                deductions_eur=Decimal("0"),
                total_eur=customs_value,
                steps=steps,
            ),
            notes=[
                "Method E applied: Customs value built from cost of production.",
            ],
        )

        result = await self._enrich_with_duty_for_input(result, item_info, val_input)
        attach_valuation_cascade_review(
            result,
            val_input,
            item_info=item_info,
            computed_input=computed_input,
        )
        self._stamp_result(result, val_input, item_info)
        return result

    async def calculate_method_f(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> ValuationResult:
        """
        Calculate customs value using Method F (Fall-back / Reasonable Means).

        Used when Methods A through E all fail or are declined.
        """
        logger.info("Attempting Method F (Fall-back / Reasonable Means)...")
        core_result = None

        # Priority 1: Manual Override
        if val_input.manual_customs_value is not None:
            logger.info("Using manual customs value override.")
            core_result = ValuationResult(
                transaction_value=val_input.base_price,
                currency=val_input.currency,
                customs_value=val_input.manual_customs_value,
                valuation_method="Method F - Manual Override",
                notes=[f"Manual override applied: {val_input.manual_method_details or 'No details provided'}"],
            )

        # Priority 2: Flexible Method B (Identical Goods)
        if not core_result:
            taric_code = getattr(item_info, "taric_code", None)
            if taric_code:
                logger.info("Attempting Flexible Method B (Identical Goods)...")
                qty = val_input.quantity or Decimal("1")
                method_f_b_result = await self.historical_repo.find_identical(
                    IdenticalGoodsCriteria(
                        taric_code=taric_code,
                        export_date_start=val_input.invoice_date - timedelta(days=180),
                        export_date_end=val_input.invoice_date + timedelta(days=180),
                        quantity=qty,
                        unit=val_input.unit,
                        country_of_origin=None,
                    )
                )
                if method_f_b_result:
                    core_result = self._convert_historical_result(
                        method_f_b_result,
                        val_input.currency,
                        val_input.invoice_date,
                        query_qty=qty,
                        query_unit=val_input.unit,
                    )
                    core_result.valuation_method = "Method F - Flexible Identical Goods"
                    core_result.notes.append("Flexible application: Extended date range and any country of origin.")
                    self._append_origin_mismatch_warning(core_result, method_f_b_result.matched_record, item_info)

        # Priority 3: Flexible Method C (Similar Goods)
        if not core_result:
            taric_code = getattr(item_info, "taric_code", None)
            if taric_code:
                logger.info("Attempting Flexible Method C (Similar Goods)...")
                qty = val_input.quantity or Decimal("1")
                method_f_c_result = await self.historical_repo.find_similar(
                    SimilarGoodsCriteria(
                        taric_code=taric_code,
                        export_date_start=val_input.invoice_date - timedelta(days=180),
                        export_date_end=val_input.invoice_date + timedelta(days=180),
                        quantity=qty,
                        unit=val_input.unit,
                        country_of_origin=None,
                    )
                )
                if method_f_c_result:
                    core_result = self._convert_historical_result(
                        method_f_c_result,
                        val_input.currency,
                        val_input.invoice_date,
                        query_qty=qty,
                        query_unit=val_input.unit,
                    )
                    core_result.valuation_method = "Method F - Flexible Similar Goods"
                    core_result.notes.append("Flexible application: Extended date range and any country of origin.")
                    self._append_origin_mismatch_warning(core_result, method_f_c_result.matched_record, item_info)

        if not core_result:
            core_result = self._create_failure_result(
                "All valuation methods (A through F) exhausted. "
                "Manual valuation is required per UCC Articles 74(2)-(3)."
            )

        core_result = await self._enrich_with_duty_for_input(core_result, item_info, val_input)
        attach_valuation_cascade_review(core_result, val_input, item_info=item_info)
        self._stamp_result(core_result, val_input, item_info)
        return core_result

    async def extract_method_d_data(self, user_response: str) -> DeductiveValueInput:
        """Extract Method D (Deductive Value) data from user's free-text response."""
        prompt = METHOD_D_EXTRACTION_PROMPT.format(user_response=user_response)
        response = await self.llm_provider.generate_json(prompt, temperature=0.0)

        # Ensure required fields have sensible defaults
        if response.get("eu_unit_selling_price") is None:
            raise ValueError(
                "Could not extract EU resale price from your response. Please provide the unit selling price in the EU."
            )

        fields = {k: v for k, v in response.items() if v is not None}
        return DeductiveValueInput(**fields)

    async def extract_method_e_data(self, user_response: str) -> ComputedValueInput:
        """Extract Method E (Computed Value) data from user's free-text response."""
        prompt = METHOD_E_EXTRACTION_PROMPT.format(user_response=user_response)
        response = await self.llm_provider.generate_json(prompt, temperature=0.0)

        if response.get("cost_of_materials") is None:
            raise ValueError(
                "Could not extract cost of materials from your response. Please provide the material cost."
            )

        fields = {k: v for k, v in response.items() if v is not None}
        return ComputedValueInput(**fields)

    async def _convert_to_eur(self, amount: Decimal, currency: str, invoice_date: date) -> Decimal:
        """Convert an amount to EUR using the calculator's currency service."""
        if currency == "EUR":
            return amount
        try:
            if self.calculator.currency_service:
                return self.calculator.currency_service.to_eur(amount, currency, invoice_date)
        except Exception as e:
            logger.warning(f"Currency conversion failed for {currency}: {e}")
        return amount

    async def _enrich_with_duty_for_input(
        self,
        result: ValuationResult,
        item_info: Item,
        val_input: ValuationInput,
    ) -> ValuationResult:
        """Enrich with duty while preserving the legacy two-argument hook.

        Args:
            result: Valuation result to enrich.
            item_info: Product and origin facts used for duty context.
            val_input: Valuation input used for confidence metadata.

        Returns:
            Duty-enriched valuation result.

        Raises:
            Exception: Propagates unexpected failures from the enrichment hook.
        """

        token = _DUTY_VALUATION_INPUT.set(val_input)
        try:
            return await self._enrich_with_duty(result, item_info)
        finally:
            _DUTY_VALUATION_INPUT.reset(token)

    async def _enrich_with_duty(
        self,
        result: ValuationResult,
        item_info: Item,
        val_input: ValuationInput | None = None,
    ) -> ValuationResult:
        """Enrich the valuation result with duty calculation."""
        val_input = val_input or _DUTY_VALUATION_INPUT.get()
        if result.valuation_method == "Failed":
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            return result

        taric_code = _item_text(item_info, "taric_code") or "0000000000"
        origin_country = _normalize_country_of_origin(_item_text(item_info, "country_of_origin"))

        if not origin_country:
            result.duty_rate = None
            result.duty_amount = None
            result.total_landed_cost = None
            result.notes.append(
                "BLOCKED: Country of origin is required for duty calculation. "
                "Cannot produce a compliant calculation without it."
            )
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            return result

        duty_result: DutyResult | None = None
        duty_error: str | None = None
        try:
            duty_result = await self.duty_service.get_duty_rate_with_warnings(taric_code, origin_country)
            if not isinstance(duty_result, DutyResult):
                raise TypeError("Duty service returned an invalid duty result.")
            duty_rate_float = duty_result.rate

            # Surface regulatory warnings (ADD/CVD, quotas, prohibitions)
            if duty_result.warnings:
                result.regulatory_warnings = duty_result.warnings
                result.measure_risks = duty_result.measure_risks or [
                    warning.to_measure_risk() for warning in duty_result.warnings
                ]
                for w in duty_result.warnings:
                    msg = (
                        f"WARNING: {w.label} (measure type {w.measure_type_id}) applies to "
                        f"TARIC {taric_code} / Origin {origin_country}"
                    )
                    if w.regulation_oj_ref:
                        msg += f" — OJ Ref: {w.regulation_oj_ref}"
                    if w.manufacturer_required:
                        msg += ". Manufacturer name REQUIRED for declaration."
                    result.notes.append(msg)

            if duty_rate_float == -1.0:
                # Specific / compound duty — use DutyExpression if available
                if duty_result.duty_expression:
                    from customs_assistant.core.duty_expression import (
                        display_duty_expression,
                        format_duty_expression_with_guidance,
                    )

                    expr = duty_result.duty_expression
                    display = display_duty_expression(expr)
                    guidance = format_duty_expression_with_guidance(expr)
                    guidance_suffix = (
                        guidance.split(" — ", 1)[-1] if " — " in guidance else "Manual duty calculation required."
                    )
                    result.duty_rate = Decimal("-1")
                    result.duty_amount = None
                    result.total_landed_cost = None
                    result.duty_expression = duty_result.duty_expression
                    result.notes.append(
                        f"Specific duty detected for TARIC {taric_code}, Origin {origin_country}: "
                        f"{display}. {guidance_suffix}"
                    )
                else:
                    # Fallback: no structured expression parsed
                    result.duty_rate = Decimal("-1")
                    result.duty_amount = None
                    result.total_landed_cost = None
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
            duty_error = str(e)
            duty_result = None
            result.duty_rate = None
            result.duty_amount = None
            result.total_landed_cost = None
            result.notes.append(
                f"BLOCKED: Duty calculation failed due to an error ({e}). "
                "Cannot produce a compliant landed cost without a confirmed duty rate."
            )

        self._attach_landed_cost_confidence(
            result,
            item_info,
            val_input,
            duty_result=duty_result,
            duty_lookup_attempted=True,
            duty_error=duty_error,
        )
        return result

    def _attach_landed_cost_confidence(
        self,
        result: ValuationResult,
        item_info: Item,
        val_input: ValuationInput | None,
        duty_result: DutyResult | None = None,
        duty_lookup_attempted: bool = False,
        duty_error: str | None = None,
    ) -> None:
        """Attach landed-cost confidence metadata to a valuation result.

        Args:
            result: Valuation result to mutate.
            item_info: Product and origin facts used for duty context.
            val_input: Valuation input used for FX and invoice-date context.
            duty_result: Duty lookup result, when a lookup was attempted.
            duty_lookup_attempted: Whether the duty service was called.
            duty_error: Recoverable duty lookup error text.

        Returns:
            None.

        Raises:
            ValueError: If Pydantic rejects the assembled confidence contract.
        """

        confidence = self._build_landed_cost_confidence(
            result=result,
            item_info=item_info,
            val_input=val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
            duty_error=duty_error,
        )
        result.landed_cost_confidence = confidence
        result.confidence = _lower_confidence(result.confidence, confidence.calculation_confidence)

    def _build_landed_cost_confidence(
        self,
        result: ValuationResult,
        item_info: Item,
        val_input: ValuationInput | None,
        duty_result: DutyResult | None,
        duty_lookup_attempted: bool,
        duty_error: str | None,
    ) -> LandedCostConfidence:
        """Build the landed-cost confidence contract for a valuation result.

        Args:
            result: Valuation result being reported.
            item_info: Product and origin facts used for duty context.
            val_input: Valuation input used for FX and invoice-date context.
            duty_result: Duty lookup result, when available.
            duty_lookup_attempted: Whether duty lookup was attempted.
            duty_error: Recoverable duty lookup error text.

        Returns:
            Structured landed-cost confidence report.

        Raises:
            ValueError: If an invalid confidence contract is assembled.
        """

        unresolved: list[str] = []
        duty_rate_source = self._build_duty_rate_source(
            result=result,
            item_info=item_info,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
            duty_error=duty_error,
        )
        duty_expression_parsing = self._build_duty_expression_parsing(
            result=result,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )
        exchange_rate_source = self._build_exchange_rate_source(result, val_input)
        quota_assumptions = self._build_quota_assumptions(result)
        rate_choice = self._build_rate_choice(result, item_info, quota_assumptions)
        tax_exclusions = TaxExclusionReport()

        if result.valuation_method == "Failed":
            unresolved.append("Customs valuation failed; landed cost is blocked until valuation is resolved.")

        if not _normalize_country_of_origin(_item_text(item_info, "country_of_origin")):
            unresolved.append("Country of origin is missing, so the duty rate cannot be confirmed.")

        if duty_error:
            unresolved.append("Duty lookup failed and must be retried or manually confirmed.")
        elif duty_lookup_attempted and (duty_result is None or duty_result.rate is None):
            unresolved.append("TARIC duty lookup returned no confirmed duty rate.")

        if duty_expression_parsing.manual_calculation_required:
            unresolved.append(
                "Specific or compound duty expression requires manual calculation before landed cost is final."
            )

        if exchange_rate_source.evidence_status == "missing":
            unresolved.append("Exchange-rate source is missing for a non-EUR valuation currency.")

        if quota_assumptions.review_required:
            unresolved.append("Tariff-rate quota exposure must be reviewed before using a quota or MFN assumption.")

        if rate_choice.review_required:
            unresolved.append(
                "Preferential-rate eligibility was supplied but this calculation uses the MFN/TARIC rate."
            )

        if result.total_landed_cost is None and result.valuation_method != "Failed":
            landed_cost_note = "Total landed cost is unavailable until duty assumptions are resolved."
            if landed_cost_note not in unresolved:
                unresolved.append(landed_cost_note)

        if result.total_landed_cost is None or result.valuation_method == "Failed":
            status = "blocked"
            calculation_confidence = ConfidenceLevel.LOW
        elif unresolved:
            status = "provisional"
            calculation_confidence = ConfidenceLevel.MEDIUM
        else:
            status = "final"
            calculation_confidence = ConfidenceLevel.HIGH

        calculation_confidence = _lower_confidence(result.confidence, calculation_confidence)
        review_required = status != "final"
        summary = self._landed_cost_summary(status, calculation_confidence, unresolved)

        return LandedCostConfidence(
            status=status,
            calculation_confidence=calculation_confidence,
            summary=summary,
            duty_rate_source=duty_rate_source,
            duty_expression_parsing=duty_expression_parsing,
            exchange_rate_source=exchange_rate_source,
            quota_assumptions=quota_assumptions,
            rate_choice=rate_choice,
            tax_exclusions=tax_exclusions,
            unresolved_assumptions=unresolved,
            review_required=review_required,
        )

    def _build_duty_rate_source(
        self,
        result: ValuationResult,
        item_info: Item,
        duty_result: DutyResult | None,
        duty_lookup_attempted: bool,
        duty_error: str | None,
    ) -> DutyRateSourceReport:
        """Build duty-rate source metadata.

        Args:
            result: Valuation result being reported.
            item_info: Product and origin facts used for duty context.
            duty_result: Duty lookup result, when available.
            duty_lookup_attempted: Whether duty lookup was attempted.
            duty_error: Recoverable duty lookup error text.

        Returns:
            Structured duty-rate source report.

        Raises:
            ValueError: If source metadata cannot be validated.
        """

        taric_code = _item_text(item_info, "taric_code") or "0000000000"
        origin_country = _normalize_country_of_origin(_item_text(item_info, "country_of_origin"))
        source_reference = TARIC_WEB_URL_TEMPLATE.format(code=taric_code) if taric_code != "0000000000" else None

        if not duty_lookup_attempted:
            return DutyRateSourceReport(
                source_type="not_attempted",
                source_name="Duty lookup not attempted",
                taric_code=taric_code,
                origin_country=origin_country,
                source_reference=source_reference,
                evidence_status="missing",
                notes=["Duty lookup requires a country of origin and declarable TARIC code."],
            )

        if duty_error:
            return DutyRateSourceReport(
                source_type="unavailable",
                source_name="EU TARIC duty lookup failed",
                taric_code=taric_code,
                origin_country=origin_country,
                source_reference=source_reference,
                evidence_status="missing",
                notes=[duty_error],
            )

        if duty_result and duty_result.rate is not None:
            if duty_result.rate == -1.0:
                duty_rate = None
                duty_rate_unit = "specific_or_compound"
            else:
                duty_rate = result.duty_rate
                duty_rate_unit = "percent"

            return DutyRateSourceReport(
                source_type="taric_service",
                source_name="EU TARIC duty lookup",
                taric_code=taric_code,
                origin_country=origin_country,
                duty_rate=duty_rate,
                duty_rate_unit=duty_rate_unit,
                source_reference=source_reference,
                evidence_status="present",
                notes=["Duty rate was returned by the configured TARIC duty service."],
            )

        return DutyRateSourceReport(
            source_type="unavailable",
            source_name="EU TARIC duty lookup returned no rate",
            taric_code=taric_code,
            origin_country=origin_country,
            source_reference=source_reference,
            evidence_status="missing",
            notes=["No confirmed duty rate was available for landed-cost calculation."],
        )

    def _build_duty_expression_parsing(
        self,
        result: ValuationResult,
        duty_result: DutyResult | None,
        duty_lookup_attempted: bool,
    ) -> DutyExpressionParsingReport:
        """Build duty-expression parsing metadata.

        Args:
            result: Valuation result being reported.
            duty_result: Duty lookup result, when available.
            duty_lookup_attempted: Whether duty lookup was attempted.

        Returns:
            Structured duty-expression parsing report.

        Raises:
            ValueError: If parsing metadata cannot be validated.
        """

        expression = duty_result.duty_expression if duty_result else result.duty_expression
        if expression is not None:
            parsed_type = str(expression.duty_type)
            status_by_type = {
                "ad_valorem": "parsed_ad_valorem",
                "specific": "parsed_specific",
                "compound": "parsed_compound",
            }
            status = status_by_type.get(parsed_type, "unparsed")
            manual_required = parsed_type in {"specific", "compound"}
            return DutyExpressionParsingReport(
                status=status,
                raw_expression=expression.raw_text,
                parsed_type=parsed_type,
                display_text=display_duty_expression(expression),
                manual_calculation_required=manual_required,
                notes=["Parsed structured TARIC duty expression."],
            )

        if result.duty_rate is not None and result.duty_rate >= 0:
            return DutyExpressionParsingReport(
                status="ad_valorem_rate",
                parsed_type="ad_valorem",
                display_text=f"{result.duty_rate}%",
                manual_calculation_required=False,
                notes=["Percentage duty rate returned; no specific or compound expression was needed."],
            )

        if duty_lookup_attempted and duty_result and duty_result.rate == -1.0:
            return DutyExpressionParsingReport(
                status="unparsed",
                manual_calculation_required=True,
                notes=["Specific or compound duty was detected, but no structured expression was parsed."],
            )

        return DutyExpressionParsingReport(
            status="not_available" if duty_lookup_attempted else "not_required",
            manual_calculation_required=False,
            notes=["No duty expression was available for parsing."],
        )

    def _build_exchange_rate_source(
        self,
        result: ValuationResult,
        val_input: ValuationInput | None,
    ) -> ExchangeRateSourceReport:
        """Build exchange-rate source metadata.

        Args:
            result: Valuation result being reported.
            val_input: Valuation input used for currency context.

        Returns:
            Structured exchange-rate source report.

        Raises:
            ValueError: If exchange-rate metadata cannot be validated.
        """

        currency = val_input.currency if val_input else result.currency
        invoice_date = val_input.invoice_date if val_input else None

        if currency == "EUR":
            return ExchangeRateSourceReport(
                source_type="not_applicable",
                source_name="No exchange conversion required",
                currency=currency,
                invoice_date=invoice_date,
                exchange_rate=Decimal("1.0"),
                evidence_status="not_applicable",
                notes=["Invoice currency is EUR."],
            )

        if result.exchange_rate_used is not None:
            reference_date = _ecb_customs_reference_date(invoice_date) if invoice_date else None
            return ExchangeRateSourceReport(
                source_type="ecb",
                source_name="ECB customs reference exchange rate",
                currency=currency,
                invoice_date=invoice_date,
                reference_date=reference_date,
                exchange_rate=result.exchange_rate_used,
                evidence_status="present",
                notes=[
                    "Currency conversion uses the customs rule based on the penultimate Wednesday "
                    "of the previous month."
                ],
            )

        return ExchangeRateSourceReport(
            source_type="unavailable",
            source_name="Exchange rate source missing",
            currency=currency,
            invoice_date=invoice_date,
            evidence_status="missing",
            notes=["A non-EUR landed-cost output requires an auditable exchange-rate source."],
        )

    def _build_quota_assumptions(self, result: ValuationResult) -> QuotaAssumptionReport:
        """Build quota assumption metadata.

        Args:
            result: Valuation result being reported.

        Returns:
            Structured quota assumption report.

        Raises:
            ValueError: If quota metadata cannot be validated.
        """

        quota_order_numbers: list[str] = []
        quota_present = False
        licence_required = False

        for risk in result.measure_risks:
            if risk.risk_category == "quota" or risk.quota is not None:
                quota_present = True
                if risk.quota and risk.quota.order_number and risk.quota.order_number not in quota_order_numbers:
                    quota_order_numbers.append(risk.quota.order_number)
                if risk.quota and risk.quota.licence_required:
                    licence_required = True

        for warning in result.regulatory_warnings:
            if warning.risk_category == "quota" or warning.measure_type_id in {122, 123}:
                quota_present = True
                if warning.quota_order_number and warning.quota_order_number not in quota_order_numbers:
                    quota_order_numbers.append(warning.quota_order_number)
                licence_required = licence_required or warning.licence_required

        if not quota_present:
            return QuotaAssumptionReport()

        notes = ["Quota rate was not automatically applied to the landed-cost calculation."]
        if licence_required:
            notes.append("Quota evidence includes a licence or proof requirement.")

        return QuotaAssumptionReport(
            quota_applicable=True,
            quota_order_numbers=quota_order_numbers,
            assumption=(
                "MFN/default TARIC duty is used unless quota order eligibility, balance, "
                "and licence/proof evidence are confirmed."
            ),
            evidence_status="needs_review",
            review_required=True,
            notes=notes,
        )

    def _build_rate_choice(
        self,
        result: ValuationResult,
        item_info: Item,
        quota_assumptions: QuotaAssumptionReport,
    ) -> RateChoiceReport:
        """Build preferential-versus-MFN rate choice metadata.

        Args:
            result: Valuation result being reported.
            item_info: Product and origin facts used for preference context.
            quota_assumptions: Quota assumptions found for the result.

        Returns:
            Structured rate-choice report.

        Raises:
            ValueError: If rate-choice metadata cannot be validated.
        """

        preference_agreement = (
            _item_text(item_info, "preference_agreement")
            or _item_text(item_info, "trade_agreement")
            or _item_text(item_info, "preferential_agreement")
        )
        preference_status = _item_text(item_info, "preference_status")
        preferential_claimed = (
            _item_bool(item_info, "preference_eligible")
            or preference_agreement is not None
            or preference_status == "preferential"
        )

        if result.duty_rate is None:
            return RateChoiceReport(
                selected_basis="unknown",
                preferential_claimed=preferential_claimed,
                preferential_agreement=preference_agreement,
                explanation="No duty rate was confirmed, so no MFN or preferential choice can be finalized.",
                review_required=True,
            )

        if preferential_claimed and result.duty_rate == Decimal("0"):
            return RateChoiceReport(
                selected_basis="preferential",
                preferential_claimed=True,
                preferential_agreement=preference_agreement,
                explanation="A zero duty rate is being treated as preferential only if proof and origin rules are confirmed.",
                review_required=False,
            )

        if preferential_claimed:
            return RateChoiceReport(
                selected_basis="mfn",
                preferential_claimed=True,
                preferential_agreement=preference_agreement,
                explanation=(
                    "The calculation uses the TARIC/MFN duty rate. Preferential treatment was not "
                    "applied because proof and rate eligibility were not confirmed in valuation."
                ),
                review_required=True,
            )

        if quota_assumptions.quota_applicable:
            return RateChoiceReport(
                selected_basis="mfn",
                preferential_claimed=False,
                preferential_agreement=None,
                explanation="The calculation uses the MFN/default TARIC rate while quota eligibility is under review.",
                review_required=True,
            )

        return RateChoiceReport(
            selected_basis="mfn",
            preferential_claimed=False,
            preferential_agreement=None,
            explanation="The calculation uses the MFN/default TARIC duty rate; no preferential claim was supplied.",
            review_required=False,
        )

    @staticmethod
    def _landed_cost_summary(
        status: str,
        calculation_confidence: ConfidenceLevel,
        unresolved: list[str],
    ) -> str:
        """Build a compact landed-cost confidence summary.

        Args:
            status: Final, provisional, or blocked landed-cost status.
            calculation_confidence: Overall calculation confidence.
            unresolved: Unresolved assumptions.

        Returns:
            Human-readable summary.

        Raises:
            None.
        """

        if status == "final":
            return (
                f"Landed cost is final within current scope with {calculation_confidence.value} confidence. "
                "VAT and excise remain excluded."
            )
        if status == "provisional":
            return (
                f"Landed cost is provisional with {calculation_confidence.value} confidence; "
                f"{len(unresolved)} assumption(s) require review."
            )
        return (
            f"Landed cost is blocked with {calculation_confidence.value} confidence; "
            f"{len(unresolved)} assumption(s) must be resolved."
        )

    def _convert_historical_result(
        self,
        historical_result: MethodBResult | MethodCResult,
        target_currency: str = "EUR",
        invoice_date: date | None = None,
        query_qty: Decimal | None = None,
        query_unit: str | None = None,
    ) -> ValuationResult:
        """Convert a historical finding into a valuation result, handling currency conversion."""

        value_eur = historical_result.adjusted_value_eur

        final_value = value_eur
        if target_currency != "EUR" and invoice_date:
            try:
                final_value = self.calculator.currency_service.convert(value_eur, "EUR", target_currency, invoice_date)
            except Exception as e:
                logger.warning(f"Failed to convert historical value to {target_currency}: {e}")
                target_currency = "EUR"

        hist_qty = historical_result.matched_record.quantity
        hist_unit = historical_result.matched_record.unit
        notes = [
            f"Based on historical record: {historical_result.matched_record.taric_code}",
            f"Record quantity: {hist_qty}, Record value: {historical_result.matched_record.customs_value_eur} EUR",
        ]

        if query_qty is not None and query_unit is not None:
            unit_label = query_unit or hist_unit
            norm_query_unit = normalize_unit(query_unit)[0] if query_unit else ""
            norm_hist_unit = normalize_unit(hist_unit)[0] if hist_unit else ""
            if query_qty == hist_qty and norm_query_unit == norm_hist_unit:
                notes.append(f"Quantity match: {query_qty} {unit_label}.")
            else:
                notes.append(
                    f"Quantity comparison: query={query_qty} {unit_label}, "
                    f"historical={hist_qty} {hist_unit}. "
                    f"No automatic price adjustment applied (UCC IA Art. 141)."
                )

        if historical_result.quantity_mismatch_warning:
            notes.append(historical_result.quantity_mismatch_warning)

        if historical_result.unit_normalization_warning:
            notes.append(historical_result.unit_normalization_warning)

        return ValuationResult(
            transaction_value=Decimal("0"),
            currency=target_currency,
            customs_value=final_value,
            valuation_method=historical_result.method,
            notes=notes,
            fallback_reason=None,
            model_provider=self._model_provider,
            model_id=self._model_id,
            prompt_sha=self._prompt_sha,
            taric_version=self._taric_version,
            decided_at=datetime.now(UTC),
        )

    def _append_origin_mismatch_warning(
        self,
        result: ValuationResult,
        matched_record: HistoricalGoodRecord,
        item_info: Item,
    ) -> None:
        """Append a warning if Method F matched a record from a different country of origin."""
        item_origin = getattr(item_info, "country_of_origin", None)
        record_origin = matched_record.country_of_origin
        if not item_origin:
            result.notes.append(
                f"Warning: Method F match produced from historical record with origin "
                f"'{record_origin}', but the importer's declared country of origin is unknown. "
                f"This carries high audit risk (anti-dumping / preferential origin exposure). "
                f"Human validation required."
            )
        elif record_origin and item_origin != record_origin:
            result.notes.append(
                "Warning: Method F applied using historical goods from a different "
                "country of origin. This carries high audit risk. Human validation required."
            )

    @staticmethod
    def _apportion_costs_for_line(
        val_input: ValuationInput,
        line_index: int = 0,
    ) -> tuple[Decimal | None, str]:
        """Apportion auxiliary costs across multi-line items for a specific line.

        Uses apportion_auto (weight priority, value fallback) to distribute
        the sum of transport_to_border, insurance, loading_charges, and
        brokerage_fees proportionally.

        Args:
            val_input: The ValuationInput with line_items populated.
            line_index: Which line to compute the share for (0-based).

        Returns:
            Tuple of (share_amount, method_name). share_amount is None if
            apportionment was not possible.
        """

        auxiliary_total = (
            val_input.additions.transport_to_border
            + val_input.additions.insurance
            + val_input.additions.loading_charges
            + val_input.additions.brokerage_fees
        )

        if auxiliary_total <= 0 or not val_input.line_items:
            return None, "none"

        apportion_lines = [
            ApportionmentLine(
                gross_weight=line.gross_weight,
                line_value=line.line_value,
            )
            for line in val_input.line_items
        ]

        try:
            shares, method = apportion_auto(apportion_lines, auxiliary_total)
        except ValueError as exc:
            logger.warning(f"Apportionment failed ({exc}); using full costs for all lines")
            return None, "none"

        if line_index >= len(shares):
            logger.warning(f"line_index {line_index} out of range for {len(shares)} shares")
            return None, method

        return shares[line_index], method

    def _create_failure_result(self, reason: str) -> ValuationResult:
        """Create a placeholder result when valuation fails completely."""
        return ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=Decimal("0"),
            valuation_method="Failed",
            fallback_reason=reason,
            notes=[reason],
        )

    def _stamp_result(
        self,
        result: ValuationResult,
        input_data: ValuationInput | InvoiceAnalysis | None = None,
        item_info: Item | None = None,
    ) -> None:
        """Stamp valuation lineage fields on a result.

        Args:
            result: Valuation result to mutate.
            input_data: Valuation input or invoice analysis used for the decision.
            item_info: Item facts used for duty and valuation context.

        Returns:
            None.

        Raises:
            TypeError: If lineage values cannot be serialised deterministically.
        """
        result.model_provider = self._model_provider
        result.model_id = self._model_id
        result.prompt_sha = self._prompt_sha
        result.taric_version = self._taric_version
        result.decided_at = datetime.now(UTC)
        input_fields: dict[str, object] = {}
        if input_data is not None:
            input_fields["valuation_input"] = input_data
        if item_info is not None:
            input_fields["item"] = {
                "taric_code": _lineage_text(getattr(item_info, "taric_code", None)),
                "country_of_origin": _lineage_text(getattr(item_info, "country_of_origin", None)),
                "description": _lineage_text(getattr(item_info, "description", None)),
            }
        result.decision_id = compute_decision_id(
            domain="valuation",
            input_fields=input_fields,
            result_fields={
                "customs_value": result.customs_value,
                "currency": result.currency,
                "valuation_method": result.valuation_method,
                "fallback_reason": result.fallback_reason,
                "duty_rate": result.duty_rate,
            },
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version=result.taric_version,
            decided_at=result.decided_at,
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
