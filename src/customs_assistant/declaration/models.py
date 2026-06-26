"""Stable declaration draft schema for broker review and filing readiness."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal  # noqa: TC003
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from customs_assistant.declaration.compliance import (  # noqa: TC001
    Box44AdditionalInformation,
    DeclarationDocumentCode,
    DeclarationScreeningResult,
    ProcedureCodeSelection,
    VatExciseReview,
)

DECLARATION_DRAFT_SCHEMA_VERSION = "CA-P2-036.declaration_draft.v1"


class DeclarationReadinessStatus(StrEnum):
    """Filing readiness state for a declaration draft."""

    NOT_READY_FOR_FILING = "not_ready_for_filing"
    READY_FOR_BROKER_REVIEW = "ready_for_broker_review"
    FILING_READY = "filing_ready"


class DeclarationPartyRole(StrEnum):
    """Party roles needed by EUCDM/SAD-style import declarations."""

    IMPORTER = "importer"
    EXPORTER = "exporter"
    DECLARANT = "declarant"
    REPRESENTATIVE = "representative"
    CONSIGNEE = "consignee"
    CONSIGNOR = "consignor"


class DeclarationExportTargetChoice(BaseModel):
    """Chosen first declaration export target and research-backed rationale.

    Args:
        target_id: Stable export target identifier.
        label: Human-readable target label.
        rationale: Why this target is selected first.
        source_references: External sources or internal notes supporting the choice.
        national_xml_feasible: Whether a country-specific XML filing adapter is
            feasible with currently available public specifications.
    """

    target_id: Literal["generic_eucdm_sad_audit_pack"]
    label: str
    rationale: str
    source_references: tuple[str, ...] = Field(default_factory=tuple)
    national_xml_feasible: bool = False


class DeclarationParty(BaseModel):
    """Party data placeholder for a declaration draft.

    Args:
        role: Declaration party role.
        name: Party name when confirmed.
        eori: EORI identifier when available.
        tin: TIN/VAT-like identifier when extracted.
        raw_identifier: Raw identifier text when normalization is uncertain.
        country: ISO country or reviewer-facing country text.
        address: Address text, retained only in draft payloads and never emitted
            to analytics.
        source_refs: Source evidence references supporting this candidate.
        confirmed: Whether the reviewer has confirmed the party data.
    """

    role: DeclarationPartyRole
    name: str | None = None
    eori: str | None = None
    tin: str | None = None
    raw_identifier: str | None = None
    country: str | None = None
    address: str | None = None
    source_refs: tuple[str, ...] = Field(default_factory=tuple)
    confirmed: bool = False


class DeclarationValue(BaseModel):
    """Value and currency for one declaration line.

    Args:
        amount: Monetary amount.
        currency: ISO currency code.
        customs_value_eur: Customs value in EUR when calculated.
        valuation_status: Structured valuation status when known.
        valuation_blocking_reasons: Reasons valuation is not filing-ready.
        source_refs: Evidence references supporting the value.
    """

    amount: Decimal | None = Field(default=None, ge=0)
    currency: str | None = None
    customs_value_eur: Decimal | None = Field(default=None, ge=0)
    valuation_status: Literal[
        "not_assessed",
        "calculated",
        "requires_more_information",
        "provisional",
    ] = "not_assessed"
    valuation_blocking_reasons: tuple[str, ...] = Field(default_factory=tuple)
    source_refs: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("currency")
    @classmethod
    def _uppercase_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip().upper()
        return stripped or None


class GoodsLineDraft(BaseModel):
    """Goods-line data in the stable declaration draft.

    Args:
        line_id: Stable declaration line identifier.
        description: Commercial goods description.
        commodity_code: HS/CN/TARIC code selected for the line.
        quantity: Declared quantity.
        unit: Quantity unit.
        origin_country: Declared origin country.
        value: Value and currency for the line.
        source_refs: Evidence references supporting the goods line.
    """

    line_id: str
    description: str | None = None
    commodity_code: str | None = Field(default=None, pattern=r"^\d{4,10}$")
    quantity: Decimal | None = Field(default=None, ge=0)
    unit: str | None = None
    origin_country: str | None = None
    value: DeclarationValue = Field(default_factory=DeclarationValue)
    source_refs: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("line_id")
    @classmethod
    def _line_id_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("line_id must not be blank")
        return stripped


class DeclarationReadinessFinding(BaseModel):
    """One missing or unresolved declaration readiness item.

    Args:
        finding_id: Stable finding identifier.
        field_path: Draft field path that must be completed.
        label: Reviewer-facing label.
        line_id: Optional goods line identifier.
        blocking: Whether this finding prevents filing-ready status.
        reason: Reviewer-facing explanation.
    """

    finding_id: str
    field_path: str
    label: str
    line_id: str | None = None
    blocking: bool = True
    reason: str


class DeclarationLineDraft(BaseModel):
    """Full declaration-line draft including compliance placeholders.

    Args:
        goods: Goods-line values.
        procedure: Procedure and additional-procedure code placeholders.
        document_codes: C/N/Y-series document code placeholders.
        box44_additional_information: Box 44 or D.E. 2/2 additional information.
        screenings: Screening results and review-required placeholders.
        vat_excise: VAT/excise calculation or review-required placeholder.
        manual_confirmations: Manual confirmations already captured for this line.
    """

    goods: GoodsLineDraft
    procedure: ProcedureCodeSelection | None = None
    document_codes: tuple[DeclarationDocumentCode, ...] = Field(default_factory=tuple)
    box44_additional_information: tuple[Box44AdditionalInformation, ...] = Field(default_factory=tuple)
    screenings: tuple[DeclarationScreeningResult, ...] = Field(default_factory=tuple)
    vat_excise: VatExciseReview | None = None
    manual_confirmations: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationDraft(BaseModel):
    """Stable declaration draft contract for audit-pack and broker handoff.

    Args:
        declaration_id: Shipment or declaration identifier.
        schema_version: Stable schema version.
        export_target: First ship target selected for this draft.
        created_at: UTC creation timestamp.
        parties: Party placeholders and confirmed parties.
        lines: Goods lines.
        readiness_status: Filing readiness state.
        readiness_findings: Missing or unresolved fields.
        notes: Reviewer-facing notes.
    """

    declaration_id: str
    schema_version: str = DECLARATION_DRAFT_SCHEMA_VERSION
    export_target: DeclarationExportTargetChoice = Field(default_factory=lambda: build_generic_eucdm_sad_target_choice())
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    parties: tuple[DeclarationParty, ...] = Field(default_factory=tuple)
    lines: tuple[DeclarationLineDraft, ...] = Field(default_factory=tuple)
    readiness_status: DeclarationReadinessStatus = DeclarationReadinessStatus.NOT_READY_FOR_FILING
    readiness_findings: tuple[DeclarationReadinessFinding, ...] = Field(default_factory=tuple)
    notes: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _sync_readiness(self) -> Self:
        evaluated = evaluate_declaration_draft_readiness(self)
        self.readiness_status = evaluated.readiness_status
        self.readiness_findings = evaluated.readiness_findings
        return self


def build_generic_eucdm_sad_target_choice() -> DeclarationExportTargetChoice:
    """Return the selected first declaration export target.

    Returns:
        Generic EUCDM/SAD audit-pack target with rationale.
    """

    return DeclarationExportTargetChoice(
        target_id="generic_eucdm_sad_audit_pack",
        label="Generic EUCDM/SAD audit-pack structured export",
        rationale=(
            "Use a defensible EUCDM/SAD-aligned draft and audit pack first. "
            "A Bulgarian national XML adapter should wait for accessible, current "
            "AIS import message schemas and business rules."
        ),
        source_references=(
            "European Commission EU Customs Data Model guidance",
            "European Commission customs declaration online filing guidance",
            "Public AIS examples showing EUCDM-based national mappings",
        ),
        national_xml_feasible=False,
    )


def evaluate_declaration_draft_readiness(draft: DeclarationDraft) -> DeclarationDraft:
    """Evaluate declaration draft completeness without mutating callers.

    Args:
        draft: Declaration draft to evaluate.

    Returns:
        Draft copy with readiness status and findings synchronized.
    """

    findings: list[DeclarationReadinessFinding] = []
    findings.extend(_party_findings(draft.parties))
    if not draft.lines:
        findings.append(
            DeclarationReadinessFinding(
                finding_id="shipment.lines.missing",
                field_path="lines",
                label="Goods lines",
                reason="At least one declaration goods line is required.",
            )
        )
    for line in draft.lines:
        findings.extend(_line_findings(line))

    blocking = [finding for finding in findings if finding.blocking]
    status = (
        DeclarationReadinessStatus.FILING_READY
        if not blocking
        else DeclarationReadinessStatus.NOT_READY_FOR_FILING
    )
    return draft.model_copy(
        update={
            "readiness_status": status,
            "readiness_findings": tuple(findings),
        }
    )


def _party_findings(parties: tuple[DeclarationParty, ...]) -> list[DeclarationReadinessFinding]:
    findings: list[DeclarationReadinessFinding] = []
    by_role = {party.role: party for party in parties}
    for role in (DeclarationPartyRole.IMPORTER, DeclarationPartyRole.EXPORTER, DeclarationPartyRole.DECLARANT):
        party = by_role.get(role)
        if party is None:
            findings.append(
                DeclarationReadinessFinding(
                    finding_id=f"party.{role.value}.missing",
                    field_path=f"parties.{role.value}",
                    label=f"{role.value.replace('_', ' ').title()} party",
                    reason=f"{role.value.replace('_', ' ').title()} details are mandatory before filing.",
                )
            )
            continue
        if not party.confirmed:
            findings.append(
                DeclarationReadinessFinding(
                    finding_id=f"party.{role.value}.unconfirmed",
                    field_path=f"parties.{role.value}.confirmed",
                    label=f"{role.value.replace('_', ' ').title()} confirmation",
                    reason=f"{role.value.replace('_', ' ').title()} party must be confirmed.",
                )
            )
        if role in {DeclarationPartyRole.IMPORTER, DeclarationPartyRole.DECLARANT} and not (party.eori or "").strip():
            findings.append(
                DeclarationReadinessFinding(
                    finding_id=f"party.{role.value}.eori",
                    field_path=f"parties.{role.value}.eori",
                    label=f"{role.value.replace('_', ' ').title()} EORI",
                    reason="Importer/declarant EORI is required before filing-ready status.",
                )
            )
    return findings


def _line_findings(line: DeclarationLineDraft) -> list[DeclarationReadinessFinding]:
    goods = line.goods
    line_id = goods.line_id
    checks = (
        ("goods.description", "Goods description", goods.description),
        ("goods.commodity_code", "Commodity code", goods.commodity_code),
        ("goods.quantity", "Quantity", goods.quantity),
        ("goods.value.amount", "Value", goods.value.amount),
        ("goods.value.currency", "Currency", goods.value.currency),
        ("goods.origin_country", "Origin country", goods.origin_country),
    )
    findings = [
        DeclarationReadinessFinding(
            finding_id=f"{line_id}.{field_path}.missing",
            field_path=f"lines.{line_id}.{field_path}",
            label=label,
            line_id=line_id,
            reason=f"{label} is required before filing-ready status.",
        )
        for field_path, label, value in checks
        if value is None or (isinstance(value, str) and not value.strip())
    ]
    if (
        goods.value.amount is not None
        and goods.value.customs_value_eur is None
        and goods.value.valuation_status in {"requires_more_information", "provisional"}
    ):
        reason = "; ".join(goods.value.valuation_blocking_reasons) or (
            "freight-to-EU-border, freight allocation, exchange rate, or valuation method requires review"
        )
        findings.append(
            DeclarationReadinessFinding(
                finding_id=f"{line_id}.goods.value.customs_value_eur.missing",
                field_path=f"lines.{line_id}.goods.value.customs_value_eur",
                label="Customs value",
                line_id=line_id,
                reason=(
                    "Customs value is not calculated; "
                    f"{reason}."
                ),
            )
        )
    if line.procedure is None or not line.procedure.confirmed:
        findings.append(
            DeclarationReadinessFinding(
                finding_id=f"{line_id}.procedure.confirmation",
                field_path=f"lines.{line_id}.procedure",
                label="Procedure code",
                line_id=line_id,
                reason="Procedure and additional procedure codes must be confirmed.",
            )
        )
    required_document_codes = [code for code in line.document_codes if code.required]
    if not required_document_codes:
        findings.append(
            DeclarationReadinessFinding(
                finding_id=f"{line_id}.document_codes.missing",
                field_path=f"lines.{line_id}.document_codes",
                label="Required document codes",
                line_id=line_id,
                reason="Required declaration document-code placeholders must be reviewed.",
            )
        )
    for code in required_document_codes:
        if not code.confirmed:
            findings.append(
                DeclarationReadinessFinding(
                    finding_id=f"{line_id}.document_code.{code.code}.unconfirmed",
                    field_path=f"lines.{line_id}.document_codes.{code.code}",
                    label=f"Document code {code.code}",
                    line_id=line_id,
                    reason=f"Required document code {code.code} must be confirmed.",
                )
            )
    for info in line.box44_additional_information:
        if info.required and not info.confirmed:
            findings.append(
                DeclarationReadinessFinding(
                    finding_id=f"{line_id}.box44.{info.code}.unconfirmed",
                    field_path=f"lines.{line_id}.box44_additional_information.{info.code}",
                    label=f"Box 44 additional information {info.code}",
                    line_id=line_id,
                    reason=f"Required Box 44 / D.E. additional information code {info.code} must be confirmed.",
                )
            )
    for screening in line.screenings:
        if screening.blocks_filing:
            findings.append(
                DeclarationReadinessFinding(
                    finding_id=f"{line_id}.screening.{screening.area.value}.unconfirmed",
                    field_path=f"lines.{line_id}.screenings.{screening.area.value}",
                    label=f"{screening.area.value.replace('_', ' ').title()} screening",
                    line_id=line_id,
                    reason=screening.reason or f"{screening.area.value} screening must be confirmed.",
                )
            )
    if line.vat_excise is not None and line.vat_excise.blocks_filing:
        findings.append(
            DeclarationReadinessFinding(
                finding_id=f"{line_id}.vat_excise.review",
                field_path=f"lines.{line_id}.vat_excise",
                label="VAT/excise review",
                line_id=line_id,
                reason=line.vat_excise.reason,
            )
        )
    return findings
