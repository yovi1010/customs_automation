"""Deterministic batch duty-treatment resolver."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, Field

from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.core.countries import is_eu_member_country, normalize_country_code

EU_TR_CUSTOMS_UNION_ATR = "EU_TR_CUSTOMS_UNION_ATR"
PREFERENTIAL_AGREEMENT = "PREFERENTIAL_AGREEMENT"
MFN_DUTY = "MFN_DUTY"
DUTY_TREATMENT_REVIEW = "DUTY_TREATMENT_REVIEW"
UNRESOLVED_DUTY_RATE = "UNRESOLVED_DUTY_RATE"
EU_ORIGIN_NO_IMPORT_DUTY = "EU_ORIGIN_NO_IMPORT_DUTY"

_TURKIYE_ALIASES = {"TR", "TURKEY", "TURKIYE", "TÜRKIYE"}
_CUSTOMS_UNION_DUTY_MEASURE_TYPES = {106}


class DutyTreatmentResolverInput(BaseModel):
    """Input facts for deterministic duty-treatment resolution.

    Args:
        line_id: Declaration line identifier.
        taric_code: TARIC/CN code for the declared goods.
        declaration_date: Import/declaration date.
        import_member_state: Import Member State.
        dispatch_country: Dispatch/export country.
        non_preferential_origin: Product non-preferential origin country.
        proof_types: Proof/treatment documents detected for the shipment.
        selected_agreement: Selected preferential agreement or customs-union regime.
        preference_eligible: Whether preferential-origin evidence is filing-ready.
        preferential_origin_country: Preferential-origin country, when separately known.
        preferential_origin_statement: Preferential-origin statement/proof, when present.
        preference_claimed: Explicit reviewer/document claim flag.
        preference_available: Explicit availability flag from origin/preference checks.
        preference_needs_review: Explicit review flag from origin/preference checks.
        customs_value: Customs value used to calculate duty amount.
        default_duty_rate: Tariff/default duty rate from existing valuation.
        taric_measure_type_id: Official TARIC measure type selected for the duty rate.
        taric_measure_description: Official TARIC measure description selected for the rate.
        taric_measure_regulation_id: Regulation identifier for the selected rate measure.
        measure_source: Source/version/date for the default measure.
    """

    line_id: str
    taric_code: str
    declaration_date: date | None = None
    import_member_state: str | None = None
    dispatch_country: str | None = None
    non_preferential_origin: str | None = None
    proof_types: list[str] = Field(default_factory=list)
    selected_agreement: str | None = None
    preference_eligible: bool = False
    preferential_origin_country: str | None = None
    preferential_origin_statement: str | None = None
    preference_claimed: bool | None = None
    preference_available: bool | None = None
    preference_needs_review: bool | None = None
    customs_value: Decimal | None = None
    default_duty_rate: Decimal | None = None
    taric_measure_type_id: int | None = None
    taric_measure_description: str | None = None
    taric_measure_regulation_id: str | None = None
    measure_source: str = ""


def has_atr_proof(proof_types: Sequence[str]) -> bool:
    """Return whether proof types include an A.TR movement certificate.

    Args:
        proof_types: Detected proof or movement-document labels.

    Returns:
        True when an A.TR free-circulation document is present.
    """

    return _has_atr(list(proof_types))


def customs_union_duty_lookup_country(
    *,
    dispatch_country: str | None,
    proof_types: Sequence[str],
) -> str | None:
    """Return TARIC geography for customs-union duty, else ``None``.

    A.TR is movement/free-circulation evidence, not origin. Lookup uses
    dispatch, and only when that dispatch is the EU–Türkiye CU partner.
    Preferential proofs (EUR.1, EUR-MED, statement on origin, REX, Form A)
    and ordinary MFN filings leave this ``None`` so callers use origin.

    Args:
        dispatch_country: Extracted country of dispatch/export.
        proof_types: Detected proof or movement-document labels.

    Returns:
        ``"TR"`` when A.TR and Türkiye dispatch are both present, otherwise
        ``None``.
    """

    if not has_atr_proof(proof_types):
        return None
    if not _is_turkiye(dispatch_country):
        return None
    return "TR"


def eu_origin_no_import_duty_allowed(
    *,
    origin_country: str | None,
    dispatch_country: str | None,
    proof_types: Sequence[str],
) -> bool:
    """Return whether EU-origin ``no_measure`` may become 0% exempted.

    That exemption is for an intra-EU movement. A third-country dispatch or
    an A.TR movement document means this is still an import, even if product
    origin is an EU member.

    Args:
        origin_country: Non-preferential product origin.
        dispatch_country: Extracted country of dispatch/export.
        proof_types: Detected proof or movement-document labels.

    Returns:
        True only when origin is EU, there is no A.TR, and dispatch is EU or
        missing.
    """

    if not is_eu_member_country(origin_country):
        return False
    if has_atr_proof(proof_types):
        return False
    if dispatch_country and not is_eu_member_country(dispatch_country):
        return False
    return True


def resolve_duty_treatment(
    request: DutyTreatmentResolverInput,
) -> DutyTreatmentResult:
    """Resolve duty treatment deterministically from supplied evidence.

    Args:
        request: Explicit treatment input facts.

    Returns:
        Duty treatment result with rate, amount, basis, evidence, and review state.
    """

    if (
        _has_atr(request.proof_types)
        and _is_turkiye(request.dispatch_country)
        and _has_zero_customs_union_duty_measure(request)
    ):
        evidence = _evidence_used(
            request,
            extra=["A.TR/free-circulation evidence", "official TARIC customs-union duty measure"],
        )
        return DutyTreatmentResult(
            line_id=request.line_id,
            route="customs_union",
            status="selected",
            treatment_name="EU-Turkiye customs union (A.TR)",
            duty_rate=Decimal("0"),
            duty_amount=_duty_amount(request.customs_value, Decimal("0")),
            treatment_basis=EU_TR_CUSTOMS_UNION_ATR,
            measure_source=request.measure_source,
            evidence=evidence,
            evidence_used=evidence,
            review_required=False,
            why_not_preferential=(
                "Preferential origin was not used; A.TR movement/free-circulation "
                "treatment was evaluated separately from product origin."
            ),
            **_separated_treatment_fields(
                request,
                duty_rate_preferential=Decimal("0"),
                duty_due_final=_duty_amount(request.customs_value, Decimal("0")),
            ),
        )

    if _has_atr(request.proof_types) and _is_turkiye(request.dispatch_country):
        reason = (
            "A.TR/free-circulation evidence requires manual duty review because "
            "no official zero-rate TARIC customs-union duty measure was selected."
        )
        if request.default_duty_rate is None:
            evidence = _evidence_used(request, extra=["A.TR/free-circulation evidence"])
            return DutyTreatmentResult(
                line_id=request.line_id,
                route="customs_union",
                status="requires_review",
                treatment_name="EU-Turkiye customs union (A.TR) candidate",
                duty_rate=None,
                duty_amount=None,
                treatment_basis=DUTY_TREATMENT_REVIEW,
                measure_source=request.measure_source,
                evidence=evidence,
                evidence_used=evidence,
                required_actions=["duty_treatment_review", "manual_treatment_review"],
                notes=[f"{reason} Default duty rate is unresolved."],
                review_required=True,
                why_not_preferential=f"{reason} Default duty rate is unresolved.",
                **_separated_treatment_fields(
                    request,
                    duty_rate_preferential=Decimal("0"),
                ),
            )
        evidence = _evidence_used(request, extra=["A.TR/free-circulation evidence"])
        return DutyTreatmentResult(
            line_id=request.line_id,
            route="customs_union",
            status="requires_review",
            treatment_name="EU-Turkiye customs union (A.TR) candidate",
            duty_rate=request.default_duty_rate,
            duty_amount=_duty_amount(request.customs_value, request.default_duty_rate),
            treatment_basis=DUTY_TREATMENT_REVIEW,
            measure_source=request.measure_source,
            evidence=evidence,
            evidence_used=evidence,
            required_actions=["duty_treatment_review", "manual_treatment_review"],
            notes=[reason],
            review_required=True,
            why_not_preferential=reason,
            **_separated_treatment_fields(
                request,
                duty_rate_preferential=Decimal("0"),
                duty_due_provisional=_duty_amount(request.customs_value, request.default_duty_rate),
            ),
        )

    if request.selected_agreement and request.preference_eligible:
        evidence = _evidence_used(
            request,
            extra=["selected preferential agreement"],
        )
        return DutyTreatmentResult(
            line_id=request.line_id,
            route="preferential_agreement",
            status="selected",
            treatment_name=request.selected_agreement,
            agreement_slug=request.selected_agreement,
            agreement_name=request.selected_agreement,
            duty_rate=Decimal("0"),
            duty_amount=_duty_amount(request.customs_value, Decimal("0")),
            treatment_basis=PREFERENTIAL_AGREEMENT,
            measure_source=request.measure_source,
            evidence=evidence,
            evidence_used=evidence,
            review_required=False,
            why_not_preferential=None,
            **_separated_treatment_fields(
                request,
                duty_rate_preferential=Decimal("0"),
                duty_due_final=_duty_amount(request.customs_value, Decimal("0")),
            ),
        )

    if _is_turkiye(request.dispatch_country):
        reason = "A.TR/free-circulation evidence missing."
        if request.default_duty_rate is None:
            return _manual_review_result(
                request,
                treatment_basis=UNRESOLVED_DUTY_RATE,
                reason=f"{reason} Default duty rate is unresolved.",
            )
        evidence = _evidence_used(request)
        return DutyTreatmentResult(
            line_id=request.line_id,
            route="ordinary_duty",
            status="requires_review",
            treatment_name="Default duty pending A.TR/free-circulation review",
            duty_rate=request.default_duty_rate,
            duty_amount=_duty_amount(request.customs_value, request.default_duty_rate),
            treatment_basis=MFN_DUTY,
            measure_source=request.measure_source,
            evidence=evidence,
            evidence_used=evidence,
            required_actions=["atr_free_circulation_evidence"],
            notes=[reason],
            review_required=True,
            why_not_preferential=reason,
            **_separated_treatment_fields(
                request,
                duty_due_provisional=_duty_amount(request.customs_value, request.default_duty_rate),
            ),
        )

    if request.default_duty_rate is None:
        return _manual_review_result(
            request,
            treatment_basis=UNRESOLVED_DUTY_RATE,
            reason="Duty rate unresolved; no deterministic duty treatment can be applied.",
        )

    evidence = _evidence_used(request)
    return DutyTreatmentResult(
        line_id=request.line_id,
        route="ordinary_duty",
        status="selected",
        treatment_name="Default third-country duty",
        duty_rate=request.default_duty_rate,
        duty_amount=_duty_amount(request.customs_value, request.default_duty_rate),
        treatment_basis=MFN_DUTY,
        measure_source=request.measure_source,
        evidence=evidence,
        evidence_used=evidence,
        review_required=False,
        **_separated_treatment_fields(
            request,
            duty_due_final=_duty_amount(request.customs_value, request.default_duty_rate),
        ),
    )


def _manual_review_result(
    request: DutyTreatmentResolverInput,
    *,
    treatment_basis: str,
    reason: str,
) -> DutyTreatmentResult:
    evidence = _evidence_used(request)
    return DutyTreatmentResult(
        line_id=request.line_id,
        route="manual_review",
        status="requires_review",
        treatment_name="Duty treatment manual review",
        duty_rate=None,
        duty_amount=None,
        treatment_basis=treatment_basis,
        measure_source=request.measure_source,
        evidence=evidence,
        evidence_used=evidence,
        required_actions=["duty_treatment_review"],
        notes=[reason],
        review_required=True,
        why_not_preferential=reason,
        **_separated_treatment_fields(request),
    )


def _has_atr(proof_types: list[str]) -> bool:
    return any(_proof_key(value) == "atr" for value in proof_types)


def _proof_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _has_zero_customs_union_duty_measure(request: DutyTreatmentResolverInput) -> bool:
    if request.default_duty_rate != Decimal("0"):
        return False
    description = (request.taric_measure_description or "").casefold()
    return (
        request.taric_measure_type_id in _CUSTOMS_UNION_DUTY_MEASURE_TYPES
        or "customs union duty" in description
    )


def _is_turkiye(country: str | None) -> bool:
    if not country:
        return False
    normalized = normalize_country_code(country)
    if normalized == "TR":
        return True
    return country.strip().upper() in _TURKIYE_ALIASES


def _duty_amount(customs_value: Decimal | None, duty_rate: Decimal | None) -> Decimal | None:
    if customs_value is None or duty_rate is None:
        return None
    return (customs_value * duty_rate / Decimal("100")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


def _separated_treatment_fields(
    request: DutyTreatmentResolverInput,
    *,
    duty_rate_preferential: Decimal | None = None,
    duty_due_provisional: Decimal | None = None,
    duty_due_final: Decimal | None = None,
) -> dict[str, object]:
    non_preferential_origin = _normalized_country_or_value(request.non_preferential_origin)
    preference_available = (
        request.preference_available
        if request.preference_available is not None
        else request.preference_eligible
    )
    preference_claimed = (
        request.preference_claimed
        if request.preference_claimed is not None
        else bool(request.selected_agreement or _has_atr(request.proof_types))
    )
    preference_needs_review = (
        request.preference_needs_review
        if request.preference_needs_review is not None
        else bool(preference_claimed and not preference_available)
    )
    preferential_origin = _normalized_country_or_value(request.preferential_origin_country)
    if preferential_origin is None and preference_available:
        preferential_origin = non_preferential_origin
    preferential_statement = (
        request.preferential_origin_statement
        if request.preferential_origin_statement
        and _is_preferential_statement_proof(request.preferential_origin_statement)
        else None
    )
    return {
        "non_preferential_origin_country": non_preferential_origin,
        "preferential_origin_country": preferential_origin,
        "preferential_origin_statement": (
            preferential_statement or _preferential_statement_from_proofs(request.proof_types)
        ),
        "movement_free_circulation_document": "A.TR" if _has_atr(request.proof_types) else None,
        "preference_claimed": bool(preference_claimed),
        "preference_available": bool(preference_available),
        "preference_needs_review": bool(preference_needs_review),
        "duty_rate_mfn": request.default_duty_rate,
        "duty_rate_preferential": duty_rate_preferential,
        "duty_due_provisional": duty_due_provisional,
        "duty_due_final": duty_due_final,
    }


def _preferential_statement_from_proofs(proof_types: list[str]) -> str | None:
    for proof in proof_types:
        if proof and _is_preferential_statement_proof(proof):
            return proof
    return None


def _is_preferential_statement_proof(value: str) -> bool:
    return _proof_key(value) in {
        "statementonorigin",
        "originstatement",
        "origindeclaration",
        "declarationoforigin",
        "eur1",
        "eurmed",
        "forma",
        "rex",
        "supplierdeclaration",
        "longtermsupplierdeclaration",
        "proofoforigin",
    }


def _normalized_country_or_value(value: str | None) -> str | None:
    if not value:
        return None
    return normalize_country_code(value) or value


def _evidence_used(
    request: DutyTreatmentResolverInput,
    *,
    extra: list[str] | None = None,
) -> list[str]:
    values: list[str] = []
    if request.taric_code:
        values.append(f"TARIC/CN {request.taric_code}")
    if request.declaration_date is not None:
        values.append(f"declaration_date={request.declaration_date.isoformat()}")
    if request.import_member_state:
        values.append(f"import_member_state={request.import_member_state}")
    if request.dispatch_country:
        values.append(f"dispatch_country={request.dispatch_country}")
    if request.taric_measure_type_id is not None:
        values.append(f"taric_measure_type={request.taric_measure_type_id}")
    if request.taric_measure_description:
        values.append(f"taric_measure={request.taric_measure_description}")
    if request.taric_measure_regulation_id:
        values.append(f"taric_measure_regulation={request.taric_measure_regulation_id}")
    if request.non_preferential_origin:
        values.append(f"non_preferential_origin={request.non_preferential_origin}")
    values.extend(f"proof={proof}" for proof in request.proof_types if proof)
    if request.selected_agreement:
        values.append(f"selected_agreement={request.selected_agreement}")
    values.extend(extra or [])
    return _dedupe(values)


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result
