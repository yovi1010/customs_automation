"""Declaration export roadmap contracts and completeness gates."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessField,
    DeclarationCompletenessResolution,
    DeclarationCompletenessStatus,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

DECLARATION_EXPORT_ROADMAP_VERSION = "SPR-042.declaration_export_roadmap.v1"


class DeclarationExportTarget(StrEnum):
    """Declaration export targets planned for broker and filing workflows."""

    CSV = "csv"
    EXCEL = "excel"
    AUDIT_JSON = "audit_json"
    BROKER_HANDOFF = "broker_handoff"
    XML = "xml"
    NATIONAL_CUSTOMS_DECLARATION = "national_customs_declaration"


class DeclarationExportTargetMaturity(StrEnum):
    """Implementation maturity for a declaration export target."""

    AVAILABLE = "available"
    CONTRACT_ONLY = "contract_only"
    PLANNED = "planned"


class DeclarationExportReadinessStatus(StrEnum):
    """Readiness state for a target after applying completeness gates."""

    READY = "ready"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    PLANNED = "planned"


class DeclarationExportFieldRequirement(BaseModel):
    """Required or recommended declaration field for an export target.

    Args:
        field_key: Completeness field key that feeds the target.
        label: Reviewer-facing field label.
        required: Whether the field must be complete before final export.
        reason: Why the target needs this field.
    """

    field_key: str
    label: str
    required: bool = True
    reason: str = ""

    @field_validator("field_key", "label")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("field requirement values must not be blank")
        return stripped


class DeclarationExportTargetContract(BaseModel):
    """Roadmap contract for one declaration export target.

    Args:
        target: Stable export target identifier.
        label: Human-readable target label.
        maturity: Current implementation maturity.
        description: Scope of the target and intended consumer.
        artifact_names: Concrete or planned artifact names for the target.
        field_requirements: Completeness fields required or recommended by the target.
        depends_on: Other export targets this target packages or derives from.
        supports_partial_output: Whether blockers may still be represented in the artifact.
        schema_references: External declaration schema, model, or filing references.
        notes: Roadmap caveats that help prevent duplicating exporter work.
    """

    target: DeclarationExportTarget
    label: str
    maturity: DeclarationExportTargetMaturity
    description: str
    artifact_names: tuple[str, ...] = Field(default_factory=tuple)
    field_requirements: tuple[DeclarationExportFieldRequirement, ...] = Field(default_factory=tuple)
    depends_on: tuple[DeclarationExportTarget, ...] = Field(default_factory=tuple)
    supports_partial_output: bool = False
    schema_references: tuple[str, ...] = Field(default_factory=tuple)
    notes: str = ""


class DeclarationExportCompletenessGate(BaseModel):
    """Completeness gate result for a single export target field.

    Args:
        field_key: Completeness field key being evaluated.
        label: Reviewer-facing field label.
        required: Whether this field blocks final export.
        status: Completeness status when known.
        complete: Whether the field is complete enough for this target.
        line_id: Declaration line identifier when line-scoped.
        reason: Blocking, waiver, or evidence note from completeness resolution.
        evidence_refs: Source references supporting the field.
    """

    field_key: str
    label: str
    required: bool
    status: DeclarationCompletenessStatus | None = None
    complete: bool = False
    line_id: str | None = None
    reason: str = ""
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationExportTargetReadiness(BaseModel):
    """Readiness for one export target after applying completeness gates.

    Args:
        contract: Target roadmap contract.
        status: Readiness state after completeness checks.
        can_export: Whether the target can be produced as a final declaration artifact.
        gates: Per-field completeness gate results.
        blocking_field_keys: Required field keys that block final export.
        summary: Reviewer-facing readiness summary.
    """

    contract: DeclarationExportTargetContract
    status: DeclarationExportReadinessStatus
    can_export: bool
    gates: tuple[DeclarationExportCompletenessGate, ...] = Field(default_factory=tuple)
    blocking_field_keys: tuple[str, ...] = Field(default_factory=tuple)
    summary: str = ""


class DeclarationExportRoadmap(BaseModel):
    """Roadmap and target readiness for declaration exports.

    Args:
        schema_version: Stable roadmap schema version.
        shipment_id: Shipment or declaration identifier when readiness was evaluated.
        targets: Target readiness entries, one per roadmap contract.
        summary: Compact readiness summary across targets.
    """

    schema_version: str = DECLARATION_EXPORT_ROADMAP_VERSION
    shipment_id: str | None = None
    targets: tuple[DeclarationExportTargetReadiness, ...] = Field(default_factory=tuple)
    summary: str = ""

    def target(self, target: DeclarationExportTarget) -> DeclarationExportTargetReadiness:
        """Return readiness for one target.

        Args:
            target: Export target to retrieve.

        Returns:
            Readiness entry for the target.

        Raises:
            KeyError: If the target is not present in the roadmap.
        """

        for readiness in self.targets:
            if readiness.contract.target is target:
                return readiness
        raise KeyError(target.value)


def declaration_export_target_contracts() -> tuple[DeclarationExportTargetContract, ...]:
    """Return the declaration export roadmap target contracts.

    Returns:
        Immutable tuple of target contracts ordered from current artifacts to future formats.
    """

    return DEFAULT_DECLARATION_EXPORT_TARGET_CONTRACTS


def build_declaration_export_roadmap(
    completeness_resolution: DeclarationCompletenessResolution | None = None,
    *,
    contracts: tuple[DeclarationExportTargetContract, ...] | None = None,
) -> DeclarationExportRoadmap:
    """Evaluate declaration export target contracts against completeness gates.

    Args:
        completeness_resolution: Optional declaration completeness result to evaluate.
        contracts: Optional override contracts for tests or national format variants.

    Returns:
        Roadmap with per-target readiness and blocker summaries.
    """

    target_contracts = contracts or DEFAULT_DECLARATION_EXPORT_TARGET_CONTRACTS
    field_index = _field_index(completeness_resolution)
    readiness = tuple(_target_readiness(contract, field_index) for contract in target_contracts)
    ready_count = sum(1 for target in readiness if target.can_export)
    return DeclarationExportRoadmap(
        shipment_id=completeness_resolution.shipment_id if completeness_resolution is not None else None,
        targets=readiness,
        summary=f"{ready_count}/{len(readiness)} declaration export target(s) ready.",
    )


def _target_readiness(
    contract: DeclarationExportTargetContract,
    field_index: dict[str, list[DeclarationCompletenessField]],
) -> DeclarationExportTargetReadiness:
    gates = tuple(_gate(requirement, field_index) for requirement in contract.field_requirements)
    blocking_keys = tuple(
        gate.field_key
        for gate in gates
        if gate.required and not gate.complete
    )
    if contract.maturity is DeclarationExportTargetMaturity.PLANNED:
        status = DeclarationExportReadinessStatus.PLANNED
        can_export = False
    elif blocking_keys and contract.supports_partial_output:
        status = DeclarationExportReadinessStatus.PARTIAL
        can_export = False
    elif blocking_keys:
        status = DeclarationExportReadinessStatus.BLOCKED
        can_export = False
    else:
        status = DeclarationExportReadinessStatus.READY
        can_export = contract.maturity is DeclarationExportTargetMaturity.AVAILABLE
    return DeclarationExportTargetReadiness(
        contract=contract,
        status=status,
        can_export=can_export,
        gates=gates,
        blocking_field_keys=blocking_keys,
        summary=_target_summary(contract, status, blocking_keys),
    )


def _gate(
    requirement: DeclarationExportFieldRequirement,
    field_index: dict[str, list[DeclarationCompletenessField]],
) -> DeclarationExportCompletenessGate:
    fields = field_index.get(requirement.field_key, [])
    if not fields:
        return DeclarationExportCompletenessGate(
            field_key=requirement.field_key,
            label=requirement.label,
            required=requirement.required,
            reason="Completeness field has not been evaluated.",
        )
    blocking_field = next((field for field in fields if not _field_complete(field)), fields[0])
    return DeclarationExportCompletenessGate(
        field_key=requirement.field_key,
        label=requirement.label,
        required=requirement.required,
        status=blocking_field.status,
        complete=all(_field_complete(field) for field in fields),
        line_id=blocking_field.line_id,
        reason=blocking_field.reason or requirement.reason,
        evidence_refs=tuple(_dedupe(ref for field in fields for ref in field.evidence_refs)),
    )


def _field_index(
    completeness_resolution: DeclarationCompletenessResolution | None,
) -> dict[str, list[DeclarationCompletenessField]]:
    if completeness_resolution is None:
        return {}
    index: dict[str, list[DeclarationCompletenessField]] = {}
    for field in _all_fields(completeness_resolution):
        index.setdefault(field.field_key, []).append(field)
    return index


def _all_fields(
    completeness_resolution: DeclarationCompletenessResolution,
) -> tuple[DeclarationCompletenessField, ...]:
    return (
        *completeness_resolution.shipment_fields,
        *(field for line in completeness_resolution.lines for field in line.fields),
    )


def _field_complete(field: DeclarationCompletenessField) -> bool:
    return field.status in _PASSING_COMPLETENESS_STATUSES and not field.blocking


def _target_summary(
    contract: DeclarationExportTargetContract,
    status: DeclarationExportReadinessStatus,
    blocking_keys: tuple[str, ...],
) -> str:
    if status is DeclarationExportReadinessStatus.PLANNED:
        return f"{contract.label} is roadmap-defined but not implemented yet."
    if not blocking_keys:
        if contract.maturity is DeclarationExportTargetMaturity.CONTRACT_ONLY:
            return f"{contract.label} contract is complete; exporter implementation is still pending."
        return f"{contract.label} is ready for final export."
    joined = ", ".join(blocking_keys)
    if status is DeclarationExportReadinessStatus.PARTIAL:
        return f"{contract.label} can carry blockers, but final filing waits on: {joined}."
    return f"{contract.label} is blocked by: {joined}."


def _dedupe(values: Iterable[object]) -> tuple[str, ...]:
    results: list[str] = []
    for value in values:
        text = str(value).strip()
        if text and text not in results:
            results.append(text)
    return tuple(results)


_PASSING_COMPLETENESS_STATUSES: Final[frozenset[DeclarationCompletenessStatus]] = frozenset(
    {
        DeclarationCompletenessStatus.COMPLETE,
        DeclarationCompletenessStatus.WAIVED,
        DeclarationCompletenessStatus.NOT_APPLICABLE,
    }
)

_CORE_LINE_REQUIREMENTS: Final[tuple[DeclarationExportFieldRequirement, ...]] = (
    DeclarationExportFieldRequirement(
        field_key="line.description",
        label="Goods description",
        reason="Needed for broker review and declaration goods item text.",
    ),
    DeclarationExportFieldRequirement(
        field_key="line.quantity",
        label="Quantity",
        reason="Needed for goods item quantity and supplementary units.",
    ),
    DeclarationExportFieldRequirement(
        field_key="line.value",
        label="Invoice value",
        reason="Needed for value, duty, and audit reconciliation.",
    ),
    DeclarationExportFieldRequirement(
        field_key="line.currency",
        label="Currency",
        reason="Needed to interpret invoice and customs values.",
    ),
    DeclarationExportFieldRequirement(
        field_key="line.origin_country",
        label="Origin country",
        reason="Needed for origin, preference, and measure checks.",
    ),
    DeclarationExportFieldRequirement(
        field_key="line.document_references",
        label="Line evidence references",
        reason="Needed to trace exported values back to source documents.",
    ),
)

_SPECIALIST_REQUIREMENTS: Final[tuple[DeclarationExportFieldRequirement, ...]] = (
    DeclarationExportFieldRequirement(
        field_key="classification.approval",
        label="Classification approval",
        reason="Final declaration formats require an approved declarable commodity code.",
    ),
    DeclarationExportFieldRequirement(
        field_key="taric.enrichment",
        label="TARIC measure enrichment",
        reason="Duty, restrictions, and document controls must be resolved before filing.",
    ),
    DeclarationExportFieldRequirement(
        field_key="origin.preference",
        label="Origin preference determination",
        reason="Preference claim and proof text must be explicit before handoff.",
    ),
    DeclarationExportFieldRequirement(
        field_key="valuation.approval",
        label="Valuation worksheet approval",
        reason="Customs value, method, and duty calculation must be approved before filing.",
    ),
)

DEFAULT_DECLARATION_EXPORT_TARGET_CONTRACTS: Final[tuple[DeclarationExportTargetContract, ...]] = (
    DeclarationExportTargetContract(
        target=DeclarationExportTarget.CSV,
        label="CSV broker line export",
        maturity=DeclarationExportTargetMaturity.AVAILABLE,
        description="Flat declaration line extract for broker review and spreadsheet import.",
        artifact_names=("declaration.csv",),
        field_requirements=_CORE_LINE_REQUIREMENTS,
        supports_partial_output=True,
        schema_references=("SPR-060 Declaration Lines CSV",),
        notes="Concrete CSV bytes are produced by declaration_export.build_declaration_export_package.",
    ),
    DeclarationExportTargetContract(
        target=DeclarationExportTarget.EXCEL,
        label="Excel broker workbook",
        maturity=DeclarationExportTargetMaturity.AVAILABLE,
        description="Workbook containing declaration lines, EUCDM field map, and evidence dossier tabs.",
        artifact_names=("declaration.xlsx",),
        field_requirements=(*_CORE_LINE_REQUIREMENTS, *_SPECIALIST_REQUIREMENTS),
        supports_partial_output=True,
        schema_references=("SPR-060 Declaration Lines", "SPR-060 EUCDM Field Map", "SPR-060 Evidence Dossier"),
        notes="Concrete XLSX bytes are produced by declaration_export.build_declaration_export_package.",
    ),
    DeclarationExportTargetContract(
        target=DeclarationExportTarget.AUDIT_JSON,
        label="Audit JSON dossier",
        maturity=DeclarationExportTargetMaturity.AVAILABLE,
        description="Machine-readable audit payload preserving values, evidence, citations, and unresolved assumptions.",
        artifact_names=("audit.json", "evidence_dossier.json", "eucdm_field_map.json"),
        field_requirements=(*_CORE_LINE_REQUIREMENTS, *_SPECIALIST_REQUIREMENTS),
        supports_partial_output=True,
        schema_references=("SPR-060 DeclarationExportAuditBundle", "SPR-060 DeclarationEvidenceDossier"),
        notes="Audit JSON intentionally carries blockers instead of hiding unresolved assumptions.",
    ),
    DeclarationExportTargetContract(
        target=DeclarationExportTarget.BROKER_HANDOFF,
        label="Broker handoff package",
        maturity=DeclarationExportTargetMaturity.AVAILABLE,
        description="ZIP package combining broker-facing CSV, XLSX, audit JSON, field maps, and ready declaration shapes.",
        artifact_names=("broker_handoff.zip", "manifest.json"),
        field_requirements=(*_CORE_LINE_REQUIREMENTS, *_SPECIALIST_REQUIREMENTS),
        depends_on=(
            DeclarationExportTarget.CSV,
            DeclarationExportTarget.EXCEL,
            DeclarationExportTarget.AUDIT_JSON,
        ),
        supports_partial_output=True,
        schema_references=("SPR-060 BrokerHandoffManifest",),
        notes="Concrete ZIP bytes are produced by declaration_export.build_declaration_export_package.",
    ),
    DeclarationExportTargetContract(
        target=DeclarationExportTarget.XML,
        label="EUCDM XML declaration payload",
        maturity=DeclarationExportTargetMaturity.CONTRACT_ONLY,
        description="Future structured XML payload mapped from the EUCDM field map and declaration-ready shapes.",
        artifact_names=("declaration.xml",),
        field_requirements=(*_CORE_LINE_REQUIREMENTS, *_SPECIALIST_REQUIREMENTS),
        depends_on=(DeclarationExportTarget.AUDIT_JSON,),
        schema_references=("EU Customs Data Model", "SAD/CDS-ready field map"),
        notes="This ticket defines the contract only; no XML serialization is implemented here.",
    ),
    DeclarationExportTargetContract(
        target=DeclarationExportTarget.NATIONAL_CUSTOMS_DECLARATION,
        label="Future national customs declaration format",
        maturity=DeclarationExportTargetMaturity.PLANNED,
        description="Country-specific customs declaration formats derived from the common EUCDM-aligned contract.",
        artifact_names=("national-declaration.<country>.<format>",),
        field_requirements=(*_CORE_LINE_REQUIREMENTS, *_SPECIALIST_REQUIREMENTS),
        depends_on=(DeclarationExportTarget.XML,),
        schema_references=("National customs schema adapter registry",),
        notes="National filing adapters should specialize this contract with country and schema metadata.",
    ),
)
