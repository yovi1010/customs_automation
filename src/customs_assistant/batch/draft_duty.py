"""Apply TARIC duty lookup and manual percent overrides on draft lines.

Used when a reviewer changes TARIC, origin, or the indicative duty percent
on the draft declaration screen. Lookup geography follows proof class:
A.TR + CU-partner dispatch uses dispatch; EUR.1 and ordinary filings use
origin. Tests inject a fake duty service so unit coverage never calls the
official TARIC API.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from customs_assistant.batch.duty_treatment import (
    EU_ORIGIN_NO_IMPORT_DUTY,
    EU_TR_CUSTOMS_UNION_ATR,
    PREFERENTIAL_AGREEMENT,
    DutyTreatmentResolverInput,
    customs_union_duty_lookup_country,
    eu_origin_no_import_duty_allowed,
    resolve_duty_treatment,
)
from customs_assistant.core.duty_service import TaricDutyLookupOutcome, TaricDutyService
from customs_assistant.core.log_safety import log_safe_event

if TYPE_CHECKING:
    from customs_assistant.batch.models import ProcessedLineItem
    from customs_assistant.core.duty_service import DutyResult

_logger = logging.getLogger(__name__)

_LOOKUP_APPLIED = "Ad valorem duty from TARIC for the current code and lookup country."
_LOOKUP_MISSING = (
    "TARIC did not return an ad valorem duty rate for the current code and lookup country."
)
_LOOKUP_FAILED = "TARIC duty lookup failed; enter an indicative duty percent."
_RETRY_TARIC_WARNING = "Retry TARIC/NTM enrichment"
_TARIC_DUTY_MISSING_KEY = "taric_duty"
_LOOKUP_EU_EXEMPT = (
    "TARIC returned no import-duty measure for this EU origin. Indicative 0% exempted."
)
_LOOKUP_CU_ZERO = "Official TARIC customs-union duty for A.TR movement. Indicative 0%."
_LOOKUP_PREFERENTIAL_ZERO = "Filing-ready preferential origin. Indicative 0%."

_CLEARABLE_TREATMENT_BASES = {
    EU_ORIGIN_NO_IMPORT_DUTY,
    EU_TR_CUSTOMS_UNION_ATR,
    PREFERENTIAL_AGREEMENT,
}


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
    if item.duty_treatment_basis in _CLEARABLE_TREATMENT_BASES:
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


def _mark_duty_lookup_unavailable(item: ProcessedLineItem) -> None:
    """Record that official TARIC duty could not be retrieved for this line."""

    if _TARIC_DUTY_MISSING_KEY not in item.missing_information:
        item.missing_information.append(_TARIC_DUTY_MISSING_KEY)
    if _RETRY_TARIC_WARNING not in item.regulatory_warnings:
        item.regulatory_warnings.append(_RETRY_TARIC_WARNING)
    item.duty_breakdown = _LOOKUP_FAILED


def _clear_duty_lookup_unavailable(item: ProcessedLineItem) -> None:
    """Clear a previous official-lookup failure once TARIC answers."""

    item.missing_information = [
        value
        for value in item.missing_information
        if value != _TARIC_DUTY_MISSING_KEY
    ]
    item.regulatory_warnings = [
        value
        for value in item.regulatory_warnings
        if value != _RETRY_TARIC_WARNING
    ]


async def refresh_line_duty_from_taric(
    item: ProcessedLineItem,
    *,
    duty_service: DutyRateLookup | None = None,
    dispatch_country: str | None = None,
    proof_types: Sequence[str] | None = None,
) -> DutyResult | None:
    """Look up duty for the current TARIC and proof-class geography.

    Lookup runs only when both a 10-digit TARIC and an ISO-2 origin are
    present. A.TR with Türkiye dispatch looks up dispatch; other proofs look
    up origin. EU-origin ``no_measure`` becomes 0% exempted only for an
    intra-EU movement.

    Args:
        item: Draft line whose TARIC or origin just changed.
        duty_service: Injected TARIC client. Defaults to ``TaricDutyService``.
        dispatch_country: Extracted country of dispatch when known.
        proof_types: Detected A.TR / EUR.1 / statement labels for the packet.

    Returns:
        The lookup result when a call was made, otherwise ``None``.
    """

    taric_code = normalized_taric_code(item)
    origin_country = normalized_origin_country(item)
    if taric_code is None or origin_country is None:
        return None

    proofs = [str(value).strip() for value in (proof_types or ()) if str(value).strip()]
    if item.proof_of_origin:
        proofs.append(str(item.proof_of_origin).strip())
    lookup_country = (
        customs_union_duty_lookup_country(
            dispatch_country=dispatch_country,
            proof_types=proofs,
        )
        or origin_country
    )

    service = duty_service or TaricDutyService()
    try:
        result = await service.get_duty_rate_with_warnings(taric_code, lookup_country)
    except Exception as exc:
        log_safe_event(
            _logger,
            logging.WARNING,
            "draft.duty_lookup_failed",
            error=exc,
        )
        apply_looked_up_duty_rate(item, None)
        _mark_duty_lookup_unavailable(item)
        return None

    if result.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE and (
        result.rate is None or float(result.rate) < 0
    ):
        apply_looked_up_duty_rate(item, None)
        _mark_duty_lookup_unavailable(item)
        return result
    _clear_duty_lookup_unavailable(item)

    measure = result.selected_measure
    default_rate: Decimal | None = None
    if result.rate is not None and float(result.rate) >= 0:
        default_rate = Decimal(str(result.rate))
    customs_value = None
    if item.customs_value is not None:
        customs_value = Decimal(str(item.customs_value))
    treatment = resolve_duty_treatment(
        DutyTreatmentResolverInput(
            line_id=item.line_id or str(item.line_number),
            taric_code=taric_code,
            dispatch_country=dispatch_country,
            non_preferential_origin=origin_country,
            proof_types=proofs,
            selected_agreement=item.preference_agreement,
            preference_eligible=item.preference_eligible is True,
            customs_value=customs_value,
            default_duty_rate=default_rate,
            taric_measure_type_id=(
                measure.measure_type_id if measure is not None else None
            ),
            taric_measure_description=(
                measure.description if measure is not None else None
            ),
            taric_measure_regulation_id=(
                measure.regulation_id if measure is not None else None
            ),
            measure_source=result.source or "",
        )
    )
    if treatment.treatment_basis == EU_TR_CUSTOMS_UNION_ATR:
        apply_looked_up_duty_rate(item, 0.0)
        item.duty_treatment_basis = EU_TR_CUSTOMS_UNION_ATR
        item.duty_treatment_review_required = treatment.review_required
        item.duty_measure_source = result.source or "taric"
        item.duty_breakdown = _LOOKUP_CU_ZERO
        return result
    if treatment.treatment_basis == PREFERENTIAL_AGREEMENT:
        apply_looked_up_duty_rate(item, 0.0)
        item.duty_treatment_basis = PREFERENTIAL_AGREEMENT
        item.duty_treatment_review_required = treatment.review_required
        item.duty_measure_source = result.source or "taric"
        item.duty_breakdown = _LOOKUP_PREFERENTIAL_ZERO
        return result

    if (
        (result.rate is None or float(result.rate) < 0)
        and result.lookup_outcome is TaricDutyLookupOutcome.NO_MEASURE
        and eu_origin_no_import_duty_allowed(
            origin_country=origin_country,
            dispatch_country=dispatch_country,
            proof_types=proofs,
        )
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
