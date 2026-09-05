"""
Orchestrates the customs valuation process, handling:
1. Invoice analysis (LLM) to extract data and find missing fields.
2. Conversational data collection for missing fields.
3. Method hierarchy execution (Method A -> B -> C).
4. Fallback logic when primary methods fail.
"""

import hashlib
import inspect
import logging
import re
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol, TypeVar

from customs_assistant.core.config import get_config, get_valuation_config
from customs_assistant.core.duty_service import (
    DutyResult,
    TaricDutyLookupOutcome,
    TaricDutyService,
)
from customs_assistant.core.fact_builders import ValuationCanonicalFacts, parse_valuation_date
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import localized_message
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    ConfidenceLevel,
    DutyExpressionParsingReport,
    DutyRateSourceReport,
    EvidenceProvenance,
    ExchangeRateSourceReport,
    InvoiceAnalysis,
    Item,
    LandedCostConfidence,
    QuotaAssumptionReport,
    RateChoiceReport,
    ValuationResult,
    ValuationStep,
)
from customs_assistant.observability import record_metric_tag
from customs_assistant.valuation.audit import CascadeReviewer, LandedCostConfidenceBuilder
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.cascade_review import attach_valuation_cascade_review
from customs_assistant.valuation.eligibility import (
    MethodAEligibilityDecision,
    evaluate_method_a_eligibility,
)
from customs_assistant.valuation.eu_locations import is_eu_location
from customs_assistant.valuation.freight_policy import apply_unsplit_freight_policy
from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    MethodBResult,
    MethodCResult,
)
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.valuation.method_1_transaction_value import (
    TransactionValueCalculator,
    apportion_costs_for_line,
)
from customs_assistant.valuation.method_2_3_identical_similar import IdenticalSimilarGoodsCalculator
from customs_assistant.valuation.method_4_deductive import DeductiveValueCalculator
from customs_assistant.valuation.method_5_computed import ComputedValueCalculator
from customs_assistant.valuation.method_6_fallback import (
    FallbackValueCalculator,
    append_origin_mismatch_warning,
)
from customs_assistant.valuation.method_common import (
    ValuationMethodMetadata,
)
from customs_assistant.valuation.method_common import (
    normalize_country_of_origin as _normalize_country_name_or_code,
)
from customs_assistant.valuation.models import (
    ComputedValueInput,
    DeductiveValueInput,
    MethodCalculationError,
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
    with_language_instruction,
)

logger = logging.getLogger(__name__)
MethodExtractionT = TypeVar("MethodExtractionT", DeductiveValueInput, ComputedValueInput)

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
_TRANSFER_PRICING_USER_PROMPT_BG = (
    "Установена е сделка между свързани лица. "
    "Разполагате ли с валидно трансферно-ценово проучване или документация, "
    "която доказва, че връзката не е повлияла на цената? (Да/Не)"
)
_INCOTERM_CODES = {
    "EXW",
    "FCA",
    "FAS",
    "FOB",
    "CFR",
    "CIF",
    "CPT",
    "CIP",
    "DAP",
    "DPU",
    "DDP",
    "DAT",
}


class ValuationLLMProvider(Protocol):
    """Protocol for LLM providers used by valuation extraction.

    Args:
        prompt: Prompt text to send to the provider.
        temperature: Optional generation temperature.

    Returns:
        Provider-specific JSON object or text response.
    """

    async def generate_json(self, prompt: str, **kwargs: object) -> dict[str, object]:
        """Generate a JSON object from a prompt."""

    async def generate(self, prompt: str, **kwargs: object) -> str:
        """Generate a text response from a prompt."""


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

    return _normalize_country_name_or_code(value)


async def _call_duty_rate_with_warnings(
    duty_service: object,
    taric_code: str,
    origin_country: str,
    language: str | None,
    reference_date: date | None = None,
) -> DutyResult:
    """Call a duty service while tolerating older test fakes without language.

    Args:
        duty_service: Service object exposing ``get_duty_rate_with_warnings``.
        taric_code: TARIC code for the lookup.
        origin_country: Origin country for the lookup.
        language: Optional UI language for user-facing source links.
        reference_date: Optional TARIC reference date.

    Returns:
        Duty result from the service.

    Raises:
        AttributeError: If the duty service lacks the required method.
        TypeError: If the service returns an invalid result or rejects required args.
    """

    lookup = getattr(duty_service, "get_duty_rate_with_warnings")
    accepts_language = False
    accepts_reference_date = False
    if language or reference_date is not None:
        try:
            parameters = inspect.signature(lookup).parameters
            accepts_language = "language" in parameters or any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
            accepts_reference_date = "reference_date" in parameters
        except (TypeError, ValueError):
            accepts_language = True
            accepts_reference_date = True

    kwargs: dict[str, object] = {}
    if accepts_language and language is not None:
        kwargs["language"] = language
    if accepts_reference_date:
        kwargs["reference_date"] = reference_date
    if kwargs:
        return await lookup(taric_code, origin_country, **kwargs)
    return await lookup(taric_code, origin_country)


def _clean_numeric_map(raw_values: object) -> dict[str, float]:
    """Return numeric mapping entries without preserving null placeholders."""

    if not isinstance(raw_values, dict):
        return {}

    cleaned: dict[str, float] = {}
    for raw_key, raw_value in raw_values.items():
        if not isinstance(raw_key, str) or raw_value is None:
            continue
        try:
            cleaned[raw_key] = float(raw_value)
        except (TypeError, ValueError):
            log_safe_event(
                logger,
                logging.WARNING,
                "valuation.llm_numeric_field_invalid",
                content=raw_key,
            )
    return cleaned


def _has_delivery_costs(raw_values: dict[str, float]) -> bool:
    """Return whether extracted additions include freight or insurance costs."""

    delivery_keys = ("transport", "freight", "shipping", "carriage", "delivery", "insurance")
    for key, value in raw_values.items():
        if value <= 0:
            continue
        lowered = key.casefold()
        if any(marker in lowered for marker in delivery_keys):
            return True
    return False


def _optional_float(raw_value: object) -> float | None:
    """Return a positive/zero float from a scalar extraction value."""

    if raw_value is None or isinstance(raw_value, bool):
        return None
    try:
        return float(raw_value)
    except (TypeError, ValueError):
        return None


def _looks_conversational_value(text: str) -> bool:
    """Return whether an extracted scalar includes conversational text."""

    lowered = text.casefold()
    markers = (
        "?",
        "какви данни",
        "какво липсва",
        "липсват",
        "моля",
        "please",
        "provide",
        "what data",
        "missing",
        "do you",
        "can you",
    )
    return any(marker in lowered for marker in markers)


def _clean_extracted_text(value: object) -> str | None:
    """Return a clean scalar text value or None for conversational placeholders."""

    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", value).strip()
    if not text or _looks_conversational_value(text):
        return None
    return text


def _clean_incoterm_value(value: object) -> str | None:
    """Return an Incoterm code without appended conversational text."""

    if not isinstance(value, str):
        return None
    upper = value.strip().upper()
    for code in _INCOTERM_CODES:
        if re.match(rf"^{code}\b", upper):
            return code
    return None if _looks_conversational_value(value) else value.strip() or None


def _clean_currency_value(value: object) -> str | None:
    """Return a three-letter currency code from an extracted scalar."""

    if not isinstance(value, str):
        return None
    match = re.search(r"\b[A-Z]{3}\b", value.strip().upper())
    return match.group(0) if match else None


def _join_missing_fields(fields: list[str]) -> str:
    """Format missing valuation fields for a user-facing prompt."""
    if len(fields) == 1:
        return fields[0]
    if len(fields) == 2:
        return f"{fields[0]} and {fields[1]}"
    return ", ".join(fields[:-1]) + f", and {fields[-1]}"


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


def _transfer_pricing_user_prompt(language: str | None) -> str:
    """Return the transfer-pricing follow-up in the requested language."""

    return _TRANSFER_PRICING_USER_PROMPT_BG if (language or "").lower() == "bg" else TRANSFER_PRICING_USER_PROMPT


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
        llm_provider: ValuationLLMProvider | None = None,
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
        self._method_metadata = ValuationMethodMetadata(
            model_provider=self._model_provider,
            model_id=self._model_id,
            prompt_sha=self._prompt_sha,
            taric_version=self._taric_version,
        )
        self._audit_builder = LandedCostConfidenceBuilder()
        self._cascade_reviewer = CascadeReviewer()
        self._method_1 = TransactionValueCalculator(
            calculator=self.calculator,
            duty_service=self.duty_service,
            audit_builder=self._audit_builder,
            metadata=self._method_metadata,
        )
        self._method_2_3 = IdenticalSimilarGoodsCalculator(
            historical_repo=self.historical_repo,
            currency_service=self.calculator.currency_service,
            method_b_c_days=self._app_config.method_b_c_days,
            metadata=self._method_metadata,
        )
        self._method_4 = DeductiveValueCalculator(
            calculator=self.calculator,
            metadata=self._method_metadata,
        )
        self._method_5 = ComputedValueCalculator(
            calculator=self.calculator,
            metadata=self._method_metadata,
        )
        self._method_6 = FallbackValueCalculator(
            historical_repo=self.historical_repo,
            currency_service=self.calculator.currency_service,
            metadata=self._method_metadata,
        )

    @property
    def llm_provider(self) -> ValuationLLMProvider:
        if not self._llm_provider:
            self._llm_provider = get_llm_provider(self._config)
        return self._llm_provider

    async def analyze_invoice(self, invoice_text: str, language: str = "en") -> InvoiceAnalysis:
        """
        Analyze invoice text using LLM to extract structured data and Identify missing fields.
        """
        prompt = with_language_instruction(
            INVOICE_ANALYSIS_PROMPT.format(invoice_text=invoice_text[:15000]),
            language,
        )  # Truncate if too long

        try:
            response_json = await self.llm_provider.generate_json(prompt, temperature=0.0)
            # Normalize and validate JSON
            missing_fields = response_json.get("missing_fields", [])
            is_related = response_json.get("is_related_party", False)
            base_price = response_json.get("base_price")
            net_goods_value = _optional_float(response_json.get("net_goods_value"))
            tax_vat_amount = _optional_float(response_json.get("tax_vat_amount"))
            invoice_total_payable = _optional_float(response_json.get("invoice_total_payable"))
            invoice_total_includes_tax = response_json.get("invoice_total_includes_tax")
            if not isinstance(invoice_total_includes_tax, bool):
                invoice_total_includes_tax = None
            currency = _clean_currency_value(response_json.get("currency"))
            incoterm = _clean_incoterm_value(response_json.get("incoterm"))
            incoterm_named_place = _clean_extracted_text(response_json.get("incoterm_named_place"))
            detected_additions = _clean_numeric_map(response_json.get("detected_additions", {}))
            detected_deductions = _clean_numeric_map(response_json.get("detected_deductions", {}))

            if net_goods_value is not None and net_goods_value > 0:
                base_price = net_goods_value
            elif (
                invoice_total_payable is not None
                and invoice_total_payable > 0
                and tax_vat_amount is not None
                and tax_vat_amount > 0
                and invoice_total_includes_tax is not False
                and invoice_total_payable > tax_vat_amount
            ):
                base_price = invoice_total_payable - tax_vat_amount
                net_goods_value = base_price
                invoice_total_includes_tax = True
            elif (
                invoice_total_payable is not None
                and invoice_total_includes_tax is True
                and net_goods_value is None
                and tax_vat_amount is None
            ):
                base_price = None
                if "VAT-exclusive invoice value" not in missing_fields:
                    missing_fields.append("VAT-exclusive invoice value")

            try:
                base_price_missing = base_price is None or float(base_price) <= 0
            except (TypeError, ValueError):
                base_price = None
                base_price_missing = True

            if base_price_missing and "Total Invoice Value" not in missing_fields:
                missing_fields.append("Total Invoice Value")

            if not currency and "Currency" not in missing_fields:
                missing_fields.append("Currency")

            if not incoterm and _has_delivery_costs(detected_additions) and "Incoterm" not in missing_fields:
                missing_fields.append("Incoterm")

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

            confidence = ConfidenceLevel.HIGH if not missing_fields else ConfidenceLevel.MEDIUM
            analysis = InvoiceAnalysis(
                base_price=base_price,
                net_goods_value=net_goods_value,
                tax_vat_amount=tax_vat_amount,
                invoice_total_payable=invoice_total_payable,
                invoice_total_includes_tax=invoice_total_includes_tax,
                currency=currency,
                invoice_date=invoice_date_raw,
                incoterm=incoterm,
                incoterm_named_place=incoterm_named_place,
                detected_additions=detected_additions,
                detected_deductions=detected_deductions,
                is_related_party=is_related,
                quantity=response_json.get("quantity"),
                unit=response_json.get("unit"),
                commercial_level=response_json.get("commercial_level"),
                missing_fields=missing_fields,
                source_provenance=[
                    EvidenceProvenance(
                        source_document="invoice_text",
                        source_type="llm_extraction",
                        field_path="invoice_analysis",
                        excerpt=invoice_text[:500],
                        confidence=0.9 if confidence == ConfidenceLevel.HIGH else 0.7,
                    )
                ],
                confidence=confidence,
            )
            return self._stamp_invoice_analysis(analysis, invoice_text[:15000])
        except Exception as e:
            log_safe_event(logger, logging.ERROR, "valuation.invoice_analysis_failed", error=e)
            analysis = InvoiceAnalysis(
                missing_fields=[
                    localized_message("valuation.invoice_analysis_failed", language)
                ],
                source_provenance=[
                    EvidenceProvenance(
                        source_document="invoice_text",
                        source_type="llm_extraction_failed",
                        field_path="invoice_analysis",
                        excerpt=invoice_text[:500],
                        confidence=0.0,
                    )
                ],
                confidence=ConfidenceLevel.LOW,
            )
            return self._stamp_invoice_analysis(analysis, invoice_text[:15000])

    def _stamp_invoice_analysis(
        self,
        analysis: InvoiceAnalysis,
        invoice_text: str,
    ) -> InvoiceAnalysis:
        """Stamp invoice extraction lineage for audit tracing.

        Args:
            analysis: Parsed invoice extraction result.
            invoice_text: Invoice OCR/text sent to the LLM.

        Returns:
            The same analysis object with lineage fields populated.

        Raises:
            TypeError: If lineage fields contain unsupported values.
        """

        analysis.model_provider = self._model_provider
        analysis.model_id = self._model_id
        analysis.prompt_sha = self._prompt_sha
        analysis.taric_version = self._taric_version
        analysis.decided_at = datetime.now(UTC)
        analysis.decision_id = compute_decision_id(
            domain="invoice-analysis",
            input_fields={
                "invoice_text": invoice_text,
            },
            result_fields={
                "base_price": analysis.base_price,
                "currency": analysis.currency,
                "invoice_date": analysis.invoice_date,
                "quantity": analysis.quantity,
                "unit": analysis.unit,
                "incoterm": analysis.incoterm,
                "incoterm_named_place": analysis.incoterm_named_place,
                "detected_additions": analysis.detected_additions,
                "detected_deductions": analysis.detected_deductions,
                "missing_fields": analysis.missing_fields,
                "is_related_party": analysis.is_related_party,
                "commercial_level": analysis.commercial_level,
                "manual_customs_value": analysis.manual_customs_value,
                "manual_method_details": analysis.manual_method_details,
                "confidence": analysis.confidence,
            },
            model_id=analysis.model_id,
            prompt_sha=analysis.prompt_sha,
            content_version=analysis.taric_version,
            decided_at=analysis.decided_at,
        )
        return analysis

    @staticmethod
    def _try_parse_date(date_str: str) -> date | None:
        """Attempt to parse a date string in common formats."""
        return parse_valuation_date(date_str)

    async def assess_relationship_justification(
        self,
        user_justification: str,
        language: str = "en",
    ) -> dict[str, object]:
        """
        Assess whether a related-party relationship EXISTS using LLM.

        Per VAL-302: The LLM only classifies whether a relationship exists (subsidiaries,
        shared directors, etc.). It does NOT judge whether the relationship influenced the
        price — that legal determination rests on the user's Yes/No response regarding a
        transfer pricing study.
        """
        prompt = with_language_instruction(
            RELATIONSHIP_ASSESSMENT_PROMPT.format(user_response=user_justification),
            language,
        )
        try:
            return await self.llm_provider.generate_json(prompt)
        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "valuation.relationship_assessment_failed",
                error=e,
            )
            return {
                "is_related": True,
                "confidence": "low",
                "relationship_type": "unknown",
                "reasoning": localized_message(
                    "valuation.relationship_assessment_failed",
                    language,
                ),
            }

    async def generate_clarification_question(
        self,
        analysis: InvoiceAnalysis,
        context_summary: str = "",
        language: str = "en",
    ) -> str:
        """
        Generate a conversational question to ask the user for missing information.
        """
        if not analysis.missing_fields:
            return ""

        prompt = with_language_instruction(
            CLARIFICATION_PROMPT.format(
                missing_fields=", ".join(
                    self._friendly_missing_field(field, language)
                    for field in analysis.missing_fields
                ),
                context_summary=context_summary,
            ),
            language,
        )

        try:
            question = await self.llm_provider.generate(prompt, temperature=0.0)
            if self._generated_question_ignores_language(question, language):
                missing = ", ".join(
                    self._friendly_missing_field(field, language)
                    for field in analysis.missing_fields
                )
                return f"Моля, предоставете следната липсваща информация: {missing}"
            return question
        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "valuation.clarification_generation_failed",
                error=e,
            )
            missing = ", ".join(
                self._friendly_missing_field(field, language)
                for field in analysis.missing_fields
            )
            if (language or "").lower() == "bg":
                return f"Моля, предоставете следната липсваща информация: {missing}"
            return f"Please provide the following missing information: {missing}"

    @staticmethod
    def _friendly_missing_field(field: str, language: str = "en") -> str:
        """Return a user-facing missing-field label for Valuation chat."""

        is_bg = (language or "").lower() == "bg"
        text = str(field or "")
        lowered = text.casefold()
        mappings = (
            ("incoterm_named_place", "място/пристанище по Incoterm" if is_bg else "destination port or place named in the Incoterm"),
            ("country_of_origin", "държава на произход" if is_bg else "country of origin"),
            ("държава на произход", "държава на произход" if is_bg else "country of origin"),
            ("страна на произход", "държава на произход" if is_bg else "country of origin"),
            ("invoice_date", "дата на фактурата" if is_bg else "invoice date"),
            ("invoice date", "дата на фактурата" if is_bg else "invoice date"),
            ("дата на фактурата", "дата на фактурата" if is_bg else "invoice date"),
            ("invoice_value", "стойност по фактурата" if is_bg else "invoice value"),
            ("total invoice value", "стойност по фактурата" if is_bg else "invoice value"),
            ("base_price", "стойност по фактурата" if is_bg else "invoice value"),
            ("стойност по фактура", "стойност по фактурата" if is_bg else "invoice value"),
            ("фактурна стойност", "стойност по фактурата" if is_bg else "invoice value"),
            ("транспорт", "транспорт до границата на ЕС" if is_bg else "freight to the EU border"),
            ("навло", "транспорт до границата на ЕС" if is_bg else "freight to the EU border"),
            ("застраховка", "застраховка" if is_bg else "insurance"),
            ("currency", "валута" if is_bg else "currency"),
            ("related_party_justification", "обосновка за свързани лица" if is_bg else "related-party price support"),
            ("method_d_data", "данни за Метод D" if is_bg else "Method D data"),
            ("method_e_data", "данни за Метод E" if is_bg else "Method E data"),
        )
        for token, label in mappings:
            if token in lowered:
                return label
        cleaned = re.sub(r"\b(?:REQUIRES_MORE_INFO|BLOCKED)\s*:\s*", "", text, flags=re.IGNORECASE)
        return cleaned.replace("_", " ").strip()

    @staticmethod
    def _generated_question_ignores_language(
        question: object,
        language: str | None,
    ) -> bool:
        """Return whether an LLM-generated valuation prompt ignored Bulgarian mode."""

        if (language or "").strip().lower() != "bg":
            return False
        text = str(question or "").strip()
        if not text or re.search(r"[А-Яа-я]", text):
            return False
        lowered = text.casefold()
        markers = (
            "please ",
            "what ",
            "which ",
            "do you ",
            "could you ",
            "provide ",
            "invoice",
            "customs value",
        )
        return "?" in text or any(marker in lowered for marker in markers)

    @staticmethod
    def _base_price_update_is_label_conflict(user_response: str) -> bool:
        """Return whether labelled additions were likely mistaken for base price."""

        invoice_terms = (
            "invoice value",
            "total invoice value",
            "base price",
            "стойност по фактура",
            "фактурна стойност",
            "сума по фактура",
        )
        addition_terms = (
            "freight",
            "transport",
            "shipping",
            "insurance",
            "assist",
            "assists",
            "royalty",
            "royalties",
            "транспорт",
            "навло",
            "превоз",
            "застраховка",
            "инструменти",
            "матрици",
            "роялти",
            "лицензионна такса",
        )
        amount_pattern = r"\d{1,3}(?:[\s,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
        has_invoice_amount = False
        has_addition_amount = False
        for match in re.finditer(amount_pattern, user_response, flags=re.IGNORECASE):
            window = user_response[max(match.start() - 48, 0): min(match.end() + 48, len(user_response))].casefold()
            if any(term in window for term in invoice_terms):
                has_invoice_amount = True
            if any(term in window for term in addition_terms):
                has_addition_amount = True
        return has_addition_amount and not has_invoice_amount

    async def collect_missing_data(
        self,
        analysis: InvoiceAnalysis,
        user_response: str,
        language: str = "en",
    ) -> ValuationInput:
        """
        Update analysis with data extracted from user's response.
        """
        prompt = with_language_instruction(
            MISSING_DATA_EXTRACTION_PROMPT.format(user_response=user_response),
            language,
        )

        try:
            updates = await self.llm_provider.generate_json(prompt, temperature=0.0)

            # Prepare update dictionary
            update_data = {}
            for field in [
                "base_price",
                "net_goods_value",
                "tax_vat_amount",
                "invoice_total_payable",
                "invoice_total_includes_tax",
                "currency",
                "invoice_date",
                "incoterm",
                "incoterm_named_place",
                "quantity",
                "unit",
                "is_related_party",
                "manual_customs_value",
                "manual_method_details",
            ]:
                value = updates.get(field)
                if value is None:
                    continue
                if field == "base_price" and self._base_price_update_is_label_conflict(user_response):
                    logger.warning("Ignoring base_price update because user supplied labelled valuation additions")
                    continue
                if field == "currency":
                    value = _clean_currency_value(value)
                elif field == "incoterm":
                    value = _clean_incoterm_value(value)
                elif field == "incoterm_named_place":
                    value = _clean_extracted_text(value)
                elif field in {"invoice_date", "unit", "manual_method_details"}:
                    value = _clean_extracted_text(value)
                if value is not None:
                    update_data[field] = value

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
            val_input.source_provenance.append(
                EvidenceProvenance(
                    source_type="llm_extraction",
                    field_path="valuation.collect_missing_data",
                    excerpt=user_response[:500],
                    confidence=0.75,
                )
            )

            # --- Related Party Assessment Logic ---
            # VAL-302: The LLM only classifies whether a relationship EXISTS.
            # If one exists, we pause and ask the user for a transfer pricing study.
            # The legal burden is on the user's Yes/No, not on the LLM's assessment.
            if updated_analysis.is_related_party:
                logger.info("Classifying related-party relationship...")
                assessment = await self.assess_relationship_justification(user_response, language=language)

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
                        _transfer_pricing_user_prompt(language),
                        valuation_input=val_input,
                    )
                else:
                    val_input.relationship_justified = True
                    val_input.warnings.append(f"Relationship classification: Determined not related ({reasoning})")

            if val_input.base_price <= 0:
                raise ValueError(
                    localized_message("valuation.base_price_blocked", language)
                )

            return val_input

        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "valuation.missing_data_collection_failed",
                error=e,
            )
            if "BLOCKED" in str(e) or isinstance(e, TransferPricingRequiredError):
                raise
            raise ValueError(
                localized_message(
                    "valuation.missing_data_failed",
                    language,
                    error=str(e),
                )
            ) from e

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
        policy = apply_unsplit_freight_policy(
            freight_to_eu_border=(
                val_input.freight_to_eu_border
                if val_input.freight_to_eu_border is not None
                else transport.freight_to_eu_border
            ),
            freight_internal_eu=(
                val_input.freight_internal_eu
                if val_input.freight_internal_eu is not None
                else transport.freight_internal_eu
            ),
            freight_split_detected=transport.freight_split_detected,
            freight_total=transport.total_amount,
        )
        val_input.freight_to_eu_border = policy.freight_to_eu_border
        val_input.freight_internal_eu = policy.freight_internal_eu
        if policy.freight_split_detected:
            val_input.freight_split_detected = True
        for warning in policy.warnings:
            if warning not in val_input.warnings:
                val_input.warnings.append(warning)
        if policy.requires_review:
            val_input.requires_human_review = True
        if (
            policy.assumption_code
            and policy.assumption_code not in val_input.review_required_assumptions
        ):
            val_input.review_required_assumptions.append(policy.assumption_code)

        return val_input

    async def calculate_from_reconciliation(
        self,
        reconciliation_result: "ReconciliationResult",  # noqa: F821
        analysis: InvoiceAnalysis,
        item_info: "Item",
        strict_missing_data: bool = False,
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
                    (
                        "Transport data merged: freight_to_eu_border_present=%s, "
                        "freight_internal_eu_present=%s, split_detected=%s"
                    ),
                    transport.freight_to_eu_border is not None,
                    transport.freight_internal_eu is not None,
                    transport.freight_split_detected,
                )
                logger.debug(
                    "Transport data merged raw freight_to_eu_border=%s freight_internal_eu=%s split_detected=%s",
                    transport.freight_to_eu_border,
                    transport.freight_internal_eu,
                    transport.freight_split_detected,
                )
            except Exception as e:
                error_type = type(e).__name__
                logger.warning(
                    "Failed to merge transport data: reason=%s proceeding_without_transport_data",
                    error_type,
                )
                logger.debug("Failed to merge transport data raw exception", exc_info=True)
                val_input.warnings.append(
                    f"Transport invoice data could not be applied: {error_type}"
                )

        return await self.calculate(
            val_input,
            item_info,
            strict_missing_data=strict_missing_data,
        )

    @staticmethod
    def _missing_explicit_costs(val_input: ValuationInput) -> list[str]:
        """Return valuation cost inputs that must be provided explicitly."""
        if not val_input.incoterm:
            return []

        incoterm = val_input.incoterm.upper()
        missing: list[str] = []
        has_freight = (
            val_input.freight_to_eu_border is not None
            or val_input.additions.transport_to_border > 0
        )
        has_insurance = (
            val_input.insurance_cost is not None
            or val_input.additions.insurance > 0
        )

        if incoterm in {"EXW", "FOB", "FCA", "FAS"} and not has_freight:
            missing.append("freight cost to the EU border")

        if incoterm in {"EXW", "FOB", "FCA", "FAS", "CFR", "CPT"} and not has_insurance:
            missing.append("insurance cost")

        if incoterm in {"CIF", "CIP"}:
            named_place = val_input.incoterm_named_place
            if named_place and not is_eu_location(named_place):
                if not has_freight:
                    missing.append("freight cost to the EU border")
                if not has_insurance:
                    missing.append("insurance cost")

        return missing

    def _create_valuation_input(self, analysis: InvoiceAnalysis) -> ValuationInput:
        """Construct ValuationInput from InvoiceAnalysis."""
        try:
            return ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()
        except ValueError as exc:
            message = str(exc)
            if "invoice date" in message.lower():
                raise ValueError(
                    "BLOCKED: Invoice date could not be determined. "
                    "Please provide the invoice date (YYYY-MM-DD). "
                    "This is required for exchange rate determination and historical value matching."
                ) from exc
            raise

    async def calculate(
        self,
        input_data: ValuationInput | InvoiceAnalysis,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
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

        if strict_missing_data:
            missing_details = self._missing_explicit_costs(val_input)
            if missing_details:
                raise ValueError(
                    "BLOCKED: The valuation flow still needs explicit "
                    f"{_join_missing_fields(missing_details)}. "
                    "Please provide these details before we calculate the customs value."
                )

        strict_method_a = strict_missing_data or val_input.valuation_execution_mode == "batch_filing"
        method_a_eligibility = evaluate_method_a_eligibility(
            val_input,
            strict=strict_method_a,
        )
        strict_method_a_blockers: list[str] = []
        strict_method_a_reason: str | None = None
        if method_a_eligibility.resale_proceeds_value is not None:
            val_input.additions.resale_proceeds = method_a_eligibility.resale_proceeds_value
        if method_a_eligibility.status == "not_applicable":
            result = self._create_method_a_eligibility_result(val_input, method_a_eligibility)
            attach_valuation_cascade_review(result, val_input, item_info=item_info)
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            self._stamp_result(result, val_input, item_info)
            return result
        if method_a_eligibility.status == "requires_more_info" and strict_method_a:
            strict_method_a_blockers = list(method_a_eligibility.missing_information)
            strict_method_a_reason = (
                method_a_eligibility.reason
                or "REQUIRES_MORE_INFO: Method A eligibility must be confirmed before filing."
            )
        for warning in method_a_eligibility.warnings:
            if warning not in val_input.warnings:
                val_input.warnings.append(warning)
        pre_method_a_blockers = {
            "buyer_restrictions_present",
            "related_party_justification",
        }
        if strict_method_a_reason is not None and any(
            blocker in pre_method_a_blockers for blocker in strict_method_a_blockers
        ):
            result = self._create_requires_input_result(
                val_input,
                strict_method_a_blockers,
                strict_method_a_reason,
            )
            for warning in val_input.warnings:
                note = f"WARNING: {warning}" if not warning.startswith("WARNING:") else warning
                if note not in result.notes:
                    result.notes.append(note)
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
        if val_input.calculation_blockers:
            result = self._create_requires_input_result(
                val_input,
                val_input.calculation_blockers,
                (
                    "REQUIRES_MORE_INFO: The valuation flow still needs explicit "
                    f"{_join_missing_fields(val_input.calculation_blockers)} before "
                    "a filing-ready customs value can be calculated."
                ),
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

        # VAL-106: Track whether the base price required human input
        price_manually_provided = val_input.requires_human_review

        # --- Method A: Transaction Value ---
        logger.info("Attempting Method A (Transaction Value)...")
        core_result: ValuationResult | None = None
        method_1_result = await self._method_1.calculate(val_input)
        if isinstance(method_1_result, ValuationResult):
            core_result = method_1_result
        elif isinstance(method_1_result, MethodCalculationError):
            result = self._create_method_calculation_error_result(val_input, method_1_result)
            attach_valuation_cascade_review(result, val_input, item_info=item_info)
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            self._stamp_result(result, val_input, item_info)
            return result
        elif not isinstance(method_1_result, MethodNotApplicable):
            result = self._create_method_calculation_error_result(
                val_input,
                MethodCalculationError(
                    method="Method A",
                    error_code="method_a_unsupported_result_type",
                    message=(
                        "Method A returned unsupported result type: "
                        f"{type(method_1_result).__name__}"
                    ),
                    retryable=False,
                    exception_type=type(method_1_result).__name__,
                ),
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

        # --- Methods B/C: Identical and Similar Goods ---
        method_b_c_missing_origin = False
        if not core_result:
            self._method_2_3.method_b_c_days = self._app_config.method_b_c_days
            historical_result = await self._method_2_3.calculate(val_input, item_info)
            core_result = historical_result.result
            method_b_c_missing_origin = historical_result.missing_origin

        # --- Method D/E: Determine order per UCC Art. 74(1) ---
        # When Methods A/B/C fail, the orchestrator returns a typed
        # requires-input result with next_required_method populated.
        if not core_result:
            if val_input.reverse_d_e:
                logger.info("Method order: E applied before D per declarant request (UCC Art. 74(1)).")
                core_result = self._create_method_data_required_result(
                    val_input,
                    "E",
                    method_b_c_missing_origin=method_b_c_missing_origin,
                )
            else:
                core_result = self._create_method_data_required_result(
                    val_input,
                    "D",
                    method_b_c_missing_origin=method_b_c_missing_origin,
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
        if (
            method_a_eligibility.status == "requires_more_info"
            and not strict_method_a
            and core_result.valuation_method == "Method A - Transaction Value"
        ):
            core_result.review_required = True
            if core_result.finality in {None, "final"}:
                core_result.finality = "requires_review"
            for missing in method_a_eligibility.missing_information:
                if missing not in core_result.missing_information:
                    core_result.missing_information.append(missing)
            for warning in method_a_eligibility.warnings:
                note = f"WARNING: {warning}" if not warning.startswith("WARNING:") else warning
                if note not in core_result.notes:
                    core_result.notes.append(note)

        if core_result.next_required_method is not None:
            attach_valuation_cascade_review(core_result, val_input, item_info=item_info)
            self._attach_landed_cost_confidence(
                core_result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            self._stamp_result(core_result, val_input, item_info)
            record_metric_tag("valuation.method_selected", core_result.valuation_method)
            return core_result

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
        if (
            strict_method_a_reason is not None
            and core_result.valuation_method == "Method A - Transaction Value"
        ):
            core_result.review_required = True
            core_result.finality = "requires_input"
            core_result.fallback_reason = strict_method_a_reason
            if strict_method_a_reason not in core_result.notes:
                core_result.notes.append(strict_method_a_reason)
            if strict_method_a_reason not in core_result.calculation_blockers:
                core_result.calculation_blockers.append(strict_method_a_reason)
            for missing in strict_method_a_blockers:
                if missing not in core_result.missing_information:
                    core_result.missing_information.append(missing)
                if missing not in core_result.calculation_blockers:
                    core_result.calculation_blockers.append(missing)
        attach_valuation_cascade_review(core_result, val_input, item_info=item_info)
        self._stamp_result(core_result, val_input, item_info)
        record_metric_tag("valuation.method_selected", core_result.valuation_method)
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

        calculation = await self._method_1.maybe_calculate_ddp_reverse_value(val_input, item_info)
        return calculation.result if calculation is not None else None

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

        return self._method_1._create_ddp_review_result(
            val_input,
            item_info,
            missing_fields=missing_fields,
            reason=reason,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )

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
        result = await self._method_4.calculate(val_input, deductive_input)

        if result.next_required_method == "D" or result.valuation_method in {METHOD_AWAITING_D, "Failed"}:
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
            record_metric_tag("valuation.method_selected", result.valuation_method)
            return result

        result = await self._enrich_with_duty_for_input(result, item_info, val_input)
        attach_valuation_cascade_review(
            result,
            val_input,
            item_info=item_info,
            deductive_input=deductive_input,
        )
        self._stamp_result(result, val_input, item_info)
        record_metric_tag("valuation.method_selected", result.valuation_method)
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
        result = await self._method_5.calculate(val_input, computed_input)

        result = await self._enrich_with_duty_for_input(result, item_info, val_input)
        attach_valuation_cascade_review(
            result,
            val_input,
            item_info=item_info,
            computed_input=computed_input,
        )
        self._stamp_result(result, val_input, item_info)
        record_metric_tag("valuation.method_selected", result.valuation_method)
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
        core_result = await self._method_6.calculate(val_input, item_info)
        core_result = await self._enrich_with_duty_for_input(core_result, item_info, val_input)
        attach_valuation_cascade_review(core_result, val_input, item_info=item_info)
        self._stamp_result(core_result, val_input, item_info)
        record_metric_tag("valuation.method_selected", core_result.valuation_method)
        return core_result

    async def extract_method_d_data(
        self,
        user_response: str,
        language: str = "en",
    ) -> DeductiveValueInput:
        """Extract Method D (Deductive Value) data from user's free-text response."""
        prompt = with_language_instruction(
            METHOD_D_EXTRACTION_PROMPT.format(user_response=user_response),
            language,
        )
        response = await self.llm_provider.generate_json(prompt, temperature=0.0)

        # Ensure required fields have sensible defaults
        if response.get("eu_unit_selling_price") is None:
            raise ValueError(
                "Could not extract EU resale price from your response. Please provide the unit selling price in the EU."
            )

        fields = {k: v for k, v in response.items() if v is not None}
        if "currency" in fields:
            cleaned_currency = _clean_currency_value(fields["currency"])
            if cleaned_currency is not None:
                fields["currency"] = cleaned_currency
        fields["source_provenance"] = [
            EvidenceProvenance(
                source_type="llm_extraction",
                field_path="valuation.method_d",
                excerpt=user_response[:500],
                confidence=0.75,
            )
        ]
        extracted = DeductiveValueInput(**fields)
        return self._stamp_method_extraction(
            extracted,
            domain="method-d-extraction",
            prompt_template=METHOD_D_EXTRACTION_PROMPT,
            field_path="valuation.method_d",
            user_response=user_response,
        )

    async def extract_method_e_data(
        self,
        user_response: str,
        language: str = "en",
    ) -> ComputedValueInput:
        """Extract Method E (Computed Value) data from user's free-text response."""
        prompt = with_language_instruction(
            METHOD_E_EXTRACTION_PROMPT.format(user_response=user_response),
            language,
        )
        response = await self.llm_provider.generate_json(prompt, temperature=0.0)

        if response.get("cost_of_materials") is None:
            raise ValueError(
                "Could not extract cost of materials from your response. Please provide the material cost."
            )

        fields = {k: v for k, v in response.items() if v is not None}
        if "currency" in fields:
            cleaned_currency = _clean_currency_value(fields["currency"])
            if cleaned_currency is not None:
                fields["currency"] = cleaned_currency
        fields["source_provenance"] = [
            EvidenceProvenance(
                source_type="llm_extraction",
                field_path="valuation.method_e",
                excerpt=user_response[:500],
                confidence=0.75,
            )
        ]
        extracted = ComputedValueInput(**fields)
        return self._stamp_method_extraction(
            extracted,
            domain="method-e-extraction",
            prompt_template=METHOD_E_EXTRACTION_PROMPT,
            field_path="valuation.method_e",
            user_response=user_response,
        )

    def _stamp_method_extraction(
        self,
        extracted: MethodExtractionT,
        *,
        domain: str,
        prompt_template: str,
        field_path: str,
        user_response: str,
    ) -> MethodExtractionT:
        """Stamp Method D/E free-text extraction lineage.

        Args:
            extracted: Parsed Method D or Method E input.
            domain: Decision-id domain prefix.
            prompt_template: Prompt template used for extraction.
            field_path: Canonical valuation field path for the extraction.
            user_response: Free-text response sent to the LLM.

        Returns:
            The same extracted input with audit lineage fields populated.

        Raises:
            TypeError: If lineage values cannot be deterministically hashed.
        """

        extracted.model_provider = self._model_provider
        extracted.model_id = self._model_id
        extracted.prompt_sha = hashlib.sha256(prompt_template.encode("utf-8")).hexdigest()[:12]
        extracted.taric_version = self._taric_version
        extracted.decided_at = datetime.now(UTC)
        lineage_fields = {
            "decision_id",
            "model_provider",
            "model_id",
            "prompt_sha",
            "taric_version",
            "decided_at",
            "source_provenance",
        }
        extracted.decision_id = compute_decision_id(
            domain=domain,
            input_fields={
                "field_path": field_path,
                "user_response": user_response,
            },
            result_fields=extracted.model_dump(mode="json", exclude=lineage_fields),
            model_id=extracted.model_id,
            prompt_sha=extracted.prompt_sha,
            content_version=extracted.taric_version,
            decided_at=extracted.decided_at,
        )
        return extracted

    async def _convert_to_eur(self, amount: Decimal, currency: str, invoice_date: date) -> Decimal:
        """Convert an amount to EUR using the calculator's currency service."""
        if currency == "EUR":
            return amount
        try:
            if self.calculator.currency_service:
                return await self.calculator.currency_service.to_eur(amount, currency, invoice_date)
        except Exception as e:
            log_safe_event(
                logger,
                logging.WARNING,
                "valuation.currency_conversion_failed",
                content=currency,
                error=e,
            )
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

        taric_code = _item_text(item_info, "taric_code")
        product_origin_country = _normalize_country_of_origin(
            _item_text(item_info, "country_of_origin")
        )
        duty_lookup_country = (
            _normalize_country_of_origin(_item_text(item_info, "duty_treatment_country"))
            or product_origin_country
        )
        language = _item_text(item_info, "language")

        if not taric_code:
            result.duty_rate = None
            result.duty_amount = None
            result.total_landed_cost = None
            result.notes.append(
                "BLOCKED: A 10-digit TARIC code is required for duty calculation. "
                "Cannot produce a compliant calculation without it."
            )
            self._attach_landed_cost_confidence(
                result,
                item_info,
                val_input,
                duty_lookup_attempted=False,
            )
            return result

        if not duty_lookup_country:
            result.duty_rate = None
            result.duty_amount = None
            result.total_landed_cost = None
            result.notes.append(
                "BLOCKED: Country of origin or duty treatment country is required for duty calculation. "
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
            duty_result = await _call_duty_rate_with_warnings(
                self.duty_service,
                taric_code,
                duty_lookup_country,
                language,
                reference_date=val_input.invoice_date if val_input is not None else None,
            )
            if not isinstance(duty_result, DutyResult):
                raise TypeError("Duty service returned an invalid duty result.")
            duty_rate_float = duty_result.rate
            if duty_result.selected_measure is not None:
                result.duty_measure_type_id = duty_result.selected_measure.measure_type_id
                result.duty_measure_description = duty_result.selected_measure.description
                result.duty_measure_regulation_id = duty_result.selected_measure.regulation_id
                result.duty_measure_valid_from = duty_result.selected_measure.valid_from
                result.duty_measure_valid_to = duty_result.selected_measure.valid_to

            # Surface regulatory warnings (ADD/CVD, quotas, prohibitions)
            if duty_result.warnings:
                result.regulatory_warnings = duty_result.warnings
                result.measure_risks = duty_result.measure_risks or [
                    warning.to_measure_risk() for warning in duty_result.warnings
                ]
                for w in duty_result.warnings:
                    msg = (
                        f"WARNING: {w.label} (measure type {w.measure_type_id}) applies to "
                        f"TARIC {taric_code} / Duty area {duty_lookup_country}"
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
                        f"Specific duty detected for TARIC {taric_code}, Duty area {duty_lookup_country}: "
                        f"{display}. {guidance_suffix}"
                    )
                else:
                    # Fallback: no structured expression parsed
                    result.duty_rate = Decimal("-1")
                    result.duty_amount = None
                    result.total_landed_cost = None
                    result.notes.append(
                        f"WARNING: Non-percentage (specific) duty detected for TARIC {taric_code}, "
                        f"Duty area {duty_lookup_country}. Manual duty calculation required."
                    )
            elif duty_rate_float is not None:
                result.duty_rate = Decimal(str(duty_rate_float))
                result.duty_amount = result.customs_value * (result.duty_rate / Decimal("100"))
                result.total_landed_cost = result.customs_value + result.duty_amount
                measure_note = ""
                if result.duty_measure_description:
                    measure_note = f", Measure {result.duty_measure_description}"
                result.notes.append(
                    f"Duty Rate: {result.duty_rate}% "
                    f"(TARIC {taric_code}, Duty area {duty_lookup_country}{measure_note})"
                )
            else:
                result.duty_rate = None
                result.duty_amount = None
                result.total_landed_cost = None
                if duty_result.lookup_outcome is TaricDutyLookupOutcome.NO_MEASURE:
                    result.notes.append(
                        "BLOCKED: TARIC returned no import-duty measure for "
                        f"TARIC {taric_code}, duty area {duty_lookup_country}. "
                        "This is not the same as a non-declarable code."
                    )
                elif duty_result.lookup_outcome is TaricDutyLookupOutcome.PRECONDITION_FAILURE:
                    result.notes.append(
                        f"BLOCKED: TARIC code {taric_code} is not declarable; "
                        "duty measure lookup was skipped."
                    )
                else:
                    result.notes.append(
                        "BLOCKED: TARIC duty lookup returned no result. This may indicate a network "
                        "error or a specific/compound duty that requires "
                        "manual determination. Cannot produce a compliant landed cost without a "
                        "confirmed duty rate."
                    )

        except Exception as e:
            log_safe_event(logger, logging.WARNING, "valuation.duty_calculation_failed", error=e)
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

        self._audit_builder.attach(
            result,
            item_info,
            val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
            duty_error=duty_error,
        )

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

        return self._audit_builder.build(
            result=result,
            item_info=item_info,
            val_input=val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
            duty_error=duty_error,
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

        return self._audit_builder._build_duty_rate_source(
            result,
            item_info,
            duty_result,
            duty_lookup_attempted,
            duty_error,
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

        return self._audit_builder._build_duty_expression_parsing(
            result,
            duty_result,
            duty_lookup_attempted,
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

        return self._audit_builder._build_exchange_rate_source(result, val_input)

    def _build_quota_assumptions(self, result: ValuationResult) -> QuotaAssumptionReport:
        """Build quota assumption metadata.

        Args:
            result: Valuation result being reported.

        Returns:
            Structured quota assumption report.

        Raises:
            ValueError: If quota metadata cannot be validated.
        """

        return self._audit_builder._build_quota_assumptions(result)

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

        return self._audit_builder._build_rate_choice(result, item_info, quota_assumptions)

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

        return LandedCostConfidenceBuilder._landed_cost_summary(status, calculation_confidence, unresolved)

    def _convert_historical_result(
        self,
        historical_result: MethodBResult | MethodCResult,
        target_currency: str = "EUR",
        invoice_date: date | None = None,
        query_qty: Decimal | None = None,
        query_unit: str | None = None,
    ) -> ValuationResult:
        """Convert a historical finding into a valuation result, handling currency conversion."""

        return self._method_2_3.convert_historical_result(
            historical_result,
            target_currency,
            invoice_date,
            query_qty=query_qty,
            query_unit=query_unit,
        )

    def _append_origin_mismatch_warning(
        self,
        result: ValuationResult,
        matched_record: HistoricalGoodRecord,
        item_info: Item,
    ) -> None:
        """Append a warning if Method F matched a record from a different country of origin."""
        append_origin_mismatch_warning(result, matched_record, item_info)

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

        return apportion_costs_for_line(val_input, line_index=line_index)

    def _create_requires_input_result(
        self,
        val_input: ValuationInput,
        missing_information: list[str],
        reason: str,
    ) -> ValuationResult:
        """Create a typed requires-input valuation result.

        Args:
            val_input: Valuation input that could not be finalised.
            missing_information: Stable field keys still required.
            reason: Reviewer-facing blocker reason.

        Returns:
            Valuation result with finality and blocker fields populated.

        Raises:
            None.
        """

        blockers = [reason]
        for missing in missing_information:
            if missing not in blockers:
                blockers.append(missing)
        return ValuationResult(
            transaction_value=val_input.base_price,
            currency=val_input.currency,
            customs_value=Decimal("0"),
            # Keep the Article 70 transaction-value base visible without
            # allowing downstream filing logic to treat it as final before
            # required Article 71 additions are supplied.
            provisional_customs_value=val_input.base_price,
            valuation_method="Requires More Information",
            fallback_reason=reason,
            confidence=ConfidenceLevel.LOW,
            notes=[reason],
            is_related_party=val_input.buyer_seller_related,
            finality="requires_input",
            missing_information=list(dict.fromkeys(missing_information)),
            review_required=True,
            calculation_blockers=blockers,
        )

    def _create_method_calculation_error_result(
        self,
        val_input: ValuationInput,
        error: MethodCalculationError,
    ) -> ValuationResult:
        """Create a blocked valuation result for operational method failures.

        Args:
            val_input: Valuation input used by the failed method.
            error: Typed method calculation error.

        Returns:
            Blocked valuation result that must not cascade to other methods.

        Raises:
            None.
        """

        reason = (
            f"BLOCKED: {error.method} operational failure "
            f"({error.error_code}): {error.message}"
        )
        blockers = [
            "method_a_operational_error",
            error.error_code,
            error.exception_type,
            error.message,
        ]
        return ValuationResult(
            transaction_value=val_input.base_price,
            currency=val_input.currency,
            customs_value=Decimal("0"),
            valuation_method=f"{error.method} Operational Error",
            fallback_reason=reason,
            confidence=ConfidenceLevel.LOW,
            notes=[
                reason,
                f"Retryable: {str(error.retryable).lower()}",
            ],
            is_related_party=val_input.buyer_seller_related,
            finality="blocked",
            review_required=True,
            calculation_blockers=[blocker for blocker in dict.fromkeys(blockers) if blocker],
            source_provenance=list(val_input.source_provenance),
        )

    def _create_method_a_eligibility_result(
        self,
        val_input: ValuationInput,
        decision: MethodAEligibilityDecision,
    ) -> ValuationResult:
        """Create a typed result when Method A is not legally applicable.

        Args:
            val_input: Valuation input that failed Article 70 eligibility.
            decision: Structured Method A eligibility decision.

        Returns:
            Valuation result that blocks filing-ready Method A use.

        Raises:
            None.
        """

        reason = decision.reason or "Method A is not applicable under UCC Article 70."
        blockers = list(dict.fromkeys([*decision.calculation_blockers, *decision.missing_information]))
        if not blockers:
            blockers = [reason]
        return ValuationResult(
            transaction_value=val_input.base_price,
            currency=val_input.currency,
            customs_value=Decimal("0"),
            valuation_method="Method A Not Applicable",
            fallback_reason=reason,
            confidence=ConfidenceLevel.LOW,
            notes=[reason],
            is_related_party=val_input.buyer_seller_related,
            finality="requires_input",
            missing_information=list(dict.fromkeys(decision.missing_information)),
            review_required=True,
            calculation_blockers=blockers,
            source_provenance=list(val_input.source_provenance),
        )

    def _create_method_data_required_result(
        self,
        val_input: ValuationInput,
        method_code: str,
        *,
        method_b_c_missing_origin: bool,
    ) -> ValuationResult:
        """Create a typed requires-input result for Method D or E data.

        Args:
            val_input: Valuation input that reached the manual-method step.
            method_code: Next method code, ``D`` or ``E``.
            method_b_c_missing_origin: Whether Methods B/C skipped because
                country of origin was missing.

        Returns:
            Valuation result with ``next_required_method`` populated.

        Raises:
            ValueError: If an unsupported method code is requested.
        """

        if method_code not in {"D", "E"}:
            raise ValueError(f"Unsupported next valuation method: {method_code}")
        if method_code == "E":
            fallback_reason = (
                "Methods A, B, and C did not produce a result. "
                "Method E (Computed Value) is being applied before Method D "
                "per your request under UCC Article 74(1). "
                "Please provide: cost of materials, fabrication cost, "
                "profit & general expenses, and transport/insurance to the EU border."
            )
            missing_key = "method_e_data"
            notes = ["Method order: E applied before D per declarant request (UCC Art. 74(1))."]
        else:
            fallback_reason = (
                "Methods A, B, and C did not produce a result. "
                "Method D (Deductive Value) requires additional data: "
                "EU resale price, commissions, transport within the EU, "
                "and import duties. Please provide this information "
                "or type 'skip' to try Method E."
            )
            missing_key = "method_d_data"
            notes = []
        if method_b_c_missing_origin:
            notes.append(_MISSING_METHOD_B_C_ORIGIN)
        return ValuationResult(
            transaction_value=Decimal("0"),
            currency=val_input.currency,
            customs_value=Decimal("0"),
            valuation_method="Requires More Information",
            fallback_reason=fallback_reason,
            confidence=ConfidenceLevel.LOW,
            notes=notes,
            finality="requires_input",
            missing_information=[missing_key],
            review_required=True,
            calculation_blockers=[fallback_reason, missing_key],
            next_required_method="D" if method_code == "D" else "E",
            source_provenance=list(val_input.source_provenance),
            model_provider=self._model_provider,
            model_id=self._model_id,
            prompt_sha=self._prompt_sha,
            taric_version=self._taric_version,
            decided_at=datetime.now(UTC),
        )

    def _create_failure_result(self, reason: str) -> ValuationResult:
        """Create a placeholder result when valuation fails completely."""
        return ValuationResult(
            transaction_value=Decimal("0"),
            currency="EUR",
            customs_value=Decimal("0"),
            valuation_method="Failed",
            fallback_reason=reason,
            notes=[reason],
            finality="blocked",
            review_required=True,
            calculation_blockers=[reason],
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
