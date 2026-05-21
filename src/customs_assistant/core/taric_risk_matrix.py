"""Shared TARIC measure risk matrix for declaration review controls."""

from __future__ import annotations

from typing import Literal, TypeAlias

from pydantic import BaseModel, Field

ADD_CVD_MEASURE_TYPES = {551, 552, 553, 554}
QUOTA_MEASURE_TYPES = {122, 123}
RESTRICTION_MEASURE_TYPES = {277, 410, 430, 477}
REGULATORY_MEASURE_TYPES = ADD_CVD_MEASURE_TYPES | QUOTA_MEASURE_TYPES | RESTRICTION_MEASURE_TYPES

RiskCategory: TypeAlias = Literal[
    "add_cvd",
    "quota",
    "suspension",
    "prohibition",
    "restriction",
    "licence",
    "proof",
    "surveillance",
    "additional_code",
    "other",
]
RiskSeverity: TypeAlias = Literal["info", "warning", "review_required", "blocked"]
RiskReviewField: TypeAlias = Literal[
    "manufacturer",
    "additional_taric_code",
    "proof_or_licence_present",
    "quota_claimed",
    "manual_signoff",
]
ReviewControlKey: TypeAlias = Literal[
    "manufacturer",
    "additional_taric_code",
    "quota_claimed",
    "proof_or_licence_present",
    "manual_signoff",
    "blocked_measure",
    "suspension_review",
    "surveillance_review",
]


class TaricMeasureRiskMatrixInput(BaseModel):
    """Inputs needed to classify a TARIC measure for declaration review.

    Args:
        measure_type_id: TARIC measure type identifier.
        label: Human-readable measure type label.
        description: Source measure or condition description.
        additional_code: Declaration additional TARIC code, when supplied.
        manufacturer_required: Whether source metadata explicitly requires manufacturer review.
        manufacturer_name: Manufacturer/exporter name tied to the measure.
        manufacturer_code: Manufacturer/exporter code tied to the measure.
        quota_order_number: TARIC quota order number, when supplied.
        document_type_code: TARIC document or certificate type code.
        document_code: TARIC document or certificate code.
        document_description: Human-readable document or certificate description.
        licence_required: Whether source metadata explicitly marks a licence requirement.
        proof_required: Whether source metadata explicitly marks a proof/certificate requirement.

    Returns:
        A validated risk-matrix input model.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    measure_type_id: int | None = None
    label: str = ""
    description: str | None = None
    additional_code: str | None = None
    manufacturer_required: bool = False
    manufacturer_name: str | None = None
    manufacturer_code: str | None = None
    quota_order_number: str | None = None
    document_type_code: str | None = None
    document_code: str | None = None
    document_description: str | None = None
    licence_required: bool = False
    proof_required: bool = False


class TaricMeasureRiskMatrixDecision(BaseModel):
    """Declaration-facing TARIC risk and review-control decision.

    Args:
        risk_category: Stable risk bucket used by UI, exports, and audit records.
        severity: Reviewer-facing severity for the measure.
        review_fields: Stable declaration fields that must be collected or confirmed.
        controls: Review controls triggered by the matrix.
        blocked: Whether automatic declaration approval must be blocked.
        manual_signoff_required: Whether a reviewer signoff is required.
        add_cvd_exposure: Whether the measure creates ADD/CVD exposure.
        quota_exposure: Whether the measure creates quota exposure.
        manufacturer_required: Whether manufacturer details must be reviewed.
        additional_code_required: Whether an additional TARIC code must be reviewed.
        quota_claim_required: Whether the declarant must confirm a quota claim.
        licence_required: Whether licence documentation is required.
        proof_required: Whether proof/certificate evidence is required.
        rationale: Compact explanation of the matrix match.

    Returns:
        A validated risk-matrix decision model.

    Raises:
        pydantic.ValidationError: If field values cannot be validated.
    """

    risk_category: RiskCategory = "other"
    severity: RiskSeverity = "warning"
    review_fields: list[RiskReviewField] = Field(default_factory=list)
    controls: list[ReviewControlKey] = Field(default_factory=list)
    blocked: bool = False
    manual_signoff_required: bool = False
    add_cvd_exposure: bool = False
    quota_exposure: bool = False
    manufacturer_required: bool = False
    additional_code_required: bool = False
    quota_claim_required: bool = False
    licence_required: bool = False
    proof_required: bool = False
    rationale: str = "No declaration risk controls matched."


def evaluate_taric_measure_risk(
    measure: TaricMeasureRiskMatrixInput,
) -> TaricMeasureRiskMatrixDecision:
    """Evaluate a TARIC measure against the declaration risk matrix.

    Args:
        measure: Normalized measure facts from official TARIC content or live warnings.

    Returns:
        Stable risk category, severity, review fields, and review controls.

    Raises:
        pydantic.ValidationError: If the decision model cannot be validated.
    """

    text = _risk_text(measure)
    source_text = _source_text(measure)
    add_cvd = _is_add_cvd(measure.measure_type_id, text)
    quota = _is_quota(measure.measure_type_id, measure.quota_order_number, text)
    prohibition = _contains_any(source_text, _PROHIBITION_TOKENS)
    restriction = bool(measure.measure_type_id in RESTRICTION_MEASURE_TYPES or _contains_any(text, _RESTRICTION_TOKENS))
    suspension = _contains_any(text, _SUSPENSION_TOKENS)
    surveillance = _contains_any(text, _SURVEILLANCE_TOKENS)
    licence = bool(measure.licence_required or _document_type(measure) == "L" or _contains_any(text, _LICENCE_TOKENS))
    proof = bool(
        measure.proof_required
        or measure.document_code
        or measure.document_type_code
        or _contains_any(text, _PROOF_TOKENS)
    )
    manufacturer = bool(
        measure.manufacturer_required
        or add_cvd
        or measure.manufacturer_name
        or measure.manufacturer_code
    )
    additional_code = bool(manufacturer or measure.additional_code)

    risk_category = _risk_category(
        add_cvd=add_cvd,
        quota=quota,
        prohibition=prohibition,
        restriction=restriction,
        licence=licence,
        proof=proof,
        surveillance=surveillance,
        suspension=suspension,
        additional_code=additional_code,
    )
    blocked = prohibition
    manual_signoff = bool(
        add_cvd
        or quota
        or restriction
        or suspension
        or licence
        or proof
        or surveillance
        or blocked
    )
    review_fields = _review_fields(
        manufacturer=manufacturer,
        additional_code=additional_code,
        quota=quota,
        licence_or_proof=licence or proof,
        manual_signoff=manual_signoff,
    )
    controls = _review_controls(
        review_fields=review_fields,
        blocked=blocked,
        suspension=suspension,
        surveillance=surveillance,
    )
    return TaricMeasureRiskMatrixDecision(
        risk_category=risk_category,
        severity=_severity(risk_category=risk_category, blocked=blocked, review_fields=review_fields),
        review_fields=review_fields,
        controls=controls,
        blocked=blocked,
        manual_signoff_required=manual_signoff,
        add_cvd_exposure=add_cvd,
        quota_exposure=quota,
        manufacturer_required=manufacturer,
        additional_code_required=additional_code,
        quota_claim_required=quota,
        licence_required=licence,
        proof_required=proof,
        rationale=_rationale(
            add_cvd=add_cvd,
            quota=quota,
            prohibition=prohibition,
            restriction=restriction,
            suspension=suspension,
            surveillance=surveillance,
            licence=licence,
            proof=proof,
            additional_code=additional_code,
        ),
    )


_ADD_CVD_TOKENS = ("anti-dumping", "antidumping", "countervailing")
_QUOTA_TOKENS = ("quota", "tariff quota", "tariff-rate quota")
_PROHIBITION_TOKENS = ("prohibition", "prohibited", "embargo", "ban")
_RESTRICTION_TOKENS = ("restriction", "restricted", "sanction")
_SUSPENSION_TOKENS = ("suspension", "autonomous tariff suspension")
_SURVEILLANCE_TOKENS = ("surveillance", "monitoring")
_LICENCE_TOKENS = ("licence", "license", "authorisation", "authorization")
_PROOF_TOKENS = ("certificate", "proof", "presentation of")


def _risk_text(measure: TaricMeasureRiskMatrixInput) -> str:
    return " ".join(
        text
        for text in (
            measure.label,
            measure.description,
            measure.document_description,
        )
        if text
    ).lower()


def _source_text(measure: TaricMeasureRiskMatrixInput) -> str:
    return " ".join(
        text
        for text in (
            measure.description,
            measure.document_description,
        )
        if text
    ).lower()


def _document_type(measure: TaricMeasureRiskMatrixInput) -> str:
    return (measure.document_type_code or "").strip().upper()


def _contains_any(text: str, tokens: tuple[str, ...]) -> bool:
    return any(token in text for token in tokens)


def _is_add_cvd(measure_type_id: int | None, text: str) -> bool:
    return bool(measure_type_id in ADD_CVD_MEASURE_TYPES or _contains_any(text, _ADD_CVD_TOKENS))


def _is_quota(measure_type_id: int | None, quota_order_number: str | None, text: str) -> bool:
    return bool(measure_type_id in QUOTA_MEASURE_TYPES or quota_order_number or _contains_any(text, _QUOTA_TOKENS))


def _risk_category(
    *,
    add_cvd: bool,
    quota: bool,
    prohibition: bool,
    restriction: bool,
    licence: bool,
    proof: bool,
    surveillance: bool,
    suspension: bool,
    additional_code: bool,
) -> RiskCategory:
    if add_cvd:
        return "add_cvd"
    if quota:
        return "quota"
    if prohibition:
        return "prohibition"
    if restriction:
        return "restriction"
    if surveillance:
        return "surveillance"
    if suspension:
        return "suspension"
    if licence:
        return "licence"
    if proof:
        return "proof"
    if additional_code:
        return "additional_code"
    return "other"


def _severity(
    *,
    risk_category: RiskCategory,
    blocked: bool,
    review_fields: list[RiskReviewField],
) -> RiskSeverity:
    if blocked:
        return "blocked"
    if risk_category in {
        "add_cvd",
        "quota",
        "suspension",
        "licence",
        "proof",
        "restriction",
        "prohibition",
        "surveillance",
    }:
        return "review_required"
    if review_fields:
        return "review_required"
    return "warning"


def _review_fields(
    *,
    manufacturer: bool,
    additional_code: bool,
    quota: bool,
    licence_or_proof: bool,
    manual_signoff: bool,
) -> list[RiskReviewField]:
    fields: list[RiskReviewField] = []
    if manufacturer:
        fields.append("manufacturer")
    if additional_code:
        fields.append("additional_taric_code")
    if quota:
        fields.append("quota_claimed")
    if licence_or_proof:
        fields.append("proof_or_licence_present")
    if manual_signoff:
        fields.append("manual_signoff")
    return fields


def _review_controls(
    *,
    review_fields: list[RiskReviewField],
    blocked: bool,
    suspension: bool,
    surveillance: bool,
) -> list[ReviewControlKey]:
    controls: list[ReviewControlKey] = [field for field in review_fields if field != "review_comment"]
    if blocked:
        controls.append("blocked_measure")
    if suspension:
        controls.append("suspension_review")
    if surveillance:
        controls.append("surveillance_review")
    return list(dict.fromkeys(controls))


def _rationale(
    *,
    add_cvd: bool,
    quota: bool,
    prohibition: bool,
    restriction: bool,
    suspension: bool,
    surveillance: bool,
    licence: bool,
    proof: bool,
    additional_code: bool,
) -> str:
    matches: list[str] = []
    if add_cvd:
        matches.append("ADD/CVD exposure")
    if quota:
        matches.append("quota exposure")
    if prohibition:
        matches.append("prohibition")
    elif restriction:
        matches.append("restriction")
    if suspension:
        matches.append("suspension")
    if surveillance:
        matches.append("surveillance")
    if licence:
        matches.append("licence requirement")
    elif proof:
        matches.append("proof/certificate requirement")
    if additional_code:
        matches.append("additional-code review")
    if not matches:
        return "No declaration risk controls matched."
    return "Matched " + ", ".join(matches) + "."
