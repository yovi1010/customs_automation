"""Method D greatest-aggregate-quantity selection helpers."""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from customs_assistant.valuation.models import DeductiveValueInput, EUResaleData


class MethodDPriceLevelReview(BaseModel):
    """Reviewer-facing aggregate quantity row for a Method D price level.

    Args:
        unit_price: EU resale unit price represented by this price level.
        aggregate_quantity: Quantity sold at this unit price after exclusions.
        commercial_levels: Commercial levels observed for this price level.
        earliest_sale_date: Earliest sale date included for this price level.
        included_sale_count: Number of non-related sales included.
        excluded_related_sale_count: Number of related-buyer sales excluded.
        selected: Whether this price level was selected.
        note: Reviewer-facing explanation for the row.

    Returns:
        A validated price-level review row.

    Raises:
        pydantic.ValidationError: If row values are invalid.
    """

    unit_price: Decimal
    aggregate_quantity: Decimal
    commercial_levels: list[str] = Field(default_factory=list)
    earliest_sale_date: date | None = None
    included_sale_count: int = 0
    excluded_related_sale_count: int = 0
    selected: bool = False
    note: str = ""


class MethodDSelectionResult(BaseModel):
    """Result of selecting the Method D greatest aggregate quantity price.

    Args:
        selected_unit_price: Unit price selected for Method D, if available.
        selected_aggregate_quantity: Aggregate quantity behind the selected price.
        price_levels: Review rows for all observed price levels.
        requires_more_info: Whether Method D lacks legally sufficient resale data.
        missing_fields: Stable fields that must be collected before Method D can apply.
        reason: Reviewer-facing reason for missing data or tie-break behavior.

    Returns:
        A validated Method D selection result.

    Raises:
        pydantic.ValidationError: If result values are invalid.
    """

    selected_unit_price: Decimal | None = None
    selected_aggregate_quantity: Decimal | None = None
    price_levels: list[MethodDPriceLevelReview] = Field(default_factory=list)
    requires_more_info: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    reason: str = ""


def select_greatest_aggregate_quantity(
    deductive_input: DeductiveValueInput,
) -> MethodDSelectionResult:
    """Select the EU unit price sold at the greatest aggregate quantity.

    Related-buyer sales are excluded. Price levels are grouped by unit price.
    Ties on aggregate quantity are resolved by selecting the lowest unit price
    and then the earliest sale date, which is conservative and deterministic.

    Args:
        deductive_input: Method D input containing EU resale observations.

    Returns:
        Selection result with review rows and missing-field status.

    Raises:
        None.
    """

    if not deductive_input.resale_data:
        reason = (
            "REQUIRES_MORE_INFO: Method D requires an EU resale table with "
            "unit_price, quantity_sold, sale_date, commercial_level, buyer_related, "
            "and applicable deductions. A single unqualified retail price is not enough."
        )
        return MethodDSelectionResult(
            requires_more_info=True,
            missing_fields=["eu_resale_data"],
            reason=reason,
        )

    excluded_counts: dict[Decimal, int] = defaultdict(int)
    included: list[EUResaleData] = []
    for sale in deductive_input.resale_data:
        if sale.buyer_related:
            excluded_counts[sale.unit_price] += 1
            continue
        included.append(sale)

    if not included:
        return MethodDSelectionResult(
            requires_more_info=True,
            missing_fields=["eu_resale_data.unrelated_buyer_sales"],
            reason=("REQUIRES_MORE_INFO: Method D cannot use EU resale observations where all buyers are related."),
        )

    grouped: dict[Decimal, list[EUResaleData]] = defaultdict(list)
    for sale in included:
        grouped[sale.unit_price].append(sale)

    rows: list[MethodDPriceLevelReview] = []
    for unit_price, sales in grouped.items():
        aggregate_quantity = sum((sale.quantity_sold for sale in sales), Decimal("0"))
        commercial_levels = sorted(
            {sale.commercial_level.strip() for sale in sales if sale.commercial_level and sale.commercial_level.strip()}
        )
        earliest_sale_date = min((sale.sale_date for sale in sales), default=None)
        rows.append(
            MethodDPriceLevelReview(
                unit_price=unit_price,
                aggregate_quantity=aggregate_quantity,
                commercial_levels=commercial_levels,
                earliest_sale_date=earliest_sale_date,
                included_sale_count=len(sales),
                excluded_related_sale_count=excluded_counts.get(unit_price, 0),
            )
        )

    rows.sort(
        key=lambda row: (
            -row.aggregate_quantity,
            row.unit_price,
            row.earliest_sale_date or date.max,
        )
    )
    selected = rows[0]
    tied_rows = [row for row in rows if row.aggregate_quantity == selected.aggregate_quantity]
    tie_note = ""
    if len(tied_rows) > 1:
        tie_note = (
            " Tie-break applied: aggregate quantities matched, so the lowest "
            "unit price and then earliest sale date was selected."
        )

    reviewed_rows: list[MethodDPriceLevelReview] = []
    for row in rows:
        selected_row = row.unit_price == selected.unit_price
        reviewed_rows.append(
            row.model_copy(
                update={
                    "selected": selected_row,
                    "note": (
                        "Selected greatest aggregate quantity price."
                        if selected_row
                        else "Competing price level not selected."
                    )
                    + (tie_note if selected_row else ""),
                }
            )
        )

    return MethodDSelectionResult(
        selected_unit_price=selected.unit_price,
        selected_aggregate_quantity=selected.aggregate_quantity,
        price_levels=reviewed_rows,
        reason=("Selected the EU unit selling price at the greatest aggregate quantity." + tie_note),
    )
