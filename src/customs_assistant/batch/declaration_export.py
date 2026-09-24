"""Declaration-ready export package generation for broker handoff."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet  # noqa: TC002
from pydantic import BaseModel, Field, field_validator

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationWorkbench,  # noqa: TC001
)
from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessField,
    DeclarationCompletenessResolution,
    DeclarationCompletenessStatus,
)
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    classification_eligible_line_hs_code,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult,  # noqa: TC001
)
from customs_assistant.batch.declaration_packet_review_export import (
    DeclarationPacketReviewExport,  # noqa: TC001
)
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment  # noqa: TC001
from customs_assistant.core.approval import ApprovalRecord, ReviewerRole
from customs_assistant.core.audit_evidence import (
    AuditEvidencePack,
    AuditReviewerDecision,
)
from customs_assistant.core.money import normalize_monetary_currency

DECLARATION_EXPORT_SCHEMA_VERSION = "SPR-060.declaration_export.v1"

ShapeName = Literal["sad", "cds"]

_INCOMPLETE_VALUATION_FINALITY = {
    "requires_input",
    "requires_review",
    "blocked",
    "provisional",
}

_INCOMPLETE_VALUATION_MARKERS = (
    "requires more information",
    "requires input",
    "requires review",
    "review required",
    "blocked",
    "failed",
    "incomplete",
    "missing",
)


class DeclarationFieldStatus(StrEnum):
    """Declaration export readiness for one mapped customs field."""

    READY = "ready"
    MISSING = "missing"
    BLOCKED = "blocked"
    WAIVED = "waived"
    ASSUMPTION = "assumption"
    NOT_APPLICABLE = "not_applicable"


class DeclarationExportFile(BaseModel):
    """File included in a broker handoff package.

    Args:
        path: Relative file path inside the handoff ZIP.
        content_type: MIME-like content type for the file.
        size_bytes: File size in bytes.
        sha256: SHA-256 checksum of the exact file bytes.
    """

    path: str
    content_type: str
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("path", "content_type")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("export file fields must not be blank")
        return stripped


class DeclarationFieldMapEntry(BaseModel):
    """EUCDM-aligned field map entry with SAD and CDS equivalents.

    Args:
        field_id: Stable export field identifier.
        label: Reviewer-facing field label.
        eucdm_data_element: EU Customs Data Model data element.
        sad_box: SAD box where the value normally appears.
        cds_data_element: UK CDS data element where applicable.
        source_path: Internal source contract field path.
        value: Exported field value rendered for broker handoff.
        status: Readiness state for the mapped value.
        line_id: Declaration line identifier for line-scoped fields.
        evidence_refs: Source references, citations, or audit IDs supporting the value.
        notes: Reviewer-facing caveat or mapping note.
    """

    field_id: str
    label: str
    eucdm_data_element: str
    sad_box: str | None = None
    cds_data_element: str | None = None
    source_path: str
    value: str | None = None
    status: DeclarationFieldStatus = DeclarationFieldStatus.READY
    line_id: str | None = None
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)
    notes: str = ""


class DeclarationDataElement(BaseModel):
    """One field in a SAD or CDS-ready declaration shape.

    Args:
        element_id: SAD box or CDS data element identifier.
        label: Human-readable field label.
        value: Exported value.
        status: Readiness state for the value.
        source_field_id: Field-map entry that produced this value.
        evidence_refs: Source references supporting the value.
    """

    element_id: str
    label: str
    value: str | None = None
    status: DeclarationFieldStatus = DeclarationFieldStatus.READY
    source_field_id: str
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationLineDataShape(BaseModel):
    """Line-level SAD or CDS-ready data shape.

    Args:
        line_id: Declaration line identifier.
        item_number: One-based goods item number.
        elements: Shape-specific field elements for this line.
    """

    line_id: str
    item_number: int = Field(ge=1)
    elements: tuple[DeclarationDataElement, ...] = Field(default_factory=tuple)


class DeclarationReadyDataShape(BaseModel):
    """Broker-ready SAD or CDS declaration data shape.

    Args:
        shape_name: Target declaration shape name.
        declaration_id: Declaration or shipment identifier.
        generated_at: UTC timestamp when the shape was generated.
        shipment_elements: Shipment-level elements for the target shape.
        line_items: Line-level declaration elements.
    """

    shape_name: ShapeName
    declaration_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    shipment_elements: tuple[DeclarationDataElement, ...] = Field(default_factory=tuple)
    line_items: tuple[DeclarationLineDataShape, ...] = Field(default_factory=tuple)


class DeclarationContentVersion(BaseModel):
    """Content or runtime version preserved in an evidence dossier.

    Args:
        domain: Decision or content domain.
        version: TARIC, agreement, source, or prompt/content version.
        lineage_id: Lineage identifier that consumed this version.
        source: Origin of the version metadata.
    """

    domain: str
    version: str
    lineage_id: str
    source: str = "audit_lineage"


class DeclarationCitation(BaseModel):
    """Citation retained for broker and audit handoff.

    Args:
        citation_id: Stable citation identifier.
        source_type: Source family.
        title: Source title or measure label.
        citation: Citation anchor or reference.
        url_or_path: Official URL or immutable source path.
        supports: Decision, fact, or line identifiers supported by this citation.
    """

    citation_id: str
    source_type: str
    title: str
    citation: str = ""
    url_or_path: str | None = None
    supports: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationReviewerDecisionEntry(BaseModel):
    """Reviewer decision normalized for the evidence dossier.

    Args:
        decision_id: Stable reviewer decision identifier.
        target_id: Reviewed object identifier.
        target_type: Reviewed object family.
        state: Reviewer decision state.
        actor_role: Reviewer role.
        actor_id: Reviewer identity when available.
        decided_at: Decision timestamp when available.
        reason: Reviewer-facing decision reason.
        notes: Reviewer notes.
        blocker_codes: Blocking reason codes when applicable.
    """

    decision_id: str
    target_id: str
    target_type: str
    state: str
    actor_role: str
    actor_id: str = ""
    decided_at: datetime | None = None
    reason: str = ""
    notes: str = ""
    blocker_codes: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationUnresolvedAssumption(BaseModel):
    """Unresolved assumption or blocker carried into the export dossier.

    Args:
        assumption_id: Stable assumption identifier.
        field_key: Completeness or source field key.
        label: Reviewer-facing field label.
        line_id: Declaration line identifier when line-scoped.
        status: Completeness status that caused the assumption.
        responsible_role: Role expected to resolve it.
        reason: Why the assumption remains unresolved.
        follow_up_question: Targeted question for resolution.
        evidence_refs: References already available for this assumption.
    """

    assumption_id: str
    field_key: str
    label: str
    line_id: str | None = None
    status: str
    responsible_role: ReviewerRole
    reason: str = ""
    follow_up_question: str | None = None
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationEvidenceDossier(BaseModel):
    """Evidence dossier bundled with declaration-ready exports.

    Args:
        declaration_id: Declaration or shipment identifier.
        generated_at: UTC timestamp for the dossier.
        content_versions: TARIC/agreement/source versions used by decisions.
        citations: Citations and source excerpts supporting declaration values.
        reviewer_decisions: Human reviewer decisions included in the handoff.
        unresolved_assumptions: Open blockers and assumptions for the broker.
        audit_pack_ids: Audit evidence pack identifiers included by reference.
    """

    declaration_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    content_versions: tuple[DeclarationContentVersion, ...] = Field(default_factory=tuple)
    citations: tuple[DeclarationCitation, ...] = Field(default_factory=tuple)
    reviewer_decisions: tuple[DeclarationReviewerDecisionEntry, ...] = Field(default_factory=tuple)
    unresolved_assumptions: tuple[DeclarationUnresolvedAssumption, ...] = Field(default_factory=tuple)
    audit_pack_ids: tuple[str, ...] = Field(default_factory=tuple)


class DeclarationExportAuditBundle(BaseModel):
    """JSON audit payload included with every declaration export package.

    Args:
        schema_version: Export schema version.
        declaration_id: Declaration or shipment identifier.
        generated_at: UTC timestamp when the audit bundle was generated.
        can_file: Whether no unresolved blockers remain.
        field_map: EUCDM-aligned field map.
        sad_shape: SAD-ready data shape.
        cds_shape: CDS-ready data shape.
        evidence_dossier: Evidence dossier with decisions and assumptions.
        completeness_summary: Human-readable completeness summary.
        audit_packs: Reusable audit evidence packs included in full.
        packet_review_export: Optional packet-review export/audit DTO.
    """

    schema_version: str = DECLARATION_EXPORT_SCHEMA_VERSION
    declaration_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    can_file: bool
    field_map: tuple[DeclarationFieldMapEntry, ...] = Field(default_factory=tuple)
    sad_shape: DeclarationReadyDataShape
    cds_shape: DeclarationReadyDataShape
    evidence_dossier: DeclarationEvidenceDossier
    completeness_summary: str = ""
    audit_packs: tuple[AuditEvidencePack, ...] = Field(default_factory=tuple)
    packet_review_export: DeclarationPacketReviewExport | None = None


class BrokerHandoffManifest(BaseModel):
    """Manifest for the broker handoff ZIP package.

    Args:
        schema_version: Export schema version.
        declaration_id: Declaration or shipment identifier.
        generated_at: UTC timestamp when the package was generated.
        can_file: Whether the package has no unresolved blockers.
        files: Files included in the ZIP package.
        unresolved_assumption_count: Number of unresolved assumptions.
        reviewer_decision_count: Number of reviewer decisions.
    """

    schema_version: str = DECLARATION_EXPORT_SCHEMA_VERSION
    declaration_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    can_file: bool
    files: tuple[DeclarationExportFile, ...] = Field(default_factory=tuple)
    unresolved_assumption_count: int = Field(ge=0)
    reviewer_decision_count: int = Field(ge=0)


class DeclarationExportPackage(BaseModel):
    """In-memory declaration-ready export package.

    Args:
        manifest: Broker handoff manifest.
        field_map: EUCDM-aligned field map.
        sad_shape: SAD-ready data shape.
        cds_shape: CDS-ready data shape.
        evidence_dossier: Evidence dossier.
        csv_text: Declaration line CSV.
        excel_bytes: XLSX workbook bytes.
        audit_json: Full audit JSON payload.
        broker_package_bytes: ZIP package bytes for broker handoff.
    """

    manifest: BrokerHandoffManifest
    field_map: tuple[DeclarationFieldMapEntry, ...]
    sad_shape: DeclarationReadyDataShape
    cds_shape: DeclarationReadyDataShape
    evidence_dossier: DeclarationEvidenceDossier
    csv_text: str
    excel_bytes: bytes
    audit_json: str
    broker_package_bytes: bytes


def build_declaration_export_package(
    *,
    declaration_id: str,
    lines: list[NormalizedDeclarationLine],
    completeness_resolution: DeclarationCompletenessResolution | None = None,
    classifications: list[DeclarationClassificationWorkbench] | None = None,
    taric_enrichments: list[DeclarationTaricEnrichment] | None = None,
    origin_preferences: list[DeclarationOriginPreferenceResult] | None = None,
    valuation_worksheet: object | None = None,
    approval_records: list[ApprovalRecord] | None = None,
    audit_packs: list[AuditEvidencePack] | None = None,
    packet_review_export: DeclarationPacketReviewExport | None = None,
) -> DeclarationExportPackage:
    """Build all declaration-ready exports for a broker handoff.

    Args:
        declaration_id: Stable declaration or shipment identifier.
        lines: Normalized declaration lines to export.
        completeness_resolution: Completeness and approval readiness result.
        classifications: Classification reviewer workbench states.
        taric_enrichments: TARIC duty and measure enrichment results.
        origin_preferences: Preferential-origin results.
        valuation_worksheet: Optional valuation worksheet contract.
        approval_records: Approval records containing reviewer decisions.
        audit_packs: Reusable audit evidence packs to include in audit JSON.
        packet_review_export: Optional packet-review export DTO used to append
            review worksheets to the declaration workbook.

    Returns:
        Declaration export package with CSV, XLSX, JSON, and ZIP bytes.
    """

    generated_at = datetime.now(UTC).replace(microsecond=0)
    context = _ExportContext(
        declaration_id=declaration_id,
        lines=lines,
        completeness_resolution=completeness_resolution,
        classifications=classifications or [],
        taric_enrichments=taric_enrichments or [],
        origin_preferences=origin_preferences or [],
        valuation_worksheet=valuation_worksheet,
        approval_records=approval_records or [],
        audit_packs=audit_packs or [],
        packet_review_export=packet_review_export,
        generated_at=generated_at,
    )
    field_map = tuple(_field_map_entries(context))
    sad_shape = _shape(context, field_map, "sad")
    cds_shape = _shape(context, field_map, "cds")
    evidence_dossier = _evidence_dossier(context)
    can_file = _can_file(completeness_resolution, evidence_dossier)
    audit_bundle = DeclarationExportAuditBundle(
        declaration_id=declaration_id,
        generated_at=generated_at,
        can_file=can_file,
        field_map=field_map,
        sad_shape=sad_shape,
        cds_shape=cds_shape,
        evidence_dossier=evidence_dossier,
        completeness_summary=completeness_resolution.summary
        if completeness_resolution is not None
        else "",
        audit_packs=tuple(context.audit_packs),
        packet_review_export=context.packet_review_export,
    )
    audit_json = audit_bundle.model_dump_json(indent=2)
    csv_text = _csv_text(context, field_map, evidence_dossier)
    excel_bytes = _excel_bytes(context, field_map, evidence_dossier)
    files = _package_files(
        csv_text=csv_text,
        excel_bytes=excel_bytes,
        audit_json=audit_json,
        field_map=field_map,
        sad_shape=sad_shape,
        cds_shape=cds_shape,
        evidence_dossier=evidence_dossier,
    )
    manifest = BrokerHandoffManifest(
        declaration_id=declaration_id,
        generated_at=generated_at,
        can_file=can_file,
        files=tuple(_file_metadata(path, content_type, content) for path, content_type, content in files),
        unresolved_assumption_count=len(evidence_dossier.unresolved_assumptions),
        reviewer_decision_count=len(evidence_dossier.reviewer_decisions),
    )
    broker_package_bytes = _zip_bytes(manifest, files)
    return DeclarationExportPackage(
        manifest=manifest,
        field_map=field_map,
        sad_shape=sad_shape,
        cds_shape=cds_shape,
        evidence_dossier=evidence_dossier,
        csv_text=csv_text,
        excel_bytes=excel_bytes,
        audit_json=audit_json,
        broker_package_bytes=broker_package_bytes,
    )


class _ExportContext(BaseModel):
    """Internal indexes used while composing declaration exports."""

    declaration_id: str
    lines: list[NormalizedDeclarationLine]
    completeness_resolution: DeclarationCompletenessResolution | None
    classifications: list[DeclarationClassificationWorkbench]
    taric_enrichments: list[DeclarationTaricEnrichment]
    origin_preferences: list[DeclarationOriginPreferenceResult]
    valuation_worksheet: object | None = None
    approval_records: list[ApprovalRecord]
    audit_packs: list[AuditEvidencePack]
    packet_review_export: DeclarationPacketReviewExport | None = None
    generated_at: datetime

    model_config = {"arbitrary_types_allowed": True}

    @property
    def classification_by_line(self) -> dict[str, DeclarationClassificationWorkbench]:
        """Return classification workbench states keyed by line ID."""

        return {item.line_id: item for item in self.classifications}

    @property
    def taric_by_line(self) -> dict[str, DeclarationTaricEnrichment]:
        """Return TARIC enrichment states keyed by line ID."""

        return {item.line_id: item for item in self.taric_enrichments}

    @property
    def origin_by_line(self) -> dict[str, DeclarationOriginPreferenceResult]:
        """Return origin preference states keyed by line ID."""

        return {item.line_id: item for item in self.origin_preferences}

    @property
    def valuation_by_line(self) -> dict[str, object]:
        """Return valuation worksheet lines keyed by line ID."""

        worksheet_lines = getattr(self.valuation_worksheet, "lines", []) or []
        return {
            str(_object_attr(item, "line_id")): item
            for item in worksheet_lines
            if _object_attr(item, "line_id") is not None
        }

    @property
    def completeness_fields_by_line(self) -> dict[tuple[str | None, str], DeclarationCompletenessField]:
        """Return completeness fields keyed by line ID and field key."""

        if self.completeness_resolution is None:
            return {}
        fields: list[DeclarationCompletenessField] = list(self.completeness_resolution.shipment_fields)
        for line_result in self.completeness_resolution.lines:
            fields.extend(line_result.fields)
        return {(field.line_id, field.field_key): field for field in fields}


def _field_map_entries(context: _ExportContext) -> list[DeclarationFieldMapEntry]:
    entries: list[DeclarationFieldMapEntry] = [
        DeclarationFieldMapEntry(
            field_id="shipment.declaration_id",
            label="Declaration reference",
            eucdm_data_element="1/8",
            sad_box="Box 7",
            cds_data_element="DE 2/5",
            source_path="declaration_id",
            value=context.declaration_id,
            evidence_refs=_audit_pack_ids(context.audit_packs),
        )
    ]
    for index, line in enumerate(context.lines, start=1):
        entries.extend(_line_field_map_entries(context, line, index))
    return entries


def _line_field_map_entries(
    context: _ExportContext,
    line: NormalizedDeclarationLine,
    index: int,
) -> list[DeclarationFieldMapEntry]:
    classification = context.classification_by_line.get(line.line_id)
    taric = context.taric_by_line.get(line.line_id)
    origin = context.origin_by_line.get(line.line_id)
    valuation = context.valuation_by_line.get(line.line_id)
    commodity_code = _commodity_code(line, classification, taric)
    evidence_refs = _line_evidence_refs(line)
    documents = _line_documents(line, origin, taric)
    customs_value = _valuation_customs_value_for_export(line, valuation)
    customs_value_blocked = _valuation_customs_value_blocked(line, valuation)
    duty_rate = _valuation_attr(valuation, "duty", "duty_rate")
    duty_amount = _valuation_attr(valuation, "duty", "duty_amount")
    return [
        _entry(
            context,
            line,
            "item_number",
            "Goods item number",
            "1/6",
            "Box 32",
            "DE 1/6",
            "line.item_number",
            str(index),
            evidence_refs,
        ),
        _entry(
            context,
            line,
            "description",
            "Description of goods",
            "6/8",
            "Box 31",
            "DE 6/8",
            "line.description",
            line.description,
            evidence_refs,
        ),
        _entry(
            context,
            line,
            "commodity_code",
            "Commodity code",
            "6/14",
            "Box 33",
            "DE 6/14",
            "classification.approval",
            commodity_code,
            _classification_refs(classification, taric),
        ),
        _entry(
            context,
            line,
            "origin_country",
            "Country of origin",
            "5/15",
            "Box 34",
            "DE 5/15",
            "line.origin_country",
            line.origin_country,
            evidence_refs,
        ),
        _entry(
            context,
            line,
            "gross_mass",
            "Gross mass",
            "6/5",
            "Box 35",
            "DE 6/5",
            "line.gross_mass",
            line.gross_mass,
            evidence_refs,
            required=False,
        ),
        _entry(
            context,
            line,
            "net_mass",
            "Net mass",
            "6/1",
            "Box 38",
            "DE 6/1",
            "line.net_mass",
            line.net_mass,
            evidence_refs,
            required=False,
        ),
        _entry(
            context,
            line,
            "invoice_value",
            "Item invoice amount",
            "4/14",
            "Box 42",
            "DE 4/14",
            "line.value",
            line.value,
            evidence_refs,
        ),
        _entry(
            context,
            line,
            "currency",
            "Currency",
            "4/10",
            "Box 22",
            "DE 4/10",
            "line.currency",
            _export_currency(line.currency),
            evidence_refs,
        ),
        _entry(
            context,
            line,
            "customs_value",
            "Customs value",
            "4/16",
            "Box 46",
            "DE 4/16",
            "valuation.approval",
            customs_value,
            _valuation_refs(valuation),
            status_override=DeclarationFieldStatus.BLOCKED if customs_value_blocked else None,
            notes=(
                "Customs value not exported because valuation requires reviewer action."
                if customs_value_blocked
                else ""
            ),
        ),
        _entry(
            context,
            line,
            "duty_rate",
            "Duty rate",
            "4/17",
            None,
            "DE 4/17",
            "valuation.duty",
            _stringify(duty_rate),
            _valuation_refs(valuation),
            required=False,
        ),
        _entry(
            context,
            line,
            "duty_amount",
            "Duty amount",
            "4/18",
            "Box 47",
            "DE 4/18",
            "valuation.duty",
            _stringify(duty_amount),
            _valuation_refs(valuation),
            required=False,
        ),
        _entry(
            context,
            line,
            "documents",
            "Documents, certificates and authorisations",
            "2/3",
            "Box 44",
            "DE 2/3",
            "line.document_references",
            documents,
            evidence_refs + _origin_refs(origin) + _taric_refs(taric),
        ),
    ]


def _entry(
    context: _ExportContext,
    line: NormalizedDeclarationLine,
    suffix: str,
    label: str,
    eucdm: str,
    sad_box: str | None,
    cds: str | None,
    source_path: str,
    value: str | None,
    evidence_refs: tuple[str, ...],
    *,
    required: bool = True,
    status_override: DeclarationFieldStatus | None = None,
    notes: str = "",
) -> DeclarationFieldMapEntry:
    status = status_override or _field_status(context, line.line_id, source_path, value, required=required)
    return DeclarationFieldMapEntry(
        field_id=f"{line.line_id}.{suffix}",
        label=label,
        eucdm_data_element=eucdm,
        sad_box=sad_box,
        cds_data_element=cds,
        source_path=source_path,
        value=value,
        status=status,
        line_id=line.line_id,
        evidence_refs=evidence_refs,
        notes=notes,
    )


def _field_status(
    context: _ExportContext,
    line_id: str,
    source_path: str,
    value: str | None,
    *,
    required: bool,
) -> DeclarationFieldStatus:
    field = context.completeness_fields_by_line.get((line_id, source_path))
    if field is not None:
        return _completeness_status(field)
    if value is None or not value.strip():
        return DeclarationFieldStatus.MISSING if required else DeclarationFieldStatus.NOT_APPLICABLE
    return DeclarationFieldStatus.READY


def _completeness_status(field: DeclarationCompletenessField) -> DeclarationFieldStatus:
    if field.blocking:
        return DeclarationFieldStatus.BLOCKED
    if field.status is DeclarationCompletenessStatus.WAIVED:
        return DeclarationFieldStatus.WAIVED
    if field.status is DeclarationCompletenessStatus.MISSING:
        return DeclarationFieldStatus.MISSING
    if field.status is DeclarationCompletenessStatus.NOT_APPLICABLE:
        return DeclarationFieldStatus.NOT_APPLICABLE
    return DeclarationFieldStatus.READY


def _shape(
    context: _ExportContext,
    field_map: tuple[DeclarationFieldMapEntry, ...],
    shape_name: ShapeName,
) -> DeclarationReadyDataShape:
    shipment_elements = tuple(
        _shape_element(entry, shape_name)
        for entry in field_map
        if entry.line_id is None and _shape_id(entry, shape_name) is not None
    )
    line_items = []
    for index, line in enumerate(context.lines, start=1):
        elements = tuple(
            _shape_element(entry, shape_name)
            for entry in field_map
            if entry.line_id == line.line_id and _shape_id(entry, shape_name) is not None
        )
        line_items.append(
            DeclarationLineDataShape(
                line_id=line.line_id,
                item_number=index,
                elements=elements,
            )
        )
    return DeclarationReadyDataShape(
        shape_name=shape_name,
        declaration_id=context.declaration_id,
        generated_at=context.generated_at,
        shipment_elements=shipment_elements,
        line_items=tuple(line_items),
    )


def _shape_element(
    entry: DeclarationFieldMapEntry,
    shape_name: ShapeName,
) -> DeclarationDataElement:
    element_id = _shape_id(entry, shape_name)
    if element_id is None:
        raise ValueError(f"field {entry.field_id} does not map to {shape_name}")
    return DeclarationDataElement(
        element_id=element_id,
        label=entry.label,
        value=entry.value,
        status=entry.status,
        source_field_id=entry.field_id,
        evidence_refs=entry.evidence_refs,
    )


def _shape_id(entry: DeclarationFieldMapEntry, shape_name: ShapeName) -> str | None:
    if shape_name == "sad":
        return entry.sad_box
    return entry.cds_data_element


def _evidence_dossier(context: _ExportContext) -> DeclarationEvidenceDossier:
    return DeclarationEvidenceDossier(
        declaration_id=context.declaration_id,
        generated_at=context.generated_at,
        content_versions=tuple(_content_versions(context)),
        citations=tuple(_citations(context)),
        reviewer_decisions=tuple(_reviewer_decisions(context)),
        unresolved_assumptions=tuple(_unresolved_assumptions(context)),
        audit_pack_ids=_audit_pack_ids(context.audit_packs),
    )


def _content_versions(context: _ExportContext) -> list[DeclarationContentVersion]:
    versions: list[DeclarationContentVersion] = []
    seen: set[tuple[str, str, str]] = set()
    for pack in context.audit_packs:
        for lineage in pack.lineage:
            if not lineage.content_version.strip():
                continue
            key = (lineage.domain, lineage.content_version, lineage.lineage_id)
            if key in seen:
                continue
            seen.add(key)
            versions.append(
                DeclarationContentVersion(
                    domain=lineage.domain,
                    version=lineage.content_version,
                    lineage_id=lineage.lineage_id,
                )
            )
    return versions


def _citations(context: _ExportContext) -> list[DeclarationCitation]:
    citations: list[DeclarationCitation] = []
    seen: set[str] = set()
    for pack in context.audit_packs:
        for excerpt in pack.source_excerpts:
            citation_id = f"audit:{pack.pack_id}:{excerpt.excerpt_id}"
            if citation_id in seen:
                continue
            seen.add(citation_id)
            citations.append(
                DeclarationCitation(
                    citation_id=citation_id,
                    source_type=excerpt.source_type,
                    title=excerpt.title,
                    citation=excerpt.citation,
                    url_or_path=excerpt.url_or_path,
                    supports=excerpt.supports,
                )
            )
    for origin in context.origin_preferences:
        for index, citation in enumerate(origin.treaty_citations, start=1):
            citation_id = f"origin:{origin.line_id}:{index}"
            if citation_id in seen:
                continue
            seen.add(citation_id)
            citations.append(
                DeclarationCitation(
                    citation_id=citation_id,
                    source_type=citation.source_type,
                    title=citation.title,
                    citation=citation.citation,
                    url_or_path=citation.url_or_path,
                    supports=(origin.line_id,),
                )
            )
    for taric in context.taric_enrichments:
        for index, risk in enumerate(taric.measure_risks, start=1):
            reference = risk.regulation_oj_ref or risk.source_url or risk.label
            if not reference:
                continue
            citation_id = f"taric:{taric.line_id}:{index}"
            if citation_id in seen:
                continue
            seen.add(citation_id)
            citations.append(
                DeclarationCitation(
                    citation_id=citation_id,
                    source_type="taric",
                    title=risk.label,
                    citation=risk.regulation_oj_ref or "",
                    url_or_path=risk.source_url,
                    supports=(taric.line_id,),
                )
            )
    return citations


def _reviewer_decisions(context: _ExportContext) -> list[DeclarationReviewerDecisionEntry]:
    decisions: list[DeclarationReviewerDecisionEntry] = []
    seen: set[str] = set()
    for record in context.approval_records:
        for decision in record.decisions:
            audit_decision = AuditReviewerDecision.from_approval_decision(decision)
            _append_reviewer_decision(decisions, seen, audit_decision)
    for pack in context.audit_packs:
        for decision in pack.reviewer_decisions:
            _append_reviewer_decision(decisions, seen, decision)
    for classification in context.classifications:
        if classification.decision.decided_at is None and not classification.decision.reviewer:
            continue
        decision_id = f"classification:{classification.line_id}:{classification.decision.status.value}"
        if decision_id in seen:
            continue
        seen.add(decision_id)
        decisions.append(
            DeclarationReviewerDecisionEntry(
                decision_id=decision_id,
                target_id=classification.line_id,
                target_type="classification",
                state=classification.decision.status.value,
                actor_role=ReviewerRole.CLASSIFICATION_REVIEWER.value,
                actor_id=classification.decision.reviewer or "",
                decided_at=classification.decision.decided_at,
                notes=classification.decision.notes,
            )
        )
    for origin in context.origin_preferences:
        _append_core_override_decision(
            decisions,
            seen,
            _object_attr(origin, "applied_override"),
            target_id=origin.line_id,
            target_type="origin",
            actor_role=ReviewerRole.ORIGIN_REVIEWER,
        )
    for valuation in context.valuation_by_line.values():
        line_id = str(_object_attr(valuation, "line_id") or "")
        _append_core_override_decision(
            decisions,
            seen,
            _object_attr(_object_attr(valuation, "valuation_result"), "applied_override"),
            target_id=line_id,
            target_type="valuation",
            actor_role=ReviewerRole.VALUATION_REVIEWER,
        )
        for override in getattr(valuation, "reviewer_overrides", []) or []:
            _append_declaration_valuation_override_decision(decisions, seen, override, default_line_id=line_id)
    return decisions


def _append_reviewer_decision(
    decisions: list[DeclarationReviewerDecisionEntry],
    seen: set[str],
    decision: AuditReviewerDecision,
) -> None:
    if decision.decision_id in seen:
        return
    seen.add(decision.decision_id)
    decisions.append(
        DeclarationReviewerDecisionEntry(
            decision_id=decision.decision_id,
            target_id=decision.target_id,
            target_type=decision.target_type,
            state=decision.state,
            actor_id=decision.actor_id,
            actor_role=decision.actor_role,
            decided_at=decision.decided_at,
            reason=decision.reason,
            notes=decision.notes,
            blocker_codes=decision.blocker_codes,
        )
    )


def _append_core_override_decision(
    decisions: list[DeclarationReviewerDecisionEntry],
    seen: set[str],
    override: object | None,
    *,
    target_id: str,
    target_type: str,
    actor_role: ReviewerRole,
) -> None:
    if override is None:
        return
    override_id = _object_attr(override, "override_id")
    if not override_id:
        return
    decision_id = f"override:{override_id}"
    if decision_id in seen:
        return
    seen.add(decision_id)
    evidence_refs = getattr(override, "evidence_references", []) or []
    notes = "; ".join(str(ref) for ref in evidence_refs if ref)
    original_decision_id = _object_attr(override, "original_decision_id")
    if original_decision_id:
        notes = f"{notes}; original decision: {original_decision_id}".strip("; ")
    scope = str(_object_attr(override, "scope") or "")
    decisions.append(
        DeclarationReviewerDecisionEntry(
            decision_id=decision_id,
            target_id=target_id or str(original_decision_id or ""),
            target_type=target_type,
            state="reviewed",
            actor_role=actor_role.value,
            actor_id=str(_object_attr(override, "reviewer_identity") or ""),
            decided_at=_object_attr(override, "recorded_at"),
            reason=str(_object_attr(override, "justification") or ""),
            notes=notes,
            blocker_codes=(scope,) if scope else (),
        )
    )


def _append_declaration_valuation_override_decision(
    decisions: list[DeclarationReviewerDecisionEntry],
    seen: set[str],
    override: object,
    *,
    default_line_id: str,
) -> None:
    override_id = _object_attr(override, "override_id")
    if not override_id:
        return
    decision_id = f"valuation_override:{override_id}"
    if decision_id in seen:
        return
    seen.add(decision_id)
    field_path = str(_object_attr(override, "field_path") or "")
    target_id = str(_object_attr(override, "line_id") or default_line_id)
    decisions.append(
        DeclarationReviewerDecisionEntry(
            decision_id=decision_id,
            target_id=target_id,
            target_type="valuation",
            state="reviewed",
            actor_role=ReviewerRole.VALUATION_REVIEWER.value,
            actor_id=str(_object_attr(override, "reviewer") or ""),
            decided_at=_object_attr(override, "decided_at"),
            reason=str(_object_attr(override, "reason") or ""),
            notes=f"Reviewer override applied to {field_path}." if field_path else "Reviewer override applied.",
            blocker_codes=(field_path,) if field_path else (),
        )
    )


def _unresolved_assumptions(context: _ExportContext) -> list[DeclarationUnresolvedAssumption]:
    assumptions: list[DeclarationUnresolvedAssumption] = []
    if context.completeness_resolution is not None:
        for index, field in enumerate(context.completeness_resolution.blockers, start=1):
            assumptions.append(
                DeclarationUnresolvedAssumption(
                    assumption_id=f"assumption:{index}",
                    field_key=field.field_key,
                    label=field.label,
                    line_id=field.line_id,
                    status=field.status.value,
                    responsible_role=field.responsible_role,
                    reason=field.reason,
                    follow_up_question=field.follow_up_question,
                    evidence_refs=tuple(field.evidence_refs),
                )
            )
    assumption_offset = len(assumptions)
    for origin_index, origin in enumerate(context.origin_preferences, start=1):
        pack = getattr(origin, "origin_evidence_pack", None)
        if pack is None or pack.readiness == "filing_ready":
            continue
        missing_values = pack.missing_evidence or origin.required_evidence or origin.missing_evidence
        reasons = pack.review_reasons or pack.blocking_reasons or origin.blocking_reasons
        for missing_index, missing_key in enumerate(missing_values or ["origin_evidence"], start=1):
            reason = reasons[min(missing_index - 1, len(reasons) - 1)] if reasons else origin.summary
            assumptions.append(
                DeclarationUnresolvedAssumption(
                    assumption_id=(
                        f"assumption:{assumption_offset + origin_index}:"
                        f"origin:{missing_index}"
                    ),
                    field_key=f"origin.{missing_key}",
                    label=f"Origin evidence: {missing_key.replace('_', ' ')}",
                    line_id=origin.line_id,
                    status=pack.readiness,
                    responsible_role=ReviewerRole.ORIGIN_REVIEWER,
                    reason=reason,
                    follow_up_question="Resolve the origin evidence requirement before filing.",
                    evidence_refs=_origin_refs(origin),
                )
            )
    valuation_offset = len(assumptions)
    for valuation_index, valuation in enumerate(context.valuation_by_line.values(), start=1):
        if not _valuation_customs_value_blocked(None, valuation):
            continue
        line_id = str(_object_attr(valuation, "line_id") or "")
        reasons = _valuation_blocking_reasons(valuation)
        reason = "; ".join(reasons) or "Valuation requires reviewer action before filing."
        assumptions.append(
            DeclarationUnresolvedAssumption(
                assumption_id=f"assumption:{valuation_offset + valuation_index}:valuation",
                field_key="valuation.customs_value",
                label="Valuation customs value",
                line_id=line_id or None,
                status=_valuation_status(valuation),
                responsible_role=ReviewerRole.VALUATION_REVIEWER,
                reason=reason,
                follow_up_question="Resolve valuation inputs before filing the customs value.",
                evidence_refs=_valuation_refs(valuation),
            )
        )
    return assumptions


def _can_file(
    completeness_resolution: DeclarationCompletenessResolution | None,
    evidence_dossier: DeclarationEvidenceDossier,
) -> bool:
    if evidence_dossier.unresolved_assumptions:
        return False
    if completeness_resolution is None:
        return True
    return completeness_resolution.can_approve


def _csv_text(
    context: _ExportContext,
    field_map: tuple[DeclarationFieldMapEntry, ...],
    evidence_dossier: DeclarationEvidenceDossier,
) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=_CSV_HEADERS)
    writer.writeheader()
    for index, line in enumerate(context.lines, start=1):
        line_entries = {entry.field_id.rsplit(".", 1)[-1]: entry for entry in field_map if entry.line_id == line.line_id}
        writer.writerow(
            {
                "Declaration ID": context.declaration_id,
                "Line ID": line.line_id,
                "Item Number": index,
                "Description": _entry_value(line_entries, "description"),
                "Commodity Code": _entry_value(line_entries, "commodity_code"),
                "Origin Country": _entry_value(line_entries, "origin_country"),
                "Invoice Value": _entry_value(line_entries, "invoice_value"),
                "Currency": _entry_value(line_entries, "currency"),
                "Customs Value": _entry_value(line_entries, "customs_value"),
                "Duty Rate": _entry_value(line_entries, "duty_rate"),
                "Duty Amount": _entry_value(line_entries, "duty_amount"),
                "Documents": _entry_value(line_entries, "documents"),
                "Readiness": _line_readiness(line_entries.values()),
                "Unresolved Assumptions": _line_assumptions(evidence_dossier, line.line_id),
            }
        )
    return output.getvalue()


def _excel_bytes(
    context: _ExportContext,
    field_map: tuple[DeclarationFieldMapEntry, ...],
    evidence_dossier: DeclarationEvidenceDossier,
) -> bytes:
    wb = Workbook()
    ws_lines = wb.active
    ws_lines.title = "Declaration Lines"
    _write_sheet(ws_lines, _CSV_HEADERS, _csv_rows(context, field_map, evidence_dossier))
    ws_map = wb.create_sheet("EUCDM Field Map")
    _write_sheet(ws_map, _FIELD_MAP_HEADERS, [_field_map_row(entry) for entry in field_map])
    ws_dossier = wb.create_sheet("Evidence Dossier")
    _write_sheet(ws_dossier, _DOSSIER_HEADERS, _dossier_rows(evidence_dossier))
    if context.packet_review_export is not None:
        _write_packet_review_sheets(wb, context.packet_review_export)
    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


def _csv_rows(
    context: _ExportContext,
    field_map: tuple[DeclarationFieldMapEntry, ...],
    evidence_dossier: DeclarationEvidenceDossier,
) -> list[dict[str, str | int | None]]:
    rows: list[dict[str, str | int | None]] = []
    for index, line in enumerate(context.lines, start=1):
        line_entries = {entry.field_id.rsplit(".", 1)[-1]: entry for entry in field_map if entry.line_id == line.line_id}
        rows.append(
            {
                "Declaration ID": context.declaration_id,
                "Line ID": line.line_id,
                "Item Number": index,
                "Description": _entry_value(line_entries, "description"),
                "Commodity Code": _entry_value(line_entries, "commodity_code"),
                "Origin Country": _entry_value(line_entries, "origin_country"),
                "Invoice Value": _entry_value(line_entries, "invoice_value"),
                "Currency": _entry_value(line_entries, "currency"),
                "Customs Value": _entry_value(line_entries, "customs_value"),
                "Duty Rate": _entry_value(line_entries, "duty_rate"),
                "Duty Amount": _entry_value(line_entries, "duty_amount"),
                "Documents": _entry_value(line_entries, "documents"),
                "Readiness": _line_readiness(line_entries.values()),
                "Unresolved Assumptions": _line_assumptions(evidence_dossier, line.line_id),
            }
        )
    return rows


def _package_files(
    *,
    csv_text: str,
    excel_bytes: bytes,
    audit_json: str,
    field_map: tuple[DeclarationFieldMapEntry, ...],
    sad_shape: DeclarationReadyDataShape,
    cds_shape: DeclarationReadyDataShape,
    evidence_dossier: DeclarationEvidenceDossier,
) -> list[tuple[str, str, bytes]]:
    return [
        ("declaration.csv", "text/csv", csv_text.encode("utf-8")),
        ("declaration.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", excel_bytes),
        ("audit.json", "application/json", audit_json.encode("utf-8")),
        ("eucdm_field_map.json", "application/json", _json_bytes(field_map)),
        ("sad_ready.json", "application/json", _json_bytes(sad_shape)),
        ("cds_ready.json", "application/json", _json_bytes(cds_shape)),
        ("evidence_dossier.json", "application/json", _json_bytes(evidence_dossier)),
    ]


def _zip_bytes(
    manifest: BrokerHandoffManifest,
    files: list[tuple[str, str, bytes]],
) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", manifest.model_dump_json(indent=2).encode("utf-8"))
        for path, _content_type, content in files:
            archive.writestr(path, content)
    return output.getvalue()


def _file_metadata(
    path: str,
    content_type: str,
    content: bytes,
) -> DeclarationExportFile:
    return DeclarationExportFile(
        path=path,
        content_type=content_type,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def _json_bytes(value: BaseModel | tuple[BaseModel, ...]) -> bytes:
    if isinstance(value, BaseModel):
        payload = value.model_dump(mode="json")
    else:
        payload = [item.model_dump(mode="json") for item in value]
    return json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")


def _write_sheet(
    ws: Worksheet,
    headers: list[str],
    rows: list[dict[str, str | int | None]],
) -> None:
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = Font(bold=True)
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, header in enumerate(headers, start=1):
            ws.cell(row=row_idx, column=col_idx, value=row.get(header))
    for col_idx, header in enumerate(headers, start=1):
        width = len(header)
        for row in ws.iter_rows(min_row=2, min_col=col_idx, max_col=col_idx, max_row=ws.max_row):
            for cell in row:
                if cell.value is not None:
                    width = max(width, len(str(cell.value)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(width + 2, 60)


def _field_map_row(entry: DeclarationFieldMapEntry) -> dict[str, str | int | None]:
    return {
        "Field ID": entry.field_id,
        "Line ID": entry.line_id,
        "Label": entry.label,
        "EUCDM Element": entry.eucdm_data_element,
        "SAD Box": entry.sad_box,
        "CDS Element": entry.cds_data_element,
        "Source Path": entry.source_path,
        "Value": entry.value,
        "Status": entry.status.value,
        "Evidence Refs": "; ".join(entry.evidence_refs),
        "Notes": entry.notes,
    }


def _dossier_rows(dossier: DeclarationEvidenceDossier) -> list[dict[str, str | int | None]]:
    rows: list[dict[str, str | int | None]] = []
    for version in dossier.content_versions:
        rows.append(
            {
                "Section": "Content Version",
                "ID": version.lineage_id,
                "Line ID": None,
                "Type/Role": version.domain,
                "Value": version.version,
                "Reason/Notes": version.source,
            }
        )
    for citation in dossier.citations:
        rows.append(
            {
                "Section": "Citation",
                "ID": citation.citation_id,
                "Line ID": "; ".join(citation.supports),
                "Type/Role": citation.source_type,
                "Value": citation.citation or citation.title,
                "Reason/Notes": citation.url_or_path,
            }
        )
    for decision in dossier.reviewer_decisions:
        rows.append(
            {
                "Section": "Reviewer Decision",
                "ID": decision.decision_id,
                "Line ID": decision.target_id,
                "Type/Role": decision.actor_role,
                "Value": decision.state,
                "Reason/Notes": decision.reason or decision.notes,
            }
        )
    for assumption in dossier.unresolved_assumptions:
        rows.append(
            {
                "Section": "Unresolved Assumption",
                "ID": assumption.assumption_id,
                "Line ID": assumption.line_id,
                "Type/Role": assumption.responsible_role.value,
                "Value": assumption.field_key,
                "Reason/Notes": assumption.reason,
            }
        )
    return rows


def _write_packet_review_sheets(
    wb: Workbook,
    packet_review_export: DeclarationPacketReviewExport,
) -> None:
    ws_summary = wb.create_sheet("Packet Summary")
    _write_sheet(ws_summary, _PACKET_SUMMARY_HEADERS, _packet_summary_rows(packet_review_export))
    ws_groups = wb.create_sheet("Line Groups")
    _write_sheet(ws_groups, _LINE_GROUP_HEADERS, _line_group_rows(packet_review_export))
    ws_issues = wb.create_sheet("Validation Issues")
    _write_sheet(ws_issues, _VALIDATION_ISSUE_HEADERS, _validation_issue_rows(packet_review_export))
    ws_classification = wb.create_sheet("Classification Review")
    _write_sheet(
        ws_classification,
        _CLASSIFICATION_REVIEW_HEADERS,
        _classification_review_rows(packet_review_export),
    )
    ws_taric = wb.create_sheet("TARIC NTM Status")
    _write_sheet(ws_taric, _TARIC_NTM_STATUS_HEADERS, _taric_ntm_status_rows(packet_review_export))
    ws_review_issues = wb.create_sheet("Review Issues")
    _write_sheet(
        ws_review_issues,
        _REVIEW_ISSUE_HEADERS,
        _review_issue_rows(packet_review_export),
    )
    if packet_review_export.packet_consistency_report is not None:
        ws_comparison = wb.create_sheet("Packet Comparison")
        _write_sheet(
            ws_comparison,
            _PACKET_COMPARISON_HEADERS,
            _packet_comparison_rows(packet_review_export),
        )
        ws_checks = wb.create_sheet("Packet Checks")
        _write_sheet(
            ws_checks,
            _PACKET_CHECK_HEADERS,
            _packet_check_rows(packet_review_export),
        )
    ws_corrections = wb.create_sheet("Correction Events")
    _write_sheet(
        ws_corrections,
        _CORRECTION_EVENT_HEADERS,
        _correction_event_rows(packet_review_export),
    )


def _packet_summary_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    summary = packet_review_export.packet_summary
    audit = packet_review_export.audit_metadata
    return [
        {
            "Job ID": packet_review_export.job_id,
            "Shipment ID": packet_review_export.shipment_id,
            "Generated At": packet_review_export.generated_at.isoformat(),
            "Packet Status": _export_text(summary.status),
            "Packet Readiness Status": packet_review_export.packet_readiness_status,
            "Packet Readiness Reason": (
                packet_review_export.packet_readiness.status_reason
                if packet_review_export.packet_readiness is not None
                else None
            ),
            "Validation Status": _export_text(summary.validation_status),
            "Can Process": _bool_text(summary.can_process),
            "Issue Count": summary.issue_count,
            "Blocking Issue Count": summary.blocking_issue_count,
            "Review Issue Count": summary.review_issue_count,
            "Requires Primary Invoice Confirmation": _bool_text(
                summary.requires_primary_invoice_confirmation
            ),
            "Open Blocking Issue IDs": _join_values(
                issue.issue_id
                for issue in packet_review_export.open_review_issues
                if issue.severity == "blocking"
            ),
            "Open Review Issue IDs": _join_values(
                issue.issue_id
                for issue in packet_review_export.open_review_issues
                if issue.severity == "review_required"
            ),
            "Human Attention Warning": packet_review_export.human_attention_warning,
            "Export Warnings": _join_values(packet_review_export.export_warnings),
            "Audit Source": audit.source,
            "Audit Source ID": audit.source_id,
            "Correlation ID": audit.correlation_id,
            "Fixture ID": audit.fixture_id,
            "Audit Notes": _join_values(audit.notes),
        }
    ]


def _line_group_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    return [
        {
            "Group ID": group.group_id,
            "Grouping Code Source": _export_text(group.grouping_code_source),
            "Grouping Code": group.grouping_code,
            "Description Family": group.normalized_description_family,
            "Line IDs": _join_values(group.line_ids),
            "Line Count": group.line_count,
            "Total Value": _export_text(group.total_value),
            "Currency": group.currency,
            "Review Required": _bool_text(group.review_required),
            "Review Reasons": _join_values(group.review_reasons),
        }
        for group in packet_review_export.line_groups
    ]


def _validation_issue_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    return [
        {
            "Issue ID": issue.issue_id,
            "Section": _export_text(issue.section),
            "Severity": _export_text(issue.severity),
            "Field Key": issue.field_key,
            "Document": issue.document,
            "Page Range": _join_values(issue.page_range),
            "Message": issue.message,
            "Evidence Snippets": _join_values(issue.evidence_snippets),
            "Suggested Action": issue.suggested_action,
        }
        for issue in packet_review_export.validation_issues
    ]


def _packet_comparison_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    """Return all canonical findings, including audit-only materiality."""

    report = packet_review_export.packet_consistency_report
    if report is None:
        return []
    return [
        {
            "Issue ID": issue.issue_id,
            "Materiality": _export_text(issue.materiality),
            "Severity": _export_text(issue.severity),
            "Status": _export_text(issue.status),
            "Question Key": issue.question_key,
            "Field Keys": _join_values(issue.field_keys),
            "Affected Documents": _join_values(issue.affected_documents),
            "Affected Lines": _join_values(issue.affected_lines),
            "Supporting Issue IDs": _join_values(issue.supporting_issue_ids),
            "Explanation": issue.explanation,
            "Audit Explanations": _join_values(issue.audit_explanations),
            "Evidence Snippets": _join_values(issue.evidence_snippets),
            "Suggested Action": issue.suggested_action,
        }
        for issue in sorted(report.issues, key=lambda item: item.issue_id)
    ]


def _packet_check_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    """Return durable status/reason for each canonical comparison component."""

    report = packet_review_export.packet_consistency_report
    if report is None:
        return []
    return [
        {
            "Component": component,
            "Status": _export_text(outcome.status),
            "Reason": _export_text(outcome.reason),
            "Issue Count": outcome.issue_count,
            "Explanation": outcome.explanation,
        }
        for component, outcome in sorted(report.check_outcomes.items())
    ]


def _classification_review_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    summaries_by_group = {
        summary.group_id: summary
        for summary in packet_review_export.group_classification_summaries
    }
    overrides_by_group: dict[str, list[object]] = {}
    for override in packet_review_export.manual_taric_overrides:
        overrides_by_group.setdefault(override.group_id, []).append(override)

    group_ids = list(summaries_by_group)
    for override in packet_review_export.manual_taric_overrides:
        if override.group_id not in summaries_by_group and override.group_id not in group_ids:
            group_ids.append(override.group_id)

    rows: list[dict[str, str | int | None]] = []
    for group_id in group_ids:
        summary = summaries_by_group.get(group_id)
        overrides = overrides_by_group.get(group_id, [])
        selected_candidate = summary.selected_candidate if summary is not None else None
        rows.append(
            {
                "Group ID": group_id,
                "Member Line IDs": _join_values(summary.member_line_ids) if summary is not None else None,
                "Representative Description": (
                    summary.representative_description if summary is not None else None
                ),
                "Status": _export_text(summary.status) if summary is not None else None,
                "Review Required": (
                    _bool_text(summary.review_required) if summary is not None else None
                ),
                "Selected TARIC Code": (
                    selected_candidate.taric_code if selected_candidate is not None else None
                ),
                "Top Candidate Codes": (
                    _join_values(candidate.taric_code for candidate in summary.top_candidates)
                    if summary is not None
                    else None
                ),
                "Confidence": _export_text(summary.confidence) if summary is not None else None,
                "Missing Attributes": (
                    _join_values(summary.missing_attributes) if summary is not None else None
                ),
                "Clarification Question": (
                    summary.clarification_question if summary is not None else None
                ),
                "Review Questions": (
                    _join_values(question.question for question in summary.review_questions)
                    if summary is not None
                    else None
                ),
                "Review Reasons": (
                    _join_values(summary.review_reasons) if summary is not None else None
                ),
                "BTI References": (
                    _join_values(summary.bti_references) if summary is not None else None
                ),
                "ECJ References": (
                    _join_values(summary.ecj_references) if summary is not None else None
                ),
                "Override TARIC Code": _join_values(
                    _object_attr(override, "taric_code") for override in overrides
                ),
                "Override Reviewer": _join_values(
                    _object_attr(override, "reviewer") for override in overrides
                ),
                "Override Reason": _join_values(
                    _object_attr(override, "reason") for override in overrides
                ),
                "Override Decided At": _join_values(
                    _object_attr(override, "decided_at") for override in overrides
                ),
                "Override Affected Line IDs": _join_values(
                    _join_values(_object_attr(override, "affected_member_line_ids") or [])
                    for override in overrides
                ),
                "Original Candidate References": _join_values(
                    _manual_override_candidate_references(overrides)
                ),
                "Override Downstream TARIC/NTM Status": _join_values(
                    _object_attr(override, "downstream_taric_ntm_status")
                    for override in overrides
                ),
            }
        )
    return rows


def _taric_ntm_status_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    return [
        {
            "Group ID": status.group_id,
            "Member Line IDs": _join_values(status.member_line_ids),
            "Status": _export_text(status.status),
            "Review Required": _bool_text(status.review_required),
            "Missing Line IDs": _join_values(status.missing_line_ids),
            "Line TARIC Codes": _join_values(_line_taric_code_rows(status.line_enrichments)),
            "Measure Risks": _join_values(_measure_risk_text(risk) for risk in status.measure_risks),
            "Additional Codes": _join_values(
                _additional_code_text(code) for code in status.additional_codes
            ),
            "Preferential Opportunities": _join_values(
                _preferential_opportunity_text(opportunity)
                for opportunity in status.preferential_opportunities
            ),
            "Review Actions": _join_values(
                _taric_review_action_text(action) for action in status.review_actions
            ),
            "Blocking Action Count": status.blocking_action_count,
            "Regulatory Summaries": _join_values(status.regulatory_summaries),
            "Review Reasons": _join_values(status.review_reasons),
        }
        for status in packet_review_export.taric_ntm_statuses
    ]


def _review_issue_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    issues = [
        *packet_review_export.open_review_issues,
        *packet_review_export.review_issue_decisions,
    ]
    return [
        {
            "Issue ID": issue.issue_id,
            "Source Type": issue.source_type,
            "Severity": issue.severity,
            "Status": issue.status,
            "Section": issue.section,
            "Title": issue.title,
            "Message": issue.message,
            "Affected Documents": _join_values(issue.affected_documents),
            "Field Keys": _join_values(issue.field_keys),
            "Source References": _join_values(
                _source_reference_text(reference)
                for reference in issue.source_references
            ),
            "Evidence Snippets": _join_values(issue.evidence_snippets),
            "Suggested Action": issue.suggested_action,
            "Decision Reason": issue.decision_reason,
            "Human Attention Required": _bool_text(issue.human_attention_required),
        }
        for issue in issues
    ]


def _correction_event_rows(
    packet_review_export: DeclarationPacketReviewExport,
) -> list[dict[str, str | int | None]]:
    return [
        {
            "Correction ID": event.correction_id,
            "Packet ID": event.packet_id,
            "Document ID": event.document_id,
            "Filename": event.filename,
            "Field Key": event.field_key,
            "Correction Type": event.correction_type,
            "Issue ID": event.issue_id,
            "Old Value": _json_value_text(event.old_value),
            "New Value": _json_value_text(event.new_value),
            "Source Excerpt": event.source_excerpt,
            "User ID": event.user_id,
            "Created At": event.created_at.isoformat(),
        }
        for event in packet_review_export.human_correction_events
    ]


def _source_reference_text(reference: object) -> str:
    document = _export_text(_object_attr(reference, "document"))
    field_key = _export_text(_object_attr(reference, "field_key"))
    line_id = _export_text(_object_attr(reference, "line_id"))
    page_range = _join_values(_object_attr(reference, "page_range") or [])
    parts = [
        document,
        f"p.{page_range}" if page_range else None,
        field_key,
        f"line={line_id}" if line_id else None,
    ]
    return " ".join(part for part in parts if part)


def _json_value_text(value: object | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, default=str)


def _manual_override_candidate_references(overrides: list[object]) -> list[str]:
    references: list[str] = []
    for override in overrides:
        for reference in _object_attr(override, "original_candidate_references") or []:
            line_id = _object_attr(reference, "line_id")
            taric_code = _object_attr(reference, "taric_code")
            rank = _object_attr(reference, "candidate_rank")
            selected = _object_attr(reference, "selected")
            parts = [
                _export_text(line_id),
                _export_text(taric_code),
                f"rank {rank}" if rank is not None else None,
                "selected" if selected else None,
            ]
            references.append(" ".join(part for part in parts if part))
    return references


def _line_taric_code_rows(enrichments: list[object]) -> list[str]:
    rows: list[str] = []
    for enrichment in enrichments:
        line_id = _object_attr(enrichment, "line_id")
        taric_code = _object_attr(enrichment, "taric_code")
        if line_id and taric_code:
            rows.append(f"{line_id}: {taric_code}")
    return rows


def _measure_risk_text(risk: object) -> str | None:
    label = _export_text(_object_attr(risk, "label"))
    category = _export_text(_object_attr(risk, "risk_category"))
    severity = _export_text(_object_attr(risk, "severity"))
    if not label:
        return None
    if category and severity:
        return f"{category}: {label} ({severity})"
    if category:
        return f"{category}: {label}"
    if severity:
        return f"{label} ({severity})"
    return label


def _additional_code_text(additional_code: object) -> str | None:
    code = _export_text(_object_attr(additional_code, "code"))
    if not code:
        return None
    code_type = _export_text(_object_attr(additional_code, "type"))
    description = _export_text(_object_attr(additional_code, "description"))
    details = _join_values(value for value in (code_type, description) if value)
    return f"{code}: {details}" if details else code


def _preferential_opportunity_text(opportunity: object) -> str | None:
    label = _export_text(_object_attr(opportunity, "label"))
    reason = _export_text(_object_attr(opportunity, "reason"))
    source = _export_text(_object_attr(opportunity, "source"))
    if not label:
        return None
    suffix = _join_values(value for value in (source, reason) if value)
    return f"{label}: {suffix}" if suffix else label


def _taric_review_action_text(action: object) -> str | None:
    label = _export_text(_object_attr(action, "label"))
    field_key = _export_text(_object_attr(action, "field_key"))
    reason = _export_text(_object_attr(action, "reason"))
    if not label:
        return None
    field_text = f" [{field_key}]" if field_key else ""
    reason_text = f": {reason}" if reason else ""
    return f"{label}{field_text}{reason_text}"


def _entry_value(entries: dict[str, DeclarationFieldMapEntry], key: str) -> str | None:
    entry = entries.get(key)
    return entry.value if entry is not None else None


def _line_readiness(entries: object) -> str:
    statuses = [entry.status for entry in entries if isinstance(entry, DeclarationFieldMapEntry)]
    if any(status is DeclarationFieldStatus.BLOCKED for status in statuses):
        return DeclarationFieldStatus.BLOCKED.value
    if any(status is DeclarationFieldStatus.MISSING for status in statuses):
        return DeclarationFieldStatus.MISSING.value
    return DeclarationFieldStatus.READY.value


def _line_assumptions(dossier: DeclarationEvidenceDossier, line_id: str) -> str:
    return "; ".join(
        assumption.reason
        for assumption in dossier.unresolved_assumptions
        if assumption.line_id == line_id and assumption.reason
    )


def _commodity_code(
    line: NormalizedDeclarationLine,
    classification: DeclarationClassificationWorkbench | None,
    taric: DeclarationTaricEnrichment | None,
) -> str | None:
    if classification is not None and classification.decision.selected_taric_code:
        return classification.decision.selected_taric_code
    if taric is not None:
        return taric.taric_code
    return classification_eligible_line_hs_code(line)


def _line_documents(
    line: NormalizedDeclarationLine,
    origin: DeclarationOriginPreferenceResult | None,
    taric: DeclarationTaricEnrichment | None,
) -> str:
    values = [ref.source_document for ref in line.document_references if ref.source_document]
    if origin is not None:
        values.extend(origin.accepted_proofs)
        if origin.proof_type:
            values.append(origin.proof_type)
    if taric is not None:
        values.extend(action.label for action in taric.review_actions if action.citation)
    return "; ".join(_dedupe(values))


def _line_evidence_refs(line: NormalizedDeclarationLine) -> tuple[str, ...]:
    refs = []
    for ref in line.document_references:
        parts = [ref.source_document, ref.field_path]
        if ref.page_number is not None:
            parts.append(f"p.{ref.page_number}")
        if ref.row_number is not None:
            parts.append(f"row {ref.row_number}")
        refs.append(" ".join(part for part in parts if part))
    return tuple(_dedupe(refs))


def _classification_refs(
    classification: DeclarationClassificationWorkbench | None,
    taric: DeclarationTaricEnrichment | None,
) -> tuple[str, ...]:
    refs = []
    if classification is not None:
        refs.extend(classification.legal_notes)
        refs.extend(classification.bti_references)
        refs.extend(classification.ecj_references)
        if classification.decision.selected_taric_code:
            refs.append(classification.decision.selected_taric_code)
    if taric is not None:
        refs.extend(_taric_refs(taric))
    return tuple(_dedupe(refs))


def _origin_refs(origin: DeclarationOriginPreferenceResult | None) -> tuple[str, ...]:
    if origin is None:
        return ()
    refs = [citation.citation for citation in origin.treaty_citations if citation.citation]
    refs.extend(origin.missing_evidence)
    refs.extend(origin.accepted_proofs)
    pack = getattr(origin, "origin_evidence_pack", None)
    if pack is not None:
        refs.extend(pack.missing_evidence)
        refs.extend(hint.code for hint in pack.document_hints if hint.code)
        refs.extend(hint.label for hint in pack.document_hints)
    override = origin.applied_override
    if override is not None:
        refs.append(f"override:{override.override_id}")
        refs.extend(override.evidence_references)
    return tuple(_dedupe(refs))


def _taric_refs(taric: DeclarationTaricEnrichment | None) -> tuple[str, ...]:
    if taric is None:
        return ()
    refs = [risk.regulation_oj_ref or risk.source_url or risk.label for risk in taric.measure_risks]
    refs.extend(action.citation for action in taric.review_actions if action.citation)
    return tuple(_dedupe(ref for ref in refs if ref))


def _valuation_refs(valuation: object | None) -> tuple[str, ...]:
    if valuation is None:
        return ()
    refs = list(getattr(valuation, "source_references", []) or [])
    result = getattr(valuation, "valuation_result", None)
    decision_id = _object_attr(result, "decision_id")
    if decision_id:
        refs.append(str(decision_id))
    override = _object_attr(result, "applied_override")
    override_id = _object_attr(override, "override_id")
    if override_id:
        refs.append(f"override:{override_id}")
        refs.extend(getattr(override, "evidence_references", []) or [])
    for reviewer_override in getattr(valuation, "reviewer_overrides", []) or []:
        reviewer_override_id = _object_attr(reviewer_override, "override_id")
        if reviewer_override_id:
            refs.append(f"valuation_override:{reviewer_override_id}")
    return tuple(_dedupe(str(ref) for ref in refs if ref))


def _valuation_customs_value_for_export(
    line: NormalizedDeclarationLine | None,
    valuation: object | None,
) -> str | None:
    """Return the customs value only when valuation is final for export."""

    customs_value = _valuation_attr(valuation, "valuation_result", "customs_value")
    if customs_value is None:
        return None
    if _valuation_customs_value_blocked(line, valuation):
        return None
    return _stringify(customs_value)


def _valuation_customs_value_blocked(
    line: NormalizedDeclarationLine | None,
    valuation: object | None,
) -> bool:
    """Return whether the valuation customs value must be withheld."""

    if valuation is None:
        return False
    if _valuation_has_incomplete_state(valuation):
        return True
    customs_value = _decimal_or_none(_valuation_attr(valuation, "valuation_result", "customs_value"))
    if customs_value != Decimal("0"):
        return False
    invoice_value = _decimal_or_none(line.value) if line is not None else None
    return invoice_value is not None and invoice_value > 0 and not bool(_valuation_refs(valuation))


def _valuation_has_incomplete_state(valuation: object) -> bool:
    """Return whether valuation approval is incomplete or review-blocked."""

    result = _object_attr(valuation, "valuation_result")
    finality = str(_object_attr(result, "finality") or "").strip().lower()
    if finality in _INCOMPLETE_VALUATION_FINALITY:
        return True
    method = str(_object_attr(result, "valuation_method") or "").strip().lower()
    fallback_reason = str(_object_attr(result, "fallback_reason") or "").strip().lower()
    if any(marker in method for marker in _INCOMPLETE_VALUATION_MARKERS):
        return True
    if any(marker in fallback_reason for marker in _INCOMPLETE_VALUATION_MARKERS):
        return True
    if bool(_object_attr(result, "review_required")):
        return True
    if _sequence_values(_object_attr(result, "missing_information")):
        return True
    if _sequence_values(_object_attr(result, "calculation_blockers")):
        return True
    cascade_review = _object_attr(valuation, "cascade_review")
    if cascade_review is not None:
        if _sequence_values(_object_attr(cascade_review, "blocking_reasons")):
            return True
        if bool(_object_attr(cascade_review, "review_required")):
            return True
    for action in getattr(valuation, "review_actions", []) or []:
        severity = str(_object_attr(action, "severity") or "").strip().lower()
        if bool(_object_attr(action, "blocking")) or severity == "blocked":
            return True
    can_approve = _object_attr(valuation, "can_approve")
    return can_approve is False


def _valuation_blocking_reasons(valuation: object) -> list[str]:
    """Return reviewer-facing valuation blockers."""

    result = _object_attr(valuation, "valuation_result")
    reasons: list[str] = []
    reasons.extend(_sequence_values(_object_attr(result, "missing_information")))
    reasons.extend(_sequence_values(_object_attr(result, "calculation_blockers")))
    fallback_reason = _object_attr(result, "fallback_reason")
    if fallback_reason:
        reasons.append(str(fallback_reason))
    cascade_review = _object_attr(valuation, "cascade_review")
    if cascade_review is not None:
        reasons.extend(_sequence_values(_object_attr(cascade_review, "blocking_reasons")))
    for action in getattr(valuation, "review_actions", []) or []:
        if bool(_object_attr(action, "blocking")):
            field_path = _object_attr(action, "field_path")
            reason = _object_attr(action, "reason")
            if field_path:
                reasons.append(str(field_path))
            if reason:
                reasons.append(str(reason))
    if not reasons:
        reasons.append("Valuation requires reviewer action before filing.")
    return _dedupe(reasons)


def _valuation_status(valuation: object) -> str:
    """Return normalized valuation status for unresolved assumptions."""

    result = _object_attr(valuation, "valuation_result")
    finality = str(_object_attr(result, "finality") or "").strip()
    if finality == "requires_input":
        return "requires_more_information"
    if finality:
        return finality
    return "requires_more_information"


def _valuation_attr(valuation: object | None, parent_name: str, child_name: str) -> object | None:
    if valuation is None:
        return None
    parent = getattr(valuation, parent_name, None)
    if parent is None:
        return None
    return getattr(parent, child_name, None)


def _export_currency(value: str | None) -> str | None:
    """Return a broker-exportable monetary currency code."""

    return normalize_monetary_currency(value)


def _object_attr(value: object | None, attr_name: str) -> object | None:
    if value is None:
        return None
    return getattr(value, attr_name, None)


def _sequence_values(value: object | None) -> list[str]:
    """Return non-empty string values from a sequence-like attribute."""

    if value is None or isinstance(value, str):
        return [value] if isinstance(value, str) and value.strip() else []
    if isinstance(value, Iterable):
        return _dedupe(str(item) for item in value)
    text = str(value).strip()
    return [text] if text else []


def _decimal_or_none(value: object | None) -> Decimal | None:
    """Parse a Decimal from export values that may include a currency suffix."""

    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    text = str(value).strip()
    if not text:
        return None
    number = text.split()[0].replace(" ", "").replace(",", ".")
    try:
        return Decimal(number)
    except (InvalidOperation, ValueError):
        return None


def _audit_pack_ids(audit_packs: list[AuditEvidencePack]) -> tuple[str, ...]:
    return tuple(pack.pack_id for pack in audit_packs)


def _stringify(value: object | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _export_text(value: object | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return _bool_text(value)
    enum_value = getattr(value, "value", None)
    if enum_value is not None:
        return str(enum_value)
    return _stringify(value)


def _bool_text(value: bool) -> str:
    return str(value).lower()


def _join_values(values: Iterable[object]) -> str:
    rendered = [_export_text(value) for value in values]
    return "; ".join(value for value in rendered if value)


def _dedupe(values: Iterable[object]) -> list[str]:
    results: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        results.append(text)
    return results


_CSV_HEADERS = [
    "Declaration ID",
    "Line ID",
    "Item Number",
    "Description",
    "Commodity Code",
    "Origin Country",
    "Invoice Value",
    "Currency",
    "Customs Value",
    "Duty Rate",
    "Duty Amount",
    "Documents",
    "Readiness",
    "Unresolved Assumptions",
]

_FIELD_MAP_HEADERS = [
    "Field ID",
    "Line ID",
    "Label",
    "EUCDM Element",
    "SAD Box",
    "CDS Element",
    "Source Path",
    "Value",
    "Status",
    "Evidence Refs",
    "Notes",
]

_DOSSIER_HEADERS = [
    "Section",
    "ID",
    "Line ID",
    "Type/Role",
    "Value",
    "Reason/Notes",
]

_PACKET_SUMMARY_HEADERS = [
    "Job ID",
    "Shipment ID",
    "Generated At",
    "Packet Status",
    "Packet Readiness Status",
    "Packet Readiness Reason",
    "Validation Status",
    "Can Process",
    "Issue Count",
    "Blocking Issue Count",
    "Review Issue Count",
    "Requires Primary Invoice Confirmation",
    "Open Blocking Issue IDs",
    "Open Review Issue IDs",
    "Human Attention Warning",
    "Export Warnings",
    "Audit Source",
    "Audit Source ID",
    "Correlation ID",
    "Fixture ID",
    "Audit Notes",
]

_LINE_GROUP_HEADERS = [
    "Group ID",
    "Grouping Code Source",
    "Grouping Code",
    "Description Family",
    "Line IDs",
    "Line Count",
    "Total Value",
    "Currency",
    "Review Required",
    "Review Reasons",
]

_REVIEW_ISSUE_HEADERS = [
    "Issue ID",
    "Source Type",
    "Severity",
    "Status",
    "Section",
    "Title",
    "Message",
    "Affected Documents",
    "Field Keys",
    "Source References",
    "Evidence Snippets",
    "Suggested Action",
    "Decision Reason",
    "Human Attention Required",
]

_CORRECTION_EVENT_HEADERS = [
    "Correction ID",
    "Packet ID",
    "Document ID",
    "Filename",
    "Field Key",
    "Correction Type",
    "Issue ID",
    "Old Value",
    "New Value",
    "Source Excerpt",
    "User ID",
    "Created At",
]

_VALIDATION_ISSUE_HEADERS = [
    "Issue ID",
    "Section",
    "Severity",
    "Field Key",
    "Document",
    "Page Range",
    "Message",
    "Evidence Snippets",
    "Suggested Action",
]

_PACKET_COMPARISON_HEADERS = [
    "Issue ID",
    "Materiality",
    "Severity",
    "Status",
    "Question Key",
    "Field Keys",
    "Affected Documents",
    "Affected Lines",
    "Supporting Issue IDs",
    "Explanation",
    "Audit Explanations",
    "Evidence Snippets",
    "Suggested Action",
]

_PACKET_CHECK_HEADERS = [
    "Component",
    "Status",
    "Reason",
    "Issue Count",
    "Explanation",
]

_CLASSIFICATION_REVIEW_HEADERS = [
    "Group ID",
    "Member Line IDs",
    "Representative Description",
    "Status",
    "Review Required",
    "Selected TARIC Code",
    "Top Candidate Codes",
    "Confidence",
    "Missing Attributes",
    "Clarification Question",
    "Review Questions",
    "Review Reasons",
    "BTI References",
    "ECJ References",
    "Override TARIC Code",
    "Override Reviewer",
    "Override Reason",
    "Override Decided At",
    "Override Affected Line IDs",
    "Original Candidate References",
    "Override Downstream TARIC/NTM Status",
]

_TARIC_NTM_STATUS_HEADERS = [
    "Group ID",
    "Member Line IDs",
    "Status",
    "Review Required",
    "Missing Line IDs",
    "Line TARIC Codes",
    "Measure Risks",
    "Additional Codes",
    "Preferential Opportunities",
    "Review Actions",
    "Blocking Action Count",
    "Regulatory Summaries",
    "Review Reasons",
]
