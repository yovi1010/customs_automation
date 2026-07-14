"""Method 1 transaction-value valuation calculator."""

import logging
from dataclasses import dataclass
from decimal import Decimal

from customs_assistant.core.duty_service import DutyResult, TaricDutyService
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import (
    ConfidenceLevel,
    Item,
    ValuationBreakdown,
    ValuationResult,
    ValuationStep,
)
from customs_assistant.valuation.apportionment import ApportionmentLine, apportion_auto
from customs_assistant.valuation.audit.landed_cost_confidence import LandedCostConfidenceBuilder
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.method_common import (
    ValuationMethodMetadata,
    item_text,
    money,
    normalize_country_of_origin,
)
from customs_assistant.valuation.models import MethodCalculationError, MethodNotApplicable, ValuationInput

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DdpReverseCalculation:
    """DDP reverse-calculation result and duty evidence.

    Args:
        result: Valuation result returned to the orchestrator facade.
        duty_result: Duty lookup result used by the calculation, when present.
        duty_lookup_attempted: Whether the duty service was called.

    Returns:
        A compact handoff object for DDP-specific Method 1 outcomes.

    Raises:
        None.
    """

    result: ValuationResult
    duty_result: DutyResult | None = None
    duty_lookup_attempted: bool = False


class TransactionValueCalculator:
    """Calculate UCC Article 70 transaction-value outcomes.

    Args:
        calculator: Core Method A customs value calculator.
        duty_service: TARIC duty service used for DDP reverse calculations.
        audit_builder: Builder for landed-cost confidence metadata.
        metadata: Valuation lineage metadata to stamp on intermediate results.

    Returns:
        A calculator focused on Method 1 transaction-value decisions.

    Raises:
        None.
    """

    def __init__(
        self,
        calculator: ValuationCalculator,
        duty_service: TaricDutyService,
        audit_builder: LandedCostConfidenceBuilder,
        metadata: ValuationMethodMetadata,
    ) -> None:
        self.calculator = calculator
        self.duty_service = duty_service
        self.audit_builder = audit_builder
        self.metadata = metadata

    async def calculate(
        self,
        val_input: ValuationInput,
    ) -> ValuationResult | MethodNotApplicable | MethodCalculationError:
        """Attempt Method 1 transaction-value calculation.

        Args:
            val_input: Validated valuation input after Incoterm enrichment.

        Returns:
            A valuation result, legal non-applicability, or an operational
            method calculation error.

        Raises:
            None.
        """

        try:
            result = await self.calculator.calculate(val_input)
        except Exception as exc:
            log_safe_event(logger, logging.ERROR, "valuation.method_a_calculation_failed", error=exc)
            return MethodCalculationError(
                method="Method A",
                error_code="method_a_operational_error",
                message=f"Method A calculation error: {exc}",
                retryable=True,
                exception_type=type(exc).__name__,
            )

        if isinstance(result, ValuationResult):
            if not result.notes:
                result.notes = []
            for warning in val_input.warnings:
                result.notes.append(f"WARNING: {warning}")
            self.metadata.apply_to_result(result)
            return result

        if isinstance(result, MethodNotApplicable):
            logger.info("Method A not applicable: %s", result.reason)
            return result

        logger.warning("Method A returned unsupported result type: %s", type(result).__name__)
        return MethodCalculationError(
            method="Method A",
            error_code="method_a_unsupported_result_type",
            message=f"Method A returned unsupported result type: {type(result).__name__}",
            retryable=False,
            exception_type=type(result).__name__,
        )

    async def maybe_calculate_ddp_reverse_value(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> DdpReverseCalculation | None:
        """Return a DDP reverse-calculation outcome when DDP facts require it.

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

        origin_country = normalize_country_of_origin(getattr(item_info, "country_of_origin", None))
        taric_code = item_text(item_info, "taric_code") or "0000000000"
        if val_input.ddp_duty_rate is None and not origin_country:
            missing_fields.append("country_of_origin")

        if missing_fields:
            result = self._create_ddp_review_result(
                val_input,
                item_info,
                missing_fields=missing_fields,
                reason=(
                    "REQUIRES_MORE_INFO: DDP reverse calculation needs confirmed "
                    "import-VAT inclusion facts, VAT rate when VAT is included, "
                    "and an ad valorem duty rate."
                ),
            )
            return DdpReverseCalculation(result=result)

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
                log_safe_event(logger, logging.WARNING, "valuation.ddp_duty_lookup_failed", error=exc)
                result = self._create_ddp_review_result(
                    val_input,
                    item_info,
                    missing_fields=["ddp_duty_rate"],
                    reason=(
                        "REQUIRES_MORE_INFO: DDP reverse calculation requires a "
                        f"confirmed ad valorem duty rate; duty lookup failed ({exc})."
                    ),
                )
                return DdpReverseCalculation(result=result, duty_lookup_attempted=duty_lookup_attempted)

            if duty_result.rate is None:
                result = self._create_ddp_review_result(
                    val_input,
                    item_info,
                    missing_fields=["ddp_duty_rate"],
                    reason="REQUIRES_MORE_INFO: DDP reverse calculation requires a confirmed ad valorem duty rate.",
                    duty_result=duty_result,
                    duty_lookup_attempted=True,
                )
                return DdpReverseCalculation(
                    result=result,
                    duty_result=duty_result,
                    duty_lookup_attempted=True,
                )
            if duty_result.rate == -1.0 or (
                duty_result.duty_expression is not None and str(duty_result.duty_expression.duty_type) != "ad_valorem"
            ):
                result = self._create_ddp_review_result(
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
                return DdpReverseCalculation(
                    result=result,
                    duty_result=duty_result,
                    duty_lookup_attempted=True,
                )
            duty_rate = Decimal(str(duty_result.rate))

        vat_included = val_input.ddp_price_includes_import_vat is True
        vat_rate = val_input.import_vat_rate if vat_included else Decimal("0")
        duty_factor = Decimal("1") + (duty_rate / Decimal("100"))
        vat_factor = Decimal("1") + (vat_rate / Decimal("100"))
        divisor = duty_factor * vat_factor
        customs_value = money(val_input.base_price / divisor)
        duty_amount = money(customs_value * (duty_rate / Decimal("100")))
        vat_amount = (
            money((customs_value + duty_amount) * (vat_rate / Decimal("100"))) if vat_included else Decimal("0")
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
        )
        if duty_result and duty_result.warnings:
            result.regulatory_warnings = duty_result.warnings
            result.measure_risks = duty_result.measure_risks or [
                warning.to_measure_risk() for warning in duty_result.warnings
            ]
        self.metadata.apply_to_result(result)
        self.audit_builder.attach(
            result,
            item_info,
            val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )
        return DdpReverseCalculation(
            result=result,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )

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
                "BLOCKED: DDP term detected without a complete EU duty/VAT reverse calculation under Art. 72(e).",
            ],
            finality="requires_input",
            missing_information=missing_fields,
            review_required=True,
            calculation_blockers=[reason, *missing_fields],
        )
        self.metadata.apply_to_result(result)
        self.audit_builder.attach(
            result,
            item_info,
            val_input,
            duty_result=duty_result,
            duty_lookup_attempted=duty_lookup_attempted,
        )
        return result


def apportion_costs_for_line(
    val_input: ValuationInput,
    line_index: int = 0,
) -> tuple[Decimal | None, str]:
    """Apportion auxiliary costs across multi-line items for a specific line.

    Args:
        val_input: Valuation input with line item apportionment facts.
        line_index: Zero-based line index to calculate.

    Returns:
        A tuple of the apportioned share and method name. The share is None
        when apportionment cannot be performed.

    Raises:
        None.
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
        log_safe_event(logger, logging.WARNING, "valuation.apportionment_failed", error=exc)
        return None, "none"

    if line_index >= len(shares):
        logger.warning("line_index %s out of range for %s shares", line_index, len(shares))
        return None, method

    return shares[line_index], method
