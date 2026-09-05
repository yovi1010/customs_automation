"""Pydantic models for BG415A draft declaration payloads."""

from __future__ import annotations

import json
from datetime import date, datetime  # noqa: TC003 - Pydantic resolves annotations at runtime.
from decimal import Decimal  # noqa: TC003 - Pydantic resolves annotations at runtime.
from enum import StrEnum
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from customs_assistant.misv.bg415a.field_catalog import (
    BG415A_FIELD_CATALOG_ID,
    MISV_SCHEMA_VERSION,
)

BG415A_MESSAGE_TYPE: Final = "BG415A"
BG415A_STANDARD_IMPORT_DRAFT: Final = "BG415A_STANDARD_IMPORT_DRAFT"
BG415A_DRAFT_MODEL_SCHEMA_VERSION: Final = "BG415A.draft_declaration.v1"

_PLACEHOLDER_VALUES: Final = {
    "TBD",
    "TO BE DETERMINED",
    "UNKNOWN",
    "N/A",
    "NA",
    "NOT APPLICABLE",
}


class Bg415ADraftCheckStatus(StrEnum):
    """Review status for draft-only checks and out-of-scope live features."""

    NOT_CHECKED = "not_checked"
    DEFERRED = "deferred"
    OUT_OF_SCOPE = "out_of_scope"
    NOT_ALLOWED = "not_allowed"
    NOT_APPLICABLE = "not_applicable"


class Bg415APartyRole(StrEnum):
    """Party roles represented in a BG415A draft declaration."""

    DECLARANT = "declarant"
    IMPORTER = "importer"
    EXPORTER = "exporter"
    REPRESENTATIVE = "representative"


class Bg415ADocumentGroupType(StrEnum):
    """BG415A document group families represented before XML serialization."""

    PREVIOUS_DOCUMENT = "previous_document"
    SUPPORTING_DOCUMENT = "supporting_document"
    TRANSPORT_DOCUMENT = "transport_document"
    ADDITIONAL_REFERENCE = "additional_reference"
    ADDITIONAL_INFORMATION = "additional_information"


class Bg415AOriginClaimType(StrEnum):
    """Origin claim categories carried by the draft declaration."""

    NON_PREFERENTIAL = "non_preferential"
    PREFERENTIAL = "preferential"
    NOT_CHECKED = "not_checked"


class Bg415ABaseModel(BaseModel):
    """Base model for BG415A draft contracts."""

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


class Bg415ASchemaProfile(Bg415ABaseModel):
    """Schema and local draft profile metadata for a BG415A declaration."""

    model_schema_version: str = BG415A_DRAFT_MODEL_SCHEMA_VERSION
    misv_schema_version: str = MISV_SCHEMA_VERSION
    message_type: Literal["BG415A"] = BG415A_MESSAGE_TYPE
    profile: Literal["BG415A_STANDARD_IMPORT_DRAFT"] = BG415A_STANDARD_IMPORT_DRAFT
    declaration_profile: str = "standard_import_h1_draft"
    catalog_id: str = BG415A_FIELD_CATALOG_ID
    mode: Literal["local_draft_only"] = "local_draft_only"
    submission_status: Literal["not_submittable"] = "not_submittable"
    not_for_submission: Literal[True] = True
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "model_schema_version",
        "misv_schema_version",
        "declaration_profile",
        "catalog_id",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415ADraftWarning(Bg415ABaseModel):
    """Reviewer-facing warning attached to a draft declaration."""

    warning_id: str
    message: str
    severity: Literal["info", "warning", "blocking"] = "warning"
    human_review_required: bool = True
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("warning_id", "message", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415AMessageHeader(Bg415ABaseModel):
    """MISV message header fields for the BG415A root message."""

    sender: str
    sender_code: str
    recipient: str
    recipient_code: str
    preparation_date_and_time: datetime
    interchange_control_reference: str
    message_id: str
    message_type: Literal["BG415A"] = BG415A_MESSAGE_TYPE
    test_indicator: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "sender",
        "sender_code",
        "recipient",
        "recipient_code",
        "interchange_control_reference",
        "message_id",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("test_indicator", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415ADecHea(Bg415ABaseModel):
    """BG415A DECHEA declaration header values independent from XML output."""

    declaration_code: str
    lrn: str
    declaration_type: str
    additional_declaration_type: str
    total_amount_invoiced: Decimal | None = Field(default=None, ge=0)
    invoice_currency: str
    total_gross_mass_kg: Decimal = Field(ge=0)
    total_net_mass_kg: Decimal | None = Field(default=None, ge=0)
    total_number_of_items: int = Field(ge=1)
    total_packages: int | None = Field(default=None, ge=0)
    compensating_product: bool | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "declaration_code",
        "lrn",
        "declaration_type",
        "additional_declaration_type",
        "invoice_currency",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator(
        "total_amount_invoiced",
        "total_gross_mass_kg",
        "total_net_mass_kg",
        mode="before",
    )
    @classmethod
    def _decimal_input(cls, value: object) -> object:
        return _reject_float(value)

    @field_validator("invoice_currency")
    @classmethod
    def _uppercase_currency(cls, value: str) -> str:
        return value.upper()


class Bg415AParty(Bg415ABaseModel):
    """Declaration party details with source provenance."""

    role: Bg415APartyRole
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

    @model_validator(mode="after")
    def _require_party_identifier(self) -> Self:
        if not any((self.name, self.tin, self.eori)):
            raise ValueError("party requires a name, TIN, or EORI")
        return self


class Bg415AParties(Bg415ABaseModel):
    """BG415A declaration parties grouped by role."""

    declarant: Bg415AParty
    importer: Bg415AParty
    exporter: Bg415AParty
    representative: Bg415AParty | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _validate_roles(self) -> Self:
        expected = (
            (self.declarant, Bg415APartyRole.DECLARANT),
            (self.importer, Bg415APartyRole.IMPORTER),
            (self.exporter, Bg415APartyRole.EXPORTER),
        )
        for party, role in expected:
            if party.role is not role:
                raise ValueError(f"{role.value} party has incorrect role")
        if self.representative is not None and self.representative.role is not Bg415APartyRole.REPRESENTATIVE:
            raise ValueError("representative party has incorrect role")
        return self


class Bg415ACustomsOffice(Bg415ABaseModel):
    """Customs office reference used by the BG415A draft."""

    office_type: Literal["lodging", "presentation", "supervising", "entry", "exit"]
    code: str
    country: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("code", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("country", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415ACustomsOffices(Bg415ABaseModel):
    """Customs office group required by BG415A CUSDEC."""

    lodging_office: Bg415ACustomsOffice
    presentation_office: Bg415ACustomsOffice | None = None
    supervising_office: Bg415ACustomsOffice | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _validate_lodging_role(self) -> Self:
        if self.lodging_office.office_type != "lodging":
            raise ValueError("lodging_office must have office_type='lodging'")
        return self


class Bg415ACommodityCode(Bg415ABaseModel):
    """Split HS, CN, and TARIC commodity code components for BG415A."""

    harmonized_system_subheading_code: str = Field(pattern=r"^\d{6}$")
    combined_nomenclature_code: str = Field(pattern=r"^\d{2}$")
    taric_code: str = Field(pattern=r"^\d{2}$")
    candidate_tariff_code: str | None = Field(default=None, pattern=r"^\d{8,10}$")
    candidate_taric_code: str | None = Field(default=None, pattern=r"^\d{8,10}$")
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "harmonized_system_subheading_code",
        "combined_nomenclature_code",
        "taric_code",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("candidate_tariff_code", "candidate_taric_code", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AAdditionalProcedure(Bg415ABaseModel):
    """Additional procedure code attached to a goods item."""

    code: str
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("code", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415AProcedure(Bg415ABaseModel):
    """Requested, previous, and additional procedure codes."""

    requested_procedure: str
    previous_procedure: str
    additional_procedures: tuple[Bg415AAdditionalProcedure, ...] = Field(min_length=1)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("requested_procedure", "previous_procedure", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415AGoodsMeasures(Bg415ABaseModel):
    """Mass and supplementary-unit measures for a goods item."""

    gross_mass_kg: Decimal = Field(ge=0)
    net_mass_kg: Decimal | None = Field(default=None, ge=0)
    supplementary_units: Decimal | None = Field(default=None, ge=0)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator(
        "gross_mass_kg",
        "net_mass_kg",
        "supplementary_units",
        mode="before",
    )
    @classmethod
    def _decimal_input(cls, value: object) -> object:
        return _reject_float(value)


class Bg415APackaging(Bg415ABaseModel):
    """Packaging line for a BG415A goods item."""

    type_of_packages: str
    number_of_packages: int | None = Field(default=None, ge=0)
    shipping_marks: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("type_of_packages", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("shipping_marks", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AOrigin(Bg415ABaseModel):
    """Origin declaration data and supporting evidence references."""

    country: str
    claim_type: Bg415AOriginClaimType = Bg415AOriginClaimType.NON_PREFERENTIAL
    evidence_document_refs: tuple[str, ...] = Field(default_factory=tuple)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("country", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("evidence_document_refs", mode="before")
    @classmethod
    def _document_refs(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415AInvoiceLine(Bg415ABaseModel):
    """Invoice value, quantity, and currency attached to a goods item."""

    value: Decimal = Field(ge=0)
    currency: str
    line_number: str | None = None
    quantity: Decimal | None = Field(default=None, ge=0)
    quantity_unit: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("currency", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("line_number", "quantity_unit", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("value", "quantity", mode="before")
    @classmethod
    def _decimal_input(cls, value: object) -> object:
        return _reject_float(value)

    @field_validator("currency")
    @classmethod
    def _uppercase_currency(cls, value: str) -> str:
        return value.upper()


class Bg415AItemDocumentReference(Bg415ABaseModel):
    """Source document fields that support a goods item."""

    document_id: str
    field_keys: tuple[str, ...] = Field(min_length=1)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("document_id", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("field_keys", mode="before")
    @classmethod
    def _field_keys(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415ADocumentGroup(Bg415ABaseModel):
    """Document group entry used by shipment or item-level BG415A groups."""

    group_type: Bg415ADocumentGroupType
    type_code: str
    reference: str
    document_id: str | None = None
    document_date: date | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("type_code", "reference", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("document_id", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415ADeliveryTerms(Bg415ABaseModel):
    """Delivery terms attached to the goods shipment."""

    incoterm: str
    place: str | None = None
    country: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("incoterm", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("place", "country", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("incoterm")
    @classmethod
    def _uppercase_incoterm(cls, value: str) -> str:
        return value.upper()


class Bg415ATransport(Bg415ABaseModel):
    """Transport details when present in the source packet."""

    mode: str | None = None
    nationality: str | None = None
    reference: str | None = None
    document_refs: tuple[str, ...] = Field(default_factory=tuple)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("mode", "nationality", "reference", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)

    @field_validator("document_refs", mode="before")
    @classmethod
    def _document_refs(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415AGoodsLocation(Bg415ABaseModel):
    """Goods location details when present in the source packet."""

    location_type: str | None = None
    qualifier: str | None = None
    country: str | None = None
    place: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("location_type", "qualifier", "country", "place", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AGoodsItem(Bg415ABaseModel):
    """Complete goods item draft independent from XML serialization."""

    goods_item_no: int = Field(ge=1)
    line_id: str
    description: str
    commodity: Bg415ACommodityCode
    measures: Bg415AGoodsMeasures
    packages: tuple[Bg415APackaging, ...] = Field(min_length=1)
    invoice_line: Bg415AInvoiceLine
    origin: Bg415AOrigin
    procedure: Bg415AProcedure
    country_of_dispatch: str | None = None
    document_references: tuple[Bg415AItemDocumentReference, ...] = Field(default_factory=tuple)
    previous_documents: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    supporting_documents: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    transport_documents: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    additional_references: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    additional_information: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("line_id", "description", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("country_of_dispatch", mode="before")
    @classmethod
    def _optional_dispatch_country(cls, value: object) -> str | None:
        text = _clean_optional_string(value)
        if text is None:
            return None
        return text.upper()


class Bg415AGoodsShipment(Bg415ABaseModel):
    """Goods shipment, document groups, delivery terms, and goods items."""

    shipment_id: str
    delivery_terms: Bg415ADeliveryTerms | None = None
    transport: Bg415ATransport | None = None
    goods_location: Bg415AGoodsLocation | None = None
    previous_documents: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    supporting_documents: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    transport_documents: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    additional_references: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    additional_information: tuple[Bg415ADocumentGroup, ...] = Field(default_factory=tuple)
    goods_items: tuple[Bg415AGoodsItem, ...] = Field(min_length=1)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("shipment_id", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415ADraftScopeItem(Bg415ABaseModel):
    """Explicit draft handling for checks outside the local model boundary."""

    area: str
    status: Bg415ADraftCheckStatus
    reason: str
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("area", "reason", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)


class Bg415ADraftScope(Bg415ABaseModel):
    """Draft status for checks, live-only features, and placeholders."""

    xml_signature: Bg415ADraftScopeItem = Field(
        default_factory=lambda: Bg415ADraftScopeItem(
            area="xml_signature",
            status=Bg415ADraftCheckStatus.OUT_OF_SCOPE,
            reason="XML digital signature is out of scope for unsigned draft output.",
        )
    )
    authorization_request_8f: Bg415ADraftScopeItem = Field(
        default_factory=lambda: Bg415ADraftScopeItem(
            area="authorization_request_8f",
            status=Bg415ADraftCheckStatus.DEFERRED,
            reason="Special-procedure authorization request 8f is deferred for the MVP draft.",
        )
    )
    guarantee: Bg415ADraftScopeItem = Field(
        default_factory=lambda: Bg415ADraftScopeItem(
            area="guarantee",
            status=Bg415ADraftCheckStatus.NOT_CHECKED,
            reason="Guarantee requirements are not checked by the BG415A draft model layer.",
        )
    )
    taric_enrichment: Bg415ADraftScopeItem = Field(
        default_factory=lambda: Bg415ADraftScopeItem(
            area="taric_enrichment",
            status=Bg415ADraftCheckStatus.NOT_CHECKED,
            reason="TARIC enrichment is not checked by this draft model.",
        )
    )
    ntm_enrichment: Bg415ADraftScopeItem = Field(
        default_factory=lambda: Bg415ADraftScopeItem(
            area="ntm_enrichment",
            status=Bg415ADraftCheckStatus.NOT_CHECKED,
            reason="NTM enrichment is not checked by this draft model.",
        )
    )
    live_submission: Bg415ADraftScopeItem = Field(
        default_factory=lambda: Bg415ADraftScopeItem(
            area="live_submission",
            status=Bg415ADraftCheckStatus.NOT_ALLOWED,
            reason="BG415A draft declarations are not live customs submissions.",
        )
    )
    source_references: tuple[str, ...] = Field(default_factory=tuple)


class Bg415ADraftDeclaration(Bg415ABaseModel):
    """Complete BG415A draft declaration before XML writer mapping."""

    schema_profile: Bg415ASchemaProfile = Field(default_factory=Bg415ASchemaProfile)
    warnings: tuple[Bg415ADraftWarning, ...] = Field(default_factory=tuple)
    message_header: Bg415AMessageHeader
    dechea: Bg415ADecHea = Field(alias="DECHEA")
    parties: Bg415AParties
    customs_offices: Bg415ACustomsOffices
    goods_shipment: Bg415AGoodsShipment
    draft_scope: Bg415ADraftScope = Field(default_factory=Bg415ADraftScope)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _validate_totals(self) -> Self:
        goods_item_count = len(self.goods_shipment.goods_items)
        if self.dechea.total_number_of_items != goods_item_count:
            raise ValueError("DECHEA total_number_of_items must match goods shipment goods_items")
        return self


def dump_bg415a_draft_declaration_json(declaration: Bg415ADraftDeclaration) -> str:
    """Serialize a BG415A draft declaration to deterministic JSON."""

    payload = declaration.model_dump(mode="json", by_alias=True)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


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


def _reject_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("Decimal fields must not be populated from float values")
    return value
