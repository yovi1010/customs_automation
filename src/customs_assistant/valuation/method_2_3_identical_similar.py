"""Method 2 and 3 historical identical/similar goods calculators."""

import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Protocol

from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import Item, ValuationResult
from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    IdenticalGoodsCriteria,
    MethodBResult,
    MethodCResult,
    SimilarGoodsCriteria,
)
from customs_assistant.valuation.method_common import (
    ValuationMethodMetadata,
    normalize_country_of_origin,
)
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.unit_normalizer import normalize_unit

logger = logging.getLogger(__name__)


class HistoricalCurrencyService(Protocol):
    """Currency service surface needed by historical valuation methods."""

    def convert(
        self,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        conversion_date: object,
    ) -> Decimal:
        """Convert a historical value between currencies.

        Args:
            amount: Amount to convert.
            from_currency: Source ISO currency code.
            to_currency: Target ISO currency code.
            conversion_date: Date used for conversion.

        Returns:
            Converted amount.

        Raises:
            Exception: If the underlying currency service cannot convert.
        """


@dataclass(frozen=True, slots=True)
class IdenticalSimilarCalculation:
    """Outcome for the Method 2/3 historical search step.

    Args:
        result: Historical valuation result, when Method B or C applies.
        missing_origin: Whether Methods B/C were blocked by missing origin.

    Returns:
        A compact handoff object for the orchestrator facade.

    Raises:
        None.
    """

    result: ValuationResult | None
    missing_origin: bool = False


class IdenticalSimilarGoodsCalculator:
    """Calculate Method 2 identical and Method 3 similar-goods values.

    Args:
        historical_repo: Repository used for historical comparator lookups.
        currency_service: Currency conversion service used for non-EUR outputs.
        method_b_c_days: Search-window size around the invoice date.
        metadata: Valuation lineage metadata to apply to results.

    Returns:
        A calculator for UCC Article 74(2) historical methods.

    Raises:
        None.
    """

    def __init__(
        self,
        historical_repo: HistoricalGoodsRepository,
        currency_service: HistoricalCurrencyService,
        method_b_c_days: int,
        metadata: ValuationMethodMetadata,
    ) -> None:
        self.historical_repo = historical_repo
        self.currency_service = currency_service
        self.method_b_c_days = method_b_c_days
        self.metadata = metadata

    async def calculate(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> IdenticalSimilarCalculation:
        """Attempt Method 2 and then Method 3 historical valuation.

        Args:
            val_input: Valuation input driving date, quantity, and unit criteria.
            item_info: Item facts containing TARIC code and country of origin.

        Returns:
            Historical result or a missing-origin indicator.

        Raises:
            None.
        """

        method_b_c_missing_origin = False
        method_b_result = await self._calculate_method_b(val_input, item_info)
        if method_b_result.result or method_b_result.missing_origin:
            return method_b_result
        method_c_result = await self._calculate_method_c(val_input, item_info)
        method_b_c_missing_origin = method_c_result.missing_origin
        return IdenticalSimilarCalculation(
            result=method_c_result.result,
            missing_origin=method_b_c_missing_origin,
        )

    async def _calculate_method_b(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> IdenticalSimilarCalculation:
        logger.info("Attempting Method B (Identical Goods)...")
        taric_code = getattr(item_info, "taric_code", None)
        origin_country = normalize_country_of_origin(getattr(item_info, "country_of_origin", None))

        if not taric_code:
            logger.warning("Method B skipped: missing TARIC code.")
            return IdenticalSimilarCalculation(result=None)
        if not origin_country:
            logger.warning("Method B skipped: missing country_of_origin.")
            return IdenticalSimilarCalculation(result=None, missing_origin=True)

        qty = val_input.quantity or Decimal("1")
        commercial_level = val_input.commercial_level
        method_b_result = await self.historical_repo.find_identical(
            IdenticalGoodsCriteria(
                taric_code=taric_code,
                country_of_origin=origin_country,
                export_date_start=val_input.invoice_date - timedelta(days=self.method_b_c_days),
                export_date_end=val_input.invoice_date + timedelta(days=self.method_b_c_days),
                quantity=qty,
                unit=val_input.unit,
                commercial_level=commercial_level,
            )
        )

        if not method_b_result:
            return IdenticalSimilarCalculation(result=None)

        result = self.convert_historical_result(
            method_b_result,
            val_input.currency,
            val_input.invoice_date,
            query_qty=qty,
            query_unit=val_input.unit,
        )
        self._append_search_notes(result, commercial_level)
        return IdenticalSimilarCalculation(result=result)

    async def _calculate_method_c(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> IdenticalSimilarCalculation:
        logger.info("Attempting Method C (Similar Goods)...")
        taric_code = getattr(item_info, "taric_code", None)
        origin_country = normalize_country_of_origin(getattr(item_info, "country_of_origin", None))

        if not taric_code:
            return IdenticalSimilarCalculation(result=None)
        if not origin_country:
            logger.warning("Method C skipped: missing country_of_origin.")
            return IdenticalSimilarCalculation(result=None, missing_origin=True)

        qty = val_input.quantity or Decimal("1")
        commercial_level = val_input.commercial_level
        method_c_result = await self.historical_repo.find_similar(
            SimilarGoodsCriteria(
                taric_code=taric_code,
                country_of_origin=origin_country,
                export_date_start=val_input.invoice_date - timedelta(days=self.method_b_c_days),
                export_date_end=val_input.invoice_date + timedelta(days=self.method_b_c_days),
                quantity=qty,
                unit=val_input.unit,
                commercial_level=commercial_level,
            )
        )

        if not method_c_result:
            return IdenticalSimilarCalculation(result=None)

        result = self.convert_historical_result(
            method_c_result,
            val_input.currency,
            val_input.invoice_date,
            query_qty=qty,
            query_unit=val_input.unit,
        )
        self._append_search_notes(result, commercial_level)
        return IdenticalSimilarCalculation(result=result)

    def convert_historical_result(
        self,
        historical_result: MethodBResult | MethodCResult,
        target_currency: str = "EUR",
        invoice_date: object | None = None,
        query_qty: Decimal | None = None,
        query_unit: str | None = None,
    ) -> ValuationResult:
        """Convert a historical finding into a valuation result.

        Args:
            historical_result: Method B or C repository match.
            target_currency: Currency requested by the valuation input.
            invoice_date: Invoice date used for conversion.
            query_qty: Quantity supplied by the current valuation input.
            query_unit: Unit supplied by the current valuation input.

        Returns:
            Valuation result based on the historical comparator.

        Raises:
            None.
        """

        value_eur = historical_result.adjusted_value_eur
        final_value = value_eur
        if target_currency != "EUR" and invoice_date:
            try:
                final_value = self.currency_service.convert(value_eur, "EUR", target_currency, invoice_date)
            except Exception as exc:
                log_safe_event(
                    logger,
                    logging.WARNING,
                    "valuation.historical_value_conversion_failed",
                    content=target_currency,
                    error=exc,
                )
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

        result = ValuationResult(
            transaction_value=Decimal("0"),
            currency=target_currency,
            customs_value=final_value,
            valuation_method=historical_result.method,
            notes=notes,
            fallback_reason=None,
        )
        self.metadata.apply_to_result(result)
        return result

    def _append_search_notes(
        self,
        result: ValuationResult,
        commercial_level: str | None,
    ) -> None:
        result.notes.append(f"Method B/C search window used: ±{self.method_b_c_days} days from invoice date.")
        if commercial_level is None:
            result.notes.append(
                "WARNING: Commercial level could not be determined from the invoice. "
                "Historical match was not filtered by commercial level (wholesale/retail/distributor/end_user). "
                "UCC compliance requires commercial level comparability."
            )
