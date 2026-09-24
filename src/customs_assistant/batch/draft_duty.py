"""Apply TARIC duty lookup and manual percent overrides on draft lines.

Used when a reviewer changes TARIC, origin, or the indicative duty percent
on the draft declaration screen. Lookup geography follows proof class:
A.TR + CU-partner dispatch uses dispatch; EUR.1 and ordinary filings use
origin. Tests inject a fake duty service so unit coverage never calls the
official TARIC API.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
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
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricLineContext,
    build_declaration_taric_enrichment,
)
from customs_assistant.core.duty_service import (
    TaricConditionEvidenceInput,
    TaricDutyLookupOutcome,
    TaricDutyService,
)
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.regulatory_context import TaricRegulatoryContext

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
_MANUAL_RATE_REVIEW_WARNING = (
    "Manual duty rate requires review after the origin or tariff context changed."
)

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
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> DutyResult:
        """Return the official duty result for one code and origin."""


@dataclass(frozen=True)
class DutyLookupInputIdentity:
    """Immutable input identity used to reject stale draft lookup responses.

    The identity intentionally contains only fields used by the current
    ``get_duty_rate_with_warnings`` boundary: code, product/lookup geography,
    language, effective date, and typed condition evidence. Destination,
    procedure, and preference remain richer-enrichment context and are not
    invented as endpoint keyword arguments.
    """

    taric_code: str
    origin_country: str
    lookup_country: str
    language: str
    reference_date: str
    condition_evidence: tuple[str, ...]


def _condition_evidence_identity(
    condition_evidence: TaricConditionEvidenceInput | None,
) -> tuple[str, ...]:
    """Return a deterministic, local identity for supported condition evidence."""

    if condition_evidence is None:
        return ()
    if isinstance(condition_evidence, Mapping):
        return tuple(
            f"{str(key)}={bool(value)}"
            for key, value in sorted(condition_evidence.items())
        )
    return tuple(item.model_dump_json() for item in condition_evidence)


def _reference_date_for_refresh(
    *,
    regulatory_context: TaricRegulatoryContext | None,
    reference_date: date | str | None,
) -> date | str | None:
    """Prefer the typed resolved context date without creating a date heuristic."""

    if regulatory_context is not None and regulatory_context.effective_date is not None:
        return regulatory_context.effective_date
    return reference_date


def _duty_lookup_input_identity(
    item: ProcessedLineItem,
    *,
    taric_code: str,
    origin_country: str,
    lookup_country: str,
    language: str | None,
    regulatory_context: TaricRegulatoryContext | None,
    reference_date: date | str | None,
    condition_evidence: TaricConditionEvidenceInput | None,
) -> DutyLookupInputIdentity:
    """Capture the supported lookup inputs currently bound to a draft line."""

    current_code = normalized_taric_code(item)
    current_origin = normalized_origin_country(item)
    effective_reference_date = _reference_date_for_refresh(
        regulatory_context=regulatory_context,
        reference_date=reference_date,
    )
    return DutyLookupInputIdentity(
        taric_code=current_code or taric_code,
        origin_country=current_origin or origin_country,
        lookup_country=lookup_country,
        language=str(language or ""),
        reference_date=(
            effective_reference_date.isoformat()
            if isinstance(effective_reference_date, date)
            else str(effective_reference_date or "")
        ),
        condition_evidence=_condition_evidence_identity(condition_evidence),
    )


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
    if not math.isfinite(rate) or rate < 0:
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
    if rate is None or not math.isfinite(float(rate)) or float(rate) < 0:
        item.duty_amount = None
        return
    duty_base = item.customs_value
    if duty_base is None and str(item.currency or "").upper() == "EUR":
        duty_base = item.invoice_value
    if duty_base is None or not math.isfinite(float(duty_base)) or float(duty_base) < 0:
        item.duty_amount = None
        return
    item.duty_amount = float(
        (Decimal(str(duty_base)) * Decimal(str(rate)) / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP,
        )
    )


def apply_manual_duty_percent(item: ProcessedLineItem, percent: float | None) -> None:
    """Store a reviewer-typed duty percent and recompute the amount.

    Args:
        item: Draft line being edited.
        percent: Ad valorem percent, or ``None`` to clear the rate.
    """

    item._duty_refresh_generation += 1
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


def invalidate_line_duty(item: ProcessedLineItem) -> None:
    """Invalidate calculated duty while retaining attributable manual amounts."""

    item._duty_refresh_generation += 1
    item.duty_taric_snapshot = None
    if item.duty_rate_override is None:
        apply_looked_up_duty_rate(item, None)
        item.duty_measure_source = None
        item.duty_breakdown = "Duty not checked: current origin or tariff input is missing."
    else:
        mark_manual_duty_rate_for_review(item)
    item.duty_treatment_review_required = True
    if "taric_duty" not in item.missing_information:
        item.missing_information.append("taric_duty")


def mark_manual_duty_rate_for_review(item: ProcessedLineItem) -> None:
    """Retain a reviewer rate while making changed lookup context reviewable."""

    if item.duty_rate_override is None:
        return
    item.duty_treatment_review_required = True
    if _MANUAL_RATE_REVIEW_WARNING not in item.regulatory_warnings:
        item.regulatory_warnings.append(_MANUAL_RATE_REVIEW_WARNING)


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

    item.duty_taric_snapshot = None
    if _TARIC_DUTY_MISSING_KEY not in item.missing_information:
        item.missing_information.append(_TARIC_DUTY_MISSING_KEY)
    if _RETRY_TARIC_WARNING not in item.regulatory_warnings:
        item.regulatory_warnings.append(_RETRY_TARIC_WARNING)
    item.duty_lookup_failed = True
    item.duty_lookup_error_code = None
    item.duty_review_reason = "Official TARIC lookup failed. Retry the lookup."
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
    language: str | None = None,
    regulatory_context: TaricRegulatoryContext | None = None,
    reference_date: date | str | None = None,
    condition_evidence: TaricConditionEvidenceInput | None = None,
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
        language: UI language supported by the duty service.
        regulatory_context: Typed job context resolved by the decision pipeline.
        reference_date: Legacy compatible date fallback when the context lacks one.
        condition_evidence: Typed review evidence for conditional measures.

    Returns:
        The lookup result when a call was made, otherwise ``None``.
    """

    item._duty_refresh_generation += 1
    generation = item._duty_refresh_generation
    manual_state = (item.duty_rate_override, item.duty_amount_override, len(item.valuation_override_records))
    taric_code = normalized_taric_code(item)
    origin_country = normalized_origin_country(item)
    if taric_code is None or origin_country is None:
        invalidate_line_duty(item)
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
    effective_reference_date = _reference_date_for_refresh(
        regulatory_context=regulatory_context,
        reference_date=reference_date,
    )
    input_identity = _duty_lookup_input_identity(
        item,
        taric_code=taric_code,
        origin_country=origin_country,
        lookup_country=lookup_country,
        language=language,
        regulatory_context=regulatory_context,
        reference_date=reference_date,
        condition_evidence=condition_evidence,
    )

    def input_is_current() -> bool:
        """Reject a late response when a user has changed supported inputs."""

        if generation != item._duty_refresh_generation:
            return False
        if manual_state != (item.duty_rate_override, item.duty_amount_override, len(item.valuation_override_records)):
            return False
        if normalized_taric_code(item) != taric_code or normalized_origin_country(item) != origin_country:
            return False
        return input_identity == _duty_lookup_input_identity(
            item,
            taric_code=taric_code,
            origin_country=origin_country,
            lookup_country=lookup_country,
            language=language,
            regulatory_context=regulatory_context,
            reference_date=reference_date,
            condition_evidence=condition_evidence,
        )

    service = duty_service or TaricDutyService()
    try:
        result = await service.get_duty_rate_with_warnings(
            taric_code,
            lookup_country,
            language=language,
            reference_date=effective_reference_date,
            condition_evidence=condition_evidence,
        )
    except Exception as exc:
        if not input_is_current():
            return None
        log_safe_event(
            _logger,
            logging.WARNING,
            "draft.duty_lookup_failed",
            error=exc,
        )
        apply_looked_up_duty_rate(item, None)
        _mark_duty_lookup_unavailable(item)
        return None

    if not input_is_current():
        return result

    if result.lookup_outcome is TaricDutyLookupOutcome.UPSTREAM_FAILURE and (
        result.rate is None or float(result.rate) < 0
    ):
        apply_looked_up_duty_rate(item, None)
        _mark_duty_lookup_unavailable(item)
        item.duty_lookup_error_code = result.lookup_error_code
        return result
    _clear_duty_lookup_unavailable(item)

    if regulatory_context is not None:
        line_context = regulatory_context.model_copy(update={"origin_country": origin_country})
        item.duty_taric_snapshot = build_declaration_taric_enrichment(
            DeclarationTaricLineContext(
                line_id=item.line_id or str(item.line_number), taric_code=taric_code,
                regulatory_context=line_context, duty_treatment_country=lookup_country,
                classification_approved=item.classification_candidate_confirmed,
                condition_evidence=list(result.measure_evaluation.condition_evidence)
                if result.measure_evaluation is not None else [],
            ), result,
        )

    missing_context = regulatory_context.missing_required_inputs() if regulatory_context is not None else []
    unresolved = result.lookup_outcome == TaricDutyLookupOutcome.CONDITIONAL_MEASURE or bool(missing_context)
    item.duty_lookup_failed = False
    item.duty_lookup_error_code = None
    if unresolved:
        item.candidate_duty_rate = float(result.rate) if result.rate is not None and result.rate >= 0 else None
        apply_looked_up_duty_rate(item, None)
        item.duty_amount = None
        item.duty_treatment_review_required = True
        item.duty_review_reason = (
            "Confirm TARIC applicability: " + ", ".join(value.replace("_", " ") for value in missing_context)
            if missing_context else "Confirm the evidence required by the conditional TARIC measure."
        )
        item.duty_breakdown = item.duty_review_reason
        item.duty_measure_source = result.source or None
        return result
    item.duty_review_reason = None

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
        if _TARIC_DUTY_MISSING_KEY not in item.missing_information:
            item.missing_information.append(_TARIC_DUTY_MISSING_KEY)
        item.duty_review_reason = "No applicable ad valorem duty rate was returned; duty remains unresolved."
        item.duty_treatment_review_required = True
        return result
    item.duty_measure_source = result.source or "taric"
    item.duty_breakdown = f"{_LOOKUP_APPLIED} Rate {result.rate:g}%."
    return result
