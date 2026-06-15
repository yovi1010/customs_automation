"""Canonical valuation application service for chat and batch adapters."""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol, cast

from customs_assistant.core.fact_builders import ValuationCanonicalFacts, parse_valuation_date
from customs_assistant.core.models import (
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    ReviewerOverride,
    ValuationInput,
    ValuationResult,
)
from customs_assistant.valuation.freight_policy import apply_unsplit_freight_policy
from customs_assistant.valuation.orchestrator import METHOD_AWAITING_D, METHOD_AWAITING_E, ValuationOrchestrator

if TYPE_CHECKING:
    from customs_assistant.valuation.models import ComputedValueInput, DeductiveValueInput, TransportInvoiceExtraction

logger = logging.getLogger(__name__)


class ValuationCalculationEngine(Protocol):
    """Protocol for valuation orchestrators wrapped by the service."""

    async def calculate(
        self,
        input_data: ValuationInput | InvoiceAnalysis,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Return a valuation result for canonical valuation input."""


class CurrencyConversionService(Protocol):
    """Protocol for currency conversion services used by valuation."""

    async def convert(
        self,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        date: date,
    ) -> Decimal:
        """Convert an amount between currencies."""


class ValuationService:
    """Shared production-finality service for customs valuation.

    Args:
        orchestrator: Optional valuation calculation engine. When omitted,
            the service owns the configured ``ValuationOrchestrator``.

    Returns:
        A service that Chat and Batch can call with ``ValuationInput``.

    Raises:
        None.
    """

    def __init__(self, orchestrator: ValuationCalculationEngine | None = None) -> None:
        self.orchestrator = orchestrator or ValuationOrchestrator()

    async def analyze_invoice(self, invoice_text: str, language: str = "en") -> InvoiceAnalysis:
        """Analyze invoice text through the owned valuation orchestrator.

        Args:
            invoice_text: User-supplied invoice facts or document text.
            language: Response language code.

        Returns:
            Structured invoice analysis.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        return await self.orchestrator.analyze_invoice(invoice_text, language=language)

    async def generate_clarification_question(
        self,
        analysis: InvoiceAnalysis,
        context_summary: str = "",
        language: str = "en",
    ) -> str:
        """Generate a valuation clarification question.

        Args:
            analysis: Current invoice analysis.
            context_summary: Optional context summary for the prompt.
            language: Response language code.

        Returns:
            Clarification question text.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        return await self.orchestrator.generate_clarification_question(
            analysis,
            context_summary=context_summary,
            language=language,
        )

    async def collect_missing_data(
        self,
        analysis: InvoiceAnalysis,
        user_response: str,
        language: str = "en",
    ) -> ValuationInput:
        """Collect missing valuation facts through the owned orchestrator.

        Args:
            analysis: Current invoice analysis.
            user_response: User response containing missing facts.
            language: Response language code.

        Returns:
            Canonical valuation input.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        return await self.orchestrator.collect_missing_data(
            analysis,
            user_response,
            language=language,
        )

    def apply_transport_data(
        self,
        val_input: ValuationInput,
        transport: TransportInvoiceExtraction,
    ) -> ValuationInput:
        """Merge transport data through the owned orchestrator.

        Args:
            val_input: Valuation input to update.
            transport: Extracted transport invoice facts.

        Returns:
            Updated valuation input.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        apply_transport_data = getattr(self.orchestrator, "apply_transport_data", None)
        if callable(apply_transport_data):
            return apply_transport_data(val_input, transport)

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

    async def convert_amount(
        self,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        invoice_date: date,
    ) -> Decimal:
        """Convert an amount using the configured valuation currency service.

        Args:
            amount: Amount to convert.
            from_currency: Source ISO 4217 currency code.
            to_currency: Target ISO 4217 currency code.
            invoice_date: Customs valuation reference date.

        Returns:
            Converted amount.

        Raises:
            Exception: If the configured currency service cannot convert.
        """

        source_currency = from_currency.upper()
        target_currency = to_currency.upper()
        if source_currency == target_currency:
            return amount

        calculator = getattr(self.orchestrator, "calculator", None)
        currency_service = getattr(calculator, "currency_service", None)
        if currency_service is None:
            from customs_assistant.valuation.currency_service import CurrencyService

            currency_service = CurrencyService()

        converter = cast(CurrencyConversionService, currency_service)
        return await converter.convert(amount, source_currency, target_currency, invoice_date)

    def create_valuation_input(self, analysis: InvoiceAnalysis) -> ValuationInput:
        """Create canonical valuation input from invoice analysis.

        Args:
            analysis: Invoice analysis to convert.

        Returns:
            Canonical valuation input.

        Raises:
            ValueError: If structural invoice facts are missing.
        """

        created = self.orchestrator._create_valuation_input(analysis)
        if isinstance(created, ValuationInput):
            return created
        return self._create_valuation_input_from_analysis(analysis)

    def try_parse_date(self, date_str: str) -> date | None:
        """Parse a date string using the owned orchestrator's parser.

        Args:
            date_str: Date text to parse.

        Returns:
            Parsed date, or None when parsing fails.

        Raises:
            None.
        """

        parsed = self.orchestrator._try_parse_date(date_str)
        if parsed is not None:
            return parsed
        return parse_valuation_date(date_str)

    async def extract_method_d_data(
        self,
        user_response: str,
        language: str = "en",
    ) -> DeductiveValueInput:
        """Extract Method D data from user text.

        Args:
            user_response: User text containing deductive value facts.
            language: Response language code.

        Returns:
            Structured Method D input.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        return await self.orchestrator.extract_method_d_data(user_response, language=language)

    async def calculate_method_d(
        self,
        val_input: ValuationInput,
        deductive_input: DeductiveValueInput,
        item_info: Item,
    ) -> ValuationResult:
        """Calculate Method D and apply finality metadata.

        Args:
            val_input: Canonical valuation input.
            deductive_input: Method D facts.
            item_info: Classified item facts.

        Returns:
            Finality-annotated valuation result.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        result = await self.orchestrator.calculate_method_d(val_input, deductive_input, item_info)
        return self.apply_finality(result, val_input, item_info)

    async def extract_method_e_data(
        self,
        user_response: str,
        language: str = "en",
    ) -> ComputedValueInput:
        """Extract Method E data from user text.

        Args:
            user_response: User text containing computed value facts.
            language: Response language code.

        Returns:
            Structured Method E input.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        return await self.orchestrator.extract_method_e_data(user_response, language=language)

    async def calculate_method_e(
        self,
        val_input: ValuationInput,
        computed_input: ComputedValueInput,
        item_info: Item,
    ) -> ValuationResult:
        """Calculate Method E and apply finality metadata.

        Args:
            val_input: Canonical valuation input.
            computed_input: Method E facts.
            item_info: Classified item facts.

        Returns:
            Finality-annotated valuation result.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        result = await self.orchestrator.calculate_method_e(val_input, computed_input, item_info)
        return self.apply_finality(result, val_input, item_info)

    async def calculate_method_f(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> ValuationResult:
        """Calculate Method F and apply finality metadata.

        Args:
            val_input: Canonical valuation input.
            item_info: Classified item facts.

        Returns:
            Finality-annotated valuation result.

        Raises:
            Exceptions raised by the wrapped orchestrator.
        """

        result = await self.orchestrator.calculate_method_f(val_input, item_info)
        return self.apply_finality(result, val_input, item_info)

    async def calculate(
        self,
        input_data: ValuationInput | InvoiceAnalysis,
        item_info: Item,
        strict_missing_data: bool = False,
    ) -> ValuationResult:
        """Calculate valuation and apply production finality gates.

        Args:
            input_data: Canonical valuation input or invoice analysis to convert.
            item_info: Classified item facts used for duty enrichment.
            strict_missing_data: Whether missing explicit costs should block immediately.

        Returns:
            Valuation result annotated with finality, missing information,
            review state, and calculation blockers.

        Raises:
            Exceptions raised by the wrapped orchestrator except structural
            blockers handled directly by this service.
        """

        if isinstance(input_data, ValuationInput):
            blockers = self._input_blockers(input_data, item_info)
            if blockers:
                return self._requires_input_result(input_data, blockers)

        result = await self.orchestrator.calculate(input_data, item_info, strict_missing_data=strict_missing_data)
        if isinstance(input_data, ValuationInput):
            self.apply_finality(result, input_data, item_info)
        else:
            self.apply_finality(result, None, item_info)
        logger.info("Valuation finality resolved: method=%s finality=%s", result.valuation_method, result.finality)
        return result

    def apply_finality(
        self,
        result: ValuationResult,
        val_input: ValuationInput | None,
        item_info: Item,
    ) -> ValuationResult:
        """Populate production finality on a valuation result.

        Args:
            result: Valuation result returned by the orchestrator.
            val_input: Canonical input used to produce the result, if available.
            item_info: Classified item facts used for duty and origin checks.

        Returns:
            The same result object with finality fields populated.

        Raises:
            None.
        """

        blockers = self._as_str_list(getattr(result, "calculation_blockers", []))
        missing = self._as_str_list(getattr(result, "missing_information", []))
        fallback_reason = self._as_optional_str(getattr(result, "fallback_reason", None))
        notes_values = self._as_str_list(getattr(result, "notes", []))
        if fallback_reason:
            notes_values.append(fallback_reason)
        notes = " ".join(notes_values).casefold()
        valuation_method = self._as_optional_str(getattr(result, "valuation_method", None)) or ""
        final_preferential_origin = self._has_final_preferential_origin(item_info)

        if val_input is not None:
            for blocker in self._input_blockers(val_input, item_info):
                self._append_once(blockers, blocker)
            for blocker in val_input.calculation_blockers:
                self._append_once(blockers, blocker)
            if not result.source_provenance:
                result.source_provenance = list(val_input.source_provenance)

        if result.next_required_method == "D" or valuation_method == METHOD_AWAITING_D:
            result.next_required_method = "D"
            self._append_once(blockers, "manual Method D data is required")
            self._append_once(missing, "method_d_data")
        elif result.next_required_method == "E" or valuation_method == METHOD_AWAITING_E:
            result.next_required_method = "E"
            self._append_once(blockers, "manual Method E data is required")
            self._append_once(missing, "method_e_data")
        if valuation_method == "Failed":
            self._append_once(blockers, fallback_reason or "valuation calculation is blocked")
        for blocker in self._blocked_note_blockers(
            notes_values,
            fallback_reason=fallback_reason,
            final_preferential_origin=final_preferential_origin,
        ):
            self._append_once(blockers, blocker)
        if "requires_more_info" in notes or "requires more info" in valuation_method.casefold():
            self._append_once(blockers, fallback_reason or "additional valuation facts are required")
        if final_preferential_origin:
            blockers = [blocker for blocker in blockers if not self._is_duty_lookup_blocker(blocker)]
            missing = [field for field in missing if field not in {"duty_rate", "manual_duty_calculation"}]
            result.duty_rate = Decimal("0")
            result.duty_amount = Decimal("0")
            result.total_landed_cost = result.customs_value
        elif result.duty_rate is None and self._text_attr(item_info, "taric_code"):
            self._append_once(blockers, "confirmed duty rate is required before landed cost is final")
        if result.duty_rate == Decimal("-1"):
            self._append_once(blockers, "specific or compound duty requires manual calculation")

        missing.extend(self._missing_keys_from_blockers(blockers))
        result.calculation_blockers = self._dedupe(blockers)
        result.missing_information = self._dedupe(missing)

        if result.calculation_blockers:
            result.finality = "blocked" if valuation_method == "Failed" else "requires_input"
            result.review_required = True
        elif self._review_required(result):
            result.finality = "requires_review"
            result.review_required = True
        else:
            result.finality = "final"

        return result

    def apply_reviewer_override(
        self,
        result: ValuationResult,
        override: ReviewerOverride,
    ) -> ValuationResult:
        """Apply an auditable closed-list reviewer override to valuation.

        Args:
            result: Finality-annotated valuation result.
            override: Reviewer override to apply.

        Returns:
            The same result object with override metadata and finality updated.

        Raises:
            ValueError: If the override is expired, out of scope, not applicable,
                or would override structural valuation facts.
        """

        if override.expiry is not None and override.expiry <= datetime.now(tz=override.expiry.tzinfo):
            raise ValueError("Reviewer override is already expired.")
        if result.override_applied or result.applied_override is not None:
            raise ValueError("Reviewer override has already been applied to this decision.")
        if result.decision_id and override.original_decision_id != result.decision_id:
            raise ValueError("Reviewer override original_decision_id must match the overridden valuation decision.")
        if override.scope != "ddp_pending_reverse_inputs":
            raise ValueError(f"Reviewer override scope {override.scope!r} is not valid for valuation.")
        if result.customs_value <= 0:
            raise ValueError("Reviewer override cannot finalise a valuation without a positive customs value.")

        blockers = list(result.calculation_blockers)
        missing = list(result.missing_information)
        structural = [blocker for blocker in blockers if self._is_structural_blocker(blocker)]
        if structural:
            raise ValueError("Reviewer override cannot bypass structural valuation blockers.")

        ddp_blockers = [blocker for blocker in blockers if self._is_ddp_blocker(blocker)]
        ddp_missing = [field for field in missing if self._is_ddp_missing_key(field)]
        if not ddp_blockers and not ddp_missing:
            raise ValueError("Reviewer override is not applicable to this valuation result.")

        result.calculation_blockers = [blocker for blocker in blockers if blocker not in ddp_blockers]
        result.missing_information = [field for field in missing if field not in ddp_missing]
        result.override_applied = True
        result.applied_override = override
        self._append_once(result.notes, f"Reviewer override applied: {override.scope}.")

        if result.calculation_blockers:
            result.finality = "requires_input"
            result.review_required = True
        else:
            result.finality = "final"
            result.review_required = False
        return result

    def _input_blockers(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> list[str]:
        blockers: list[str] = []
        if val_input.base_price <= 0:
            blockers.append("invoice value must be present and greater than zero")
        if not val_input.currency:
            blockers.append("invoice currency is required")
        if val_input.invoice_date is None:
            blockers.append("invoice date is required")
        if not val_input.incoterm and self._requires_incoterm_for_delivery_costs(val_input):
            blockers.append("Incoterm is required to determine freight and insurance treatment")
        if self._text_attr(item_info, "taric_code") and not self._text_attr(item_info, "country_of_origin"):
            blockers.append("country of origin is required for duty calculation")
        if val_input.buyer_seller_related and not val_input.relationship_justified:
            blockers.append("related-party price requires transfer-pricing justification")
        return blockers

    @staticmethod
    def _requires_incoterm_for_delivery_costs(val_input: ValuationInput) -> bool:
        """Return whether delivery-cost facts need explicit Incoterm treatment.

        Args:
            val_input: Valuation input being checked.

        Returns:
            True when freight or insurance values are present and no Incoterm
            was supplied to explain whether those amounts are included.

        Raises:
            None.
        """

        return any(
            amount is not None and amount > 0
            for amount in (
                val_input.freight_to_eu_border,
                val_input.freight_internal_eu,
                val_input.insurance_cost,
                val_input.additions.transport_to_border,
                val_input.additions.insurance,
                val_input.deductions.transport_internal_eu,
            )
        )

    def _create_valuation_input_from_analysis(self, analysis: InvoiceAnalysis) -> ValuationInput:
        """Build valuation input when a wrapped test double has no builder.

        Args:
            analysis: Invoice analysis to convert.

        Returns:
            Canonical valuation input.

        Raises:
            ValueError: If structural invoice facts are missing.
        """

        return ValuationCanonicalFacts.from_invoice_analysis(analysis).to_input()

    def _requires_input_result(
        self,
        val_input: ValuationInput,
        blockers: list[str],
    ) -> ValuationResult:
        missing = self._missing_keys_from_blockers(blockers)
        reason = "REQUIRES_MORE_INFO: " + "; ".join(blockers)
        return ValuationResult(
            transaction_value=val_input.base_price,
            currency=val_input.currency,
            customs_value=Decimal("0"),
            valuation_method="Requires More Information",
            fallback_reason=reason,
            confidence=ConfidenceLevel.LOW,
            notes=[reason],
            finality="requires_input",
            missing_information=missing,
            review_required=True,
            calculation_blockers=self._dedupe(blockers),
            is_related_party=val_input.buyer_seller_related,
        )

    def _missing_keys_from_blockers(self, blockers: list[str]) -> list[str]:
        missing: list[str] = []
        mapping: tuple[tuple[str, str], ...] = (
            ("invoice value", "invoice_value"),
            ("currency", "currency"),
            ("invoice date", "invoice_date"),
            ("incoterm", "incoterm"),
            ("related-party", "related_party_justification"),
            ("transfer-pricing", "related_party_justification"),
            ("country of origin", "country_of_origin"),
            ("freight", "freight_to_eu_border"),
            ("duty rate", "duty_rate"),
            ("specific or compound duty", "manual_duty_calculation"),
            ("method data", "manual_method_data"),
            ("ddp", "ddp_reverse_inputs"),
        )
        for blocker in blockers:
            lowered = blocker.casefold()
            for token, key in mapping:
                if token in lowered:
                    self._append_once(missing, key)
        return missing

    def _blocked_note_blockers(
        self,
        notes: list[str],
        *,
        fallback_reason: str | None,
        final_preferential_origin: bool,
    ) -> list[str]:
        """Return blockers derived from explicit ``BLOCKED:`` result notes.

        Args:
            notes: Valuation notes and fallback reason text.
            fallback_reason: Optional orchestrator fallback reason.
            final_preferential_origin: Whether a final preferential origin
                result makes MFN duty lookup unnecessary.

        Returns:
            Structured blocker text, excluding duty-lookup-only notes when
            final preference already determines a zero duty amount.

        Raises:
            None.
        """

        blockers: list[str] = []
        for note in notes:
            if "blocked:" not in note.casefold():
                continue
            if final_preferential_origin and self._is_duty_lookup_blocker(note):
                continue
            blockers.append(fallback_reason or note)
        return self._dedupe(blockers)

    def _is_duty_lookup_blocker(self, blocker: str) -> bool:
        """Return whether a blocker only concerns MFN duty lookup.

        Args:
            blocker: Blocker or note text to classify.

        Returns:
            ``True`` for missing/failed TARIC duty lookup blockers that should
            not prevent zero-duty preferential finality.

        Raises:
            None.
        """

        lowered = blocker.casefold()
        if "ddp" in lowered or "art. 72(e)" in lowered:
            return False
        duty_markers = (
            "taric duty lookup",
            "duty calculation failed",
            "confirmed duty rate",
            "duty rate is required",
            "specific or compound duty",
            "manual duty calculation",
        )
        return any(marker in lowered for marker in duty_markers)

    def _is_structural_blocker(self, blocker: str) -> bool:
        lowered = blocker.casefold()
        always_structural_tokens = (
            "specific or compound duty",
            "manual method",
            "method d",
            "method e",
        )
        if any(token in lowered for token in always_structural_tokens):
            return True
        structural_tokens = (
            "invoice value",
            "base price",
            "currency",
            "invoice date",
            "country of origin",
            "related-party",
            "transfer-pricing",
            "duty rate",
        )
        return any(token in lowered for token in structural_tokens) and "ddp" not in lowered

    def _has_final_preferential_origin(self, item_info: Item) -> bool:
        preference = getattr(item_info, "preference_eligible", None)
        if preference is True:
            return True
        is_final_preferential = getattr(item_info, "is_final_preferential", None)
        return is_final_preferential is True

    def _text_attr(self, item_info: Item, attr: str) -> str:
        value = getattr(item_info, attr, None)
        if value is None:
            return ""
        return str(value).strip()

    def _is_ddp_blocker(self, blocker: str) -> bool:
        lowered = blocker.casefold()
        return "ddp" in lowered or "art. 72(e)" in lowered

    def _is_ddp_missing_key(self, key: str) -> bool:
        return key in {
            "ddp_reverse_inputs",
            "ddp_price_includes_import_vat",
            "import_vat_rate",
            "ddp_duty_rate",
        }

    def _append_once(self, values: list[str], value: str) -> None:
        if value and value not in values:
            values.append(value)

    def _dedupe(self, values: list[str]) -> list[str]:
        deduped: list[str] = []
        for value in values:
            if value and value not in deduped:
                deduped.append(value)
        return deduped

    def _as_optional_str(self, value: object) -> str | None:
        if isinstance(value, str):
            return value
        return None

    def _as_str_list(self, value: object) -> list[str]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str)]
        if isinstance(value, tuple):
            return [item for item in value if isinstance(item, str)]
        return []

    def _review_required(self, result: ValuationResult) -> bool:
        if getattr(result, "review_required", False) is True:
            return True
        cascade_review = getattr(result, "cascade_review", None)
        return getattr(cascade_review, "review_required", False) is True
