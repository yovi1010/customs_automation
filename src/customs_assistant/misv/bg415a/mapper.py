"""Map BATCH declaration export data into the BG415A draft model."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date  # noqa: TC003 - Pydantic resolves annotations at runtime.
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from customs_assistant.core.countries import normalize_country_code
from customs_assistant.misv.bg415a.codes import bg415a_country_code, bg415a_package_type
from customs_assistant.misv.bg415a.metadata_profile import (
    Bg415AMetadataIssue,
    Bg415AMetadataProfile,
    Bg415AMetadataProfileResult,
)
from customs_assistant.misv.bg415a.models import (
    Bg415AAdditionalProcedure,
    Bg415ACommodityCode,
    Bg415ACustomsOffice,
    Bg415ACustomsOffices,
    Bg415ADecHea,
    Bg415ADeliveryTerms,
    Bg415ADocumentGroup,
    Bg415ADocumentGroupType,
    Bg415ADraftCheckStatus,
    Bg415ADraftDeclaration,
    Bg415ADraftScope,
    Bg415ADraftScopeItem,
    Bg415ADraftWarning,
    Bg415AGoodsItem,
    Bg415AGoodsLocation,
    Bg415AGoodsMeasures,
    Bg415AGoodsShipment,
    Bg415AInvoiceLine,
    Bg415AItemDocumentReference,
    Bg415AOrigin,
    Bg415AOriginClaimType,
    Bg415APackaging,
    Bg415AParties,
    Bg415AParty,
    Bg415APartyRole,
    Bg415AProcedure,
    Bg415ASchemaProfile,
    Bg415ATransport,
)

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_export import (
        DeclarationExportPackage,
        DeclarationFieldMapEntry,
    )
    from customs_assistant.batch.declaration_lines import (
        DeclarationDocumentReference,
        NormalizedDeclarationLine,
    )

_APOSTROPHE_GROUP_SEPARATOR = "\u2019"
_NUMERIC_SEPARATORS = frozenset({".", ",", "'", _APOSTROPHE_GROUP_SEPARATOR})
_DECIMAL_CONTEXT_TOKENS = frozenset(
    {
        "BGN",
        "CT",
        "CTN",
        "EUR",
        "GBP",
        "KG",
        "KGM",
        "KGS",
        "LB",
        "LBS",
        "PK",
        "PCE",
        "PC",
        "PCS",
        "USD",
    }
)
_DECIMAL_CONTEXT_SYMBOLS = frozenset({"\u20ac", "$", "\u00a3"})


class Bg415AMapperBaseModel(BaseModel):
    """Base model for deterministic BG415A mapper contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("source_references", mode="before", check_fields=False)
    @classmethod
    def _clean_source_references(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415AMappingIssue(Bg415AMapperBaseModel):
    """Reviewer-facing mapper gap or warning."""

    issue_id: str
    severity: Literal["warning", "blocking"]
    field_key: str
    message: str
    line_id: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("issue_id", "field_key", "message", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("line_id", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AProcedureMapping(Bg415AMapperBaseModel):
    """Procedure metadata supplied to the mapper for BG415A goods items."""

    requested_procedure: str
    previous_procedure: str
    additional_procedures: tuple[str, ...] = Field(min_length=1)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("requested_procedure", "previous_procedure", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("additional_procedures", mode="before")
    @classmethod
    def _additional_procedures(cls, value: object) -> tuple[str, ...]:
        cleaned = _clean_string_tuple(value)
        if not cleaned:
            raise ValueError("additional_procedures must not be empty")
        return cleaned


class Bg415ADocumentMapping(Bg415AMapperBaseModel):
    """Customs document group evidence available to the BG415A mapper."""

    group_type: Bg415ADocumentGroupType
    type_code: str
    reference: str
    document_id: str | None = None
    document_date: date | None = None
    line_id: str | None = None
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("type_code", "reference", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("document_id", "line_id", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AMappingContext(Bg415AMapperBaseModel):
    """Supplemental BG415A metadata not present on normalized BATCH lines."""

    shipment_id: str | None = None
    lodging_office_country: str | None = None
    parties: Bg415AParties | None = None
    default_procedure: Bg415AProcedureMapping | None = None
    procedure_by_line: dict[str, Bg415AProcedureMapping] = Field(default_factory=dict)
    document_groups: tuple[Bg415ADocumentMapping, ...] = Field(default_factory=tuple)
    delivery_terms: Bg415ADeliveryTerms | None = None
    transport: Bg415ATransport | None = None
    goods_location: Bg415AGoodsLocation | None = None
    country_of_dispatch: str | None = None
    warnings: tuple[Bg415ADraftWarning, ...] = Field(default_factory=tuple)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("shipment_id", "lodging_office_country", "country_of_dispatch", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AMappingResult(Bg415AMapperBaseModel):
    """BG415A mapper output plus non-invented data gaps."""

    declaration: Bg415ADraftDeclaration | None = None
    issues: tuple[Bg415AMappingIssue, ...] = Field(default_factory=tuple)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @property
    def blocking_issues(self) -> tuple[Bg415AMappingIssue, ...]:
        """Return issues that prevent a valid BG415A draft model."""

        return tuple(issue for issue in self.issues if issue.severity == "blocking")


@dataclass(frozen=True)
class _LineInput:
    line_id: str
    source_line_id: str | None
    description: str | None
    commodity_code: str | None
    gross_mass: object | None
    net_mass: object | None
    package_count: object | None
    package_type: str | None
    package_marks: str | None
    invoice_value: object | None
    currency: str | None
    quantity: object | None
    quantity_unit: str | None
    origin_country: str | None
    origin_claim_type: Bg415AOriginClaimType
    origin_evidence_document_refs: tuple[str, ...]
    document_references: tuple[DeclarationDocumentReference, ...]
    source_references: tuple[str, ...]


def map_batch_to_bg415a_draft_declaration(
    *,
    metadata_profile: Bg415AMetadataProfile | Bg415AMetadataProfileResult,
    lines: Sequence[NormalizedDeclarationLine] | None = None,
    export_package: DeclarationExportPackage | None = None,
    context: Bg415AMappingContext | None = None,
) -> Bg415AMappingResult:
    """Map BATCH declaration data into a BG415A local draft declaration.

    Args:
        metadata_profile: Loaded BG415A metadata profile, or profile load result
            carrying blocking metadata issues.
        lines: Normalized declaration lines when available.
        export_package: Declaration-ready export package fallback. Package-only
            mapping preserves available export fields but reports gaps for data
            not carried by the package contract, such as packaging.
        context: Supplemental procedure, document, party, and shipment metadata.

    Returns:
        Mapping result containing a draft declaration when all required model
        fields are present, and explicit issues for missing or unsupported data.
    """

    mapping_context = context or Bg415AMappingContext()
    profile, metadata_issues = _metadata_profile(metadata_profile)
    issues = list(metadata_issues)
    source_references = list(_metadata_source_references(metadata_profile))
    source_references.extend(mapping_context.source_references)
    if export_package is not None:
        source_references.append(f"declaration_export_package:{export_package.manifest.declaration_id}")

    if profile is None:
        return _result(None, issues, source_references)

    line_inputs = _line_inputs(lines=lines, export_package=export_package)
    if not line_inputs:
        issues.append(
            _issue(
                issue_id="bg415a_mapper_missing_lines",
                field_key="lines",
                message="At least one declaration line is required for BG415A goods items.",
            )
        )
        return _result(None, issues, source_references)

    goods_items: list[Bg415AGoodsItem] = []
    total_gross_mass = Decimal("0")
    total_net_mass: Decimal | None = Decimal("0")
    total_packages = 0
    invoice_entries: list[_InvoiceTotalEntry] = []
    saw_net_mass = False
    saw_package_count = False

    for index, line in enumerate(line_inputs, start=1):
        item, item_issues, item_totals = _goods_item(index, line, profile, mapping_context)
        issues.extend(item_issues)
        if item is None:
            continue
        goods_items.append(item)
        total_gross_mass += item_totals.gross_mass
        if item_totals.net_mass is not None:
            saw_net_mass = True
            total_net_mass = (total_net_mass or Decimal("0")) + item_totals.net_mass
        invoice_entries.append(
            _InvoiceTotalEntry(
                amount=item_totals.invoice_value,
                currency=line.currency,
                source_references=line.source_references,
            )
        )
        if item_totals.package_count is not None:
            saw_package_count = True
            total_packages += item_totals.package_count

    parties, party_issues = _parties(profile, mapping_context)
    issues.extend(party_issues)
    if _has_blocking_issues(issues):
        return _result(None, issues, source_references)
    if parties is None:
        raise AssertionError("blocking party issues must prevent declaration construction")
    total_amount = _complete_invoice_total(
        invoice_entries,
        invoice_currency=profile.declaration_metadata.invoice_currency,
    )
    if total_amount is None:
        issues.append(
            _warning(
                issue_id="bg415a_mapper_invoice_total_unavailable",
                field_key="DECHEA.total_amount_invoiced",
                message=(
                    "Total invoice amount is omitted because every invoice line must "
                    "have a known amount in the declaration invoice currency."
                ),
                source_references=tuple(
                    reference
                    for entry in invoice_entries
                    for reference in entry.source_references
                ),
            )
        )

    dechea = Bg415ADecHea(
        declaration_code=profile.declaration_metadata.declaration_code,
        lrn=profile.declaration_metadata.lrn,
        declaration_type=profile.declaration_metadata.declaration_type,
        additional_declaration_type=profile.declaration_metadata.additional_declaration_type,
        total_amount_invoiced=total_amount,
        invoice_currency=profile.declaration_metadata.invoice_currency,
        total_gross_mass_kg=total_gross_mass,
        total_net_mass_kg=total_net_mass if saw_net_mass else None,
        total_number_of_items=len(goods_items),
        total_packages=total_packages if saw_package_count else None,
        source_references=_dedupe(
            [
                *profile.declaration_metadata.source_references,
                *mapping_context.source_references,
            ]
        ),
    )
    declaration = Bg415ADraftDeclaration(
        schema_profile=Bg415ASchemaProfile(
            misv_schema_version=profile.misv_schema_version,
            profile=profile.profile,
            declaration_profile=profile.declaration_profile,
            catalog_id=profile.catalog_id,
            mode=profile.mode,
            submission_status=profile.submission_status,
            not_for_submission=profile.not_for_submission,
            source_references=profile.source_references,
        ),
        warnings=mapping_context.warnings,
        message_header=profile.message_header,
        DECHEA=dechea,
        parties=parties,
        customs_offices=Bg415ACustomsOffices(
            lodging_office=Bg415ACustomsOffice(
                office_type="lodging",
                code=profile.declaration_metadata.lodging_office_code,
                country=mapping_context.lodging_office_country,
                source_references=profile.declaration_metadata.source_references,
            )
        ),
        goods_shipment=Bg415AGoodsShipment(
            shipment_id=_shipment_id(profile, export_package, mapping_context),
            delivery_terms=mapping_context.delivery_terms,
            transport=mapping_context.transport,
            goods_location=mapping_context.goods_location,
            previous_documents=_document_groups(mapping_context, None, Bg415ADocumentGroupType.PREVIOUS_DOCUMENT),
            supporting_documents=_document_groups(mapping_context, None, Bg415ADocumentGroupType.SUPPORTING_DOCUMENT),
            transport_documents=_document_groups(mapping_context, None, Bg415ADocumentGroupType.TRANSPORT_DOCUMENT),
            additional_references=_document_groups(mapping_context, None, Bg415ADocumentGroupType.ADDITIONAL_REFERENCE),
            additional_information=_document_groups(mapping_context, None, Bg415ADocumentGroupType.ADDITIONAL_INFORMATION),
            goods_items=tuple(goods_items),
            source_references=_dedupe(source_references),
        ),
        draft_scope=_draft_scope(profile),
        source_references=_dedupe(source_references),
    )
    return _result(declaration, issues, source_references)


@dataclass(frozen=True)
class _ItemTotals:
    gross_mass: Decimal
    net_mass: Decimal | None
    invoice_value: Decimal | None
    package_count: int | None


@dataclass(frozen=True)
class _InvoiceTotalEntry:
    """One invoice value/currency pair used for declaration-level aggregation."""

    amount: Decimal | None
    currency: str | None
    source_references: tuple[str, ...]


def _goods_item(
    index: int,
    line: _LineInput,
    profile: Bg415AMetadataProfile,
    context: Bg415AMappingContext,
) -> tuple[Bg415AGoodsItem | None, list[Bg415AMappingIssue], _ItemTotals]:
    issues: list[Bg415AMappingIssue] = []
    line_refs = _line_source_references(line)
    description = _required_line_text(line.description, "line.description", line, issues)
    commodity = _commodity(line, issues)
    gross_mass = _required_decimal(line.gross_mass, "line.gross_mass", line, issues)
    net_mass = _optional_decimal(line.net_mass, "line.net_mass", line, issues)
    package_type = _required_line_text(bg415a_package_type(line.package_type), "line.package_type", line, issues)
    package_count = _optional_int(line.package_count, "line.package_count", line, issues)
    invoice_value = _required_decimal(line.invoice_value, "line.value", line, issues)
    quantity = _optional_decimal(line.quantity, "line.quantity", line, issues)
    origin_country = _required_line_text(bg415a_country_code(line.origin_country), "line.origin_country", line, issues)
    procedure_mapping = context.procedure_by_line.get(line.line_id) or context.default_procedure
    if procedure_mapping is None:
        issues.append(
            _line_issue(
                line,
                "line.procedure",
                "BG415A Procedure metadata is required for each goods item.",
            )
        )
    if issues:
        return None, issues, _ItemTotals(
            gross_mass=gross_mass or Decimal("0"),
            net_mass=net_mass,
            invoice_value=invoice_value,
            package_count=package_count,
        )

    if (
        description is None
        or commodity is None
        or gross_mass is None
        or package_type is None
        or invoice_value is None
        or origin_country is None
        or procedure_mapping is None
    ):
        raise AssertionError("blocking line issues must prevent item construction")

    item = Bg415AGoodsItem(
        goods_item_no=index,
        line_id=line.line_id,
        description=description,
        commodity=commodity,
        measures=Bg415AGoodsMeasures(
            gross_mass_kg=gross_mass,
            net_mass_kg=net_mass,
            source_references=line_refs,
        ),
        packages=(
            Bg415APackaging(
                type_of_packages=package_type,
                number_of_packages=package_count,
                shipping_marks=line.package_marks,
                source_references=line_refs,
            ),
        ),
        invoice_line=Bg415AInvoiceLine(
            value=invoice_value,
            currency=line.currency or profile.declaration_metadata.invoice_currency,
            line_number=str(index),
            quantity=quantity,
            quantity_unit=line.quantity_unit,
            source_references=line_refs,
        ),
        origin=Bg415AOrigin(
            country=origin_country,
            claim_type=line.origin_claim_type,
            evidence_document_refs=line.origin_evidence_document_refs,
            source_references=line_refs,
        ),
        procedure=Bg415AProcedure(
            requested_procedure=procedure_mapping.requested_procedure,
            previous_procedure=procedure_mapping.previous_procedure,
            additional_procedures=tuple(
                Bg415AAdditionalProcedure(
                    code=code,
                    source_references=procedure_mapping.source_references,
                )
                for code in procedure_mapping.additional_procedures
            ),
            source_references=procedure_mapping.source_references,
        ),
        country_of_dispatch=_iso2_dispatch_country(context.country_of_dispatch),
        document_references=_item_document_references(line),
        previous_documents=_document_groups(context, line.line_id, Bg415ADocumentGroupType.PREVIOUS_DOCUMENT),
        supporting_documents=_document_groups(context, line.line_id, Bg415ADocumentGroupType.SUPPORTING_DOCUMENT),
        transport_documents=_document_groups(context, line.line_id, Bg415ADocumentGroupType.TRANSPORT_DOCUMENT),
        additional_references=_document_groups(context, line.line_id, Bg415ADocumentGroupType.ADDITIONAL_REFERENCE),
        additional_information=_document_groups(context, line.line_id, Bg415ADocumentGroupType.ADDITIONAL_INFORMATION),
        source_references=line_refs,
    )
    return item, issues, _ItemTotals(
        gross_mass=gross_mass,
        net_mass=net_mass,
        invoice_value=invoice_value,
        package_count=package_count,
    )


def _metadata_profile(
    metadata_profile: Bg415AMetadataProfile | Bg415AMetadataProfileResult,
) -> tuple[Bg415AMetadataProfile | None, list[Bg415AMappingIssue]]:
    if isinstance(metadata_profile, Bg415AMetadataProfile):
        return metadata_profile, []
    issues = [_metadata_issue(issue) for issue in metadata_profile.issues]
    return metadata_profile.profile, issues


def _metadata_issue(issue: Bg415AMetadataIssue) -> Bg415AMappingIssue:
    return Bg415AMappingIssue(
        issue_id=f"bg415a_mapper_{issue.issue_id}",
        severity="blocking" if issue.severity == "blocking" else "warning",
        field_key=issue.field_key,
        message=issue.message,
        source_references=issue.source_references,
    )


def _metadata_source_references(
    metadata_profile: Bg415AMetadataProfile | Bg415AMetadataProfileResult,
) -> tuple[str, ...]:
    if isinstance(metadata_profile, Bg415AMetadataProfile):
        return metadata_profile.source_references
    return metadata_profile.source_references


def _line_inputs(
    *,
    lines: Sequence[NormalizedDeclarationLine] | None,
    export_package: DeclarationExportPackage | None,
) -> list[_LineInput]:
    if lines is not None:
        return [_line_input_from_normalized(line) for line in lines]
    if export_package is not None:
        return _line_inputs_from_package(export_package)
    return []


def _line_input_from_normalized(line: NormalizedDeclarationLine) -> _LineInput:
    source_refs = [
        f"normalized_line:{line.line_id}",
        f"source_line:{line.source_line_id}",
        *_reference_texts(line.document_references),
    ]
    return _LineInput(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        commodity_code=line.hs_code,
        gross_mass=line.gross_mass,
        net_mass=line.net_mass,
        package_count=line.package_count,
        package_type=line.package_type,
        package_marks=None,
        invoice_value=line.value,
        currency=line.currency,
        quantity=line.quantity,
        quantity_unit=line.unit,
        origin_country=line.origin_country,
        origin_claim_type=Bg415AOriginClaimType.NON_PREFERENTIAL,
        origin_evidence_document_refs=_origin_document_refs(line.document_references),
        document_references=tuple(line.document_references),
        source_references=_dedupe(source_refs),
    )


def _line_inputs_from_package(export_package: DeclarationExportPackage) -> list[_LineInput]:
    entries_by_line: dict[str, list[DeclarationFieldMapEntry]] = {}
    for entry in export_package.field_map:
        if entry.line_id is None:
            continue
        entries_by_line.setdefault(entry.line_id, []).append(entry)
    ordered_line_ids = _package_line_order(export_package, entries_by_line)
    return [_line_input_from_field_map(line_id, entries_by_line[line_id]) for line_id in ordered_line_ids]


def _package_line_order(
    export_package: DeclarationExportPackage,
    entries_by_line: dict[str, list[DeclarationFieldMapEntry]],
) -> list[str]:
    order = {
        item.line_id: item.item_number
        for item in export_package.sad_shape.line_items
    }
    return sorted(entries_by_line, key=lambda line_id: (order.get(line_id, 10_000), line_id))


def _line_input_from_field_map(
    line_id: str,
    entries: list[DeclarationFieldMapEntry],
) -> _LineInput:
    values = {entry.source_path: entry.value for entry in entries}
    evidence_refs = _dedupe(ref for entry in entries for ref in entry.evidence_refs)
    return _LineInput(
        line_id=line_id,
        source_line_id=None,
        description=values.get("line.description"),
        commodity_code=values.get("classification.approval"),
        gross_mass=values.get("line.gross_mass"),
        net_mass=values.get("line.net_mass"),
        package_count=None,
        package_type=None,
        package_marks=None,
        invoice_value=values.get("line.value"),
        currency=values.get("line.currency"),
        quantity=None,
        quantity_unit=None,
        origin_country=values.get("line.origin_country"),
        origin_claim_type=Bg415AOriginClaimType.NON_PREFERENTIAL,
        origin_evidence_document_refs=(),
        document_references=(),
        source_references=_dedupe([f"declaration_export_field_map:{line_id}", *evidence_refs]),
    )


def _commodity(line: _LineInput, issues: list[Bg415AMappingIssue]) -> Bg415ACommodityCode | None:
    code = _digits(line.commodity_code)
    if len(code) != 10:
        issues.append(
            _line_issue(
                line,
                "line.commodity_code",
                "A 10-digit TARIC commodity code is required to populate HS6, CN2, and TARIC2.",
            )
        )
        return None
    return Bg415ACommodityCode(
        harmonized_system_subheading_code=code[:6],
        combined_nomenclature_code=code[6:8],
        taric_code=code[8:10],
        candidate_tariff_code=code,
        candidate_taric_code=code,
        source_references=_line_source_references(line),
    )


def _parties(
    profile: Bg415AMetadataProfile,
    context: Bg415AMappingContext,
) -> tuple[Bg415AParties | None, list[Bg415AMappingIssue]]:
    if context.parties is not None:
        return context.parties, []
    issues: list[Bg415AMappingIssue] = []
    party_metadata = profile.party_metadata
    declarant = _party(Bg415APartyRole.DECLARANT, party_metadata.declarant_tin, issues)
    importer = _party(Bg415APartyRole.IMPORTER, party_metadata.importer_tin, issues)
    exporter = _party(Bg415APartyRole.EXPORTER, party_metadata.exporter_tin, issues)
    if declarant is None or importer is None or exporter is None:
        return None, issues
    return Bg415AParties(
        declarant=declarant,
        importer=importer,
        exporter=exporter,
        source_references=party_metadata.source_references,
    ), issues


def _party(
    role: Bg415APartyRole,
    tin: str | None,
    issues: list[Bg415AMappingIssue],
) -> Bg415AParty | None:
    if tin is None:
        issues.append(
            _issue(
                issue_id=f"bg415a_mapper_missing_{role.value}_tin",
                field_key=f"party_metadata.{role.value}_tin",
                message=f"BG415A {role.value} party metadata must include a TIN, EORI, or name.",
            )
        )
        return None
    return Bg415AParty(role=role, tin=tin)


def _draft_scope(profile: Bg415AMetadataProfile) -> Bg415ADraftScope:
    draft_scope = profile.draft_scope
    return Bg415ADraftScope(
        xml_signature=_scope_item(
            "xml_signature",
            draft_scope.xml_signature,
            "XML digital signature remains out of scope for the local BG415A draft.",
        ),
        authorization_request_8f=_scope_item(
            "authorization_request_8f",
            draft_scope.authorization_request_8f,
            "Authorization request 8f is deferred unless supplied by a later workflow.",
        ),
        guarantee=_scope_item(
            "guarantee",
            draft_scope.guarantee,
            "Guarantee requirements are not checked by the BG415A mapper.",
        ),
        taric_enrichment=_scope_item(
            "taric_enrichment",
            draft_scope.taric_enrichment,
            "TARIC enrichment is not checked by the BG415A mapper.",
        ),
        ntm_enrichment=_scope_item(
            "ntm_enrichment",
            draft_scope.ntm_enrichment,
            "NTM enrichment is not checked by the BG415A mapper.",
        ),
        live_submission=_scope_item(
            "live_submission",
            draft_scope.live_submission,
            "BG415A mapper output is a local draft and is not a live submission.",
        ),
        source_references=draft_scope.source_references,
    )


def _scope_item(
    area: str,
    status: Bg415ADraftCheckStatus,
    reason: str,
) -> Bg415ADraftScopeItem:
    return Bg415ADraftScopeItem(area=area, status=status, reason=reason)


def _shipment_id(
    profile: Bg415AMetadataProfile,
    export_package: DeclarationExportPackage | None,
    context: Bg415AMappingContext,
) -> str:
    if context.shipment_id is not None:
        return context.shipment_id
    if export_package is not None:
        return export_package.manifest.declaration_id
    return profile.batch_id or profile.declaration_metadata.lrn


def _document_groups(
    context: Bg415AMappingContext,
    line_id: str | None,
    group_type: Bg415ADocumentGroupType,
) -> tuple[Bg415ADocumentGroup, ...]:
    return tuple(
        Bg415ADocumentGroup(
            group_type=document.group_type,
            type_code=document.type_code,
            reference=document.reference,
            document_id=document.document_id,
            document_date=document.document_date,
            source_references=document.source_references,
        )
        for document in context.document_groups
        if document.line_id == line_id and document.group_type is group_type
    )


def _item_document_references(line: _LineInput) -> tuple[Bg415AItemDocumentReference, ...]:
    fields_by_document: dict[str, list[str]] = {}
    for reference in line.document_references:
        if not reference.source_document or not reference.field_path:
            continue
        fields_by_document.setdefault(reference.source_document, []).append(reference.field_path)
    return tuple(
        Bg415AItemDocumentReference(
            document_id=document_id,
            field_keys=tuple(_dedupe(field_keys)),
            source_references=_line_source_references(line),
        )
        for document_id, field_keys in sorted(fields_by_document.items())
    )


def _required_line_text(
    value: str | None,
    field_key: str,
    line: _LineInput,
    issues: list[Bg415AMappingIssue],
) -> str | None:
    text = _clean_optional_string(value)
    if text is None:
        issues.append(_line_issue(line, field_key, f"BG415A requires {field_key} for each goods item."))
    return text


def _required_decimal(
    value: object | None,
    field_key: str,
    line: _LineInput,
    issues: list[Bg415AMappingIssue],
) -> Decimal | None:
    decimal_value = _decimal_value(value)
    if decimal_value is None:
        issues.append(_line_issue(line, field_key, f"BG415A requires a decimal value for {field_key}."))
    return decimal_value


def _optional_decimal(
    value: object | None,
    field_key: str,
    line: _LineInput,
    issues: list[Bg415AMappingIssue],
) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    decimal_value = _decimal_value(value)
    if decimal_value is None:
        issues.append(_line_issue(line, field_key, f"Could not parse decimal value for {field_key}."))
    return decimal_value


def _optional_int(
    value: object | None,
    field_key: str,
    line: _LineInput,
    issues: list[Bg415AMappingIssue],
) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    decimal_value = _decimal_value(value)
    if decimal_value is None:
        issues.append(_line_issue(line, field_key, f"Could not parse integer value for {field_key}."))
        return None
    if decimal_value != decimal_value.to_integral_value():
        issues.append(_line_issue(line, field_key, f"Package count for {field_key} must be an integer."))
        return None
    return int(decimal_value)


def _decimal_value(value: object | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    text = str(value).strip()
    if not text:
        return None
    numeric_text = _decimal_numeric_text(text)
    if numeric_text is None:
        return None
    normalized = _normalize_decimal_text(numeric_text)
    if normalized is None:
        return None
    try:
        return Decimal(normalized)
    except InvalidOperation:
        return None


def _decimal_numeric_text(value: str) -> str | None:
    text = value.replace("\u00a0", " ").replace("\u202f", " ").strip()
    if not text:
        return None
    tokens = text.split()
    if len(tokens) == 1:
        token = tokens[0]
        return token if _numeric_fragment(token) else None
    if _context_token(tokens[0]) and all(_numeric_fragment(token) for token in tokens[1:]):
        return "".join(tokens[1:])
    if _context_token(tokens[-1]) and all(_numeric_fragment(token) for token in tokens[:-1]):
        return "".join(tokens[:-1])
    if all(_numeric_fragment(token) for token in tokens):
        return "".join(tokens)
    return None


def _normalize_decimal_text(value: str) -> str | None:
    text = value.replace("'", "").replace(_APOSTROPHE_GROUP_SEPARATOR, "").strip()
    if not text:
        return None
    sign = ""
    if text[0] in {"+", "-"}:
        sign = text[0]
        text = text[1:]
    if not text or any(character not in "0123456789.," for character in text):
        return None
    if text.isdigit():
        return f"{sign}{text}"

    dots = text.count(".")
    commas = text.count(",")
    if dots and commas:
        return _normalize_mixed_decimal_separators(text, sign)
    if dots:
        return _normalize_single_separator_decimal(text, sign, ".")
    if commas:
        return _normalize_single_separator_decimal(text, sign, ",")
    return None


def _normalize_mixed_decimal_separators(value: str, sign: str) -> str | None:
    dot_index = value.rfind(".")
    comma_index = value.rfind(",")
    decimal_separator = "." if dot_index > comma_index else ","
    grouping_separator = "," if decimal_separator == "." else "."
    integer_part, fractional_part = value.rsplit(decimal_separator, 1)
    if not fractional_part.isdigit():
        return None
    if not _valid_grouped_integer(integer_part, grouping_separator):
        return None
    return f"{sign}{integer_part.replace(grouping_separator, '')}.{fractional_part}"


def _normalize_single_separator_decimal(value: str, sign: str, separator: str) -> str | None:
    separator_count = value.count(separator)
    if separator_count > 1:
        if not _valid_grouped_integer(value, separator):
            return None
        return f"{sign}{value.replace(separator, '')}"

    integer_part, fractional_part = value.split(separator, 1)
    if not integer_part.isdigit() or not fractional_part.isdigit():
        return None
    if separator == "," and len(fractional_part) == 3 and len(integer_part) <= 3:
        return None
    return f"{sign}{integer_part}.{fractional_part}"


def _valid_grouped_integer(value: str, separator: str) -> bool:
    groups = value.split(separator)
    if len(groups) <= 1:
        return value.isdigit()
    first, *rest = groups
    return (
        first.isdigit()
        and 1 <= len(first) <= 3
        and all(group.isdigit() and len(group) == 3 for group in rest)
    )


def _numeric_fragment(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    sign_count = text.count("+") + text.count("-")
    if sign_count > 1:
        return False
    if sign_count == 1 and text[0] not in {"+", "-"}:
        return False
    return any(character.isdigit() for character in text) and all(
        character.isdigit() or character in _NUMERIC_SEPARATORS or character in {"+", "-"}
        for character in text
    )


def _context_token(value: str) -> bool:
    text = value.strip().strip(":").upper()
    return text in _DECIMAL_CONTEXT_TOKENS or text in _DECIMAL_CONTEXT_SYMBOLS


def _origin_document_refs(references: Sequence[DeclarationDocumentReference]) -> tuple[str, ...]:
    return tuple(
        _dedupe(
            reference.source_document
            for reference in references
            if reference.source_document
            and "origin" in reference.field_path.casefold()
        )
    )


def _reference_texts(references: Sequence[DeclarationDocumentReference]) -> list[str]:
    return [_reference_text(reference) for reference in references if _reference_text(reference)]


def _reference_text(reference: DeclarationDocumentReference) -> str:
    parts = [
        reference.source_document,
        reference.field_path,
        f"p.{reference.page_number}" if reference.page_number is not None else "",
        f"row {reference.row_number}" if reference.row_number is not None else "",
        f"line {reference.line_number}" if reference.line_number is not None else "",
    ]
    return " ".join(part for part in parts if part)


def _line_source_references(line: _LineInput) -> tuple[str, ...]:
    return _dedupe(line.source_references)


def _line_issue(line: _LineInput, field_key: str, message: str) -> Bg415AMappingIssue:
    return _issue(
        issue_id=f"bg415a_mapper_missing_{line.line_id}_{field_key.replace('.', '_')}",
        field_key=field_key,
        message=message,
        line_id=line.line_id,
        source_references=line.source_references,
    )


def _issue(
    *,
    issue_id: str,
    field_key: str,
    message: str,
    line_id: str | None = None,
    source_references: Sequence[str] = (),
) -> Bg415AMappingIssue:
    return Bg415AMappingIssue(
        issue_id=issue_id,
        severity="blocking",
        field_key=field_key,
        line_id=line_id,
        message=message,
        source_references=tuple(source_references),
    )


def _warning(
    *,
    issue_id: str,
    field_key: str,
    message: str,
    source_references: Sequence[str] = (),
) -> Bg415AMappingIssue:
    return Bg415AMappingIssue(
        issue_id=issue_id,
        severity="warning",
        field_key=field_key,
        message=message,
        source_references=tuple(source_references),
    )


def _complete_invoice_total(
    entries: Sequence[_InvoiceTotalEntry],
    *,
    invoice_currency: str,
) -> Decimal | None:
    """Return a total only when every line has the declared invoice currency."""

    expected_currency = _currency_key(invoice_currency)
    if expected_currency is None or not entries:
        return None
    if any(entry.amount is None for entry in entries):
        return None
    if any(_currency_key(entry.currency) != expected_currency for entry in entries):
        return None
    return sum((entry.amount for entry in entries if entry.amount is not None), Decimal("0"))


def _currency_key(value: str | None) -> str | None:
    cleaned = _clean_optional_string(value)
    return cleaned.upper() if cleaned else None


def _result(
    declaration: Bg415ADraftDeclaration | None,
    issues: Sequence[Bg415AMappingIssue],
    source_references: Sequence[str],
) -> Bg415AMappingResult:
    return Bg415AMappingResult(
        declaration=declaration,
        issues=tuple(sorted(issues, key=_issue_sort_key)),
        source_references=_dedupe(source_references),
    )


def _issue_sort_key(issue: Bg415AMappingIssue) -> tuple[int, str, str, str]:
    return (
        0 if issue.severity == "blocking" else 1,
        issue.line_id or "",
        issue.field_key,
        issue.issue_id,
    )


def _has_blocking_issues(issues: Sequence[Bg415AMappingIssue]) -> bool:
    return any(issue.severity == "blocking" for issue in issues)


def _iso2_dispatch_country(value: str | None) -> str | None:
    """Return an ISO-2 dispatch country when the mapper was given one."""

    return normalize_country_code(value)


def _digits(value: object | None) -> str:
    if value is None:
        return ""
    return "".join(character for character in str(value) if character.isdigit())


def _clean_required_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("required field must be a string")
    stripped = value.strip()
    if not stripped:
        raise ValueError("required field must not be blank")
    return stripped


def _clean_optional_string(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return str(value).strip() or None
    stripped = value.strip()
    return stripped or None


def _clean_string_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    values = (value,) if isinstance(value, str) else value
    if not isinstance(values, Iterable):
        raise ValueError("string collection field must be iterable")
    return _dedupe(_clean_optional_string(item) for item in values)


def _dedupe(values: Iterable[object | None]) -> tuple[str, ...]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return tuple(deduped)
