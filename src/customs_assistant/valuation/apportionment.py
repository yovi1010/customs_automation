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
from decimal import ROUND_FLOOR, Decimal, getcontext

logger = logging.getLogger(__name__)

# Use sufficient precision for division
getcontext().prec = 28
_CENT = Decimal("0.01")


class ApportionmentLine:
    """A single line item with the data needed for apportionment.

    Attributes:
        gross_weight: Weight in kg from packing list (None if unknown).
        line_value: Invoice line value in the invoice currency.
    """

    def __init__(
        self,
        gross_weight: Decimal | None = None,
        line_value: Decimal | None = None,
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
            raise ValueError(f"Line {i} has no gross_weight — cannot apportion by weight")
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
            raise ValueError(f"Line {i} has no line_value — cannot apportion by value")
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
    all_have_weight = all(line.gross_weight is not None and line.gross_weight > 0 for line in lines)
    if all_have_weight:
        try:
            return apportion_by_weight(lines, total_amount), "weight"
        except ValueError:
            logger.warning("Weight apportionment failed, falling back to value")

    all_have_value = all(line.line_value is not None and line.line_value > 0 for line in lines)
    if all_have_value:
        return apportion_by_value(lines, total_amount), "value"

    raise ValueError("Cannot apportion: some lines lack both gross_weight and line_value")


def _distribute(
    shares: list[Decimal],
    total_share: Decimal,
    total_amount: Decimal,
) -> list[Decimal]:
    """Distribute *total_amount* proportional to *shares*.

    Uses largest-remainder allocation so rounded line amounts sum exactly to
    *total_amount* while preserving proportional shares before rounding.
    """

    return allocate_largest_remainder(
        shares,
        total_amount,
        total_share=total_share,
    )


def allocate_largest_remainder(
    shares: list[Decimal],
    total_amount: Decimal,
    *,
    total_share: Decimal | None = None,
    precision: Decimal = _CENT,
) -> list[Decimal]:
    """Allocate a Decimal amount exactly using largest remainders.

    Args:
        shares: Non-negative proportional shares for each output line.
        total_amount: Total amount to allocate.
        total_share: Optional precomputed sum of shares.
        precision: Currency precision, normally one cent.

    Returns:
        Rounded allocations whose sum equals ``total_amount`` rounded to
        ``precision``.

    Raises:
        ValueError: If shares are invalid or precision is not positive.
    """

    if precision <= 0:
        raise ValueError("precision must be positive")
    if not shares:
        return []
    if any(share < 0 for share in shares):
        raise ValueError("shares must be non-negative")

    share_total = total_share if total_share is not None else sum(shares, Decimal("0"))
    if share_total <= 0:
        raise ValueError(f"Total share is zero or negative: {share_total}")

    rounded_total = total_amount.quantize(precision)
    exact_amounts = [(rounded_total * share) / share_total for share in shares]
    floors: list[Decimal] = []
    remainders: list[tuple[Decimal, int]] = []

    for index, exact in enumerate(exact_amounts):
        floor_units = (exact / precision).to_integral_value(rounding=ROUND_FLOOR)
        floor_amount = floor_units * precision
        floors.append(floor_amount)
        remainders.append((exact - floor_amount, index))

    allocated = sum(floors, Decimal("0"))
    remainder_units = int(((rounded_total - allocated) / precision).to_integral_value())
    if remainder_units < 0:
        raise ValueError("largest-remainder allocation produced a negative remainder")

    result = list(floors)
    for _remainder, index in sorted(remainders, key=lambda item: (-item[0], item[1]))[:remainder_units]:
        result[index] += precision

    return result
