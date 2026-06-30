"""Declaration completeness resolver for approval readiness gates."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationDecisionStatus,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceStatus,
)
from customs_assistant.core.approval import ApprovalRecord, ApprovalState, ReviewerRole
from customs_assistant.declaration.compliance import (
    DeclarationComplianceProfile,
    ScreeningStatus,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from customs_assistant.batch.declaration_classification import DeclarationClassificationWorkbench
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
    from customs_assistant.batch.declaration_origin import DeclarationOriginPreferenceResult
    from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
    from customs_assistant.valuation.declaration_worksheet import DeclarationValuationWorksheet


class DeclarationCompletenessStatus(StrEnum):
    """Completeness state for a required declaration fact or gate."""

    COMPLETE = "complete"
    MISSING = "missing"
    BLOCKED = "blocked"
    CONFLICTING = "conflicting"
    WAIVED = "waived"
    NOT_APPLICABLE = "not_applicable"
    NOT_CHECKED = "not_checked"


class DeclarationCompletenessScope(StrEnum):
    """Scope for a completeness field."""

    SHIPMENT = "shipment"
    LINE = "line"


class DeclarationCompletenessWaiver(BaseModel):
    """Reviewer waiver for a missing or blocking declaration fact.

    Args:
        waiver_id: Stable waiver identifier.
        field_key: Completeness field key being waived.
        reason: Reviewer-facing waiver reason.
        reviewer: Reviewer identity or role label.
        line_id: Optional declaration line identifier for line-scoped waivers.
        decided_at: Timestamp when the waiver was recorded.
    """

    waiver_id: str
    field_key: str
    reason: str
    reviewer: str | None = None
    line_id: str | None = None
    decided_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("waiver_id", "field_key", "reason")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("waiver fields must not be blank")
        return stripped


class DeclarationCompletenessField(BaseModel):
    """One declaration completeness fact, evidence gate, or workflow gate.

    Args:
        field_key: Stable machine-readable field key.
        label: Reviewer-facing label.
        scope: Shipment or line scope.
        responsible_role: Role expected to resolve the field.
        status: Current completeness status.
        line_id: Declaration line identifier for line-scoped fields.
        reason: Why the field is missing, blocked, complete, or waived.
        follow_up_question: Targeted question to ask a reviewer or customer.
        source: Workflow that produced the field.
        blocking: Whether approval must wait for this field.
        evidence_refs: Source references or citations supporting the field.
        waiver: Waiver that clears this field, when present.
    """

    field_key: str
    label: str
    scope: DeclarationCompletenessScope
    responsible_role: ReviewerRole
    status: DeclarationCompletenessStatus
    line_id: str | None = None
    reason: str = ""
    follow_up_question: str | None = None
    source: str = "declaration"
    blocking: bool = False
    evidence_refs: list[str] = Field(default_factory=list)
    waiver: DeclarationCompletenessWaiver | None = None


class DeclarationCompletenessLineResult(BaseModel):
    """Completeness result for one declaration line.

    Args:
        line_id: Declaration line identifier.
        description: Line description.
        fields: Completeness fields and workflow gates for this line.
        can_approve: Whether the line can advance to approval.
        follow_up_questions: Targeted questions for unresolved line fields.
    """

    line_id: str
    description: str
    fields: list[DeclarationCompletenessField] = Field(default_factory=list)
    can_approve: bool = False
    follow_up_questions: list[str] = Field(default_factory=list)


class DeclarationCompletenessRoleGroup(BaseModel):
    """Completeness blockers grouped by responsible reviewer role.

    Args:
        role: Reviewer role responsible for the blockers.
        fields: Blocking fields assigned to the role.
        follow_up_questions: Deduplicated questions assigned to the role.
    """

    role: ReviewerRole
    fields: list[DeclarationCompletenessField] = Field(default_factory=list)
    follow_up_questions: list[str] = Field(default_factory=list)


class DeclarationCompletenessResolution(BaseModel):
    """Shipment-level declaration completeness resolution.

    Args:
        shipment_id: Stable shipment, batch, or declaration identifier.
        lines: Per-line completeness results.
        shipment_fields: Shipment-level completeness fields.
        role_groups: Blocking fields grouped by responsible role.
        blockers: Flat list of blocking fields.
        follow_up_questions: Deduplicated questions across shipment and lines.
        can_approve: Whether declaration approval may proceed.
        summary: Compact reviewer-facing summary.
    """

    shipment_id: str
    lines: list[DeclarationCompletenessLineResult] = Field(default_factory=list)
    shipment_fields: list[DeclarationCompletenessField] = Field(default_factory=list)
    role_groups: list[DeclarationCompletenessRoleGroup] = Field(default_factory=list)
    blockers: list[DeclarationCompletenessField] = Field(default_factory=list)
    follow_up_questions: list[str] = Field(default_factory=list)
    can_approve: bool = False
    summary: str = ""


def build_declaration_completeness_resolution(
    *,
    shipment_id: str,
    lines: list[NormalizedDeclarationLine],
    classifications: list[DeclarationClassificationWorkbench] | None = None,
    taric_enrichments: list[DeclarationTaricEnrichment] | None = None,
    origin_preferences: list[DeclarationOriginPreferenceResult] | None = None,
    valuation_worksheet: DeclarationValuationWorksheet | None = None,
    compliance_profiles: list[DeclarationComplianceProfile] | None = None,
    approval_records: list[ApprovalRecord] | None = None,
    waivers: list[DeclarationCompletenessWaiver] | None = None,
) -> DeclarationCompletenessResolution:
    """Resolve declaration completeness and approval readiness.

    Args:
        shipment_id: Stable shipment, batch, or declaration identifier.
        lines: Normalized declaration lines to check.
        classifications: Classification workbench states keyed by line ID.
        taric_enrichments: TARIC measure enrichment results keyed by line ID.
        origin_preferences: Origin preference results keyed by line ID.
        valuation_worksheet: Optional shipment valuation worksheet.
        compliance_profiles: Declaration compliance coverage profiles.
        approval_records: Existing approval records to fold into readiness.
        waivers: Reviewer waivers that explicitly clear blockers.

    Returns:
        Completeness resolution with blockers, role groups, questions, and approval gate.
    """

    waiver_index = _waiver_index(waivers or [])
    classification_by_line = {item.line_id: item for item in classifications or []}
    taric_by_line = {item.line_id: item for item in taric_enrichments or []}
    origin_by_line = {item.line_id: item for item in origin_preferences or []}
    compliance_by_line = {item.line_id: item for item in compliance_profiles or []}
    valuation_by_line = {
        item.line_id: item for item in (valuation_worksheet.lines if valuation_worksheet else [])
    }
    approval_by_target = {item.target_id: item for item in approval_records or []}

    line_results = [
        _line_result(
            line,
            classification=classification_by_line.get(line.line_id),
            taric=taric_by_line.get(line.line_id),
            origin=origin_by_line.get(line.line_id),
            valuation=valuation_by_line.get(line.line_id),
            compliance=compliance_by_line.get(line.line_id),
            approval=approval_by_target.get(line.line_id),
            waiver_index=waiver_index,
        )
        for line in lines
    ]
    shipment_fields = _shipment_fields(
        shipment_id,
        lines=line_results,
        valuation_worksheet=valuation_worksheet,
        approval=approval_by_target.get(shipment_id),
        waiver_index=waiver_index,
    )
    blockers = [
        field
        for field in [*shipment_fields, *(field for result in line_results for field in result.fields)]
        if field.blocking
    ]
    questions = _dedupe(
        question
        for field in [*shipment_fields, *(field for result in line_results for field in result.fields)]
        if field.follow_up_question is not None and field.blocking
        for question in (field.follow_up_question,)
    )
    role_groups = _role_groups(blockers)
    return DeclarationCompletenessResolution(
        shipment_id=shipment_id,
        lines=line_results,
        shipment_fields=shipment_fields,
        role_groups=role_groups,
        blockers=blockers,
        follow_up_questions=questions,
        can_approve=not blockers,
        summary=_summary(line_results, blockers),
    )


def _line_result(
    line: NormalizedDeclarationLine,
    *,
    classification: DeclarationClassificationWorkbench | None,
    taric: DeclarationTaricEnrichment | None,
    origin: DeclarationOriginPreferenceResult | None,
    valuation: object | None,
    compliance: DeclarationComplianceProfile | None,
    approval: ApprovalRecord | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> DeclarationCompletenessLineResult:
    fields: list[DeclarationCompletenessField] = []
    fields.extend(_line_fact_fields(line, waiver_index))
    fields.extend(_line_warning_fields(line, waiver_index))
    fields.extend(_line_control_fields(line, waiver_index))
    fields.append(_classification_field(line, classification, waiver_index))
    fields.extend(_taric_fields(line, taric, waiver_index))
    fields.extend(_origin_fields(line, origin, waiver_index))
    fields.extend(_valuation_fields(line, valuation, waiver_index))
    fields.extend(_compliance_fields(line, compliance, waiver_index))
    fields.extend(_approval_fields(line.line_id, approval, waiver_index, scope=DeclarationCompletenessScope.LINE))
    blockers = [field for field in fields if field.blocking]
    return DeclarationCompletenessLineResult(
        line_id=line.line_id,
        description=line.description,
        fields=fields,
        can_approve=not blockers,
        follow_up_questions=_dedupe(
            field.follow_up_question for field in blockers if field.follow_up_question is not None
        ),
    )


def _line_fact_fields(
    line: NormalizedDeclarationLine,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    checks = (
        ("line.description", "Goods description", line.description, "What is the commercial goods description?"),
        ("line.quantity", "Quantity", line.quantity, "What quantity should be declared for this line?"),
        ("line.value", "Invoice value", line.value, "What invoice value should be declared for this line?"),
        ("line.currency", "Currency", line.currency, "What currency applies to this line value?"),
        ("line.origin_country", "Origin country", line.origin_country, "What origin country should be declared?"),
    )
    fields = [
        _field(
            field_key=field_key,
            label=label,
            scope=DeclarationCompletenessScope.LINE,
            role=ReviewerRole.PREPARER,
            line_id=line.line_id,
            complete=_present(value),
            missing_reason=f"{label} is required before declaration approval.",
            question=question,
            source="normalized_line",
            waiver_index=waiver_index,
        )
        for field_key, label, value, question in checks
    ]
    if not line.document_references:
        fields.append(
            _field(
                field_key="line.document_references",
                label="Line evidence references",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.PREPARER,
                line_id=line.line_id,
                complete=False,
                missing_reason="Line has no source evidence references.",
                question="Which document, page, or row supports this declaration line?",
                source="normalized_line",
                waiver_index=waiver_index,
            )
        )
    return fields


def _line_control_fields(
    line: NormalizedDeclarationLine,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    fields: list[DeclarationCompletenessField] = []
    for control in line.controls:
        if not control.blocking:
            continue
        fields.append(
            _field(
                field_key=f"line.control.{control.control_type.value}",
                label=f"{control.control_type.value.replace('_', ' ').title()} review",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.PREPARER,
                line_id=line.line_id,
                complete=False,
                missing_reason=control.reason,
                question=f"Please resolve the {control.control_type.value.replace('_', ' ')} control for line {line.line_id}.",
                source="line_controls",
                waiver_index=waiver_index,
            )
        )
    return fields


def _line_warning_fields(
    line: NormalizedDeclarationLine,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    fields: list[DeclarationCompletenessField] = []
    for warning in line.missing_source_warnings:
        blocking = warning.severity in {"review_required", "blocked"} or "contradict" in warning.message.lower()
        if not blocking:
            continue
        field_key = f"line.warning.{warning.field_key}"
        waiver = waiver_index.get((line.line_id, field_key)) or waiver_index.get((None, field_key))
        status = (
            DeclarationCompletenessStatus.CONFLICTING
            if "contradict" in warning.message.lower()
            else DeclarationCompletenessStatus.MISSING
        )
        if waiver is not None:
            status = DeclarationCompletenessStatus.WAIVED
        fields.append(
            DeclarationCompletenessField(
                field_key=field_key,
                label=warning.field_key.replace("_", " ").title(),
                scope=DeclarationCompletenessScope.LINE,
                responsible_role=ReviewerRole.PREPARER,
                status=status,
                line_id=line.line_id,
                reason=waiver.reason if waiver else warning.message,
                follow_up_question=None
                if waiver
                else f"Please resolve {warning.field_key.replace('_', ' ')} evidence for line {line.line_id}.",
                source="document_reconciliation",
                blocking=waiver is None,
                waiver=waiver,
            )
        )
    return fields


def _classification_field(
    line: NormalizedDeclarationLine,
    classification: DeclarationClassificationWorkbench | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> DeclarationCompletenessField:
    if classification is None:
        return _field(
            field_key="classification.workbench",
            label="Classification workbench",
            scope=DeclarationCompletenessScope.LINE,
            role=ReviewerRole.CLASSIFICATION_REVIEWER,
            line_id=line.line_id,
            complete=False,
            missing_reason="No classification workbench exists for the line.",
            question=f"Which 10-digit TARIC code should be approved for line {line.line_id}?",
            source="classification",
            waiver_index=waiver_index,
        )
    approved = (
        classification.can_advance_to_taric_enrichment
        and classification.decision.status is DeclarationClassificationDecisionStatus.APPROVED
    )
    selected = classification.decision.selected_taric_code or "the selected candidate"
    return _field(
        field_key="classification.approval",
        label="Classification approval",
        scope=DeclarationCompletenessScope.LINE,
        role=ReviewerRole.CLASSIFICATION_REVIEWER,
        line_id=line.line_id,
        complete=approved,
        missing_reason="Classification reviewer approval is required before declaration approval.",
        question=f"Can a classification reviewer approve {selected} for line {line.line_id}?",
        source="classification",
        evidence_refs=[selected] if approved else [],
        waiver_index=waiver_index,
    )


def _taric_fields(
    line: NormalizedDeclarationLine,
    taric: DeclarationTaricEnrichment | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    if taric is None:
        return [
            _field(
                field_key="taric.enrichment",
                label="TARIC measure enrichment",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.REGULATORY_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason="TARIC duty and measure enrichment has not been completed.",
                question=f"Run TARIC enrichment and resolve measure risks for line {line.line_id}.",
                source="taric",
                waiver_index=waiver_index,
            )
        ]
    fields: list[DeclarationCompletenessField] = []
    for action in taric.review_actions:
        if not action.blocking:
            continue
        fields.append(
            _field(
                field_key=f"taric.action.{action.action_id}",
                label=action.label,
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.REGULATORY_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason=action.reason or "TARIC measure action blocks declaration approval.",
                question=f"{action.label} for line {line.line_id}.",
                source="taric",
                evidence_refs=[action.citation] if action.citation else [],
                waiver_index=waiver_index,
            )
        )
    failure_field = _taric_enrichment_failure_field(line, taric, waiver_index)
    if failure_field is not None:
        fields.append(failure_field)
    if not fields:
        fields.append(
            DeclarationCompletenessField(
                field_key="taric.enrichment",
                label="TARIC measure enrichment",
                scope=DeclarationCompletenessScope.LINE,
                responsible_role=ReviewerRole.REGULATORY_REVIEWER,
                status=DeclarationCompletenessStatus.COMPLETE,
                line_id=line.line_id,
                reason=taric.regulatory_summary,
                source="taric",
                evidence_refs=[citation for risk in taric.measure_risks for citation in [risk.regulation_oj_ref] if citation],
            )
        )
    return fields


def _taric_enrichment_failure_field(
    line: NormalizedDeclarationLine,
    taric: DeclarationTaricEnrichment,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> DeclarationCompletenessField | None:
    action = next(
        (
            item
            for item in taric.review_actions
            if getattr(item, "category", "") == "taric_enrichment_failure"
        ),
        None,
    )
    if action is None:
        return None
    field_key = "taric.enrichment"
    waiver = waiver_index.get((line.line_id, field_key)) or waiver_index.get((None, field_key))
    if waiver is not None:
        return DeclarationCompletenessField(
            field_key=field_key,
            label="TARIC measure enrichment",
            scope=DeclarationCompletenessScope.LINE,
            responsible_role=ReviewerRole.REGULATORY_REVIEWER,
            status=DeclarationCompletenessStatus.WAIVED,
            line_id=line.line_id,
            reason=waiver.reason,
            source="taric",
            waiver=waiver,
        )
    reason = action.reason or taric.regulatory_summary or (
        "TARIC/NTM enrichment was not checked."
    )
    return DeclarationCompletenessField(
        field_key=field_key,
        label="TARIC measure enrichment",
        scope=DeclarationCompletenessScope.LINE,
        responsible_role=ReviewerRole.REGULATORY_REVIEWER,
        status=DeclarationCompletenessStatus.NOT_CHECKED,
        line_id=line.line_id,
        reason=reason,
        follow_up_question=(
            action.label
            or f"Run TARIC enrichment and resolve measure risks for line {line.line_id}."
        ),
        source="taric",
        blocking=True,
        evidence_refs=[action.citation] if action.citation else [],
    )


def _origin_fields(
    line: NormalizedDeclarationLine,
    origin: DeclarationOriginPreferenceResult | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    if origin is None:
        return [
            _field(
                field_key="origin.preference",
                label="Origin preference determination",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.ORIGIN_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason="Origin preference determination has not been completed.",
                question=f"Should preference be claimed for line {line.line_id}, and what evidence supports it?",
                source="origin",
                waiver_index=waiver_index,
            )
        ]
    fields: list[DeclarationCompletenessField] = []
    blocks = origin.status in {
        DeclarationOriginPreferenceStatus.MISSING_EVIDENCE,
        DeclarationOriginPreferenceStatus.UNSUPPORTED_RULE,
    }
    if blocks:
        reason = "; ".join(origin.missing_evidence) or origin.explanation or "Origin evidence is incomplete."
        fields.append(
            _field(
                field_key="origin.evidence",
                label="Origin evidence",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.ORIGIN_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason=reason,
                question=f"What proof, BOM, supplier declaration, or direct transport evidence resolves origin for line {line.line_id}?",
                source="origin",
                waiver_index=waiver_index,
            )
        )
    for action in origin.review_actions:
        if not action.blocking:
            continue
        fields.append(
            _field(
                field_key=f"origin.action.{action.action_id}",
                label=action.label,
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.ORIGIN_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason=action.reason,
                question=f"{action.label} for line {line.line_id}.",
                source="origin",
                evidence_refs=[action.citation] if action.citation else [],
                waiver_index=waiver_index,
            )
        )
    if not fields:
        fields.append(
            DeclarationCompletenessField(
                field_key="origin.preference",
                label="Origin preference determination",
                scope=DeclarationCompletenessScope.LINE,
                responsible_role=ReviewerRole.ORIGIN_REVIEWER,
                status=DeclarationCompletenessStatus.COMPLETE,
                line_id=line.line_id,
                reason=origin.summary,
                source="origin",
                evidence_refs=[citation.citation for citation in origin.treaty_citations if citation.citation],
            )
        )
    return fields


def _valuation_fields(
    line: NormalizedDeclarationLine,
    valuation: object | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    if valuation is None:
        return [
            _field(
                field_key="valuation.worksheet",
                label="Valuation worksheet",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.VALUATION_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason="Valuation and duty worksheet is missing for the line.",
                question=f"What customs value, valuation method, and duty calculation apply to line {line.line_id}?",
                source="valuation",
                waiver_index=waiver_index,
            )
        ]
    can_approve = bool(getattr(valuation, "can_approve", False))
    fields = [
        _field(
            field_key="valuation.approval",
            label="Valuation worksheet approval",
            scope=DeclarationCompletenessScope.LINE,
            role=ReviewerRole.VALUATION_REVIEWER,
            line_id=line.line_id,
            complete=can_approve,
            missing_reason="Valuation worksheet has blocking review actions.",
            question=f"Resolve valuation worksheet blockers for line {line.line_id}.",
            source="valuation",
            waiver_index=waiver_index,
        )
    ]
    for action in getattr(valuation, "review_actions", []):
        if not getattr(action, "blocking", False):
            continue
        fields.append(
            _field(
                field_key=f"valuation.action.{action.action_id}",
                label=action.label,
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.VALUATION_REVIEWER,
                line_id=line.line_id,
                complete=False,
                missing_reason=action.reason,
                question=f"{action.label} for line {line.line_id}.",
                source="valuation",
                waiver_index=waiver_index,
            )
        )
    return fields


def _compliance_fields(
    line: NormalizedDeclarationLine,
    compliance: DeclarationComplianceProfile | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    if compliance is None:
        return []

    fields: list[DeclarationCompletenessField] = []
    fields.append(
        _field(
            field_key="procedure.code",
            label="Procedure code",
            scope=DeclarationCompletenessScope.LINE,
            role=ReviewerRole.PREPARER,
            line_id=line.line_id,
            complete=compliance.procedure_code is not None
            and compliance.procedure_code.procedure_code is not None
            and compliance.procedure_code.confirmed,
            missing_reason="Procedure code and additional procedure code selections must be confirmed.",
            question=f"Which procedure and additional procedure codes apply to line {line.line_id}?",
            source="declaration_compliance",
            waiver_index=waiver_index,
        )
    )
    for document_code in compliance.document_codes:
        if not document_code.required:
            continue
        fields.append(
            _field(
                field_key=f"document_code.{document_code.code}",
                label=f"Document code {document_code.code}",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.REGULATORY_REVIEWER,
                line_id=line.line_id,
                complete=document_code.confirmed,
                missing_reason=f"Required {document_code.series.value}-series document code {document_code.code} must be confirmed.",
                question=f"Confirm document code {document_code.code} evidence for line {line.line_id}.",
                source="declaration_compliance",
                evidence_refs=list(document_code.evidence_refs),
                waiver_index=waiver_index,
            )
        )
    for entry in compliance.additional_information:
        if not entry.required:
            continue
        fields.append(
            _field(
                field_key=f"box44.{entry.code}",
                label=f"Box 44 additional information {entry.code}",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.REGULATORY_REVIEWER,
                line_id=line.line_id,
                complete=entry.confirmed,
                missing_reason=f"Required Box 44 / D.E. additional information code {entry.code} must be confirmed.",
                question=f"Confirm Box 44 additional information {entry.code} for line {line.line_id}.",
                source="declaration_compliance",
                evidence_refs=list(entry.source_refs),
                waiver_index=waiver_index,
            )
        )
    for screening in compliance.screenings:
        if screening.status in {ScreeningStatus.CLEAR, ScreeningStatus.NOT_APPLICABLE}:
            continue
        fields.append(
            _field(
                field_key=f"screening.{screening.area.value}",
                label=f"{screening.area.value.replace('_', ' ').title()} screening",
                scope=DeclarationCompletenessScope.LINE,
                role=ReviewerRole.REGULATORY_REVIEWER,
                line_id=line.line_id,
                complete=screening.confirmed and screening.status is not ScreeningStatus.BLOCKED,
                missing_reason=screening.reason or "Screening result must be confirmed.",
                question=f"Confirm {screening.area.value.replace('_', ' ')} screening for line {line.line_id}.",
                source="declaration_compliance",
                evidence_refs=list(screening.evidence_refs),
                waiver_index=waiver_index,
            )
        )
    fields.append(
        _field(
            field_key="vat_excise.review",
            label="VAT/excise review",
            scope=DeclarationCompletenessScope.LINE,
            role=ReviewerRole.REGULATORY_REVIEWER,
            line_id=line.line_id,
            complete=not compliance.vat_excise.blocks_filing,
            missing_reason=compliance.vat_excise.reason,
            question=f"Confirm VAT and excise treatment for line {line.line_id}.",
            source="declaration_compliance",
            waiver_index=waiver_index,
        )
    )
    return fields


def _approval_fields(
    target_id: str,
    approval: ApprovalRecord | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
    *,
    scope: DeclarationCompletenessScope,
) -> list[DeclarationCompletenessField]:
    if approval is None:
        return []
    fields: list[DeclarationCompletenessField] = []
    for role in approval.missing_required_review_roles():
        fields.append(
            _field(
                field_key=f"approval.role.{role.value}",
                label=f"{role.value.replace('_', ' ').title()} signoff",
                scope=scope,
                role=role,
                line_id=target_id if scope is DeclarationCompletenessScope.LINE else None,
                complete=False,
                missing_reason=f"{role.value.replace('_', ' ').title()} has not reviewed this target.",
                question=f"Can a {role.value.replace('_', ' ')} review and sign off {target_id}?",
                source="approval",
                waiver_index=waiver_index,
            )
        )
    if approval.current_state is ApprovalState.BLOCKED:
        fields.append(
            _field(
                field_key="approval.blocked",
                label="Approval blocker",
                scope=scope,
                role=ReviewerRole.DECLARATION_APPROVER,
                line_id=target_id if scope is DeclarationCompletenessScope.LINE else None,
                complete=False,
                missing_reason="; ".join(approval.blocking_reasons()) or "Approval record is blocked.",
                question=f"What is needed to unblock approval for {target_id}?",
                source="approval",
                waiver_index=waiver_index,
            )
        )
    return fields


def _shipment_fields(
    shipment_id: str,
    *,
    lines: list[DeclarationCompletenessLineResult],
    valuation_worksheet: DeclarationValuationWorksheet | None,
    approval: ApprovalRecord | None,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
) -> list[DeclarationCompletenessField]:
    fields: list[DeclarationCompletenessField] = []
    fields.append(
        _field(
            field_key="shipment.lines",
            label="Declaration lines",
            scope=DeclarationCompletenessScope.SHIPMENT,
            role=ReviewerRole.PREPARER,
            line_id=None,
            complete=bool(lines),
            missing_reason="At least one declaration line is required.",
            question="Which goods lines should be included in the declaration?",
            source="shipment",
            waiver_index=waiver_index,
        )
    )
    if valuation_worksheet is not None:
        fields.append(
            _field(
                field_key="shipment.valuation",
                label="Shipment valuation worksheet",
                scope=DeclarationCompletenessScope.SHIPMENT,
                role=ReviewerRole.VALUATION_REVIEWER,
                line_id=None,
                complete=valuation_worksheet.can_approve,
                missing_reason="Shipment valuation worksheet has blocking review actions.",
                question="Which shipment-level valuation blocker must be resolved?",
                source="valuation",
                waiver_index=waiver_index,
            )
        )
    fields.extend(
        _approval_fields(
            shipment_id,
            approval,
            waiver_index,
            scope=DeclarationCompletenessScope.SHIPMENT,
        )
    )
    return fields


def _field(
    *,
    field_key: str,
    label: str,
    scope: DeclarationCompletenessScope,
    role: ReviewerRole,
    line_id: str | None,
    complete: bool,
    missing_reason: str,
    question: str,
    source: str,
    waiver_index: dict[tuple[str | None, str], DeclarationCompletenessWaiver],
    evidence_refs: list[str] | None = None,
) -> DeclarationCompletenessField:
    waiver = waiver_index.get((line_id, field_key)) or waiver_index.get((None, field_key))
    if complete:
        return DeclarationCompletenessField(
            field_key=field_key,
            label=label,
            scope=scope,
            responsible_role=role,
            status=DeclarationCompletenessStatus.COMPLETE,
            line_id=line_id,
            reason="Complete.",
            source=source,
            evidence_refs=evidence_refs or [],
        )
    if waiver is not None:
        return DeclarationCompletenessField(
            field_key=field_key,
            label=label,
            scope=scope,
            responsible_role=role,
            status=DeclarationCompletenessStatus.WAIVED,
            line_id=line_id,
            reason=waiver.reason,
            source=source,
            evidence_refs=evidence_refs or [],
            waiver=waiver,
        )
    return DeclarationCompletenessField(
        field_key=field_key,
        label=label,
        scope=scope,
        responsible_role=role,
        status=DeclarationCompletenessStatus.MISSING,
        line_id=line_id,
        reason=missing_reason,
        follow_up_question=question,
        source=source,
        blocking=True,
        evidence_refs=evidence_refs or [],
    )


def _waiver_index(
    waivers: list[DeclarationCompletenessWaiver],
) -> dict[tuple[str | None, str], DeclarationCompletenessWaiver]:
    return {(waiver.line_id, waiver.field_key): waiver for waiver in waivers}


def _role_groups(
    blockers: list[DeclarationCompletenessField],
) -> list[DeclarationCompletenessRoleGroup]:
    grouped: dict[ReviewerRole, list[DeclarationCompletenessField]] = {}
    for blocker in blockers:
        grouped.setdefault(blocker.responsible_role, []).append(blocker)
    return [
        DeclarationCompletenessRoleGroup(
            role=role,
            fields=fields,
            follow_up_questions=_dedupe(
                field.follow_up_question for field in fields if field.follow_up_question is not None
            ),
        )
        for role, fields in grouped.items()
    ]


def _summary(
    lines: list[DeclarationCompletenessLineResult],
    blockers: list[DeclarationCompletenessField],
) -> str:
    ready_count = sum(1 for line in lines if line.can_approve)
    line_count = len(lines)
    if not blockers:
        return f"Declaration completeness passed for {ready_count}/{line_count} line(s)."
    return (
        f"Declaration completeness blocked by {len(blockers)} field(s); "
        f"{ready_count}/{line_count} line(s) can advance."
    )


def _dedupe(values: Iterable[object]) -> list[str]:
    results: list[str] = []
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text and text not in results:
            results.append(text)
    return results


def _present(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True
