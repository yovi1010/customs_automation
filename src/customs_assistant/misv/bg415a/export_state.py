"""Typed BG415A export setup state and local profile storage."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime  # noqa: TC003 - Pydantic resolves at runtime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BG415A_EXPORT_STATE_SCHEMA_VERSION = "BG415A.export_state.v1"
BG415A_PROFILE_STORE_SCHEMA_VERSION = "BG415A.profile_store.v1"
BG415A_STANDARD_IMPORT_TEMPLATE_ID = "standard_import_h1_draft"

_LRN_TOKEN_RE = re.compile(r"[^A-Za-z0-9]+")


class Bg415AExportStateBaseModel(BaseModel):
    """Base model for BG415A setup state contracts."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("source_references", mode="before", check_fields=False)
    @classmethod
    def _clean_source_references(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415AProfileParty(Bg415AExportStateBaseModel):
    """Reusable party details for a BG415A trader/declarant/importer profile."""

    name: str | None = None
    tin: str | None = None
    eori: str | None = None
    country: str | None = None
    address: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("name", "tin", "eori", "country", "address", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @property
    def has_identifier(self) -> bool:
        """Return whether the party carries a value usable in BG415A."""

        return any((self.name, self.tin, self.eori))


class Bg415AWorkspaceProfile(Bg415AExportStateBaseModel):
    """Reusable workspace-level profile for non-document BG415A metadata."""

    profile_id: str = "default"
    label: str = "Default BG415A profile"
    sender: str | None = None
    sender_code: str | None = None
    recipient: str | None = None
    recipient_code: str | None = None
    test_indicator: str | None = "1"
    declarant: Bg415AProfileParty = Field(default_factory=Bg415AProfileParty)
    importer: Bg415AProfileParty = Field(default_factory=Bg415AProfileParty)
    exporter: Bg415AProfileParty = Field(default_factory=Bg415AProfileParty)
    representative: Bg415AProfileParty = Field(default_factory=Bg415AProfileParty)
    lodging_office_code: str | None = None
    lodging_office_country: str | None = "BG"
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "profile_id",
        "label",
        "sender",
        "sender_code",
        "recipient",
        "recipient_code",
        "test_indicator",
        "lodging_office_code",
        "lodging_office_country",
        mode="before",
    )
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("profile_id", "label")
    @classmethod
    def _default_required_text(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("profile_id and label must not be empty")
        return value

    @field_validator("lodging_office_code")
    @classmethod
    def _uppercase_lodging_office(cls, value: str | None) -> str | None:
        return value.upper() if value else None

    @field_validator("lodging_office_country")
    @classmethod
    def _uppercase_country(cls, value: str | None) -> str | None:
        return value.upper() if value else None


class Bg415AProcedureTemplate(Bg415AExportStateBaseModel):
    """Reusable procedure template for BG415A goods-item procedures."""

    template_id: str = BG415A_STANDARD_IMPORT_TEMPLATE_ID
    label: str = "Standard import H1 draft"
    declaration_code: str = "H1"
    declaration_type: str = "IM"
    additional_declaration_type: str = "A"
    requested_procedure: str = "40"
    previous_procedure: str = "00"
    additional_procedures: tuple[str, ...] = ("000",)
    source_references: tuple[str, ...] = (f"bg415a_procedure_template:{BG415A_STANDARD_IMPORT_TEMPLATE_ID}",)

    @field_validator(
        "template_id",
        "label",
        "declaration_code",
        "declaration_type",
        "additional_declaration_type",
        "requested_procedure",
        "previous_procedure",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        cleaned = _clean_optional_string(value)
        if cleaned is None:
            raise ValueError("procedure template text fields must not be empty")
        return cleaned

    @field_validator("additional_procedures", mode="before")
    @classmethod
    def _additional_procedures(cls, value: object) -> tuple[str, ...]:
        cleaned = _clean_string_tuple(value)
        if not cleaned:
            raise ValueError("additional_procedures must not be empty")
        return cleaned

    @field_validator(
        "declaration_code",
        "declaration_type",
        "additional_declaration_type",
        "requested_procedure",
        "previous_procedure",
    )
    @classmethod
    def _uppercase_codes(cls, value: str) -> str:
        return value.upper()


class Bg415AFieldSourceRecord(Bg415AExportStateBaseModel):
    """Source selected for one BG415A export setup field."""

    field_path: str
    source_category: Literal[
        "document",
        "profile",
        "procedure_template",
        "generated",
        "reviewer_input",
        "not_checked",
    ]
    value: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("field_path", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        cleaned = _clean_optional_string(value)
        if cleaned is None:
            raise ValueError("field_path must not be empty")
        return cleaned

    @field_validator("value", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415ASetupAuditCommand(Bg415AExportStateBaseModel):
    """Attributable immutable record of one reviewer-saved setup field."""

    command_id: str
    actor_id: str
    field_key: str
    value_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    occurred_at: datetime


class Bg415AExportJobState(Bg415AExportStateBaseModel):
    """Per-job BG415A setup state used by app routes and export builders."""

    schema_version: str = BG415A_EXPORT_STATE_SCHEMA_VERSION
    selected_profile_id: str | None = None
    selected_procedure_template_id: str = BG415A_STANDARD_IMPORT_TEMPLATE_ID
    reviewer_profile: Bg415AWorkspaceProfile = Field(default_factory=Bg415AWorkspaceProfile)
    procedure_template: Bg415AProcedureTemplate = Field(default_factory=Bg415AProcedureTemplate)
    line_procedure_overrides: dict[str, Bg415AProcedureTemplate] = Field(default_factory=dict)
    generated_lrn: str | None = None
    lrn: str | None = None
    message_id: str | None = None
    invoice_currency: str | None = None
    lodging_office_code: str | None = None
    lodging_office_country: str | None = None
    delivery_incoterm: str | None = None
    delivery_place: str | None = None
    delivery_country: str | None = None
    transport_mode: str | None = None
    transport_reference: str | None = None
    acknowledgement_recorded: bool = False
    field_sources: dict[str, Bg415AFieldSourceRecord] = Field(default_factory=dict)
    declaration_field_overrides: dict[str, str] = Field(default_factory=dict)
    setup_audit_commands: tuple[Bg415ASetupAuditCommand, ...] = ()
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "selected_profile_id",
        "selected_procedure_template_id",
        "generated_lrn",
        "lrn",
        "message_id",
        "invoice_currency",
        "lodging_office_code",
        "lodging_office_country",
        "delivery_incoterm",
        "delivery_place",
        "delivery_country",
        "transport_mode",
        "transport_reference",
        mode="before",
    )
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator(
        "invoice_currency",
        "lodging_office_code",
        "lodging_office_country",
        "delivery_incoterm",
        "delivery_country",
    )
    @classmethod
    def _uppercase_codes(cls, value: str | None) -> str | None:
        return value.upper() if value else None

    @model_validator(mode="after")
    def _sync_template_id(self) -> Bg415AExportJobState:
        if not self.selected_procedure_template_id:
            self.selected_procedure_template_id = self.procedure_template.template_id
        return self


class Bg415AProfileStorePayload(Bg415AExportStateBaseModel):
    """JSON payload persisted by the local BG415A profile store."""

    schema_version: str = BG415A_PROFILE_STORE_SCHEMA_VERSION
    profiles: list[Bg415AWorkspaceProfile] = Field(default_factory=list)


class Bg415AProfileStore:
    """Small JSON-backed local store for reusable BG415A profiles."""

    def __init__(self, path: Path | None = None, *, owner_id: str | None = None) -> None:
        if path is not None:
            self.path = path
        elif owner_id:
            digest = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
            self.path = default_bg415a_profile_store_path().with_name(f"bg415a_profiles_{digest}.json")
        else:
            self.path = default_bg415a_profile_store_path()

    def load(self) -> list[Bg415AWorkspaceProfile]:
        """Load stored profiles, returning an empty list when none exist."""

        if not self.path.exists():
            return []
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return Bg415AProfileStorePayload.model_validate(payload).profiles

    def save(self, profiles: Sequence[Bg415AWorkspaceProfile]) -> None:
        """Persist profiles to the local JSON file."""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = Bg415AProfileStorePayload(profiles=list(profiles))
        self.path.write_text(
            payload.model_dump_json(indent=2, exclude_none=True),
            encoding="utf-8",
        )

    def upsert(self, profile: Bg415AWorkspaceProfile) -> None:
        """Insert or replace one profile by profile ID."""

        existing = {item.profile_id: item for item in self.load()}
        existing[profile.profile_id] = profile
        self.save(tuple(existing.values()))


def default_bg415a_profile_store_path() -> Path:
    """Return the default user-local BG415A profile store path."""

    return Path.home() / ".customs_assistant" / "bg415a_profiles.json"


def generate_bg415a_lrn(
    job_id: str,
    generated_at: datetime | None = None,
    *,
    operator_identifier: str | None = None,
    b2b: bool = True,
) -> str | None:
    """Return no LRN until a durable operator/year sequence allocator exists.

    RBG007 requires the five-digit suffix to be unique for the operator and
    calendar year. A hash-derived suffix cannot prove that invariant, so the
    review workflow requires an explicitly reviewed LRN for now.
    """

    return None


def default_bg415a_export_job_state(
    job_id: str,
    *,
    generated_at: datetime | None = None,
) -> Bg415AExportJobState:
    """Build default per-job BG415A setup state."""

    return Bg415AExportJobState(
        generated_lrn=generate_bg415a_lrn(job_id, generated_at=generated_at),
        source_references=("bg415a_export_state:generated_defaults",),
    )


def merge_bg415a_profile_values(
    base: Bg415AWorkspaceProfile,
    overrides: Mapping[str, object],
) -> Bg415AWorkspaceProfile:
    """Return a profile with flat form-style overrides applied."""

    return base.model_copy(
        update={
            "profile_id": _clean_optional_string(overrides.get("profile_id")) or base.profile_id,
            "label": _clean_optional_string(overrides.get("profile_label")) or base.label,
            "sender": _clean_optional_string(overrides.get("sender")),
            "sender_code": _clean_optional_string(overrides.get("sender_code")),
            "recipient": _clean_optional_string(overrides.get("recipient")),
            "recipient_code": _clean_optional_string(overrides.get("recipient_code")),
            "test_indicator": _clean_optional_string(overrides.get("test_indicator")),
            "lodging_office_code": _clean_optional_string(overrides.get("lodging_office_code")),
            "lodging_office_country": _clean_optional_string(overrides.get("lodging_office_country")),
            "declarant": _party_from_overrides("declarant", overrides),
            "importer": _party_from_overrides("importer", overrides),
            "exporter": _party_from_overrides("exporter", overrides),
            "representative": _party_from_overrides("representative", overrides),
        }
    )


def merge_bg415a_state_values(
    state: Bg415AExportJobState,
    values: Mapping[str, object],
) -> Bg415AExportJobState:
    """Return per-job BG415A setup state with reviewer form values applied."""

    profile = merge_bg415a_profile_values(state.reviewer_profile, values)
    template = Bg415AProcedureTemplate(
        template_id=state.procedure_template.template_id,
        label=state.procedure_template.label,
        declaration_code=_clean_optional_string(values.get("declaration_code")) or "H1",
        declaration_type=_clean_optional_string(values.get("declaration_type")) or "IM",
        additional_declaration_type=(_clean_optional_string(values.get("additional_declaration_type")) or "A"),
        requested_procedure=_clean_optional_string(values.get("requested_procedure")) or "40",
        previous_procedure=_clean_optional_string(values.get("previous_procedure")) or "00",
        additional_procedures=_split_codes(values.get("additional_procedures")) or ("000",),
    )
    return state.model_copy(
        update={
            "selected_profile_id": profile.profile_id,
            "reviewer_profile": profile,
            "procedure_template": template,
            "selected_procedure_template_id": template.template_id,
            "lrn": _clean_optional_string(values.get("lrn")),
            "message_id": _clean_optional_string(values.get("message_id")),
            "invoice_currency": _clean_optional_string(values.get("invoice_currency")),
            "lodging_office_code": _clean_optional_string(values.get("lodging_office_code")),
            "lodging_office_country": _clean_optional_string(values.get("lodging_office_country")),
            "delivery_incoterm": _clean_optional_string(values.get("delivery_incoterm")),
            "delivery_place": _clean_optional_string(values.get("delivery_place")),
            "delivery_country": _clean_optional_string(values.get("delivery_country")),
            "transport_mode": _clean_optional_string(values.get("transport_mode")),
            "transport_reference": _clean_optional_string(values.get("transport_reference")),
            "acknowledgement_recorded": _truthy(values.get("acknowledge_review")),
        }
    )


def _party_from_overrides(prefix: str, values: Mapping[str, object]) -> Bg415AProfileParty:
    return Bg415AProfileParty(
        name=_clean_optional_string(values.get(f"{prefix}_name")),
        tin=_clean_optional_string(values.get(f"{prefix}_tin")),
        eori=_clean_optional_string(values.get(f"{prefix}_eori")),
        country=_clean_optional_string(values.get(f"{prefix}_country")),
        address=_clean_optional_string(values.get(f"{prefix}_address")),
        source_references=(f"bg415a_setup_form:{prefix}",),
    )


def _split_codes(value: object) -> tuple[str, ...]:
    text = _clean_optional_string(value)
    if text is None:
        return ()
    return tuple(part.upper() for part in re.split(r"[\s,;]+", text) if part.strip())


def _truthy(value: object) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on", "acknowledged"}


def _clean_optional_string(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _clean_string_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values: Iterable[object] = (value,)
    elif isinstance(value, Iterable):
        values = value
    else:
        values = (value,)
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = _clean_optional_string(item)
        if text is None or text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
    return tuple(cleaned)
