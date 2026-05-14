"""
Apportionment of auxiliary costs (freight, insurance, loading, brokerage)
across multi-line invoices per UCC IA Article 138.

Default apportionment method:
  1. By gross weight — when packing list weights are available.
  2. By invoice line value — fallback when weights are missing.

Each function returns a list of Decimal amounts that sums exactly to
the total, rounded to 2 decimal places with the remainder distributed
to the first line(s) to prevent accumulation error.
"""

import logging
from decimal import Decimal, ROUND_HALF_UP, getcontext
from typing import Optional

logger = logging.getLogger(__name__)

# Use sufficient precision for division
getcontext().prec = 28


class ApportionmentLine:
    """A single line item with the data needed for apportionment.

    Attributes:
        gross_weight: Weight in kg from packing list (None if unknown).
        line_value: Invoice line value in the invoice currency.
    """

    def __init__(
        self,
        gross_weight: Optional[Decimal] = None,
        line_value: Optional[Decimal] = None,
    ):
        self.gross_weight = gross_weight
        self.line_value = line_value


def apportion_by_weight(
    lines: list[ApportionmentLine],
    total_amount: Decimal,
) -> list[Decimal]:
    """Apportion *total_amount* across lines proportional to gross weight.

    Args:
        lines: Line items with ``gross_weight`` populated.
        total_amount: The total amount to distribute (e.g. total freight).

    Returns:
        A list of Decimal amounts, one per line, that sums exactly to
        *total_amount*.

    Raises:
        ValueError: If any line has a negative weight, or total weight is
            zero/negative, or any weight is None.
    """
    if not lines:
        return []

    weights: list[Decimal] = []
    for i, line in enumerate(lines):
        if line.gross_weight is None:
            raise ValueError(
                f"Line {i} has no gross_weight — cannot apportion by weight"
            )
        if line.gross_weight < 0:
            raise ValueError(f"Line {i} has negative gross_weight: {line.gross_weight}")
        weights.append(line.gross_weight)

    total_weight = sum(weights)
    if total_weight <= 0:
        raise ValueError(f"Total weight is zero or negative: {total_weight}")

    return _distribute(weights, total_weight, total_amount)


def apportion_by_value(
    lines: list[ApportionmentLine],
    total_amount: Decimal,
) -> list[Decimal]:
    """Apportion *total_amount* across lines proportional to invoice line value.

    Args:
        lines: Line items with ``line_value`` populated.
        total_amount: The total amount to distribute (e.g. total freight).

    Returns:
        A list of Decimal amounts, one per line, that sums exactly to
        *total_amount*.

    Raises:
        ValueError: If any line has a negative value, or total value is
            zero/negative, or any value is None.
    """
    if not lines:
        return []

    values: list[Decimal] = []
    for i, line in enumerate(lines):
        if line.line_value is None:
            raise ValueError(
                f"Line {i} has no line_value — cannot apportion by value"
            )
        if line.line_value < 0:
            raise ValueError(f"Line {i} has negative line_value: {line.line_value}")
        values.append(line.line_value)

    total_value = sum(values)
    if total_value <= 0:
        raise ValueError(f"Total value is zero or negative: {total_value}")

    return _distribute(values, total_value, total_amount)


def apportion_auto(
    lines: list[ApportionmentLine],
    total_amount: Decimal,
) -> tuple[list[Decimal], str]:
    """Apportion using the best available method.

    Priority:
      1. By weight if ALL lines have ``gross_weight`` set and total > 0.
      2. Fall back to by value if ALL lines have ``line_value`` set.
      3. Raise if neither method is possible.

    Returns:
        (apportioned_amounts, method_name) where method_name is
        ``"weight"`` or ``"value"``.
    """
    all_have_weight = all(
        line.gross_weight is not None and line.gross_weight > 0 for line in lines
    )
    if all_have_weight:
        try:
            return apportion_by_weight(lines, total_amount), "weight"
        except ValueError:
            logger.warning("Weight apportionment failed, falling back to value")

    all_have_value = all(
        line.line_value is not None and line.line_value > 0 for line in lines
    )
    if all_have_value:
        return apportion_by_value(lines, total_amount), "value"

    raise ValueError(
        "Cannot apportion: some lines lack both gross_weight and line_value"
    )


def _distribute(
    shares: list[Decimal],
    total_share: Decimal,
    total_amount: Decimal,
) -> list[Decimal]:
    """Distribute *total_amount* proportional to *shares*.

    Uses ROUND_HALF_UP and allocates rounding remainder to the first
    lines to ensure the result sums exactly to *total_amount*.
    """
    result: list[Decimal] = []
    allocated = Decimal("0")

    for share in shares:
        proportion = share / total_share
        amount = (total_amount * proportion).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        result.append(amount)
        allocated += amount

    # Distribute rounding remainder to first line(s)
    remainder = total_amount - allocated
    idx = 0
    while remainder != Decimal("0") and idx < len(result):
        penny = Decimal("0.01") if remainder > 0 else Decimal("-0.01")
        result[idx] += penny
        allocated += penny
        remainder = total_amount - allocated
        idx += 1

    return result