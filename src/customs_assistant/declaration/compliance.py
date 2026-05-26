"""Declaration compliance coverage placeholders and completeness helpers."""

from __future__ import annotations

from decimal import Decimal  # noqa: TC003
from enum import StrEnum
from typing import TYPE_CHECKING, Self

from pydantic import BaseModel, Field, field_validator, model_validator

if TYPE_CHECKING:
    from customs_assistant.core.models import TaricMeasureRisk


class ScreeningArea(StrEnum):
    """Compliance screening areas that affect declaration readiness."""

    DUAL_USE = "dual_use"
    EU_SANCTIONS = "eu_sanctions"
    CBAM = "cbam"
    CITES = "cites"
    PROHIBITIONS_RESTRICTIONS = "prohibitions_restrictions"


class ScreeningStatus(StrEnum):
    """Compliance screening result state."""

    CLEAR = "clear"
    WARNING = "warning"
    REVIEW_REQUIRED = "review_required"
    BLOCKED = "blocked"
    NOT_APPLICABLE = "not_applicable"


class DocumentCodeSeries(StrEnum):
    """Declaration document-code series."""

    C = "C"
    N = "N"
    Y = "Y"


class DeclarationScreeningResult(BaseModel):
    """One screening result or explicit review-required placeholder.

    Args:
        area: Screening area.
        status: Screening status.
        reason: Reviewer-facing reason.
        evidence_refs: Evidence or source references supporting the status.
        confirmed: Whether a reviewer has confirmed the screening result.
    """

    area: ScreeningArea
    status: ScreeningStatus
    reason: str = ""
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)
    confirmed: bool = False

    @property
    def blocks_filing(self) -> bool:
        """Return whether this screening blocks filing-ready status.

        Returns:
            True when the result is blocked or unconfirmed review is required.
        """

        return self.status in {ScreeningStatus.BLOCKED, ScreeningStatus.REVIEW_REQUIRED} and not self.confirmed


class DeclarationDocumentCode(BaseModel):
    """Document-code placeholder for declaration review.

    Args:
        code: Declaration document code.
        series: C/N/Y code series.
        label: Reviewer-facing document-code label.
        source_document: Source document or evidence expected for the code.
        evidence_required: Whether source evidence must be attached.
        required: Whether the code is mandatory for filing-ready status.
        declaration_field_mapping: EUCDM/SAD field mapping such as Box 44.
        confirmed: Whether a reviewer confirmed the code/evidence.
        evidence_refs: Evidence references supporting the code.
    """

    code: str
    series: DocumentCodeSeries
    label: str
    source_document: str | None = None
    evidence_required: bool = True
    required: bool = True
    declaration_field_mapping: str = "SAD Box 44 / EUCDM D.E. 2/3"
    confirmed: bool = False
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("code")
    @classmethod
    def _code_matches_series(cls, value: str) -> str:
        stripped = value.strip().upper()
        if len(stripped) < 2:
            raise ValueError("document code must include a series prefix")
        return stripped

    @model_validator(mode="after")
    def _validate_series_prefix(self) -> Self:
        if not self.code.startswith(self.series.value):
            raise ValueError("document code prefix must match its C/N/Y series")
        return self


class ProcedureCodeSelection(BaseModel):
    """Customs procedure and additional-procedure code selection.

    Args:
        requested_procedure: Requested two-digit customs procedure.
        previous_procedure: Previous two-digit procedure.
        additional_procedure_codes: Additional procedure codes.
        confirmed: Whether a reviewer confirmed the selection.
    """

    requested_procedure: str | None = Field(default=None, pattern=r"^\d{2}$")
    previous_procedure: str | None = Field(default=None, pattern=r"^\d{2}$")
    additional_procedure_codes: tuple[str, ...] = Field(default_factory=tuple)
    confirmed: bool = False

    @property
    def procedure_code(self) -> str | None:
        """Return the four-digit procedure code when complete.

        Returns:
            Combined requested and previous procedure code, or None.
        """

        if self.requested_procedure is None or self.previous_procedure is None:
            return None
        return f"{self.requested_procedure}{self.previous_procedure}"


class Box44AdditionalInformation(BaseModel):
    """Box 44 / EUCDM additional information code placeholder.

    Args:
        code: Additional information code.
        text: Additional information text.
        required: Whether this entry blocks filing until confirmed.
        source_refs: Evidence references supporting the entry.
        confirmed: Whether a reviewer confirmed this entry.
    """

    code: str
    text: str = ""
    required: bool = True
    source_refs: tuple[str, ...] = Field(default_factory=tuple)
    confirmed: bool = False

    @field_validator("code")
    @classmethod
    def _code_not_blank(cls, value: str) -> str:
        stripped = value.strip().upper()
        if not stripped:
            raise ValueError("additional information code must not be blank")
        return stripped


class VatExciseReview(BaseModel):
    """VAT and excise calculation or review-required placeholder.

    Args:
        vat_rate: Import VAT percentage when known.
        excise_required: Whether excise appears relevant.
        status: Review status for VAT/excise.
        reason: Reviewer-facing reason.
        confirmed: Whether the VAT/excise treatment is confirmed.
    """

    vat_rate: Decimal | None = Field(default=None, ge=0, le=100)
    excise_required: bool | None = None
    status: ScreeningStatus = ScreeningStatus.REVIEW_REQUIRED
    reason: str = "VAT and excise treatment must be reviewed before filing-ready status."
    confirmed: bool = False

    @property
    def blocks_filing(self) -> bool:
        """Return whether VAT/excise review blocks filing.

        Returns:
            True when review remains required or blocked.
        """

        return self.status in {ScreeningStatus.REVIEW_REQUIRED, ScreeningStatus.BLOCKED} and not self.confirmed


class DeclarationComplianceProfile(BaseModel):
    """Compliance coverage for a declaration line.

    Args:
        line_id: Declaration line identifier.
        taric_code: TARIC/CN/HS code screened.
        screenings: Dual-use, sanctions, CBAM, CITES, and restriction results.
        document_codes: C/N/Y-series document-code placeholders.
        procedure_code: Procedure-code selection.
        additional_information: Box 44 additional information code placeholders.
        vat_excise: VAT/excise review status.
    """

    line_id: str
    taric_code: str
    screenings: tuple[DeclarationScreeningResult, ...] = Field(default_factory=tuple)
    document_codes: tuple[DeclarationDocumentCode, ...] = Field(default_factory=tuple)
    procedure_code: ProcedureCodeSelection | None = None
    additional_information: tuple[Box44AdditionalInformation, ...] = Field(default_factory=tuple)
    vat_excise: VatExciseReview = Field(default_factory=VatExciseReview)

    def blocking_reasons(self) -> tuple[str, ...]:
        """Return reviewer-facing filing blockers.

        Returns:
            Tuple of blocking reasons.
        """

        reasons: list[str] = []
        if self.procedure_code is None or not self.procedure_code.confirmed:
            reasons.append("Procedure code and additional procedure codes must be confirmed.")
        for screening in self.screenings:
            if screening.blocks_filing:
                reasons.append(screening.reason or f"{screening.area.value} screening requires confirmation.")
        for document_code in self.document_codes:
            if document_code.required and not document_code.confirmed:
                reasons.append(f"Required document code {document_code.code} must be confirmed.")
        for entry in self.additional_information:
            if entry.required and not entry.confirmed:
                reasons.append(f"Required Box 44 / D.E. additional information code {entry.code} must be confirmed.")
        if self.vat_excise.blocks_filing:
            reasons.append(self.vat_excise.reason)
        return tuple(dict.fromkeys(reasons))


def build_compliance_profile_from_taric_risks(
    *,
    line_id: str,
    taric_code: str,
    risks: list[TaricMeasureRisk],
    procedure_code: ProcedureCodeSelection | None = None,
    document_codes: list[DeclarationDocumentCode] | None = None,
    vat_excise: VatExciseReview | None = None,
) -> DeclarationComplianceProfile:
    """Build declaration compliance placeholders from TARIC measure risks.

    Args:
        line_id: Declaration line identifier.
        taric_code: TARIC/CN/HS code.
        risks: Structured TARIC measure risks.
        procedure_code: Optional reviewer-supplied procedure code.
        document_codes: Optional reviewer-supplied document code additions.
        vat_excise: Optional VAT/excise review result.

    Returns:
        Compliance profile with screening and document-code placeholders.
    """

    screenings = _screenings_for_risks(taric_code, risks)
    generated_codes = _document_codes_for_risks(taric_code, risks, screenings)
    additional_information = _additional_information_for_screenings(screenings)
    return DeclarationComplianceProfile(
        line_id=line_id,
        taric_code=taric_code,
        screenings=tuple(screenings),
        document_codes=tuple(_dedupe_document_codes([*generated_codes, *(document_codes or [])])),
        procedure_code=procedure_code,
        additional_information=tuple(additional_information),
        vat_excise=vat_excise or VatExciseReview(),
    )


def _screenings_for_risks(
    taric_code: str,
    risks: list[TaricMeasureRisk],
) -> list[DeclarationScreeningResult]:
    screenings = [
        DeclarationScreeningResult(
            area=ScreeningArea.DUAL_USE,
            status=ScreeningStatus.REVIEW_REQUIRED,
            reason="Dual-use applicability must be confirmed for declaration readiness.",
        ),
        DeclarationScreeningResult(
            area=ScreeningArea.EU_SANCTIONS,
            status=ScreeningStatus.REVIEW_REQUIRED,
            reason="EU sanctions screening must be confirmed for parties, origin, and goods.",
        ),
    ]
    if _is_cbam_candidate(taric_code):
        screenings.append(
            DeclarationScreeningResult(
                area=ScreeningArea.CBAM,
                status=ScreeningStatus.REVIEW_REQUIRED,
                reason="CBAM candidate goods detected from commodity code; CBAM reporting evidence must be reviewed.",
            )
        )
    if any(_risk_category(risk) in {"prohibition", "restriction", "licence", "surveillance"} for risk in risks):
        screenings.append(
            DeclarationScreeningResult(
                area=ScreeningArea.PROHIBITIONS_RESTRICTIONS,
                status=ScreeningStatus.REVIEW_REQUIRED,
                reason="TARIC measures indicate prohibitions, restrictions, licences, or surveillance controls.",
                evidence_refs=tuple(_risk_ref(risk) for risk in risks if _risk_ref(risk)),
            )
        )
    if any("cites" in _risk_text(risk) for risk in risks):
        screenings.append(
            DeclarationScreeningResult(
                area=ScreeningArea.CITES,
                status=ScreeningStatus.REVIEW_REQUIRED,
                reason="CITES-related wording was detected in TARIC measure evidence.",
            )
        )
    return screenings


def _document_codes_for_risks(
    taric_code: str,
    risks: list[TaricMeasureRisk],
    screenings: list[DeclarationScreeningResult],
) -> list[DeclarationDocumentCode]:
    codes: list[DeclarationDocumentCode] = []
    if any(screening.area is ScreeningArea.CBAM for screening in screenings):
        codes.append(
            DeclarationDocumentCode(
                code="Y999",
                series=DocumentCodeSeries.Y,
                label="CBAM review placeholder",
                source_document="CBAM report or non-applicability evidence",
                evidence_required=True,
                required=True,
            )
        )
    if any(screening.area is ScreeningArea.DUAL_USE for screening in screenings):
        codes.append(
            DeclarationDocumentCode(
                code="Y901",
                series=DocumentCodeSeries.Y,
                label="Dual-use non-control or authorisation placeholder",
                source_document="Dual-use screening evidence",
                evidence_required=True,
                required=True,
            )
        )
    if any(screening.area is ScreeningArea.PROHIBITIONS_RESTRICTIONS for screening in screenings):
        codes.append(
            DeclarationDocumentCode(
                code="C999",
                series=DocumentCodeSeries.C,
                label="Restriction/licence certificate placeholder",
                source_document="Licence, certificate, or restriction review evidence",
                evidence_required=True,
                required=True,
            )
        )
    for risk in risks:
        requirement = getattr(risk, "licence_or_restriction", None)
        document_code = getattr(requirement, "document_code", None)
        if isinstance(document_code, str) and len(document_code.strip()) >= 2:
            code = document_code.strip().upper()
            series = _document_series(code)
            if series is not None:
                codes.append(
                    DeclarationDocumentCode(
                        code=code,
                        series=series,
                        label=getattr(risk, "label", "") or "TARIC-required document",
                        source_document="TARIC measure evidence",
                        required=True,
                        evidence_refs=tuple(ref for ref in (_risk_ref(risk),) if ref),
                    )
                )
    if _is_cbam_candidate(taric_code) and not codes:
        codes.append(
            DeclarationDocumentCode(
                code="Y999",
                series=DocumentCodeSeries.Y,
                label="CBAM review placeholder",
                source_document="CBAM report or non-applicability evidence",
            )
        )
    return codes


def _additional_information_for_screenings(
    screenings: list[DeclarationScreeningResult],
) -> list[Box44AdditionalInformation]:
    entries: list[Box44AdditionalInformation] = []
    if any(screening.area is ScreeningArea.CBAM for screening in screenings):
        entries.append(
            Box44AdditionalInformation(
                code="CBAM-REVIEW",
                text="Confirm CBAM applicability and supporting evidence before filing.",
                required=True,
            )
        )
    if any(screening.area is ScreeningArea.PROHIBITIONS_RESTRICTIONS for screening in screenings):
        entries.append(
            Box44AdditionalInformation(
                code="P&R-REVIEW",
                text="Confirm prohibition/restriction outcome and applicable document codes.",
                required=True,
            )
        )
    return entries


def _is_cbam_candidate(taric_code: str) -> bool:
    code = "".join(character for character in taric_code if character.isdigit())
    return code.startswith(("72", "73", "76", "2523", "2804", "3102", "3103", "3104", "3105", "2716"))


def _document_series(code: str) -> DocumentCodeSeries | None:
    prefix = code[:1].upper()
    if prefix in {"C", "N", "Y"}:
        return DocumentCodeSeries(prefix)
    return None


def _risk_category(risk: TaricMeasureRisk) -> str:
    return str(getattr(risk, "risk_category", "") or "").lower()


def _risk_text(risk: TaricMeasureRisk) -> str:
    return " ".join(
        str(value or "")
        for value in (
            getattr(risk, "label", ""),
            getattr(risk, "risk_category", ""),
            getattr(risk, "duty_expression", ""),
            getattr(risk, "regulation_oj_ref", ""),
        )
    ).lower()


def _risk_ref(risk: TaricMeasureRisk) -> str:
    for attr in ("regulation_oj_ref", "regulation_id", "source_url", "label"):
        value = getattr(risk, attr, None)
        if value:
            return str(value)
    return ""


def _dedupe_document_codes(
    codes: list[DeclarationDocumentCode],
) -> list[DeclarationDocumentCode]:
    results: list[DeclarationDocumentCode] = []
    seen: set[str] = set()
    for code in codes:
        if code.code in seen:
            continue
        seen.add(code.code)
        results.append(code)
    return results
