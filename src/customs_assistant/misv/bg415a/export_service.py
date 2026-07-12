"""Guarded BG415A unsigned draft XML export service."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from customs_assistant.misv.bg415a.mapper import (
    Bg415AMappingContext,
    Bg415AMappingResult,
    map_batch_to_bg415a_draft_declaration,
)
from customs_assistant.misv.bg415a.metadata_profile import (
    Bg415AMetadataProfileResult,
    load_bg415a_metadata_profile,
)
from customs_assistant.misv.bg415a.readiness import (
    Bg415AReadinessResult,
    Bg415AReadinessStatus,
    evaluate_bg415a_readiness,
)
from customs_assistant.misv.bg415a.xml_writer import write_bg415a_draft_xml
from customs_assistant.misv.bg415a.xsd_validator import (
    Bg415AXsdValidationResult,
    validate_bg415a_xml,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from customs_assistant.batch.declaration_export import DeclarationExportPackage
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine

BG415A_EXPORT_SERVICE_SCHEMA_VERSION: Final = "BG415A.export_service.v1"
BG415A_EXPORT_LABEL: Final = "Bulgarian Import Declaration XML Draft - BG415A / MISV 5.07"
BG415A_EXPORT_NOTICE: Final = "Unsigned draft. Not submitted to MISV."
BG415A_DRAFT_WARNING: Final = (
    "This file is an unsigned draft generated for review. It has not been submitted "
    "to MISV and is not a customs acceptance or legal clearance decision."
)

_APPLICATION_XML: Final = "application/xml"
_FILENAME_TOKEN_PATTERN: Final = re.compile(r"[^A-Za-z0-9_.-]+")


class Bg415AExportStatus(StrEnum):
    """Download state for a BG415A draft export request."""

    BLOCKED = "blocked"
    NEEDS_REVIEW = "needs_review"
    READY = "ready"


class Bg415AExportServiceBaseModel(BaseModel):
    """Base model for BG415A export service contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Bg415AExportAuditMetadata(Bg415AExportServiceBaseModel):
    """Reviewable audit metadata recorded for every BG415A draft export attempt.

    Args:
        batch_id: Batch or job identifier used to scope the export attempt.
        generated_at: UTC timestamp used for audit and filename generation.
        operator_label: Human-readable export label shown to operators.
        operator_notice: Short draft-only operator notice.
        draft_warning: Full warning that this draft is unsigned and not accepted by customs.
        readiness: Readiness JSON preserved with the export attempt.
        xsd_validation: XSD validation result when XML generation was attempted.
        acknowledgement_required: Whether review-only readiness required acknowledgement.
        acknowledgement_recorded: Whether the caller explicitly acknowledged review issues.
        can_submit: Always false; this service never submits to MISV.
        not_submitted_to_misv: Always true; this service is local draft-only.
    """

    schema_version: str = BG415A_EXPORT_SERVICE_SCHEMA_VERSION
    batch_id: str
    generated_at: datetime
    operator_label: str = BG415A_EXPORT_LABEL
    operator_notice: str = BG415A_EXPORT_NOTICE
    draft_warning: str = BG415A_DRAFT_WARNING
    readiness: Bg415AReadinessResult
    xsd_validation: Bg415AXsdValidationResult | None = None
    acknowledgement_required: bool
    acknowledgement_recorded: bool
    can_submit: Literal[False] = False
    not_submitted_to_misv: Literal[True] = True

    @field_validator("batch_id", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415AExportReadinessCheck(Bg415AExportServiceBaseModel):
    """Readiness-only service result produced before XML download.

    Args:
        batch_id: Batch or job identifier checked for draft export.
        generated_at: UTC timestamp for the check.
        metadata_result: Loaded BG415A metadata profile result.
        mapping_result: BATCH-to-BG415A mapping result.
        readiness: BG415A readiness gate result.
        audit_metadata: Draft-only audit metadata with readiness JSON.
    """

    batch_id: str
    generated_at: datetime
    metadata_result: Bg415AMetadataProfileResult
    mapping_result: Bg415AMappingResult
    readiness: Bg415AReadinessResult
    audit_metadata: Bg415AExportAuditMetadata

    @field_validator("batch_id", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415AExportResult(Bg415AExportServiceBaseModel):
    """Guarded BG415A XML export result.

    Args:
        batch_id: Batch or job identifier used for the export.
        status: Service-level download state.
        status_code: HTTP-compatible status code for route adapters.
        content_type: Content type when XML bytes are downloadable.
        filename: Download filename when XML bytes are downloadable.
        xml_bytes: Generated XML bytes, omitted for blocked or unacknowledged exports.
        readiness: BG415A readiness gate result.
        metadata_result: Loaded BG415A metadata profile result.
        mapping_result: BATCH-to-BG415A mapping result.
        xsd_validation: XSD validation result when XML was generated.
        audit_metadata: Draft-only audit metadata with readiness and validation details.
        errors: Export-level validation or generation errors.
    """

    batch_id: str
    status: Bg415AExportStatus
    status_code: int
    content_type: Literal["application/xml"] | None = None
    filename: str | None = None
    xml_bytes: bytes | None = None
    readiness: Bg415AReadinessResult
    metadata_result: Bg415AMetadataProfileResult
    mapping_result: Bg415AMappingResult
    xsd_validation: Bg415AXsdValidationResult | None = None
    audit_metadata: Bg415AExportAuditMetadata
    errors: tuple[str, ...] = Field(default_factory=tuple)

    @property
    def can_download(self) -> bool:
        """Return whether XML bytes are present and safe to download."""

        return self.xml_bytes is not None

    @field_validator("batch_id", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


def check_bg415a_draft_export_readiness(
    *,
    batch_id: str,
    lines: Sequence[NormalizedDeclarationLine] | None = None,
    metadata_profile_data: Mapping[str, object] | None = None,
    mapping_context: Bg415AMappingContext | None = None,
    export_package: DeclarationExportPackage | None = None,
    generated_at: datetime | None = None,
) -> Bg415AExportReadinessCheck:
    """Check BG415A draft export readiness without generating XML bytes.

    Args:
        batch_id: Batch or job identifier for metadata and audit scoping.
        lines: Normalized declaration lines to map into BG415A goods items.
        metadata_profile_data: BG415A metadata payload supplied by the caller.
        mapping_context: Supplemental BG415A mapping data not present on BATCH lines.
        export_package: Optional declaration export package fallback.
        generated_at: Optional deterministic timestamp for tests.

    Returns:
        Readiness-only result with metadata, mapping, readiness, and audit metadata.
    """

    export_generated_at = _normalized_generated_at(generated_at)
    cleaned_batch_id = _clean_required_string(batch_id)
    metadata_result = load_bg415a_metadata_profile(
        metadata_profile_data,
        batch_id=cleaned_batch_id,
        batch_goods_lines=_line_payloads(lines),
    )
    mapping_result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=metadata_result,
        lines=lines,
        export_package=export_package,
        context=mapping_context,
    )
    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)
    audit_metadata = _audit_metadata(
        batch_id=cleaned_batch_id,
        generated_at=export_generated_at,
        readiness=readiness,
        xsd_validation=None,
        acknowledge_review=False,
    )
    return Bg415AExportReadinessCheck(
        batch_id=cleaned_batch_id,
        generated_at=export_generated_at,
        metadata_result=metadata_result,
        mapping_result=mapping_result,
        readiness=readiness,
        audit_metadata=audit_metadata,
    )


def _build_bg415a_draft_export(
    *,
    batch_id: str,
    lines: Sequence[NormalizedDeclarationLine] | None = None,
    metadata_profile_data: Mapping[str, object] | None = None,
    mapping_context: Bg415AMappingContext | None = None,
    export_package: DeclarationExportPackage | None = None,
    acknowledge_review: bool = False,
    generated_at: datetime | None = None,
    schema_dir: Path | None = None,
) -> Bg415AExportResult:
    """Build a guarded BG415A unsigned draft XML export.

    Args:
        batch_id: Batch or job identifier used for metadata and filename scoping.
        lines: Normalized declaration lines to map into BG415A goods items.
        metadata_profile_data: BG415A metadata payload supplied by the caller.
        mapping_context: Supplemental BG415A mapping data not present on BATCH lines.
        export_package: Optional declaration export package fallback.
        acknowledge_review: Explicit reviewer acknowledgement for review-only readiness.
        generated_at: Optional deterministic timestamp for tests.
        schema_dir: Exact active-release XSD directory; defaults to the bundled local release.

    Returns:
        Export result. Blocked and unacknowledged review-only results never include XML bytes.
    """

    readiness_check = check_bg415a_draft_export_readiness(
        batch_id=batch_id,
        lines=lines,
        metadata_profile_data=metadata_profile_data,
        mapping_context=mapping_context,
        export_package=export_package,
        generated_at=generated_at,
    )
    readiness = readiness_check.readiness

    if not readiness.can_generate_xml or readiness.status is Bg415AReadinessStatus.BLOCKED:
        return _export_result(
            readiness_check,
            status=Bg415AExportStatus.BLOCKED,
            status_code=409,
            acknowledge_review=acknowledge_review,
            errors=_issue_messages(readiness.blocking_issues),
        )

    if readiness.requires_acknowledgement and not acknowledge_review:
        return _export_result(
            readiness_check,
            status=Bg415AExportStatus.NEEDS_REVIEW,
            status_code=409,
            acknowledge_review=False,
            errors=("Explicit reviewer acknowledgement is required before draft XML download.",),
        )

    declaration = readiness_check.mapping_result.declaration
    if declaration is None:
        return _export_result(
            readiness_check,
            status=Bg415AExportStatus.BLOCKED,
            status_code=409,
            acknowledge_review=acknowledge_review,
            errors=("BG415A draft declaration is not available for XML generation.",),
        )

    xml_bytes = write_bg415a_draft_xml(declaration)
    validation = validate_bg415a_xml(xml_bytes, source_path=_source_path(readiness_check), schema_dir=schema_dir)
    if not validation.valid:
        return _export_result(
            readiness_check,
            status=Bg415AExportStatus.BLOCKED,
            status_code=409,
            acknowledge_review=acknowledge_review,
            xsd_validation=validation,
            errors=_validation_error_messages(validation),
        )

    status = (
        Bg415AExportStatus.NEEDS_REVIEW
        if readiness.status is Bg415AReadinessStatus.NEEDS_REVIEW
        else Bg415AExportStatus.READY
    )
    return _export_result(
        readiness_check,
        status=status,
        status_code=200,
        acknowledge_review=acknowledge_review,
        xsd_validation=validation,
        xml_bytes=xml_bytes,
        filename=_download_filename(readiness_check, status),
        content_type=_APPLICATION_XML,
    )


def _export_result(
    readiness_check: Bg415AExportReadinessCheck,
    *,
    status: Bg415AExportStatus,
    status_code: int,
    acknowledge_review: bool,
    xsd_validation: Bg415AXsdValidationResult | None = None,
    xml_bytes: bytes | None = None,
    filename: str | None = None,
    content_type: Literal["application/xml"] | None = None,
    errors: Sequence[str] = (),
) -> Bg415AExportResult:
    audit_metadata = _audit_metadata(
        batch_id=readiness_check.batch_id,
        generated_at=readiness_check.generated_at,
        readiness=readiness_check.readiness,
        xsd_validation=xsd_validation,
        acknowledge_review=acknowledge_review,
    )
    return Bg415AExportResult(
        batch_id=readiness_check.batch_id,
        status=status,
        status_code=status_code,
        content_type=content_type,
        filename=filename,
        xml_bytes=xml_bytes,
        readiness=readiness_check.readiness,
        metadata_result=readiness_check.metadata_result,
        mapping_result=readiness_check.mapping_result,
        xsd_validation=xsd_validation,
        audit_metadata=audit_metadata,
        errors=tuple(_dedupe(errors)),
    )


def _audit_metadata(
    *,
    batch_id: str,
    generated_at: datetime,
    readiness: Bg415AReadinessResult,
    xsd_validation: Bg415AXsdValidationResult | None,
    acknowledge_review: bool,
) -> Bg415AExportAuditMetadata:
    return Bg415AExportAuditMetadata(
        batch_id=batch_id,
        generated_at=generated_at,
        readiness=readiness,
        xsd_validation=xsd_validation,
        acknowledgement_required=readiness.requires_acknowledgement,
        acknowledgement_recorded=bool(acknowledge_review and readiness.requires_acknowledgement),
    )


def _download_filename(
    readiness_check: Bg415AExportReadinessCheck,
    status: Bg415AExportStatus,
) -> str:
    lrn = _filename_lrn(readiness_check)
    timestamp = readiness_check.generated_at.strftime("%Y%m%d%H%M%S")
    tokens = [
        "BG415A_DRAFT",
        _filename_token(readiness_check.batch_id, fallback="batch"),
        _filename_token(lrn, fallback="lrn"),
    ]
    if status is Bg415AExportStatus.NEEDS_REVIEW:
        tokens.append("NEEDS_REVIEW")
    tokens.append(timestamp)
    return f"{'_'.join(tokens)}.xml"


def _filename_lrn(readiness_check: Bg415AExportReadinessCheck) -> str:
    declaration = readiness_check.mapping_result.declaration
    if declaration is not None:
        return declaration.dechea.lrn
    profile = readiness_check.metadata_result.profile
    if profile is not None:
        return profile.declaration_metadata.lrn
    return "UNKNOWN_LRN"


def _filename_token(value: object, *, fallback: str) -> str:
    cleaned = _FILENAME_TOKEN_PATTERN.sub("_", str(value).strip()).strip("._-")
    return cleaned or fallback


def _source_path(readiness_check: Bg415AExportReadinessCheck) -> str:
    return f"BG415A_DRAFT_{_filename_token(readiness_check.batch_id, fallback='batch')}.xml"


def _normalized_generated_at(value: datetime | None) -> datetime:
    generated_at = value or datetime.now(UTC)
    if generated_at.tzinfo is None:
        return generated_at.replace(tzinfo=UTC)
    return generated_at.astimezone(UTC)


def _line_payloads(
    lines: Sequence[NormalizedDeclarationLine] | None,
) -> tuple[Mapping[str, object], ...]:
    if lines is None:
        return ()
    return tuple(line.model_dump() for line in lines)


def _issue_messages(issues: Sequence[object]) -> tuple[str, ...]:
    return tuple(text for issue in issues if (text := str(getattr(issue, "message", "")).strip()))


def _validation_error_messages(validation: Bg415AXsdValidationResult) -> tuple[str, ...]:
    messages = [error.message for error in validation.errors if error.message.strip()]
    return tuple(messages or [validation.message])


def _dedupe(values: Sequence[str]) -> tuple[str, ...]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return tuple(deduped)


def _clean_required_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("required field must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError("required field must not be blank")
    return stripped


__all__ = [
    "BG415A_DRAFT_WARNING",
    "BG415A_EXPORT_LABEL",
    "BG415A_EXPORT_NOTICE",
    "BG415A_EXPORT_SERVICE_SCHEMA_VERSION",
    "Bg415AExportAuditMetadata",
    "Bg415AExportReadinessCheck",
    "Bg415AExportResult",
    "Bg415AExportStatus",
]
