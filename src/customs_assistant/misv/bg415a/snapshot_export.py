"""Immutable declaration snapshots, evidence lineage, and BG415A export audit."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal, Self
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict, Field, model_validator

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine  # noqa: TC001
from customs_assistant.batch.document_intelligence.review_commands import PacketReviewCommandLog  # noqa: TC001
from customs_assistant.batch.document_intelligence.snapshots import PacketSnapshotLedger  # noqa: TC001
from customs_assistant.batch.domain_dossiers import SnapshotBoundDomainDossiers  # noqa: TC001
from customs_assistant.misv.bg415a.business_rules import (
    Bg415AConformanceReport,
    build_bg415a_conformance_report,
    evaluate_bg415a_business_rules,
)
from customs_assistant.misv.bg415a.export_service import _build_bg415a_draft_export
from customs_assistant.misv.bg415a.export_state import Bg415ASetupAuditCommand  # noqa: TC001
from customs_assistant.misv.bg415a.mapper import Bg415AMappingContext  # noqa: TC001
from customs_assistant.misv.bg415a.xsd_validator import (
    bundled_bg415a_xsd_dir,
    compile_bg415a_schema,
    validate_bg415a_xml,
)
from customs_assistant.misv.release_manifest import (
    MisvReleaseActivationStore,
    MisvReleaseManifest,
    load_misv_release_manifest,
    misv_release_manifest_sha256,
    verify_misv_release_manifest,
)

MAPPING_VERSION = "BG415A.approved_snapshot_mapping.v2"

_MAPPER_SYSTEM_PATHS = frozenset(
    {
        "BG415A/MessageType",
        "BG415A/preparationDateAndTime",
    }
)

# Exact mapper contract for values entered or accepted on the BG415A setup
# surface.  This deliberately uses complete XML paths: suffix/fuzzy matching
# could attribute one review action to a different declaration leaf.
BG415A_SETUP_SOURCE_REGISTRY: dict[str, str] = {
    "BG415A/IntConRef": "message_id",
    "BG415A/MessageId": "message_id",
    "BG415A/Sender": "sender",
    "BG415A/SenderCode": "sender_code",
    "BG415A/Recipient": "recipient",
    "BG415A/RecipientCode": "recipient_code",
    "BG415A/TestIndicator": "test_indicator",
    "BG415A/DECHEA/DeclarationCode": "declaration_code",
    "BG415A/DECHEA/Lrn": "lrn",
    "BG415A/DECHEA/DeclarationType": "declaration_type",
    "BG415A/DECHEA/AddDeclarationType": "additional_declaration_type",
    "BG415A/DECHEA/InvoiceCurrency": "invoice_currency",
    "BG415A/DECLARANT/TIN": "declarant_tin",
    "BG415A/EXPORTER/TIN": "exporter_tin",
    "BG415A/GOODSSHIPMENT/CONSIGNMENT/TransportDocument/type": "transport_mode",
    "BG415A/GOODSSHIPMENT/CONSIGNMENT/TransportDocument/referenceNumber": "transport_reference",
    "BG415A/GOODSSHIPMENT/IMPORTER/TIN": "importer_tin",
    "BG415A/GOODSSHIPMENT/DeliveryTerms/incotermCode": "delivery_incoterm",
    "BG415A/GOODSSHIPMENT/DeliveryTerms/country": "delivery_country",
    "BG415A/GOODSSHIPMENT/DeliveryTerms/location": "delivery_place",
    "BG415A/LODGINGOFFICE/CustOfficeCode": "lodging_office_code",
}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _FrozenDict(dict[str, object]):
    """JSON-compatible mapping that cannot change after validation."""

    def _immutable(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("declaration snapshot mappings are immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = _immutable

    def __deepcopy__(self, _memo: dict[int, object]) -> _FrozenDict:
        return self


class EvidenceIdentity(_Model):
    """Authoritative evidence identifiers available to declaration lineage."""

    observation_ids: tuple[str, ...] = ()
    reviewer_command_ids: tuple[str, ...] = ()
    domain_result_ids: tuple[str, ...] = ()
    system_evidence_ids: tuple[str, ...] = ()
    derived_line_evidence_ids: tuple[str, ...] = ()


class SystemEvidence(_Model):
    """Canonical reviewed packet fact, bound to one packet snapshot."""

    evidence_id: str
    field_key: str
    value_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_snapshot_id: str
    packet_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DerivedLineEvidence(_Model):
    """Canonical normalized declaration line derived from the approved packet."""

    evidence_id: str
    line_id: str
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_snapshot_id: str
    packet_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CommandEvidence(_Model):
    command_id: str
    target_id: str
    observation_ids: tuple[str, ...] = ()
    actor_id: str
    value_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class LinkEvidence(_Model):
    link_id: str
    source_entity_id: str
    target_entity_id: str
    observation_ids: tuple[str, ...] = ()
    reviewer_command_id: str


class DomainResultEvidence(_Model):
    domain: Literal["classification", "origin", "valuation", "duty"]
    result_id: str
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_snapshot_id: str
    input_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    accepted_by: str
    acceptance_command_id: str


class DutyResultBinding(_Model):
    """Canonical accepted duty artifact supplied by its authoritative adapter."""

    result_id: str
    payload: dict[str, object]
    input_snapshot_id: str
    input_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    accepted_by: str
    acceptance_command_id: str


class EvidenceIndex(_Model):
    """Evidence allow-list derived from reviewed state, never caller supplied."""

    packet_snapshot_id: str
    packet_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    command_log_position: int = Field(ge=0)
    identities: EvidenceIdentity
    commands: tuple[CommandEvidence, ...] = ()
    links: tuple[LinkEvidence, ...] = ()
    domain_results: tuple[DomainResultEvidence, ...] = ()
    system_evidence: tuple[SystemEvidence, ...] = ()
    derived_lines: tuple[DerivedLineEvidence, ...] = ()

    @classmethod
    def from_review_state(
        cls,
        *,
        ledger: PacketSnapshotLedger,
        command_log: PacketReviewCommandLog,
        dossiers: SnapshotBoundDomainDossiers,
        duty_result_binding: DutyResultBinding,
        setup_commands: tuple[Bg415ASetupAuditCommand, ...] = (),
        normalized_lines: tuple[NormalizedDeclarationLine, ...] = (),
    ) -> Self:
        """Index only current reviewed links, commands, and bound dossiers."""
        snapshot = ledger.current_snapshot
        if ledger.active_approval is None:
            raise ValueError("packet snapshot is not currently approved")
        if command_log.revision != snapshot.command_log_position:
            raise ValueError("review command log is not at the approved snapshot position")
        dossier_values = (dossiers.classification, dossiers.origin, dossiers.valuation)
        if any(
            item.snapshot_id != snapshot.snapshot_id
            or item.snapshot_sha256 != snapshot.content_sha256
            or item.packet_id != ledger.packet_id
            for item in dossier_values
        ):
            raise ValueError("domain dossier is stale or belongs to another packet")
        observations = {observation_id for link in snapshot.reviewed_links for observation_id in link.observation_ids}
        observations.update(
            observation_id
            for dossier in dossier_values
            for link in dossier.approved_links
            for observation_id in link.observation_ids
        )
        effective_setup_commands = {
            item.field_key: item
            for item in setup_commands
        }
        command_evidence = tuple(
            CommandEvidence(
                command_id=item.command_id,
                target_id=item.target_id,
                observation_ids=item.observation_ids,
                actor_id=item.actor_id,
            )
            for item in command_log.commands
        ) + tuple(
            CommandEvidence(
                command_id=item.command_id,
                target_id=f"bg415a.setup.{item.field_key}",
                actor_id=item.actor_id,
                value_sha256=item.value_sha256,
            )
            for item in sorted(effective_setup_commands.values(), key=lambda item: item.field_key)
        )
        command_ids = {item.command_id for item in command_evidence}
        link_evidence = tuple(
            LinkEvidence(
                link_id=link.link_id,
                source_entity_id=link.source_entity_id,
                target_entity_id=link.target_entity_id,
                observation_ids=link.observation_ids,
                reviewer_command_id=link.reviewer_command_id,
            )
            for link in snapshot.reviewed_links
        )
        if any(item.reviewer_command_id not in command_ids for item in link_evidence):
            raise ValueError("approved link is not backed by a current reviewer command")
        domain_results: list[DomainResultEvidence] = []
        for domain, dossier in zip(("classification", "origin", "valuation"), dossier_values, strict=True):
            approval_command = next(
                (
                    item
                    for item in reversed(command_log.commands)
                    if item.command_type.value == "approve_domain" and item.target_id == domain
                ),
                None,
            )
            if approval_command is None:
                raise ValueError(f"{domain} result lacks an acceptance command")
            digest = _model_hash(dossier)
            domain_results.append(
                DomainResultEvidence(
                    domain=domain,
                    result_id=f"{domain}:{digest}",
                    payload_sha256=digest,
                    input_snapshot_id=snapshot.snapshot_id,
                    input_snapshot_sha256=snapshot.content_sha256,
                    accepted_by=approval_command.actor_id,
                    acceptance_command_id=approval_command.command_id,
                )
            )
        if (
            duty_result_binding.input_snapshot_id != snapshot.snapshot_id
            or duty_result_binding.input_snapshot_sha256 != snapshot.content_sha256
            or duty_result_binding.acceptance_command_id not in command_ids
        ):
            raise ValueError("duty result is missing, stale, or not accepted")
        duty_digest = hashlib.sha256(_canonical_json(duty_result_binding.payload).encode()).hexdigest()
        duty_command = next(
            (item for item in command_log.commands if item.command_id == duty_result_binding.acceptance_command_id),
            None,
        )
        expected_duty_result_id = f"duty:{duty_digest}"
        if (
            duty_command is None
            or duty_command.command_type.value != "approve_domain"
            or duty_command.target_id != "duty"
            or duty_command.actor_id != duty_result_binding.accepted_by
            or duty_result_binding.result_id != expected_duty_result_id
        ):
            raise ValueError("duty result acceptance is not attributable to the canonical duty artifact")
        domain_results.append(
            DomainResultEvidence(
                domain="duty",
                result_id=duty_result_binding.result_id,
                payload_sha256=duty_digest,
                input_snapshot_id=snapshot.snapshot_id,
                input_snapshot_sha256=snapshot.content_sha256,
                accepted_by=duty_result_binding.accepted_by,
                acceptance_command_id=duty_result_binding.acceptance_command_id,
            )
        )
        commands = tuple(item.command_id for item in command_evidence)
        results = tuple(item.result_id for item in domain_results)
        system_evidence = tuple(
            SystemEvidence(
                evidence_id=f"packet-fact:{key}:{_value_hash(value)}",
                field_key=key,
                value_sha256=_value_hash(value),
                packet_snapshot_id=snapshot.snapshot_id,
                packet_snapshot_sha256=snapshot.content_sha256,
            )
            for key, value in sorted(snapshot.reviewed_values.items())
        )
        derived_lines = tuple(
            DerivedLineEvidence(
                evidence_id=f"derived-line:{line.line_id}:{_model_hash(line)}",
                line_id=line.line_id,
                payload_sha256=_model_hash(line),
                packet_snapshot_id=snapshot.snapshot_id,
                packet_snapshot_sha256=snapshot.content_sha256,
            )
            for line in normalized_lines
        )
        return cls(
            packet_snapshot_id=snapshot.snapshot_id,
            packet_snapshot_sha256=snapshot.content_sha256,
            command_log_position=command_log.revision,
            identities=EvidenceIdentity(
                observation_ids=tuple(sorted(observations)),
                reviewer_command_ids=commands,
                domain_result_ids=results,
                system_evidence_ids=tuple(item.evidence_id for item in system_evidence),
                derived_line_evidence_ids=tuple(item.evidence_id for item in derived_lines),
            ),
            commands=command_evidence,
            links=link_evidence,
            domain_results=tuple(domain_results),
            system_evidence=system_evidence,
            derived_lines=derived_lines,
        )


class DeclarationFieldLineage(_Model):
    """Trace an indexed XML leaf to reviewed evidence."""

    xml_path: str
    declaration_field: str
    line_id: str | None = None
    observation_ids: tuple[str, ...] = ()
    reviewer_command_ids: tuple[str, ...] = ()
    domain_result_ids: tuple[str, ...] = ()
    system_evidence_ids: tuple[str, ...] = ()
    derived_line_evidence_ids: tuple[str, ...] = ()
    value_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def require_source(self) -> Self:
        if not (
            self.observation_ids
            or self.reviewer_command_ids
            or self.domain_result_ids
            or self.system_evidence_ids
            or self.derived_line_evidence_ids
        ):
            raise ValueError("lineage requires an authoritative evidence identity")
        if self.declaration_field == self.xml_path:
            raise ValueError("lineage declaration field cannot be a blanket XML-path claim")
        if "/GOODITEM" in self.xml_path and self.line_id is None:
            raise ValueError("goods-item lineage requires a line_id")
        return self


class Bg415AFieldSource(_Model):
    """Exact authoritative sources for one emitted BG415A leaf."""

    xml_path: str
    declaration_field: str
    line_id: str | None = None
    observation_ids: tuple[str, ...] = ()
    reviewer_command_ids: tuple[str, ...] = ()
    domain_result_ids: tuple[str, ...] = ()
    reviewed_link_ids: tuple[str, ...] = ()
    system_evidence_ids: tuple[str, ...] = ()
    derived_line_evidence_ids: tuple[str, ...] = ()


class Bg415AFieldSourceMap(_Model):
    """Explicit one-to-one source map produced by the declaration mapper."""

    fields: tuple[Bg415AFieldSource, ...]

    @model_validator(mode="after")
    def unique_paths(self) -> Self:
        paths = [item.xml_path for item in self.fields]
        if len(paths) != len(set(paths)):
            raise ValueError("field source map contains duplicate XML paths")
        return self


class SnapshotReadinessBinding(_Model):
    """One readiness decision bound to the exact reviewed packet revision."""

    dimension: str
    status: str
    check_version: str
    input_snapshot_id: str
    input_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DraftDeclarationSnapshot(_Model):
    """Content-addressed declaration input; approval is deliberately separate."""

    schema_version: str = "draft_declaration_snapshot.v3"
    snapshot_id: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_id: str
    owner_id: str
    tenant_id: str
    packet_snapshot_id: str
    packet_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    normalized_lines: tuple[NormalizedDeclarationLine, ...]
    metadata_profile_data: dict[str, object]
    mapping_context: Bg415AMappingContext
    domain_readiness: tuple[SnapshotReadinessBinding, ...]
    product_mode: Literal["review_draft", "declaration_ready"] = "review_draft"
    required_domains: tuple[str, ...]
    evidence_index: EvidenceIndex
    lineage: tuple[DeclarationFieldLineage, ...]
    code_list_versions: dict[str, str]
    rule_versions: dict[str, str]
    declarable: bool = True
    superseded: bool = False

    @classmethod
    def build(cls, **values: object) -> Self:
        values["content_sha256"] = "0" * 64
        provisional = cls.model_validate(values)
        return cls.model_validate(provisional.model_copy(update={"content_sha256": _snapshot_hash(provisional)}))

    @model_validator(mode="after")
    def validate_hash_and_binding(self) -> Self:
        if self.content_sha256 != "0" * 64 and self.content_sha256 != _snapshot_hash(self):
            raise ValueError("declaration snapshot hash does not match content")
        if (
            self.evidence_index.packet_snapshot_id != self.packet_snapshot_id
            or self.evidence_index.packet_snapshot_sha256 != self.packet_snapshot_sha256
        ):
            raise ValueError("evidence index is not bound to the packet snapshot")
        object.__setattr__(self, "metadata_profile_data", _deep_freeze(self.metadata_profile_data))
        object.__setattr__(self, "code_list_versions", _deep_freeze(self.code_list_versions))
        object.__setattr__(self, "rule_versions", _deep_freeze(self.rule_versions))
        return self

    def gate_errors(self) -> tuple[str, ...]:
        errors: list[str] = []
        if self.superseded:
            errors.append("Declaration snapshot is superseded.")
        if not self.declarable or not self.normalized_lines:
            errors.append("Declaration snapshot is non-declarable or empty.")

        def normalized(value: object) -> str:
            text = str(getattr(value, "value", value))
            return text.rsplit(".", 1)[-1].lower()

        states = {normalized(item.dimension): item for item in self.domain_readiness}
        for domain in self.required_domains:
            state = states.get(normalized(domain))
            status = getattr(state.status, "value", state.status) if state is not None else None
            if isinstance(status, str) and "." in status:
                status = status.rsplit(".", 1)[-1].lower()
            allowed_status = status == "ready" or (
                self.product_mode == "review_draft"
                and normalized(domain) == "bg415a_mapping"
                and status == "needs_review"
            )
            if (
                state is None
                or not allowed_status
                or state.input_snapshot_id != self.packet_snapshot_id
                or state.input_snapshot_sha256 != self.packet_snapshot_sha256
            ):
                errors.append(
                    f"Required domain is stale or incomplete: {domain} "
                    f"(status={status}, input={getattr(state, 'input_snapshot_id', None)}/"
                    f"{getattr(state, 'input_snapshot_sha256', None)}, expected="
                    f"{self.packet_snapshot_id}/{self.packet_snapshot_sha256}, keys={tuple(states)})."
                )
        errors.extend(_lineage_errors(self.lineage, self.evidence_index))
        return tuple(errors)


class DeclarationSnapshotApproval(_Model):
    """Reviewer approval of one exact declaration snapshot hash."""

    approval_id: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    packet_snapshot_id: str
    packet_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    owner_id: str
    tenant_id: str
    actor_id: str
    approved_at: datetime
    reason: str = Field(min_length=1)
    superseded: bool = False


class DeclarationSnapshotAcknowledgement(_Model):
    """One actor-scoped acknowledgement for an exact approved declaration snapshot."""

    acknowledgement_id: str
    snapshot_id: str
    snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approval_id: str
    owner_id: str
    tenant_id: str
    actor_id: str
    created_at: datetime


class SnapshotExportStatus(StrEnum):
    BLOCKED = "blocked"
    NEEDS_REVIEW = "needs_review"
    READY = "ready"


class Bg415AExportAttempt(_Model):
    schema_version: Literal["BG415A.export_attempt.v1", "BG415A.export_attempt.v2"] = (
        "BG415A.export_attempt.v1"
    )
    audit_id: str
    snapshot_id: str
    snapshot_sha256: str
    owner_id: str
    tenant_id: str
    actor_id: str
    acknowledgement_id: str | None
    declaration_approval_id: str | None
    packet_snapshot_id: str
    packet_snapshot_sha256: str
    attempted_at: datetime
    status: SnapshotExportStatus
    xml_sha256: str | None = None
    xsd_version: str
    xsd_checksum: str
    mapping_version: str = MAPPING_VERSION
    readiness_json: str
    code_list_versions_json: str
    rule_versions_json: str
    evidence_index_sha256: str
    lineage_manifest_sha256: str
    misv_release_id: str
    release_manifest_sha256: str
    conformance_report_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    conformance_report_json: str | None = None
    release_activation_event_id: str | None = None
    release_mode: Literal[
        "active_verified",
        "owner_attested_official_draft",
        "local_unverified_fallback",
    ]
    can_submit: Literal[False] = False
    draft_notice: str = "Unsigned local review draft—not submitted/not accepted."

    @model_validator(mode="after")
    def validate_conformance_binding(self) -> Self:
        if (
            self.schema_version == "BG415A.export_attempt.v2"
            and self.release_mode == "local_unverified_fallback"
        ):
            raise ValueError("v2 export attempts cannot use the legacy fallback release mode")
        if self.conformance_report_json is None:
            if self.conformance_report_sha256 is not None or self.status is not SnapshotExportStatus.BLOCKED:
                raise ValueError("only blocked attempts may omit conformance evidence")
            return self
        report = Bg415AConformanceReport.model_validate_json(self.conformance_report_json)
        digest = hashlib.sha256(self.conformance_report_json.encode()).hexdigest()
        if (
            self.conformance_report_sha256 != digest
            or report.declaration_snapshot_sha256 != self.snapshot_sha256
            or report.xml_sha256 != self.xml_sha256
            or report.misv_release_id != self.misv_release_id
            or report.release_manifest_sha256 != self.release_manifest_sha256
        ):
            raise ValueError("conformance report is not bound to the export attempt")
        expected_status = SnapshotExportStatus.NEEDS_REVIEW if report.approval_blocked else SnapshotExportStatus.READY
        if self.status is not expected_status:
            raise ValueError("export status does not match conformance gate")
        return self


class SnapshotExportResult(_Model):
    status: SnapshotExportStatus
    xml_bytes: bytes | None = None
    xml_sha256: str | None = None
    errors: tuple[str, ...] = ()
    conformance_report: Bg415AConformanceReport | None = None
    attempt: Bg415AExportAttempt


class Bg415ASnapshotExportStore:
    """Durable, scoped declaration snapshots, approvals, acknowledgements and attempts."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS declaration_snapshots(snapshot_id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,tenant_id TEXT NOT NULL,payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS declaration_approvals(approval_id TEXT PRIMARY KEY,snapshot_id TEXT NOT NULL,owner_id TEXT NOT NULL,tenant_id TEXT NOT NULL,payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS declaration_acknowledgements(acknowledgement_id TEXT PRIMARY KEY,snapshot_id TEXT NOT NULL,snapshot_sha256 TEXT NOT NULL,owner_id TEXT NOT NULL,tenant_id TEXT NOT NULL,actor_id TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS bg415a_export_attempts(audit_id TEXT PRIMARY KEY,snapshot_id TEXT NOT NULL,payload TEXT NOT NULL);
            """)
            acknowledgement_columns = {
                row[1]
                for row in db.execute("PRAGMA table_info(declaration_acknowledgements)")
            }
            if "approval_id" not in acknowledgement_columns:
                db.execute(
                    "ALTER TABLE declaration_acknowledgements "
                    "ADD COLUMN approval_id TEXT NOT NULL DEFAULT 'legacy_unbound'"
                )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def save_snapshot(self, snapshot: DraftDeclarationSnapshot) -> None:
        payload = snapshot.model_dump_json()
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM declaration_snapshots WHERE snapshot_id=?", (snapshot.snapshot_id,)
            ).fetchone()
            if row:
                if row[0] != payload:
                    raise ValueError("declaration snapshot ID is immutable")
                return
            db.execute(
                "INSERT INTO declaration_snapshots(snapshot_id,owner_id,tenant_id,payload) VALUES(?,?,?,?)",
                (snapshot.snapshot_id, snapshot.owner_id, snapshot.tenant_id, payload),
            )
            persisted = db.execute(
                "SELECT payload FROM declaration_snapshots WHERE snapshot_id=?",
                (snapshot.snapshot_id,),
            ).fetchone()
            if persisted is None or persisted[0] != payload:
                raise RuntimeError("declaration snapshot persistence verification failed")

    def approve(
        self,
        snapshot: DraftDeclarationSnapshot,
        *,
        ledger: PacketSnapshotLedger,
        command_log: PacketReviewCommandLog,
        dossiers: SnapshotBoundDomainDossiers,
        duty_result_binding: DutyResultBinding,
        setup_commands: tuple[Bg415ASetupAuditCommand, ...] = (),
        actor_id: str,
        reason: str,
        approved_at: datetime,
    ) -> DeclarationSnapshotApproval:
        current = ledger.current_snapshot
        if (
            ledger.packet_id != snapshot.packet_id
            or ledger.owner_id != snapshot.owner_id
            or current.snapshot_id != snapshot.packet_snapshot_id
            or current.content_sha256 != snapshot.packet_snapshot_sha256
            or ledger.active_approval is None
        ):
            raise ValueError("declaration snapshot is not bound to the current approved packet")
        if snapshot.gate_errors():
            raise ValueError(f"declaration snapshot is not approvable: {'; '.join(snapshot.gate_errors())}")
        reconstructed = EvidenceIndex.from_review_state(
            ledger=ledger,
            command_log=command_log,
            dossiers=dossiers,
            duty_result_binding=duty_result_binding,
            setup_commands=setup_commands,
            normalized_lines=snapshot.normalized_lines if snapshot.evidence_index.derived_lines else (),
        )
        rendered = _build_bg415a_draft_export(
            batch_id=snapshot.packet_id,
            lines=snapshot.normalized_lines,
            metadata_profile_data=snapshot.metadata_profile_data,
            mapping_context=snapshot.mapping_context,
            acknowledge_review=True,
            generated_at=approved_at,
        )
        if rendered.xml_bytes is None:
            raise ValueError("declaration snapshot cannot be rendered for approval")
        expected_with_mapper = bind_mapper_system_evidence(reconstructed, rendered.xml_bytes)
        if _model_hash(_without_mapper_evidence(reconstructed)) != _model_hash(
            _without_mapper_evidence(snapshot.evidence_index)
        ):
            raise ValueError("declaration evidence index differs from authoritative reviewed state")
        snapshot_mapper = tuple(
            item for item in snapshot.evidence_index.system_evidence if item.evidence_id.startswith("mapper:")
        )
        expected_mapper = tuple(
            item for item in expected_with_mapper.system_evidence if item.evidence_id.startswith("mapper:")
        )
        if snapshot_mapper and snapshot_mapper != expected_mapper:
            raise ValueError("mapper system evidence differs from rendered declaration")
        approval = DeclarationSnapshotApproval(
            approval_id=f"declaration-approval:{snapshot.snapshot_id}:{snapshot.content_sha256[:12]}",
            snapshot_id=snapshot.snapshot_id,
            snapshot_sha256=snapshot.content_sha256,
            packet_snapshot_id=snapshot.packet_snapshot_id,
            packet_snapshot_sha256=snapshot.packet_snapshot_sha256,
            owner_id=snapshot.owner_id,
            tenant_id=snapshot.tenant_id,
            actor_id=actor_id,
            approved_at=approved_at,
            reason=reason,
        )
        with self._connect() as db:
            existing = db.execute(
                "SELECT payload FROM declaration_approvals WHERE approval_id=?",
                (approval.approval_id,),
            ).fetchone()
            if existing is not None:
                persisted = DeclarationSnapshotApproval.model_validate_json(existing[0])
                if (
                    persisted.snapshot_id == approval.snapshot_id
                    and persisted.snapshot_sha256 == approval.snapshot_sha256
                    and persisted.packet_snapshot_id == approval.packet_snapshot_id
                    and persisted.packet_snapshot_sha256 == approval.packet_snapshot_sha256
                    and persisted.owner_id == approval.owner_id
                    and persisted.tenant_id == approval.tenant_id
                    and persisted.actor_id == approval.actor_id
                    and persisted.reason == approval.reason
                ):
                    return persisted
                raise ValueError("declaration approval ID is immutable")
            # Exactly one declaration approval may be active for a packet.  This
            # transaction prevents an older declaration from remaining exportable
            # after a reviewer accepts a replacement over the same packet revision.
            rows = db.execute(
                "SELECT approval_id,payload FROM declaration_approvals WHERE owner_id=? AND tenant_id=?",
                (snapshot.owner_id, snapshot.tenant_id),
            ).fetchall()
            for prior_id, payload in rows:
                prior = DeclarationSnapshotApproval.model_validate_json(payload)
                if prior.packet_snapshot_id == snapshot.packet_snapshot_id and not prior.superseded:
                    db.execute(
                        "UPDATE declaration_approvals SET payload=? WHERE approval_id=?",
                        (prior.model_copy(update={"superseded": True}).model_dump_json(), prior_id),
                    )
            db.execute(
                "INSERT INTO declaration_approvals VALUES(?,?,?,?,?)",
                (
                    approval.approval_id,
                    approval.snapshot_id,
                    approval.owner_id,
                    approval.tenant_id,
                    approval.model_dump_json(),
                ),
            )
        return approval

    def get_snapshot(self, snapshot_id: str, *, owner_id: str, tenant_id: str) -> DraftDeclarationSnapshot:
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM declaration_snapshots WHERE snapshot_id=? AND owner_id=? AND tenant_id=?",
                (snapshot_id, owner_id, tenant_id),
            ).fetchone()
            exists = db.execute("SELECT 1 FROM declaration_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if not row:
            if exists:
                raise PermissionError("declaration snapshot is not accessible")
            raise KeyError(snapshot_id)
        snapshot = DraftDeclarationSnapshot.model_validate_json(row[0])
        raw_readiness = json.loads(row[0]).get("domain_readiness", [])
        if raw_readiness and not snapshot.domain_readiness:
            raise RuntimeError("persisted declaration readiness failed model validation")
        return snapshot

    def snapshots_for_packet(
        self,
        packet_id: str,
        *,
        owner_id: str,
        tenant_id: str,
    ) -> tuple[DraftDeclarationSnapshot, ...]:
        """Return immutable declaration snapshots visible to one packet owner."""

        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM declaration_snapshots WHERE owner_id=? AND tenant_id=? ORDER BY rowid DESC",
                (owner_id, tenant_id),
            ).fetchall()
        snapshots = tuple(DraftDeclarationSnapshot.model_validate_json(row[0]) for row in rows)
        return tuple(snapshot for snapshot in snapshots if snapshot.packet_id == packet_id)

    def active_approval(self, snapshot: DraftDeclarationSnapshot) -> DeclarationSnapshotApproval | None:
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM declaration_approvals WHERE snapshot_id=? AND owner_id=? AND tenant_id=? ORDER BY rowid DESC",
                (snapshot.snapshot_id, snapshot.owner_id, snapshot.tenant_id),
            ).fetchall()
        approvals = (DeclarationSnapshotApproval.model_validate_json(row[0]) for row in rows)
        return next(
            (item for item in approvals if not item.superseded and item.snapshot_sha256 == snapshot.content_sha256),
            None,
        )

    def supersede_approval(self, approval_id: str, *, owner_id: str, tenant_id: str) -> None:
        """Durably revoke an approval after a newer declaration or packet revision."""
        with self._connect() as db:
            row = db.execute(
                "SELECT payload FROM declaration_approvals WHERE approval_id=? AND owner_id=? AND tenant_id=?",
                (approval_id, owner_id, tenant_id),
            ).fetchone()
            if row is None:
                raise PermissionError("declaration approval is not accessible")
            approval = DeclarationSnapshotApproval.model_validate_json(row[0])
            db.execute(
                "UPDATE declaration_approvals SET payload=? WHERE approval_id=?",
                (approval.model_copy(update={"superseded": True}).model_dump_json(), approval_id),
            )

    def record_acknowledgement(
        self, *, snapshot: DraftDeclarationSnapshot, actor_id: str, acknowledgement_id: str
    ) -> DeclarationSnapshotAcknowledgement:
        """Record an idempotent acknowledgement bound to the active approval."""

        with self._connect() as db:
            approval_rows = db.execute(
                "SELECT payload FROM declaration_approvals "
                "WHERE snapshot_id=? AND owner_id=? AND tenant_id=? ORDER BY rowid DESC",
                (snapshot.snapshot_id, snapshot.owner_id, snapshot.tenant_id),
            ).fetchall()
            approval = None
            for row in approval_rows:
                candidate = DeclarationSnapshotApproval.model_validate_json(row[0])
                if not candidate.superseded and candidate.snapshot_sha256 == snapshot.content_sha256:
                    approval = candidate
                    break
            if approval is None:
                raise ValueError("an exact active declaration approval is required before acknowledgement")
            created_at = datetime.now(UTC)
            acknowledgement = DeclarationSnapshotAcknowledgement(
                acknowledgement_id=acknowledgement_id,
                snapshot_id=snapshot.snapshot_id,
                snapshot_sha256=snapshot.content_sha256,
                approval_id=approval.approval_id,
                owner_id=snapshot.owner_id,
                tenant_id=snapshot.tenant_id,
                actor_id=actor_id,
                created_at=created_at,
            )
            existing = db.execute(
                "SELECT acknowledgement_id,snapshot_id,snapshot_sha256,approval_id,owner_id,tenant_id,actor_id,created_at "
                "FROM declaration_acknowledgements WHERE acknowledgement_id=?",
                (acknowledgement_id,),
            ).fetchone()
            if existing is not None:
                persisted = _acknowledgement_from_row(existing)
                if (
                    persisted.snapshot_id == acknowledgement.snapshot_id
                    and persisted.snapshot_sha256 == acknowledgement.snapshot_sha256
                    and persisted.approval_id == acknowledgement.approval_id
                    and persisted.owner_id == acknowledgement.owner_id
                    and persisted.tenant_id == acknowledgement.tenant_id
                    and persisted.actor_id == acknowledgement.actor_id
                ):
                    return persisted
                raise ValueError("declaration acknowledgement ID is immutable")
            db.execute(
                "INSERT INTO declaration_acknowledgements(acknowledgement_id,snapshot_id,snapshot_sha256,"
                "owner_id,tenant_id,actor_id,created_at,approval_id) VALUES(?,?,?,?,?,?,?,?)",
                (
                    acknowledgement_id,
                    snapshot.snapshot_id,
                    snapshot.content_sha256,
                    snapshot.owner_id,
                    snapshot.tenant_id,
                    actor_id,
                    created_at.isoformat(),
                    approval.approval_id,
                ),
            )
        return acknowledgement

    def has_acknowledgement(
        self, *, snapshot: DraftDeclarationSnapshot, actor_id: str, acknowledgement_id: str | None
    ) -> bool:
        if not acknowledgement_id:
            return False
        approval = self.active_approval(snapshot)
        if approval is None:
            return False
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM declaration_acknowledgements WHERE acknowledgement_id=? "
                "AND snapshot_id=? AND snapshot_sha256=? AND approval_id=? "
                "AND owner_id=? AND tenant_id=? AND actor_id=?",
                (
                    acknowledgement_id,
                    snapshot.snapshot_id,
                    snapshot.content_sha256,
                    approval.approval_id,
                    snapshot.owner_id,
                    snapshot.tenant_id,
                    actor_id,
                ),
            ).fetchone() is not None

    def latest_acknowledgement(
        self,
        *,
        snapshot: DraftDeclarationSnapshot,
        actor_id: str,
    ) -> DeclarationSnapshotAcknowledgement | None:
        """Return the actor's newest acknowledgement for the active approval."""

        approval = self.active_approval(snapshot)
        if approval is None:
            return None
        with self._connect() as db:
            row = db.execute(
                "SELECT acknowledgement_id,snapshot_id,snapshot_sha256,approval_id,owner_id,tenant_id,actor_id,created_at "
                "FROM declaration_acknowledgements WHERE snapshot_id=? AND snapshot_sha256=? "
                "AND approval_id=? AND owner_id=? AND tenant_id=? AND actor_id=? ORDER BY rowid DESC LIMIT 1",
                (
                    snapshot.snapshot_id,
                    snapshot.content_sha256,
                    approval.approval_id,
                    snapshot.owner_id,
                    snapshot.tenant_id,
                    actor_id,
                ),
            ).fetchone()
        return _acknowledgement_from_row(row) if row is not None else None

    def save_attempt(self, attempt: Bg415AExportAttempt) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO bg415a_export_attempts VALUES(?,?,?)",
                (attempt.audit_id, attempt.snapshot_id, attempt.model_dump_json()),
            )

    def export_attempts(self, snapshot_id: str, *, owner_id: str, tenant_id: str) -> tuple[Bg415AExportAttempt, ...]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM bg415a_export_attempts WHERE snapshot_id=? ORDER BY rowid", (snapshot_id,)
            ).fetchall()
        rows = [
            row
            for row in rows
            if (attempt := Bg415AExportAttempt.model_validate_json(row[0])).owner_id == owner_id
            and attempt.tenant_id == tenant_id
        ]
        return tuple(Bg415AExportAttempt.model_validate_json(row[0]) for row in rows)


def _acknowledgement_from_row(row: tuple[object, ...]) -> DeclarationSnapshotAcknowledgement:
    """Deserialize one acknowledgement storage row without exposing its SQL shape."""

    return DeclarationSnapshotAcknowledgement(
        acknowledgement_id=str(row[0]),
        snapshot_id=str(row[1]),
        snapshot_sha256=str(row[2]),
        approval_id=str(row[3]),
        owner_id=str(row[4]),
        tenant_id=str(row[5]),
        actor_id=str(row[6]),
        created_at=str(row[7]),
    )


def export_approved_bg415a_snapshot(
    *,
    store: Bg415ASnapshotExportStore,
    snapshot_id: str,
    owner_id: str,
    tenant_id: str,
    actor_id: str,
    acknowledgement_id: str | None,
    current_ledger: PacketSnapshotLedger,
    release_store: MisvReleaseActivationStore | None = None,
    allow_owner_attested_official_draft: bool = True,
) -> SnapshotExportResult:
    """Export exclusively from a persisted, exactly approved declaration snapshot."""
    snapshot = store.get_snapshot(snapshot_id, owner_id=owner_id, tenant_id=tenant_id)
    errors = list(snapshot.gate_errors())
    current = current_ledger.current_snapshot
    if (
        current_ledger.packet_id != snapshot.packet_id
        or current_ledger.owner_id != snapshot.owner_id
        or current.snapshot_id != snapshot.packet_snapshot_id
        or current.content_sha256 != snapshot.packet_snapshot_sha256
        or current_ledger.active_approval is None
    ):
        errors.append("Declaration snapshot is stale against the authoritative packet ledger.")
    declaration_approval = store.active_approval(snapshot)
    if declaration_approval is None:
        errors.append("Exact declaration snapshot approval is missing or superseded.")
    if not store.has_acknowledgement(snapshot=snapshot, actor_id=actor_id, acknowledgement_id=acknowledgement_id):
        errors.append("A durable acknowledgement scoped to this snapshot and actor is required.")
    active_release = release_store.active_event() if release_store is not None else None
    if active_release is not None:
        release_root = Path(active_release.artifact_root)
        release_manifest = MisvReleaseManifest.model_validate_json(active_release.manifest_json)
        release_mode: Literal["active_verified", "owner_attested_official_draft"] = "active_verified"
    elif allow_owner_attested_official_draft:
        release_root = bundled_bg415a_xsd_dir().parent
        release_manifest = load_misv_release_manifest(release_root / "release_manifest.json")
        release_mode = "owner_attested_official_draft"
    else:
        release_root = bundled_bg415a_xsd_dir().parent
        release_manifest = load_misv_release_manifest(release_root / "release_manifest.json")
        release_mode = "owner_attested_official_draft"
        errors.append("No approved active MISV release is configured.")
    schema = compile_bg415a_schema(schema_dir=release_root / "xsd")
    release_verification = verify_misv_release_manifest(release_manifest, artifact_root=release_root)
    if not schema.compiled or not release_verification.valid:
        errors.append("Pinned MISV release artifacts failed runtime verification.")
    xml_bytes: bytes | None = None
    conformance_report: Bg415AConformanceReport | None = None
    if not errors:
        result = _build_bg415a_draft_export(
            batch_id=snapshot.packet_id,
            lines=snapshot.normalized_lines,
            metadata_profile_data=snapshot.metadata_profile_data,
            mapping_context=snapshot.mapping_context,
            acknowledge_review=True,
            generated_at=declaration_approval.approved_at,
            schema_dir=release_root / "xsd",
        )  # type: ignore[union-attr]
        xml_bytes = result.xml_bytes
        if xml_bytes is None:
            errors.extend(result.errors)
        else:
            active_xsd = validate_bg415a_xml(xml_bytes, schema_dir=release_root / "xsd")
            if not active_xsd.valid:
                errors.append("XML failed validation against the selected MISV release schema.")
                xml_bytes = None
        if xml_bytes is not None:
            emitted = _emitted_xml_values(xml_bytes)
            lineage = {item.xml_path: item for item in snapshot.lineage}
            missing = set(emitted) - set(lineage)
            mismatched = sorted(
                path
                for path, value in emitted.items()
                if path in lineage and lineage[path].value_sha256 != _value_hash(value)
            )
            if missing:
                errors.append(f"missing lineage for XML paths: {sorted(missing)}")
            if mismatched:
                errors.append(f"lineage value digest mismatch for XML paths: {mismatched}")
            if missing or mismatched:
                xml_bytes = None
    xml_hash = hashlib.sha256(xml_bytes).hexdigest() if xml_bytes else None
    if xml_bytes is not None and result.mapping_result.declaration is not None:
        rule_results = evaluate_bg415a_business_rules(
            result.mapping_result.declaration,
            currency_codes=None,
            evaluated_at=declaration_approval.approved_at,
        )  # type: ignore[union-attr]
        conformance_report = build_bg415a_conformance_report(
            misv_release_id=release_manifest.release_id,
            release_manifest_sha256=misv_release_manifest_sha256(release_manifest),
            declaration_snapshot_sha256=snapshot.content_sha256,
            xml_sha256=xml_hash,  # type: ignore[arg-type]
            rule_set_version="BG415A.business_rules.v2",
            rule_coverage_sha256_value=release_manifest.workbook_coverage_sha256,  # type: ignore[arg-type]
            enrichment_snapshot_sha256={},
            results=rule_results,
        )
    conformance_json = conformance_report.model_dump_json() if conformance_report else None
    conformance_hash = hashlib.sha256(conformance_json.encode()).hexdigest() if conformance_json else None
    export_status = SnapshotExportStatus.BLOCKED
    if xml_bytes is not None and conformance_report is not None:
        export_status = (
            SnapshotExportStatus.NEEDS_REVIEW if conformance_report.approval_blocked else SnapshotExportStatus.READY
        )
    attempt = Bg415AExportAttempt(
        schema_version="BG415A.export_attempt.v2",
        audit_id=f"bg415a:{snapshot.snapshot_id}:{time.time_ns()}",
        snapshot_id=snapshot.snapshot_id,
        snapshot_sha256=snapshot.content_sha256,
        owner_id=owner_id,
        tenant_id=tenant_id,
        actor_id=actor_id,
        acknowledgement_id=acknowledgement_id,
        attempted_at=datetime.now(UTC),
        declaration_approval_id=declaration_approval.approval_id if declaration_approval else None,
        packet_snapshot_id=snapshot.packet_snapshot_id,
        packet_snapshot_sha256=snapshot.packet_snapshot_sha256,
        status=export_status,
        xml_sha256=xml_hash,
        xsd_version=release_manifest.misv_version,
        xsd_checksum=hashlib.sha256("".join(schema.checksums).encode()).hexdigest(),
        readiness_json=json.dumps(
            [item.model_dump(mode="json") for item in snapshot.domain_readiness], separators=(",", ":")
        ),
        code_list_versions_json=_canonical_json(snapshot.code_list_versions),
        rule_versions_json=_canonical_json(snapshot.rule_versions),
        evidence_index_sha256=_model_hash(snapshot.evidence_index),
        lineage_manifest_sha256=_models_hash(snapshot.lineage),
        misv_release_id=release_manifest.release_id,
        release_manifest_sha256=misv_release_manifest_sha256(release_manifest),
        conformance_report_sha256=conformance_hash,
        conformance_report_json=conformance_json,
        release_activation_event_id=active_release.event_id if active_release else None,
        release_mode=release_mode,
    )
    store.save_attempt(attempt)
    return SnapshotExportResult(
        status=attempt.status,
        xml_bytes=xml_bytes,
        xml_sha256=xml_hash,
        errors=tuple(errors),
        conformance_report=conformance_report,
        attempt=attempt,
    )


def _lineage_errors(entries: tuple[DeclarationFieldLineage, ...], index: EvidenceIndex) -> tuple[str, ...]:
    if not entries:
        return ("Declaration snapshot has no XML lineage manifest.",)
    known = index.identities
    errors: list[str] = []
    for item in entries:
        if (
            set(item.observation_ids) - set(known.observation_ids)
            or set(item.reviewer_command_ids) - set(known.reviewer_command_ids)
            or set(item.domain_result_ids) - set(known.domain_result_ids)
            or set(item.system_evidence_ids) - set(known.system_evidence_ids)
            or set(item.derived_line_evidence_ids) - set(known.derived_line_evidence_ids)
        ):
            errors.append(f"Unknown evidence identity in lineage: {item.xml_path}.")
    return tuple(errors)


def build_xml_lineage_manifest(
    xml_bytes: bytes, *, evidence_index: EvidenceIndex, field_source_map: Bg415AFieldSourceMap
) -> tuple[DeclarationFieldLineage, ...]:
    """Validate an explicit mapper source map against emitted leaves and reviewed state."""
    emitted = _emitted_xml_values(xml_bytes)
    sources = {item.xml_path: item for item in field_source_map.fields}
    missing = set(emitted) - set(sources)
    unknown = set(sources) - set(emitted)
    if missing or unknown:
        raise ValueError(f"field source map mismatch: missing={sorted(missing)}, unknown={sorted(unknown)}")
    commands = {item.command_id: item for item in evidence_index.commands}
    links = {item.link_id: item for item in evidence_index.links}
    results = {item.result_id: item for item in evidence_index.domain_results}
    system = {item.evidence_id: item for item in evidence_index.system_evidence}
    derived = {item.evidence_id: item for item in evidence_index.derived_lines}
    entries: list[DeclarationFieldLineage] = []
    for path, value in sorted(emitted.items()):
        source = sources[path]
        source_commands = tuple(commands.get(item) for item in source.reviewer_command_ids)
        source_links = tuple(links.get(item) for item in source.reviewed_link_ids)
        source_results = tuple(results.get(item) for item in source.domain_result_ids)
        source_system = tuple(system.get(item) for item in source.system_evidence_ids)
        source_derived = tuple(derived.get(item) for item in source.derived_line_evidence_ids)
        if any(
            item is None for item in (*source_commands, *source_links, *source_results, *source_system, *source_derived)
        ):
            raise ValueError(f"unknown authoritative source for {path}")
        linked_observations = {obs for link in source_links if link for obs in link.observation_ids}
        if set(source.observation_ids) - linked_observations:
            raise ValueError(f"observations are not covered by the selected reviewed links for {path}")
        if source.line_id is None:
            allowed_header_targets = {source.declaration_field, path}
            setup_key = BG415A_SETUP_SOURCE_REGISTRY.get(path)
            if setup_key is not None:
                allowed_header_targets.add(f"bg415a.setup.{setup_key}")
            if source.reviewer_command_ids and any(
                command is None or command.target_id not in allowed_header_targets for command in source_commands
            ):
                raise ValueError(f"header reviewer command does not match the field: {path}")
            setup_key = BG415A_SETUP_SOURCE_REGISTRY.get(path)
            if setup_key is not None:
                setup_commands = tuple(
                    command
                    for command in source_commands
                    if command is not None and command.target_id == f"bg415a.setup.{setup_key}"
                )
                if setup_commands and any(command.value_sha256 != _value_hash(value) for command in setup_commands):
                    raise ValueError(f"setup command value differs from emitted XML: {path}")
        else:
            if any(item is not None and item.line_id != source.line_id for item in source_derived):
                raise ValueError(f"derived line evidence does not cover line field: {path}")
            if any(
                command is not None
                and command.target_id not in {source.line_id, source.declaration_field, path}
                and command.target_id not in {result.domain for result in source_results if result}
                for command in source_commands
            ):
                raise ValueError(f"reviewer command does not cover line field: {path}")
            if any(
                link is not None and source.line_id not in {link.source_entity_id, link.target_entity_id}
                for link in source_links
            ):
                raise ValueError(f"reviewed link does not cover line field: {path}")
        if not (
            source.observation_ids
            or source.reviewer_command_ids
            or source.domain_result_ids
            or source.system_evidence_ids
            or source.derived_line_evidence_ids
        ):
            raise ValueError(f"no authoritative field source for {path}")
        entries.append(
            DeclarationFieldLineage(
                xml_path=path,
                declaration_field=source.declaration_field,
                line_id=source.line_id,
                observation_ids=source.observation_ids,
                reviewer_command_ids=source.reviewer_command_ids,
                domain_result_ids=source.domain_result_ids,
                system_evidence_ids=source.system_evidence_ids,
                derived_line_evidence_ids=source.derived_line_evidence_ids,
                value_sha256=_value_hash(value),
            )
        )
    return tuple(entries)


def build_bg415a_field_source_map(
    xml_bytes: bytes,
    *,
    evidence_index: EvidenceIndex,
    line_ids: tuple[str, ...],
) -> Bg415AFieldSourceMap:
    """Resolve emitted fields only to commands/results that explicitly cover them."""
    fields: list[Bg415AFieldSource] = []
    for path in sorted(_emitted_xml_values(xml_bytes)):
        line_id: str | None = None
        if "/GOODITEM[" in path:
            item_number = int(path.split("/GOODITEM[", 1)[1].split("]", 1)[0])
            if item_number > len(line_ids):
                raise ValueError("XML goods item has no declaration line")
            line_id = line_ids[item_number - 1]
        elif "/GOODITEM/" in path:
            if not line_ids:
                raise ValueError("XML goods item has no declaration line")
            line_id = line_ids[0]
        declaration_field = _declaration_field(path, line_id=line_id)
        domain = _field_domain(path)
        results = tuple(
            item.result_id for item in evidence_index.domain_results if domain is not None and item.domain == domain
        )
        commands = tuple(
            item.command_id
            for item in evidence_index.commands
            if item.target_id
            in (
                {
                    declaration_field,
                    path,
                    *(
                        (f"bg415a.setup.{BG415A_SETUP_SOURCE_REGISTRY[path]}",)
                        if path in BG415A_SETUP_SOURCE_REGISTRY
                        else ()
                    ),
                }
                if line_id is None
                else {line_id, declaration_field, path}
            )
        )
        links = tuple(
            item.link_id
            for item in evidence_index.links
            if line_id is not None and line_id in {item.source_entity_id, item.target_entity_id}
        )
        observations = tuple(
            sorted({obs for item in evidence_index.links if item.link_id in links for obs in item.observation_ids})
        )
        system_ids = tuple(
            item.evidence_id
            for item in evidence_index.system_evidence
            if line_id is None and item.field_key == declaration_field
        )
        derived_ids = tuple(
            item.evidence_id
            for item in evidence_index.derived_lines
            if (line_id is not None and item.line_id == line_id) or (line_id is None and _is_line_aggregate_path(path))
        )
        if line_id is None and not (commands or results or system_ids or derived_ids):
            raise ValueError(f"header field lacks an exact authoritative source: {path}")
        if line_id is not None and not (commands or results or links or derived_ids):
            raise ValueError(f"line field lacks an exact authoritative source: {path}")
        fields.append(
            Bg415AFieldSource(
                xml_path=path,
                declaration_field=declaration_field,
                line_id=line_id,
                observation_ids=observations,
                reviewer_command_ids=commands,
                domain_result_ids=results,
                reviewed_link_ids=links,
                system_evidence_ids=system_ids,
                derived_line_evidence_ids=derived_ids,
            )
        )
    return Bg415AFieldSourceMap(fields=tuple(fields))


def bind_mapper_system_evidence(index: EvidenceIndex, xml_bytes: bytes) -> EvidenceIndex:
    """Bind deterministic envelope fields to the versioned mapper output."""

    values = _emitted_xml_values(xml_bytes)
    additions = tuple(
        SystemEvidence(
            evidence_id=f"mapper:{MAPPING_VERSION}:{path}:{_value_hash(values[path])}",
            field_key=_declaration_field(path, line_id=None),
            value_sha256=_value_hash(values[path]),
            packet_snapshot_id=index.packet_snapshot_id,
            packet_snapshot_sha256=index.packet_snapshot_sha256,
        )
        for path in sorted(_MAPPER_SYSTEM_PATHS & values.keys())
    )
    system = tuple(sorted((*index.system_evidence, *additions), key=lambda item: item.evidence_id))
    identities = index.identities.model_copy(update={"system_evidence_ids": tuple(item.evidence_id for item in system)})
    return index.model_copy(update={"identities": identities, "system_evidence": system})


def _without_mapper_evidence(index: EvidenceIndex) -> EvidenceIndex:
    system = tuple(item for item in index.system_evidence if not item.evidence_id.startswith("mapper:"))
    identities = index.identities.model_copy(update={"system_evidence_ids": tuple(item.evidence_id for item in system)})
    return index.model_copy(update={"identities": identities, "system_evidence": system})


def _field_domain(path: str) -> Literal["classification", "origin", "valuation", "duty"] | None:
    if "/CommodityCode/" in path:
        return "classification"
    if "/ORIGIN/" in path:
        return "origin"
    if path.rsplit("/", 1)[-1] in {"amount", "InvoiceCurrency", "TotalAmountInvoiced"}:
        return "valuation"
    return None


def _is_line_aggregate_path(path: str) -> bool:
    """Return whether a header value is deterministically derived from approved lines."""

    leaf = path.rsplit("/", 1)[-1]
    return leaf in {
        "GrossMass",
        "NetMass",
        "NumberOfItems",
        "NumberOfPackages",
        "TotalPackages",
        "TotalGrossMassKg",
        "TotalNetMassKg",
        "TotalGoodsItems",
        "TotalNumberOfItems",
    }


def _declaration_field(path: str, *, line_id: str | None) -> str:
    """Return a stable field key that preserves distinct repeated XML leaves."""
    if line_id is None:
        suffix = path.removeprefix("BG415A/").replace("/", ".")
        return f"header.{suffix}"
    if "/GOODITEM[" in path:
        suffix = path.split("]", 1)[1].lstrip("/").replace("/", ".")
    else:
        suffix = path.split("/GOODITEM/", 1)[1].replace("/", ".")
    return f"lines.{line_id}.{suffix}"


def _snapshot_hash(snapshot: DraftDeclarationSnapshot) -> str:
    payload = snapshot.model_dump(mode="json", exclude={"content_sha256"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _model_hash(value: BaseModel) -> str:
    return hashlib.sha256(_canonical_json(value.model_dump(mode="json")).encode()).hexdigest()


def _models_hash(values: tuple[BaseModel, ...]) -> str:
    return hashlib.sha256(_canonical_json([value.model_dump(mode="json") for value in values]).encode()).hexdigest()


def _deep_freeze(value: object) -> object:
    if isinstance(value, dict):
        return _FrozenDict({str(key): _deep_freeze(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_deep_freeze(item) for item in value)
    return value


def _emitted_xml_paths(xml_bytes: bytes) -> set[str]:
    return set(_emitted_xml_values(xml_bytes))


def _emitted_xml_values(xml_bytes: bytes) -> dict[str, str]:
    root = ElementTree.fromstring(xml_bytes)
    paths: dict[str, str] = {}

    def visit(element: ElementTree.Element, path: str) -> None:
        children = list(element)
        if not children:
            paths[path] = element.text or ""
            return
        totals = {child.tag: sum(other.tag == child.tag for other in children) for child in children}
        seen: dict[str, int] = {}
        for child in children:
            seen[child.tag] = seen.get(child.tag, 0) + 1
            suffix = f"[{seen[child.tag]}]" if totals[child.tag] > 1 else ""
            visit(child, f"{path}/{child.tag}{suffix}")

    visit(root, root.tag)
    return paths


def _value_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


__all__ = [
    "Bg415AExportAttempt",
    "Bg415AFieldSource",
    "Bg415AFieldSourceMap",
    "Bg415ASnapshotExportStore",
    "DeclarationFieldLineage",
    "DeclarationSnapshotAcknowledgement",
    "DeclarationSnapshotApproval",
    "DraftDeclarationSnapshot",
    "EvidenceIdentity",
    "EvidenceIndex",
    "SnapshotExportResult",
    "SnapshotExportStatus",
    "SnapshotReadinessBinding",
    "build_bg415a_field_source_map",
    "build_xml_lineage_manifest",
    "export_approved_bg415a_snapshot",
]
