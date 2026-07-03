"""Metadata profile boundary for BG415A draft export inputs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from customs_assistant.misv.bg415a.field_catalog import (
    BG415A_FIELD_CATALOG_ID,
    MISV_SCHEMA_VERSION,
)
from customs_assistant.misv.bg415a.models import (
    BG415A_MESSAGE_TYPE,
    BG415A_STANDARD_IMPORT_DRAFT,
    Bg415ADraftCheckStatus,
    Bg415AMessageHeader,
)

BG415A_METADATA_SCHEMA_VERSION: Final = "MISV_5_07"
BG415A_METADATA_PROFILE_MODEL_VERSION: Final = "BG415A.metadata_profile.v1"

Bg415AMetadataReadinessStatus = Literal["ready", "needs_review", "blocked", "not_checked"]
Bg415AMetadataIssueSeverity = Literal["info", "warning", "needs_review", "blocking"]
Bg415AMetadataIssueStatus = Literal["ready", "needs_review", "blocked", "not_checked"]

_SUPPORTED_SCHEMA_INPUTS: Final = frozenset(
    {
        BG415A_METADATA_SCHEMA_VERSION,
        f"MISV {MISV_SCHEMA_VERSION}",
        MISV_SCHEMA_VERSION,
    }
)
_PLACEHOLDER_VALUES: Final = {
    "TBD",
    "TO BE DETERMINED",
    "UNKNOWN",
    "N/A",
    "NA",
    "NOT APPLICABLE",
}


class Bg415AMetadataBaseModel(BaseModel):
    """Base model for BG415A metadata profile contracts."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        str_strip_whitespace=True,
    )

    @field_validator("source_references", mode="before", check_fields=False)
    @classmethod
    def _clean_source_references(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415ADeclarationMetadata(Bg415AMetadataBaseModel):
    """Declaration-level metadata supplied outside normalized BATCH goods lines."""

    declaration_code: str
    lrn: str
    declaration_type: str
    additional_declaration_type: str
    lodging_office_code: str = Field(min_length=8, max_length=8)
    invoice_currency: str
    standard_import_note: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "declaration_code",
        "lrn",
        "declaration_type",
        "additional_declaration_type",
        "lodging_office_code",
        "invoice_currency",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("standard_import_note", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("invoice_currency")
    @classmethod
    def _uppercase_currency(cls, value: str) -> str:
        return value.upper()

    @field_validator("lodging_office_code")
    @classmethod
    def _uppercase_lodging_office(cls, value: str) -> str:
        return value.upper()


class Bg415APartyMetadata(Bg415AMetadataBaseModel):
    """Party identifiers supplied as declaration metadata when BATCH lacks them."""

    declarant_tin: str | None = None
    importer_tin: str | None = None
    exporter_tin: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("declarant_tin", "importer_tin", "exporter_tin", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AMetadataDraftScope(Bg415AMetadataBaseModel):
    """Draft-only scope markers carried with the metadata profile."""

    xml_signature: Bg415ADraftCheckStatus = Bg415ADraftCheckStatus.OUT_OF_SCOPE
    authorization_request_8f: Bg415ADraftCheckStatus = Bg415ADraftCheckStatus.DEFERRED
    guarantee: Bg415ADraftCheckStatus = Bg415ADraftCheckStatus.NOT_CHECKED
    taric_enrichment: Bg415ADraftCheckStatus = Bg415ADraftCheckStatus.NOT_CHECKED
    ntm_enrichment: Bg415ADraftCheckStatus = Bg415ADraftCheckStatus.NOT_CHECKED
    live_submission: Bg415ADraftCheckStatus = Bg415ADraftCheckStatus.NOT_ALLOWED
    source_references: tuple[str, ...] = Field(default_factory=tuple)


class Bg415AMetadataProfile(Bg415AMetadataBaseModel):
    """Versioned BG415A metadata profile accepted by draft export workflows."""

    model_schema_version: str = BG415A_METADATA_PROFILE_MODEL_VERSION
    batch_id: str | None = None
    schema_version: Literal["MISV_5_07"] = BG415A_METADATA_SCHEMA_VERSION
    misv_schema_version: str = MISV_SCHEMA_VERSION
    message_type: Literal["BG415A"] = BG415A_MESSAGE_TYPE
    profile: Literal["BG415A_STANDARD_IMPORT_DRAFT"] = BG415A_STANDARD_IMPORT_DRAFT
    declaration_profile: Literal["standard_import_h1_draft"] = "standard_import_h1_draft"
    catalog_id: str = BG415A_FIELD_CATALOG_ID
    mode: Literal["local_draft_only"] = "local_draft_only"
    submission_status: Literal["not_submittable"] = "not_submittable"
    not_for_submission: Literal[True] = True
    message_header: Bg415AMessageHeader
    declaration_metadata: Bg415ADeclarationMetadata
    party_metadata: Bg415APartyMetadata = Field(default_factory=Bg415APartyMetadata)
    draft_scope: Bg415AMetadataDraftScope = Field(default_factory=Bg415AMetadataDraftScope)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("batch_id", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("model_schema_version", "misv_schema_version", "catalog_id", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _schema_version(cls, value: object) -> object:
        return _normalize_schema_version(value)

    @model_validator(mode="after")
    def _validate_schema_scope(self) -> "Bg415AMetadataProfile":
        if self.misv_schema_version != MISV_SCHEMA_VERSION:
            raise ValueError(f"misv_schema_version must be {MISV_SCHEMA_VERSION}")
        if self.catalog_id != BG415A_FIELD_CATALOG_ID:
            raise ValueError(f"catalog_id must be {BG415A_FIELD_CATALOG_ID}")
        return self


class Bg415AMetadataReadiness(Bg415AMetadataBaseModel):
    """Readiness state for metadata profile availability."""

    status: Bg415AMetadataReadinessStatus
    draft_xml_generation_status: Literal["ready", "blocked", "not_checked"]
    can_generate_draft_xml: bool
    can_submit: Literal[False] = False
    review_required: bool
    reason: str
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("reason", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415AMetadataIssue(Bg415AMetadataBaseModel):
    """Reviewer-facing issue emitted by the BG415A metadata boundary."""

    issue_id: str
    code: str
    severity: Bg415AMetadataIssueSeverity
    status: Bg415AMetadataIssueStatus
    field_key: str
    xml_path: str | None = None
    message: str
    document_refs: tuple[str, ...] = Field(default_factory=tuple)
    suggested_reviewer_action: str
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "issue_id",
        "code",
        "field_key",
        "message",
        "suggested_reviewer_action",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("xml_path", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("document_refs", mode="before")
    @classmethod
    def _document_refs(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415AMetadataNotChecked(Bg415AMetadataBaseModel):
    """Explicit not-checked state for checks outside the metadata boundary."""

    schema_validation: Literal["not_checked"] = "not_checked"
    taric_enrichment: Literal["not_checked"] = "not_checked"
    ntm_enrichment: Literal["not_checked"] = "not_checked"
    live_submission: Literal["not_checked"] = "not_checked"


class Bg415AMetadataProfileResult(Bg415AMetadataBaseModel):
    """Profile load result with readiness and reviewer-facing issues."""

    batch_id: str | None = None
    profile: Bg415AMetadataProfile | None = None
    readiness: Bg415AMetadataReadiness
    issues: tuple[Bg415AMetadataIssue, ...] = Field(default_factory=tuple)
    not_checked: Bg415AMetadataNotChecked = Field(default_factory=Bg415AMetadataNotChecked)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("batch_id", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


def load_bg415a_metadata_profile(
    data: Mapping[str, object] | None,
    batch_id: str | None = None,
    batch_goods_lines: Sequence[Mapping[str, object]] | None = None,
) -> Bg415AMetadataProfileResult:
    """Load a BG415A metadata profile without mutating BATCH goods lines.

    Args:
        data: JSON/API metadata profile payload, or ``None`` when no profile was supplied.
        batch_id: Optional batch scope for persisted or export-time profile use.
        batch_goods_lines: Optional normalized BATCH goods lines; accepted to make the
            boundary explicit and never mutated by this loader.

    Returns:
        Loaded profile result, or a deterministic blocked result for missing metadata.
    """

    _ = batch_goods_lines
    if data is None:
        return build_missing_metadata_profile_result(batch_id=batch_id)

    profile = Bg415AMetadataProfile.model_validate(
        _build_metadata_profile_payload(data, batch_id=batch_id)
    )
    return Bg415AMetadataProfileResult(
        batch_id=profile.batch_id,
        profile=profile,
        readiness=Bg415AMetadataReadiness(
            status="needs_review",
            draft_xml_generation_status="ready",
            can_generate_draft_xml=True,
            review_required=True,
            reason=(
                "BG415A draft metadata is available for export-time mapping, "
                "but human review and live submission checks remain required."
            ),
        ),
        issues=(),
        source_references=profile.source_references,
    )


def build_missing_metadata_profile_result(
    batch_id: str | None = None,
    missing_field_keys: Sequence[str] | None = None,
) -> Bg415AMetadataProfileResult:
    """Build deterministic blocked readiness for absent BG415A metadata."""

    field_keys = tuple(missing_field_keys or _DEFAULT_MISSING_METADATA_FIELD_KEYS)
    issues = tuple(_missing_metadata_issue(field_key) for field_key in field_keys)
    return Bg415AMetadataProfileResult(
        batch_id=batch_id,
        profile=None,
        readiness=Bg415AMetadataReadiness(
            status="blocked",
            draft_xml_generation_status="blocked",
            can_generate_draft_xml=False,
            review_required=True,
            reason="Required synthetic BG415A draft metadata is missing.",
        ),
        issues=issues,
    )


def _build_metadata_profile_payload(
    data: Mapping[str, object],
    batch_id: str | None,
) -> dict[str, object]:
    message = _mapping_field(data, "message")
    catalog = _mapping_field(data, "catalog")
    payload_batch_id = batch_id if batch_id is not None else _optional_mapping_text(data, "batch_id")
    schema_value = (
        data.get("schema_version")
        or message.get("schema_version")
        or catalog.get("schema_profile")
    )
    source_references = _source_references(data)

    return {
        "batch_id": payload_batch_id,
        "schema_version": schema_value,
        "misv_schema_version": MISV_SCHEMA_VERSION,
        "message_type": data.get("message_type") or message.get("message_type"),
        "profile": data.get("profile") or message.get("profile"),
        "declaration_profile": data.get("declaration_profile") or message.get("declaration_profile"),
        "catalog_id": data.get("catalog_id") or catalog.get("catalog_id"),
        "mode": data.get("mode") or message.get("mode"),
        "submission_status": data.get("submission_status") or message.get("submission_status"),
        "not_for_submission": data.get("not_for_submission", True),
        "message_header": deepcopy(_mapping_field(data, "message_header")),
        "declaration_metadata": deepcopy(_mapping_field(data, "declaration_metadata")),
        "party_metadata": deepcopy(_mapping_field(data, "party_metadata")),
        "draft_scope": deepcopy(_mapping_field(data, "draft_scope")),
        "source_references": source_references,
    }


def _mapping_field(data: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be an object")
    return value


def _optional_mapping_text(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) else None


def _normalize_schema_version(value: object) -> object:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped in _SUPPORTED_SCHEMA_INPUTS:
        return BG415A_METADATA_SCHEMA_VERSION
    return stripped


def _source_references(data: Mapping[str, object]) -> tuple[str, ...]:
    explicit = data.get("source_references")
    if explicit is not None:
        return _clean_string_tuple(explicit)
    fixture_id = data.get("fixture_id")
    if isinstance(fixture_id, str) and fixture_id.strip():
        return (f"fixture:{fixture_id.strip()}",)
    return ()


_DEFAULT_MISSING_METADATA_FIELD_KEYS: Final = (
    "message_header.sender",
    "declaration_metadata.lodging_office_code",
    "party_metadata.declarant_tin",
    "party_metadata.importer_tin",
)

_MISSING_METADATA_ISSUES: Final[dict[str, dict[str, str]]] = {
    "message_header.sender": {
        "issue_id": "bg415a_metadata_missing_sender",
        "code": "BG415A_METADATA_MISSING_SENDER",
        "xml_path": "BG415A/Sender",
        "message": "Required BG415A message sender metadata was not supplied.",
        "suggested_reviewer_action": (
            "Provide synthetic sender metadata before draft XML generation."
        ),
    },
    "declaration_metadata.lodging_office_code": {
        "issue_id": "bg415a_metadata_missing_lodging_office",
        "code": "BG415A_METADATA_MISSING_LODGING_OFFICE",
        "xml_path": "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode",
        "message": "Required BG415A lodging office metadata was not supplied.",
        "suggested_reviewer_action": (
            "Provide a synthetic eight-character lodging office code for mapper tests."
        ),
    },
    "party_metadata.declarant_tin": {
        "issue_id": "bg415a_metadata_missing_declarant_tin",
        "code": "BG415A_METADATA_MISSING_DECLARANT_TIN",
        "xml_path": "BG415A/CUSDEC/DECLARANT/TIN",
        "message": "Required BG415A declarant party metadata was not supplied.",
        "suggested_reviewer_action": (
            "Provide declarant party TIN, EORI, or name metadata before draft XML generation."
        ),
    },
    "party_metadata.importer_tin": {
        "issue_id": "bg415a_metadata_missing_importer_tin",
        "code": "BG415A_METADATA_MISSING_IMPORTER_TIN",
        "xml_path": "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN",
        "message": "Required BG415A importer party metadata was not supplied.",
        "suggested_reviewer_action": (
            "Provide importer party TIN, EORI, or name metadata before draft XML generation."
        ),
    },
}


def _missing_metadata_issue(field_key: str) -> Bg415AMetadataIssue:
    issue = _MISSING_METADATA_ISSUES.get(
        field_key,
        {
            "issue_id": f"bg415a_metadata_missing_{field_key.replace('.', '_')}",
            "code": "BG415A_METADATA_MISSING_FIELD",
            "xml_path": "",
            "message": f"Required BG415A metadata field {field_key} was not supplied.",
            "suggested_reviewer_action": "Provide the missing BG415A metadata field.",
        },
    )
    return Bg415AMetadataIssue(
        issue_id=issue["issue_id"],
        code=issue["code"],
        severity="blocking",
        status="blocked",
        field_key=field_key,
        xml_path=issue["xml_path"],
        message=issue["message"],
        document_refs=(),
        suggested_reviewer_action=issue["suggested_reviewer_action"],
    )


def _clean_required_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("required field must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError("required field must not be blank")
    if stripped.upper() in _PLACEHOLDER_VALUES:
        raise ValueError("required field cannot use placeholder values")
    return stripped


def _clean_optional_string(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("optional field must be a string when supplied")
    stripped = value.strip()
    if not stripped or stripped.upper() in _PLACEHOLDER_VALUES:
        return None
    return stripped


def _clean_string_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    raw_values = (value,) if isinstance(value, str) else value
    if not isinstance(raw_values, (list, tuple, set)):
        raise ValueError("string collection field must be a sequence")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_values:
        text = _clean_optional_string(item)
        if text is None or text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
    return tuple(cleaned)
