"""Apply TARIC duty lookup and manual percent overrides on draft lines.

Used when a reviewer changes TARIC, origin, or the indicative duty percent
on the draft declaration screen. Lookup is always by the current 10-digit
code plus ISO-2 origin. Tests inject a fake duty service so unit coverage
never calls the official TARIC API.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol

from customs_assistant.batch.duty_treatment import EU_ORIGIN_NO_IMPORT_DUTY
from customs_assistant.core.countries import is_eu_member_country
from customs_assistant.core.duty_service import TaricDutyLookupOutcome, TaricDutyService
from customs_assistant.core.log_safety import log_safe_event

if TYPE_CHECKING:
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.core.duty_service import DutyResult

_logger = logging.getLogger(__name__)

_LOOKUP_APPLIED = "Ad valorem duty from TARIC for the current code and origin."
_LOOKUP_MISSING = (
    "TARIC did not return an ad valorem duty rate for the current code and origin."
)
_LOOKUP_FAILED = "TARIC duty lookup failed; enter an indicative duty percent."
_LOOKUP_EU_EXEMPT = (
    "TARIC returned no import-duty measure for this EU origin. Indicative 0% exempted."
)


class DutyRateLookup(Protocol):
    """Minimal TARIC duty lookup used by draft recalculation."""

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
    ) -> DutyResult:
        """Return the official duty result for one code and origin."""


def parse_duty_percent(raw: str) -> float | None:
    """Parse a reviewer-typed ad valorem percent.

    Empty input clears the rate. Commas, spaces, and a trailing ``%`` are
    accepted. Negative values are rejected.

    Args:
        raw: Form value from the draft duty cell.

    Returns:
        Parsed percent, or ``None`` when the field is cleared.

    Raises:
        ValueError: If the value is not a non-negative number.
    """

    cleaned = str(raw or "").strip().replace("%", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        return None
    try:
        rate = float(cleaned)
    except ValueError as exc:
        raise ValueError("invalid_duty_percent") from exc
    if rate < 0:
        raise ValueError("invalid_duty_percent")
    return rate


def normalized_taric_code(item: ProcessedLineItem) -> str | None:
    """Return the item's 10-digit TARIC code, or ``None`` if not declarable."""

    digits = "".join(ch for ch in str(item.taric_code or "") if ch.isdigit())
    return digits if len(digits) == 10 else None


def normalized_origin_country(item: ProcessedLineItem) -> str | None:
    """Return the item's ISO-2 origin, or ``None`` if missing/invalid."""

    country = str(item.origin_country or "").strip().upper()
    return country if len(country) == 2 and country.isalpha() else None


def recalculate_line_duty_amount(item: ProcessedLineItem) -> None:
    """Set ``duty_amount`` from customs value and the current percent.

    A stored ``duty_amount_override`` always wins. Negative or missing rates
    leave the amount empty.
    """

    if item.duty_amount_override is not None:
        item.duty_amount = float(item.duty_amount_override)
        return
    rate = item.duty_rate
    if rate is None or float(rate) < 0:
        item.duty_amount = None
        return
    duty_base = item.customs_value
    if duty_base is None and str(item.currency or "").upper() == "EUR":
        duty_base = item.invoice_value
    if duty_base is None:
        item.duty_amount = None
        return
    item.duty_amount = round(float(duty_base) * float(rate) / 100, 2)


def apply_manual_duty_percent(item: ProcessedLineItem, percent: float | None) -> None:
    """Store a reviewer-typed duty percent and recompute the amount.

    Args:
        item: Draft line being edited.
        percent: Ad valorem percent, or ``None`` to clear the rate.
    """

    if percent is None:
        item.duty_rate = None
        item.duty_rate_override = None
        item.duty_amount = None if item.duty_amount_override is None else float(
            item.duty_amount_override
        )
        return
    item.duty_rate_override = float(percent)
    item.duty_rate = float(percent)
    item.duty_treatment_review_required = False
    recalculate_line_duty_amount(item)


def apply_looked_up_duty_rate(item: ProcessedLineItem, rate: float | None) -> None:
    """Apply an official ad valorem rate, replacing any previous percent.

    Non-ad-valorem results (``None`` or negative sentinel) clear the snapshot
    rate so the reviewer can type a percent.
    """

    item.duty_rate_override = None
    if item.duty_treatment_basis == EU_ORIGIN_NO_IMPORT_DUTY:
        item.duty_treatment_basis = None
    if rate is None or float(rate) < 0:
        item.duty_rate = None
        if item.duty_amount_override is None:
            item.duty_amount = None
        else:
            item.duty_amount = float(item.duty_amount_override)
        return
    item.duty_rate = float(rate)
    item.duty_treatment_review_required = False
    recalculate_line_duty_amount(item)


async def refresh_line_duty_from_taric(
    item: ProcessedLineItem,
    *,
    duty_service: DutyRateLookup | None = None,
) -> DutyResult | None:
    """Look up duty for the current TARIC + origin and apply it.

    Lookup runs only when both a 10-digit TARIC and an ISO-2 origin are
    present. An EU origin with TARIC ``no_measure`` is stored as indicative
    0% exempted. Other empty or failed lookups leave the percent empty.

    Args:
        item: Draft line whose TARIC or origin just changed.
        duty_service: Injected TARIC client. Defaults to ``TaricDutyService``.

    Returns:
        The lookup result when a call was made, otherwise ``None``.
    """

    taric_code = normalized_taric_code(item)
    origin_country = normalized_origin_country(item)
    if taric_code is None or origin_country is None:
        return None

    service = duty_service or TaricDutyService()
    try:
        result = await service.get_duty_rate_with_warnings(taric_code, origin_country)
    except Exception as exc:
        log_safe_event(
            _logger,
            logging.WARNING,
            "draft.duty_lookup_failed",
            error=exc,
        )
        apply_looked_up_duty_rate(item, None)
        item.duty_breakdown = _LOOKUP_FAILED
        return None

    if (
        (result.rate is None or float(result.rate) < 0)
        and result.lookup_outcome is TaricDutyLookupOutcome.NO_MEASURE
        and is_eu_member_country(origin_country)
    ):
        apply_looked_up_duty_rate(item, 0.0)
        item.duty_treatment_basis = EU_ORIGIN_NO_IMPORT_DUTY
        item.duty_measure_source = result.source or "taric"
        item.duty_breakdown = _LOOKUP_EU_EXEMPT
        return result

    apply_looked_up_duty_rate(item, result.rate)
    if result.rate is None or float(result.rate) < 0:
        item.duty_breakdown = _LOOKUP_MISSING
        item.duty_measure_source = result.source or None
        return result
    item.duty_measure_source = result.source or "taric"
    item.duty_breakdown = f"{_LOOKUP_APPLIED} Rate {result.rate:g}%."
    return result
