"""Landed-cost confidence audit builders for valuation results."""

from decimal import Decimal

from customs_assistant.core.duty_expression import display_duty_expression
from customs_assistant.core.duty_service import DutyResult, build_taric_web_url
from customs_assistant.core.models import (
    ConfidenceLevel,
    DutyExpressionParsingReport,
    DutyRateSourceReport,
    ExchangeRateSourceReport,
    Item,
    LandedCostConfidence,
    QuotaAssumptionReport,
    RateChoiceReport,
    TaxExclusionReport,
    ValuationResult,
)
from customs_assistant.valuation.method_common import (
    ecb_customs_reference_date,
    item_bool,
    item_text,
    lower_confidence,
    normalize_country_of_origin,
)
from customs_assistant.valuation.models import ValuationInput


class LandedCostConfidenceBuilder:
    """Build and attach landed-cost confidence audit metadata.

    The builder centralizes duty-rate source, duty-expression parsing,
    exchange-rate source, quota, rate-choice, and tax-exclusion metadata so
    method calculators can focus on valuation math.
    """

    def attach(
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

        confidence = self.build(
            result=result,
            item_info=item_info,
            val_input=val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
            duty_error=duty_error,
        )
        result.landed_cost_confidence = confidence
        result.confidence = lower_confidence(result.confidence, confidence.calculation_confidence)

    def build(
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

        if not normalize_country_of_origin(item_text(item_info, "country_of_origin")):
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

        calculation_confidence = lower_confidence(result.confidence, calculation_confidence)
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
        taric_code = item_text(item_info, "taric_code") or "0000000000"
        origin_country = normalize_country_of_origin(item_text(item_info, "country_of_origin"))
        source_reference = (
            build_taric_web_url(taric_code, item_text(item_info, "language"))
            if taric_code != "0000000000"
            else None
        )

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
            notes = ["Duty rate was returned by the configured TARIC duty service."]
            if duty_result.selected_measure is not None:
                measure = duty_result.selected_measure
                parts = [
                    value
                    for value in (
                        measure.description,
                        f"measure type {measure.measure_type_id}" if measure.measure_type_id is not None else None,
                        measure.regulation_id,
                    )
                    if value
                ]
                if parts:
                    notes.append(f"Selected TARIC measure: {', '.join(parts)}.")

            return DutyRateSourceReport(
                source_type="taric_service",
                source_name="EU TARIC duty lookup",
                taric_code=taric_code,
                origin_country=origin_country,
                duty_rate=duty_rate,
                duty_rate_unit=duty_rate_unit,
                source_reference=source_reference,
                evidence_status="present",
                notes=notes,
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
            reference_date = ecb_customs_reference_date(invoice_date) if invoice_date else None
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
        preference_agreement = (
            item_text(item_info, "preference_agreement")
            or item_text(item_info, "trade_agreement")
            or item_text(item_info, "preferential_agreement")
        )
        preference_status = item_text(item_info, "preference_status")
        preferential_claimed = (
            item_bool(item_info, "preference_eligible")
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
