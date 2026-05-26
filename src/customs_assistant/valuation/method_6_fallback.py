"""Method 6 fall-back valuation calculator."""

import logging
from datetime import timedelta
from decimal import Decimal

from customs_assistant.core.models import Item, ValuationResult
from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository
from customs_assistant.valuation.historical_goods_models import (
    HistoricalGoodRecord,
    IdenticalGoodsCriteria,
    SimilarGoodsCriteria,
)
from customs_assistant.valuation.method_2_3_identical_similar import (
    HistoricalCurrencyService,
    IdenticalSimilarGoodsCalculator,
)
from customs_assistant.valuation.method_common import ValuationMethodMetadata, create_failure_result
from customs_assistant.valuation.models import ValuationInput

logger = logging.getLogger(__name__)


class FallbackValueCalculator:
    """Calculate Method 6 fall-back values under UCC Article 74(3).

    Args:
        historical_repo: Repository used for flexible historical lookups.
        currency_service: Currency service used to convert historical values.
        metadata: Valuation lineage metadata to apply to results.

    Returns:
        A calculator focused on Method 6 reasonable-means valuation.

    Raises:
        None.
    """

    def __init__(
        self,
        historical_repo: HistoricalGoodsRepository,
        currency_service: HistoricalCurrencyService,
        metadata: ValuationMethodMetadata,
    ) -> None:
        self.historical_repo = historical_repo
        self.converter = IdenticalSimilarGoodsCalculator(
            historical_repo=historical_repo,
            currency_service=currency_service,
            method_b_c_days=180,
            metadata=metadata,
        )
        self.metadata = metadata

    async def calculate(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> ValuationResult:
        """Calculate a Method 6 fall-back valuation.

        Args:
            val_input: Original valuation input with optional manual override.
            item_info: Item facts used for flexible historical lookup.

        Returns:
            A Method 6 manual, flexible historical, or failure result.

        Raises:
            None.
        """

        logger.info("Attempting Method F (Fall-back / Reasonable Means)...")
        core_result: ValuationResult | None = None

        if val_input.manual_customs_value is not None:
            logger.info("Using manual customs value override.")
            core_result = ValuationResult(
                transaction_value=val_input.base_price,
                currency=val_input.currency,
                customs_value=val_input.manual_customs_value,
                valuation_method="Method F - Manual Override",
                notes=[f"Manual override applied: {val_input.manual_method_details or 'No details provided'}"],
            )
            self.metadata.apply_to_result(core_result)

        if not core_result:
            core_result = await self._calculate_flexible_method_b(val_input, item_info)

        if not core_result:
            core_result = await self._calculate_flexible_method_c(val_input, item_info)

        if not core_result:
            core_result = create_failure_result(
                "All valuation methods (A through F) exhausted. "
                "Manual valuation is required per UCC Articles 74(2)-(3)."
            )
            self.metadata.apply_to_result(core_result)

        return core_result

    async def _calculate_flexible_method_b(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> ValuationResult | None:
        taric_code = getattr(item_info, "taric_code", None)
        if not taric_code:
            return None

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
        if not method_f_b_result:
            return None

        result = self.converter.convert_historical_result(
            method_f_b_result,
            val_input.currency,
            val_input.invoice_date,
            query_qty=qty,
            query_unit=val_input.unit,
        )
        result.valuation_method = "Method F - Flexible Identical Goods"
        result.notes.append("Flexible application: Extended date range and any country of origin.")
        append_origin_mismatch_warning(result, method_f_b_result.matched_record, item_info)
        return result

    async def _calculate_flexible_method_c(
        self,
        val_input: ValuationInput,
        item_info: Item,
    ) -> ValuationResult | None:
        taric_code = getattr(item_info, "taric_code", None)
        if not taric_code:
            return None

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
        if not method_f_c_result:
            return None

        result = self.converter.convert_historical_result(
            method_f_c_result,
            val_input.currency,
            val_input.invoice_date,
            query_qty=qty,
            query_unit=val_input.unit,
        )
        result.valuation_method = "Method F - Flexible Similar Goods"
        result.notes.append("Flexible application: Extended date range and any country of origin.")
        append_origin_mismatch_warning(result, method_f_c_result.matched_record, item_info)
        return result


def append_origin_mismatch_warning(
    result: ValuationResult,
    matched_record: HistoricalGoodRecord,
    item_info: Item,
) -> None:
    """Append a warning if Method 6 matched a different country of origin.

    Args:
        result: Valuation result whose notes should receive the warning.
        matched_record: Historical comparator selected by Method 6.
        item_info: Current item facts supplied by the importer.

    Returns:
        None.

    Raises:
        None.
    """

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
