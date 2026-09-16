"""Readiness gate for BG415A unsigned draft XML export."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from customs_assistant.misv.bg415a.field_catalog import (
    BG415A_WORKBOOK_SOURCE,
    Bg415AFieldCatalogEntry,
    get_bg415a_field_catalog,
)
from customs_assistant.misv.bg415a.models import (
    BG415A_MESSAGE_TYPE,
    Bg415ADraftCheckStatus,
    Bg415ADraftDeclaration,
)

if TYPE_CHECKING:
    from customs_assistant.misv.bg415a.mapper import (
        Bg415AMappingIssue,
        Bg415AMappingResult,
    )
    from customs_assistant.misv.bg415a.metadata_profile import (
        Bg415AMetadataIssue,
        Bg415AMetadataProfileResult,
    )

_LRN_PATTERN: Final = re.compile(r"^\d{15}H[09]\d{5}$")
_SUPPORTED_DECLARATION_CODES: Final = frozenset({"H1", "H2", "H3", "H4", "H5", "I1"})
_SUPPORTED_DECLARATION_TYPES: Final = frozenset({"IM", "CO"})


class Bg415AReadinessStatus(StrEnum):
    """Overall BG415A draft XML readiness state."""

    BLOCKED = "blocked"
    NEEDS_REVIEW = "needs_review"
    READY_FOR_DRAFT_EXPORT = "ready_for_draft_export"


class Bg415AReadinessIssueSeverity(StrEnum):
    """Reviewer-facing severity for one readiness issue."""

    BLOCKING = "blocking"
    NEEDS_REVIEW = "needs_review"
    INFO = "info"


class Bg415AReadinessIssueStatus(StrEnum):
    """Local check status for one readiness issue."""

    BLOCKED = "blocked"
    NEEDS_REVIEW = "needs_review"
    NOT_CHECKED = "not_checked"
    READY = "ready"


class Bg415AReadinessBaseModel(BaseModel):
    """Base model for BG415A readiness contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    @field_validator("source_provenance", "source_references", mode="before", check_fields=False)
    @classmethod
    def _clean_source_references(cls, value: object) -> tuple[str, ...]:
        return _clean_string_tuple(value)


class Bg415AReadinessIssue(Bg415AReadinessBaseModel):
    """One blocking or review-only BG415A readiness issue.

    Args:
        issue_id: Stable machine-readable issue identifier.
        severity: Reviewer-facing issue severity.
        status: Current local check status.
        status_impact: Overall readiness state caused by this issue.
        field_path: Model or XML field path affected by the issue.
        source_reference: MISV rule, XSD, workbook, or mapper source.
        message: Redacted human-readable issue description.
        suggested_reviewer_action: Action that a reviewer can take.
        source_provenance: Source references from mapper/model inputs where available.
        line_id: Optional declaration line identifier for item-level issues.
    """

    issue_id: str
    severity: Bg415AReadinessIssueSeverity
    status: Bg415AReadinessIssueStatus
    status_impact: Bg415AReadinessStatus
    field_path: str
    source_reference: str
    message: str
    suggested_reviewer_action: str
    source_provenance: tuple[str, ...] = Field(default_factory=tuple)
    line_id: str | None = None

    @field_validator(
        "issue_id",
        "field_path",
        "source_reference",
        "message",
        "suggested_reviewer_action",
        mode="before",
    )
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @field_validator("line_id", mode="before")
    @classmethod
    def _optional_text(cls, value: object) -> str | None:
        return _clean_optional_string(value)


class Bg415AReadinessNotChecked(Bg415AReadinessBaseModel):
    """Explicit not-checked state for BG415A rules outside this MVP gate."""

    schema_validation: Literal["not_checked"] = "not_checked"
    taric_enrichment: Literal["not_checked"] = "not_checked"
    ntm_enrichment: Literal["not_checked"] = "not_checked"
    workbook_dependent_rules: Literal["not_checked"] = "not_checked"
    supplementary_unit_rules: Literal["not_checked"] = "not_checked"
    document_code_conditions: Literal["not_checked"] = "not_checked"
    preference_additional_procedure_rules: Literal["not_checked"] = "not_checked"
    live_submission: Literal["not_checked"] = "not_checked"


class Bg415AReadinessResult(Bg415AReadinessBaseModel):
    """Deterministic readiness result for BG415A draft XML generation.

    Args:
        status: Overall readiness gate state.
        draft_xml_generation_status: Whether local draft XML generation is blocked.
        can_generate_xml: Flag later export services can use before XML download.
        can_generate_draft_xml: Backward-compatible draft XML generation flag.
        can_submit: Always false for unsigned local BG415A drafts.
        requires_acknowledgement: Whether a reviewer acknowledgement is required.
        review_required: Whether human review remains required.
        reason: Redacted reviewer-facing summary.
        issues: Deterministically ordered readiness issues.
        not_checked: Explicit not-checked scope markers.
        source_references: Source references inherited from inputs.
    """

    status: Bg415AReadinessStatus
    draft_xml_generation_status: Literal["ready", "blocked"]
    can_generate_xml: bool
    can_generate_draft_xml: bool
    can_submit: Literal[False] = False
    requires_acknowledgement: bool
    review_required: bool
    reason: str
    issues: tuple[Bg415AReadinessIssue, ...] = Field(default_factory=tuple)
    not_checked: Bg415AReadinessNotChecked = Field(default_factory=Bg415AReadinessNotChecked)
    source_references: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("reason", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> str:
        return _clean_required_string(value)

    @property
    def can_download(self) -> bool:
        """Return whether unsigned local draft XML may be generated."""

        return self.can_generate_draft_xml

    @property
    def blocking_issues(self) -> tuple[Bg415AReadinessIssue, ...]:
        """Return issues that block local draft XML generation."""

        return tuple(issue for issue in self.issues if issue.severity is Bg415AReadinessIssueSeverity.BLOCKING)

    @property
    def review_issues(self) -> tuple[Bg415AReadinessIssue, ...]:
        """Return issues that require explicit human acknowledgement."""

        return tuple(
            issue
            for issue in self.issues
            if issue.status_impact is Bg415AReadinessStatus.NEEDS_REVIEW
        )


def evaluate_bg415a_readiness(
    *,
    declaration: Bg415ADraftDeclaration | None = None,
    mapping_result: Bg415AMappingResult | None = None,
    metadata_result: Bg415AMetadataProfileResult | None = None,
) -> Bg415AReadinessResult:
    """Evaluate whether BG415A XML export is blocked, review-only, or ready.

    Args:
        declaration: Draft declaration to evaluate directly.
        mapping_result: Optional mapper output whose issues should be surfaced.
        metadata_result: Optional metadata profile result to evaluate before mapping.

    Returns:
        Deterministic BG415A readiness result for operator review.
    """

    issues: list[Bg415AReadinessIssue] = []
    source_references: list[str] = []

    if metadata_result is not None:
        source_references.extend(metadata_result.source_references)
        issues.extend(_metadata_issues(metadata_result.issues))

    if mapping_result is not None:
        source_references.extend(mapping_result.source_references)
        issues.extend(_mapper_issues(mapping_result.issues))
        if declaration is None:
            declaration = mapping_result.declaration

    if declaration is not None:
        source_references.extend(declaration.source_references)
        issues.extend(_declaration_issues(declaration))
        issues.extend(_standard_review_warnings(declaration))
    elif not issues:
        issues.append(_missing_declaration_issue(source_references))

    ordered_issues = tuple(sorted(_dedupe_issues(issues), key=_issue_sort_key))
    return _result(ordered_issues, source_references)


def _metadata_issues(
    issues: Sequence[Bg415AMetadataIssue],
) -> list[Bg415AReadinessIssue]:
    return [
        _issue(
            issue_id=issue.issue_id,
            severity=(
                Bg415AReadinessIssueSeverity.BLOCKING
                if issue.severity == "blocking"
                else Bg415AReadinessIssueSeverity.NEEDS_REVIEW
            ),
            status=(
                Bg415AReadinessIssueStatus.BLOCKED
                if issue.status == "blocked"
                else Bg415AReadinessIssueStatus.NEEDS_REVIEW
            ),
            status_impact=(
                Bg415AReadinessStatus.BLOCKED
                if issue.status == "blocked" or issue.severity == "blocking"
                else Bg415AReadinessStatus.NEEDS_REVIEW
            ),
            field_path=issue.xml_path or issue.field_key,
            source_reference=_source_reference(issue.xml_path) if issue.xml_path else issue.code,
            message=issue.message,
            suggested_reviewer_action=issue.suggested_reviewer_action,
            source_provenance=[*issue.source_references, *issue.document_refs],
        )
        for issue in issues
    ]


def _mapper_issues(
    issues: Sequence[Bg415AMappingIssue],
) -> list[Bg415AReadinessIssue]:
    readiness_issues: list[Bg415AReadinessIssue] = []
    for issue in issues:
        field_path = _MAPPER_FIELD_PATHS.get(issue.field_key, issue.field_key)
        blocking = issue.severity == "blocking"
        readiness_issues.append(
            _issue(
                issue_id=issue.issue_id,
                severity=(
                    Bg415AReadinessIssueSeverity.BLOCKING
                    if blocking
                    else Bg415AReadinessIssueSeverity.NEEDS_REVIEW
                ),
                status=(
                    Bg415AReadinessIssueStatus.BLOCKED
                    if blocking
                    else Bg415AReadinessIssueStatus.NEEDS_REVIEW
                ),
                status_impact=(
                    Bg415AReadinessStatus.BLOCKED
                    if blocking
                    else Bg415AReadinessStatus.NEEDS_REVIEW
                ),
                field_path=field_path,
                source_reference=(
                    _source_reference(field_path)
                    if field_path.startswith("BG415A/")
                    else "BGXML-06 mapper"
                ),
                message=issue.message,
                suggested_reviewer_action=_mapper_action(issue.field_key),
                source_provenance=issue.source_references,
                line_id=issue.line_id,
            )
        )
    return readiness_issues


def _declaration_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    issues: list[Bg415AReadinessIssue] = []
    issues.extend(_message_header_issues(declaration))
    issues.extend(_dechea_issues(declaration))
    issues.extend(_party_issues(declaration))
    issues.extend(_office_issues(declaration))
    issues.extend(_goods_item_issues(declaration))
    issues.extend(_mass_total_issues(declaration))
    return issues


def _message_header_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    header = getattr(declaration, "message_header", None)
    provenance = _source_refs(header) or _source_refs(declaration)
    issues: list[Bg415AReadinessIssue] = []
    for attr, field_path, label in _MESSAGE_HEADER_FIELDS:
        value = getattr(header, attr, None) if header is not None else None
        if not _present(value):
            issues.append(
                _blocking_issue(
                    issue_id=f"bg415a_readiness_missing_message_header_{attr}",
                    field_path=field_path,
                    message=f"Required BG415A message header field {label} is missing.",
                    suggested_reviewer_action=(
                        "Provide the missing synthetic message header metadata before draft XML generation."
                    ),
                    source_provenance=provenance,
                )
            )
    message_type = getattr(header, "message_type", None) if header is not None else None
    if _present(message_type) and message_type != BG415A_MESSAGE_TYPE:
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_invalid_message_type",
                field_path="BG415A/MessageType",
                message="BG415A readiness requires message type BG415A.",
                suggested_reviewer_action="Set the message type to BG415A for this draft profile.",
                source_provenance=provenance,
            )
        )
    sender = getattr(header, "sender", None) if header is not None else None
    if _present(sender) and str(sender) != "TRA.APP":
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_invalid_sender",
                field_path="BG415A/Sender",
                source_reference=f"workbook:{BG415A_WORKBOOK_SOURCE}:BG415A:row:7",
                message="BG415A Message sender must be TRA.APP.",
                suggested_reviewer_action="Set Message sender to TRA.APP.",
                source_provenance=provenance,
            )
        )
    recipient = getattr(header, "recipient", None) if header is not None else None
    if _present(recipient) and str(recipient) != "MISV.BG":
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_invalid_recipient",
                field_path="BG415A/Recipient",
                source_reference=f"workbook:{BG415A_WORKBOOK_SOURCE}:BG415A:row:9",
                message="BG415A Message recipient must be MISV.BG.",
                suggested_reviewer_action="Set Message recipient to MISV.BG.",
                source_provenance=provenance,
            )
        )
    recipient_code = getattr(header, "recipient_code", None) if header is not None else None
    lodging_office = getattr(getattr(declaration, "customs_offices", None), "lodging_office", None)
    lodging_code = getattr(lodging_office, "code", None)
    if _present(recipient_code) and _present(lodging_code) and str(recipient_code) != str(lodging_code):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_recipient_code_lodging_office_mismatch_rbg095",
                field_path="BG415A/RecipientCode",
                source_reference=f"workbook:{BG415A_WORKBOOK_SOURCE}:BG415A:row:10; rule:RBG095",
                message="RecipientCode must equal the customs office of lodging code.",
                suggested_reviewer_action="Use the reviewed lodging-office code as RecipientCode.",
                source_provenance=provenance,
            )
        )
    interchange_reference = (
        getattr(header, "interchange_control_reference", None) if header is not None else None
    )
    message_id = getattr(header, "message_id", None) if header is not None else None
    if _present(interchange_reference) and _present(message_id) and interchange_reference != message_id:
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_interchange_reference_message_id_mismatch",
                field_path="BG415A/IntConRef",
                source_reference=f"workbook:{BG415A_WORKBOOK_SOURCE}:BG415A:row:12",
                message="For BG415A, IntConRef must equal the current MessageId.",
                suggested_reviewer_action="Set IntConRef to the current MessageId.",
                source_provenance=provenance,
            )
        )
    return issues


def _dechea_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    dechea = getattr(declaration, "dechea", None)
    provenance = _source_refs(dechea) or _source_refs(declaration)
    issues: list[Bg415AReadinessIssue] = []
    for attr, field_path, label in _DECHEA_REQUIRED_FIELDS:
        value = getattr(dechea, attr, None) if dechea is not None else None
        if not _present(value):
            issues.append(
                _blocking_issue(
                    issue_id=f"bg415a_readiness_missing_dechea_{attr}",
                    field_path=field_path,
                    message=f"Required BG415A DECHEA field {label} is missing.",
                    suggested_reviewer_action=(
                        "Provide the missing declaration header metadata before draft XML generation."
                    ),
                    source_provenance=provenance,
                )
            )

    lrn = getattr(dechea, "lrn", None) if dechea is not None else None
    if _present(lrn) and not _valid_lrn(str(lrn)):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_invalid_lrn_rbg007",
                field_path="BG415A/DECHEA/Lrn",
                source_reference="rule:RBG007",
                message=(
                    "The LRN does not match the 22-character BG415A RBG007 structure."
                ),
                suggested_reviewer_action=(
                    "Provide YY + 13-digit operator identifier + H + channel 0/9 + 5-digit sequence."
                ),
                source_provenance=provenance,
            )
        )

    declaration_code = getattr(dechea, "declaration_code", None) if dechea is not None else None
    if _present(declaration_code) and str(declaration_code).upper() not in _SUPPORTED_DECLARATION_CODES:
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_invalid_declaration_code_rbg031",
                field_path="BG415A/DECHEA/DeclarationCode",
                source_reference="rule:RBG031",
                message="DeclarationCode must be one of H1, H2, H3, H4, H5, or I1.",
                suggested_reviewer_action=(
                    "Confirm the declaration code is valid for BG415A standard import draft export."
                ),
                source_provenance=provenance,
            )
        )

    declaration_type = getattr(dechea, "declaration_type", None) if dechea is not None else None
    if _present(declaration_type) and str(declaration_type).upper() not in _SUPPORTED_DECLARATION_TYPES:
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_invalid_declaration_type_rbg033",
                field_path="BG415A/DECHEA/DeclarationType",
                source_reference="rule:RBG033",
                message="DeclarationType must be IM or CO.",
                suggested_reviewer_action="Select the reviewed IM or CO declaration type.",
                source_provenance=provenance,
            )
        )

    total_gross = _decimal_value(
        getattr(dechea, "total_gross_mass_kg", None) if dechea is not None else None
    )
    if total_gross is not None and total_gross <= Decimal("0"):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_non_positive_total_gross_mass_rbg198",
                field_path="BG415A/DECHEA/TotalGrossMassKg",
                source_reference="rule:RBG198",
                message="BG415A total gross mass must be greater than zero.",
                suggested_reviewer_action="Correct the declaration total gross mass.",
                source_provenance=provenance,
            )
        )

    total_net = _decimal_value(
        getattr(dechea, "total_net_mass_kg", None) if dechea is not None else None
    )
    if total_net is not None and total_net <= Decimal("0"):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_non_positive_total_net_mass_rbg198",
                field_path="BG415A/DECHEA/TotalNetMassKg",
                source_reference="rule:RBG198",
                message="Populated BG415A total net mass must be greater than zero.",
                suggested_reviewer_action="Correct or remove the declaration total net mass.",
                source_provenance=provenance,
            )
        )

    total_items = getattr(dechea, "total_number_of_items", None) if dechea is not None else None
    if _present(total_items) and not _positive_integer(total_items):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_non_positive_total_items",
                field_path="BG415A/DECHEA/TotalNumberOfItems",
                message="BG415A total number of items must be greater than zero.",
                suggested_reviewer_action="Correct the declaration item count.",
                source_provenance=provenance,
            )
        )

    return issues


def _party_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    parties = getattr(declaration, "parties", None)
    issues: list[Bg415AReadinessIssue] = []
    declarant = getattr(parties, "declarant", None) if parties is not None else None
    importer = getattr(parties, "importer", None) if parties is not None else None
    if not _party_present(declarant):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_missing_declarant",
                field_path="BG415A/CUSDEC/DECLARANT",
                message="BG415A requires a declarant party with a TIN, EORI, or name.",
                suggested_reviewer_action="Provide declarant party metadata before draft XML generation.",
                source_provenance=_source_refs(parties),
            )
        )
    if not _party_present(importer):
        issues.append(
            _blocking_issue(
                issue_id="bg415a_readiness_missing_importer",
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER",
                message="BG415A requires an importer party with a TIN, EORI, or name.",
                suggested_reviewer_action="Provide importer party metadata before draft XML generation.",
                source_provenance=_source_refs(parties),
            )
        )
    return issues


def _office_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    offices = getattr(declaration, "customs_offices", None)
    lodging_office = getattr(offices, "lodging_office", None) if offices is not None else None
    if lodging_office is not None and _present(getattr(lodging_office, "code", None)):
        return []
    return [
        _blocking_issue(
            issue_id="bg415a_readiness_missing_lodging_office",
            field_path="BG415A/CUSDEC/LODGINGOFFICE",
            message="BG415A requires a customs office of lodging.",
            suggested_reviewer_action=(
                "Provide an eight-character lodging office code before draft XML generation."
            ),
            source_provenance=_source_refs(offices),
        )
    ]


def _goods_item_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    shipment = getattr(declaration, "goods_shipment", None)
    items = _goods_items(declaration)
    if not items:
        return [
            _blocking_issue(
                issue_id="bg415a_readiness_missing_goods_items",
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM",
                message="BG415A requires at least one goods item.",
                suggested_reviewer_action="Add one or more declaration goods items.",
                source_provenance=_source_refs(shipment),
            )
        ]

    issues: list[Bg415AReadinessIssue] = []
    for index, item in enumerate(items, start=1):
        issues.extend(_commodity_issues(item, index))
        issues.extend(_procedure_issues(item, index))
        issues.extend(_measure_issues(item, index))
        issues.extend(_packaging_issues(item, index))
    return issues


def _commodity_issues(item: object, index: int) -> list[Bg415AReadinessIssue]:
    commodity = getattr(item, "commodity", None)
    line_id = _line_id(item, index)
    provenance = _source_refs(commodity) or _source_refs(item)
    if commodity is None:
        return [
            _blocking_issue(
                issue_id=f"bg415a_readiness_missing_commodity_{_issue_token(line_id)}",
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity",
                message="BG415A requires a commodity group for each goods item.",
                suggested_reviewer_action="Provide a valid 10-digit TARIC commodity code split.",
                source_provenance=provenance,
                line_id=line_id,
            )
        ]

    hs6 = getattr(commodity, "harmonized_system_subheading_code", None)
    cn2 = getattr(commodity, "combined_nomenclature_code", None)
    taric2 = getattr(commodity, "taric_code", None)
    candidate = getattr(commodity, "candidate_taric_code", None) or getattr(
        commodity,
        "candidate_tariff_code",
        None,
    )
    split = f"{hs6 or ''}{cn2 or ''}{taric2 or ''}"
    invalid_split = not (
        _digits_exact(hs6, 6)
        and _digits_exact(cn2, 2)
        and _digits_exact(taric2, 2)
    )
    candidate_digits = _digits(candidate)
    if candidate_digits and len(candidate_digits) == 10 and candidate_digits != split:
        invalid_split = True

    if not invalid_split:
        return []
    return [
        _blocking_issue(
            issue_id=f"bg415a_readiness_invalid_commodity_code_{_issue_token(line_id)}",
            field_path=(
                "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/CommodityCode"
            ),
            message="The goods item commodity code cannot be split into HS6, CN2, and TARIC2.",
            suggested_reviewer_action=(
                "Provide a valid 10-digit TARIC code so HS6, CN2, and TARIC2 can be populated."
            ),
            source_provenance=provenance,
            line_id=line_id,
        )
    ]


def _procedure_issues(item: object, index: int) -> list[Bg415AReadinessIssue]:
    procedure = getattr(item, "procedure", None)
    line_id = _line_id(item, index)
    provenance = _source_refs(procedure) or _source_refs(item)
    if procedure is None:
        return [
            _blocking_issue(
                issue_id=f"bg415a_readiness_missing_procedure_{_issue_token(line_id)}",
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure",
                message="BG415A requires a procedure group for each goods item.",
                suggested_reviewer_action="Provide requested, previous, and additional procedure codes.",
                source_provenance=provenance,
                line_id=line_id,
            )
        ]

    issues: list[Bg415AReadinessIssue] = []
    for attr, field_path, label in _PROCEDURE_REQUIRED_FIELDS:
        if not _present(getattr(procedure, attr, None)):
            issues.append(
                _blocking_issue(
                    issue_id=f"bg415a_readiness_missing_{attr}_{_issue_token(line_id)}",
                    field_path=field_path,
                    message=f"BG415A requires {label} for each goods item.",
                    suggested_reviewer_action=f"Provide the missing {label}.",
                    source_provenance=provenance,
                    line_id=line_id,
                )
            )

    additional = tuple(getattr(procedure, "additional_procedures", ()) or ())
    if not additional:
        issues.append(
            _blocking_issue(
                issue_id=f"bg415a_readiness_missing_additional_procedure_{_issue_token(line_id)}",
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/AdditionalProcedure",
                message="BG415A requires at least one additional procedure code.",
                suggested_reviewer_action="Provide the applicable additional procedure code.",
                source_provenance=provenance,
                line_id=line_id,
            )
        )
    for additional_index, procedure_item in enumerate(additional, start=1):
        if not _present(getattr(procedure_item, "code", None)):
            issues.append(
                _blocking_issue(
                    issue_id=(
                        "bg415a_readiness_missing_additional_procedure_code_"
                        f"{_issue_token(line_id)}_{additional_index}"
                    ),
                    field_path=(
                        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/"
                        "AdditionalProcedure/additionalProcedure"
                    ),
                    message="BG415A additional procedure entries require a code.",
                    suggested_reviewer_action="Provide the missing additional procedure code.",
                    source_provenance=provenance,
                    line_id=line_id,
                )
            )
    return issues


def _measure_issues(item: object, index: int) -> list[Bg415AReadinessIssue]:
    measures = getattr(item, "measures", None)
    line_id = _line_id(item, index)
    provenance = _source_refs(measures) or _source_refs(item)
    if measures is None:
        return [
            _blocking_issue(
                issue_id=f"bg415a_readiness_missing_gross_mass_{_issue_token(line_id)}",
                field_path=(
                    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg"
                ),
                source_reference="rule:RBG198",
                message="BG415A requires a gross mass for each goods item.",
                suggested_reviewer_action="Provide a goods-item gross mass greater than zero.",
                source_provenance=provenance,
                line_id=line_id,
            )
        ]

    issues: list[Bg415AReadinessIssue] = []
    gross_mass = _decimal_value(getattr(measures, "gross_mass_kg", None))
    if gross_mass is None:
        issues.append(
            _blocking_issue(
                issue_id=f"bg415a_readiness_missing_gross_mass_{_issue_token(line_id)}",
                field_path=(
                    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg"
                ),
                source_reference="rule:RBG198",
                message="BG415A requires a gross mass for each goods item.",
                suggested_reviewer_action="Provide a goods-item gross mass greater than zero.",
                source_provenance=provenance,
                line_id=line_id,
            )
        )
    elif gross_mass <= Decimal("0"):
        issues.append(
            _blocking_issue(
                issue_id=f"bg415a_readiness_non_positive_gross_mass_{_issue_token(line_id)}",
                field_path=(
                    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg"
                ),
                source_reference="rule:RBG198",
                message="BG415A goods item gross mass must be greater than zero.",
                suggested_reviewer_action="Correct the goods-item gross mass.",
                source_provenance=provenance,
                line_id=line_id,
            )
        )

    net_mass = _decimal_value(getattr(measures, "net_mass_kg", None))
    if net_mass is not None and net_mass <= Decimal("0"):
        issues.append(
            _blocking_issue(
                issue_id=f"bg415a_readiness_non_positive_net_mass_{_issue_token(line_id)}",
                field_path=(
                    "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/NetMassKg"
                ),
                source_reference="rule:RBG198",
                message="Populated BG415A goods item net mass must be greater than zero.",
                suggested_reviewer_action="Correct or remove the goods-item net mass.",
                source_provenance=provenance,
                line_id=line_id,
            )
        )
    return issues


def _packaging_issues(item: object, index: int) -> list[Bg415AReadinessIssue]:
    line_id = _line_id(item, index)
    packages = tuple(getattr(item, "packages", ()) or ())
    provenance = _source_refs(item)
    if not packages:
        return [
            _blocking_issue(
                issue_id=f"bg415a_readiness_missing_packaging_{_issue_token(line_id)}",
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/PACKAGING",
                message="BG415A requires packaging for each goods item.",
                suggested_reviewer_action="Provide package type details for the goods item.",
                source_provenance=provenance,
                line_id=line_id,
            )
        ]

    issues: list[Bg415AReadinessIssue] = []
    for package_index, package in enumerate(packages, start=1):
        if _present(getattr(package, "type_of_packages", None)):
            continue
        issues.append(
            _blocking_issue(
                issue_id=(
                    "bg415a_readiness_missing_package_type_"
                    f"{_issue_token(line_id)}_{package_index}"
                ),
                field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/PACKAGING/TypeOfPackages",
                message="BG415A packaging entries require a package type.",
                suggested_reviewer_action="Provide the package type code for the goods item.",
                source_provenance=_source_refs(package) or provenance,
                line_id=line_id,
            )
        )
    return issues


def _mass_total_issues(declaration: Bg415ADraftDeclaration) -> list[Bg415AReadinessIssue]:
    dechea = getattr(declaration, "dechea", None)
    total_gross = _decimal_value(
        getattr(dechea, "total_gross_mass_kg", None) if dechea is not None else None
    )
    if total_gross is None:
        return []

    gross_values: list[Decimal] = []
    for item in _goods_items(declaration):
        measures = getattr(item, "measures", None)
        gross_mass = _decimal_value(
            getattr(measures, "gross_mass_kg", None) if measures is not None else None
        )
        if gross_mass is None:
            return []
        gross_values.append(gross_mass)

    if not gross_values or sum(gross_values, Decimal("0")) == total_gross:
        return []
    return [
        _blocking_issue(
            issue_id="bg415a_readiness_total_gross_mass_mismatch_rbg022",
            field_path="BG415A/DECHEA/TotalGrossMassKg",
            source_reference="rule:RBG022",
            message="BG415A total gross mass does not equal the goods-item gross mass sum.",
            suggested_reviewer_action="Correct the declaration total gross mass or the item masses.",
            source_provenance=_dedupe(
                [
                    *_source_refs(dechea),
                    *(
                        ref
                        for item in _goods_items(declaration)
                        for ref in _source_refs(getattr(item, "measures", None))
                    ),
                ]
            ),
        )
    ]


def _standard_review_warnings(
    declaration: Bg415ADraftDeclaration,
) -> list[Bg415AReadinessIssue]:
    provenance = _dedupe([*_source_refs(declaration), *_source_refs(getattr(declaration, "draft_scope", None))])
    warnings = [
        _review_issue(
            issue_id="bg415a_taric_ntm_not_checked",
            status=Bg415AReadinessIssueStatus.NOT_CHECKED,
            field_path="taric_ntm.enrichment",
            source_reference="BGXML-07 local readiness scope",
            message="Current TARIC measures and NTM enrichment have not been checked.",
            suggested_reviewer_action=(
                "Run TARIC and NTM enrichment before treating the declaration as filing-ready."
            ),
            source_provenance=provenance,
        ),
        _review_issue(
            issue_id="bg415a_workbook_dependent_rules_not_checked",
            status=Bg415AReadinessIssueStatus.NOT_CHECKED,
            field_path="BG415A",
            source_reference=f"workbook:{BG415A_WORKBOOK_SOURCE}:dependent-rules",
            message="Workbook-dependent BG415A rules are not fully automated in this MVP gate.",
            suggested_reviewer_action=(
                "Review dependent workbook rows manually or wait for later rule automation."
            ),
            source_provenance=provenance,
        ),
        _review_issue(
            issue_id="bg415a_supplementary_units_not_checked",
            status=Bg415AReadinessIssueStatus.NOT_CHECKED,
            field_path=(
                "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/"
                "GOODSMEASURE/SupplementaryUnits"
            ),
            source_reference="rule:CBG002",
            message="Supplementary units may be required for some commodity codes but are not checked.",
            suggested_reviewer_action=(
                "Review commodity measures and add supplementary units when required."
            ),
            source_provenance=provenance,
        ),
        _review_issue(
            issue_id="bg415a_document_code_conditions_not_checked_swv011_swv012",
            status=Bg415AReadinessIssueStatus.NOT_CHECKED,
            field_path="BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/SupportingDocument",
            source_reference="rules:SWV011,SWV012",
            message="CBAM/Y128 and related document-code conditions are not fully checked.",
            suggested_reviewer_action=(
                "Review supporting documents and additional references for CBAM/Y128 coverage."
            ),
            source_provenance=provenance,
        ),
        _review_issue(
            issue_id="bg415a_preference_additional_procedure_partial_rbg202",
            status=Bg415AReadinessIssueStatus.NOT_CHECKED,
            field_path=(
                "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/"
                "AdditionalProcedure/additionalProcedure"
            ),
            source_reference="rule:RBG202",
            message="Preference and additional-procedure rule coverage is partial.",
            suggested_reviewer_action=(
                "Review preference and additional procedure combinations before relying on the draft."
            ),
            source_provenance=provenance,
        ),
        _review_issue(
            issue_id="bg415a_unsigned_xml_not_submittable",
            status=Bg415AReadinessIssueStatus.NEEDS_REVIEW,
            field_path="BG415A/ds:Signature",
            message="Unsigned BG415A XML cannot be sent to MISV B2B.",
            suggested_reviewer_action="Apply the later signing and B2B submission workflow before filing.",
            source_provenance=provenance,
        ),
        _review_issue(
            issue_id="bg415a_b2b_bg906a_rejection_possible",
            status=Bg415AReadinessIssueStatus.NEEDS_REVIEW,
            field_path="MISV/B2B/BG906A",
            source_reference="MISV B2B business rejection",
            message="MISV B2B can still return a BG906A business rejection after draft export.",
            suggested_reviewer_action="Review any BG906A response before treating a submission as accepted.",
            source_provenance=provenance,
        ),
    ]
    return _scope_filtered_warnings(declaration, warnings)


def _scope_filtered_warnings(
    declaration: Bg415ADraftDeclaration,
    warnings: list[Bg415AReadinessIssue],
) -> list[Bg415AReadinessIssue]:
    draft_scope = getattr(declaration, "draft_scope", None)
    if draft_scope is None:
        return warnings

    taric_status = _scope_status(getattr(draft_scope, "taric_enrichment", None))
    ntm_status = _scope_status(getattr(draft_scope, "ntm_enrichment", None))
    live_status = _scope_status(getattr(draft_scope, "live_submission", None))
    filtered: list[Bg415AReadinessIssue] = []
    for warning in warnings:
        if (
            warning.issue_id == "bg415a_taric_ntm_not_checked"
            and taric_status not in _NOT_CHECKED_SCOPE_STATUSES
            and ntm_status not in _NOT_CHECKED_SCOPE_STATUSES
        ):
            continue
        if (
            warning.issue_id == "bg415a_b2b_bg906a_rejection_possible"
            and live_status is Bg415ADraftCheckStatus.NOT_ALLOWED
        ):
            filtered.append(warning)
            continue
        filtered.append(warning)
    return filtered


def _missing_declaration_issue(
    source_references: Sequence[str],
) -> Bg415AReadinessIssue:
    return _blocking_issue(
        issue_id="bg415a_readiness_missing_declaration",
        field_path="BG415A",
        source_reference="BGXML-07 readiness gate",
        message="No BG415A draft declaration is available for readiness evaluation.",
        suggested_reviewer_action="Run metadata loading and BG415A mapping before export.",
        source_provenance=source_references,
    )


def _result(
    issues: tuple[Bg415AReadinessIssue, ...],
    source_references: Sequence[str],
) -> Bg415AReadinessResult:
    has_blockers = any(issue.status_impact is Bg415AReadinessStatus.BLOCKED for issue in issues)
    has_review = any(issue.status_impact is Bg415AReadinessStatus.NEEDS_REVIEW for issue in issues)
    if has_blockers:
        status = Bg415AReadinessStatus.BLOCKED
        generation_status: Literal["ready", "blocked"] = "blocked"
        can_generate = False
        requires_acknowledgement = False
        review_required = True
        reason = "BG415A draft XML generation is blocked by required data or rule issues."
    elif has_review:
        status = Bg415AReadinessStatus.NEEDS_REVIEW
        generation_status = "ready"
        can_generate = True
        requires_acknowledgement = True
        review_required = True
        reason = (
            "BG415A draft XML can be generated locally after explicit reviewer "
            "acknowledgement; unresolved checks remain not checked or partial."
        )
    else:
        status = Bg415AReadinessStatus.READY_FOR_DRAFT_EXPORT
        generation_status = "ready"
        can_generate = True
        requires_acknowledgement = False
        review_required = False
        reason = "BG415A draft XML is locally ready for unsigned draft export."

    return Bg415AReadinessResult(
        status=status,
        draft_xml_generation_status=generation_status,
        can_generate_xml=can_generate,
        can_generate_draft_xml=can_generate,
        requires_acknowledgement=requires_acknowledgement,
        review_required=review_required,
        reason=reason,
        issues=issues,
        source_references=_dedupe(source_references),
    )


def _blocking_issue(
    *,
    issue_id: str,
    field_path: str,
    message: str,
    suggested_reviewer_action: str,
    source_reference: str | None = None,
    source_provenance: Sequence[str] = (),
    line_id: str | None = None,
) -> Bg415AReadinessIssue:
    return _issue(
        issue_id=issue_id,
        severity=Bg415AReadinessIssueSeverity.BLOCKING,
        status=Bg415AReadinessIssueStatus.BLOCKED,
        status_impact=Bg415AReadinessStatus.BLOCKED,
        field_path=field_path,
        source_reference=source_reference or _source_reference(field_path),
        message=message,
        suggested_reviewer_action=suggested_reviewer_action,
        source_provenance=source_provenance,
        line_id=line_id,
    )


def _review_issue(
    *,
    issue_id: str,
    field_path: str,
    message: str,
    suggested_reviewer_action: str,
    status: Bg415AReadinessIssueStatus,
    source_reference: str | None = None,
    source_provenance: Sequence[str] = (),
) -> Bg415AReadinessIssue:
    return _issue(
        issue_id=issue_id,
        severity=Bg415AReadinessIssueSeverity.NEEDS_REVIEW,
        status=status,
        status_impact=Bg415AReadinessStatus.NEEDS_REVIEW,
        field_path=field_path,
        source_reference=source_reference or _source_reference(field_path),
        message=message,
        suggested_reviewer_action=suggested_reviewer_action,
        source_provenance=source_provenance,
    )


def _issue(
    *,
    issue_id: str,
    severity: Bg415AReadinessIssueSeverity,
    status: Bg415AReadinessIssueStatus,
    status_impact: Bg415AReadinessStatus,
    field_path: str,
    source_reference: str,
    message: str,
    suggested_reviewer_action: str,
    source_provenance: Sequence[str] = (),
    line_id: str | None = None,
) -> Bg415AReadinessIssue:
    return Bg415AReadinessIssue(
        issue_id=issue_id,
        severity=severity,
        status=status,
        status_impact=status_impact,
        field_path=field_path,
        source_reference=source_reference,
        message=message,
        suggested_reviewer_action=suggested_reviewer_action,
        source_provenance=tuple(source_provenance),
        line_id=line_id,
    )


def _mapper_action(field_key: str) -> str:
    return _MAPPER_ACTIONS.get(
        field_key,
        "Resolve the mapper issue before generating BG415A draft XML.",
    )


def _source_reference(field_path: str | None) -> str:
    entry = _catalog_entry(field_path)
    if entry is None:
        return "BGXML-07 readiness gate"
    return _entry_source_reference(entry)


def _entry_source_reference(entry: Bg415AFieldCatalogEntry) -> str:
    references: list[str] = []
    if entry.rule_ids:
        references.append(f"rules:{','.join(entry.rule_ids)}")
    if entry.xsd_source is not None:
        xsd = entry.xsd_source
        references.append(f"schema:{xsd.file}:{xsd.line}:{xsd.component}")
    if entry.workbook_source is not None:
        workbook = entry.workbook_source
        references.append(f"workbook:{workbook.workbook}:{workbook.sheet}:row:{workbook.row}")
    return "; ".join(references) or "BGXML-07 readiness gate"


def _catalog_entry(field_path: str | None) -> Bg415AFieldCatalogEntry | None:
    if field_path is None:
        return None
    return _CATALOG_BY_PATH.get(field_path)


def _valid_lrn(value: str) -> bool:
    return bool(_LRN_PATTERN.fullmatch(value)) and value.upper() == value


def _party_present(party: object | None) -> bool:
    if party is None:
        return False
    return any(
        _present(getattr(party, attr, None))
        for attr in ("tin", "eori", "name")
    )


def _goods_items(declaration: Bg415ADraftDeclaration) -> tuple[object, ...]:
    shipment = getattr(declaration, "goods_shipment", None)
    if shipment is None:
        return ()
    items = getattr(shipment, "goods_items", ()) or ()
    return tuple(items)


def _scope_status(scope_item: object | None) -> Bg415ADraftCheckStatus | None:
    if scope_item is None:
        return None
    status = getattr(scope_item, "status", None)
    return status if isinstance(status, Bg415ADraftCheckStatus) else None


def _line_id(item: object, index: int) -> str:
    value = getattr(item, "line_id", None)
    return str(value).strip() if _present(value) else f"item-{index}"


def _issue_token(value: object) -> str:
    token = re.sub(r"[^A-Za-z0-9]+", "_", str(value).strip()).strip("_").lower()
    return token or "unknown"


def _digits_exact(value: object | None, length: int) -> bool:
    text = str(value).strip() if value is not None else ""
    return len(text) == length and text.isdigit()


def _digits(value: object | None) -> str:
    if value is None:
        return ""
    return "".join(character for character in str(value) if character.isdigit())


def _positive_integer(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    if isinstance(value, Decimal):
        return value == value.to_integral_value() and value > 0
    text = str(value).strip()
    return text.isdigit() and int(text) > 0


def _decimal_value(value: object | None) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _present(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _source_refs(value: object | None) -> tuple[str, ...]:
    if value is None:
        return ()
    return _clean_string_tuple(getattr(value, "source_references", ()))


def _dedupe_issues(
    issues: Sequence[Bg415AReadinessIssue],
) -> list[Bg415AReadinessIssue]:
    deduped: list[Bg415AReadinessIssue] = []
    seen: set[tuple[str, str, str | None]] = set()
    for issue in issues:
        key = (issue.issue_id, issue.field_path, issue.line_id)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(issue)
    return deduped


def _issue_sort_key(issue: Bg415AReadinessIssue) -> tuple[int, str, str, str, str]:
    severity_rank = {
        Bg415AReadinessIssueSeverity.BLOCKING: 0,
        Bg415AReadinessIssueSeverity.NEEDS_REVIEW: 1,
        Bg415AReadinessIssueSeverity.INFO: 2,
    }[issue.severity]
    return (severity_rank, issue.line_id or "", issue.field_path, issue.issue_id, issue.message)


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


_MESSAGE_HEADER_FIELDS: Final = (
    ("sender", "BG415A/Sender", "sender"),
    ("sender_code", "BG415A/SenderCode", "sender code"),
    ("recipient", "BG415A/Recipient", "recipient"),
    ("recipient_code", "BG415A/RecipientCode", "recipient code"),
    ("preparation_date_and_time", "BG415A/preparationDateAndTime", "preparation date and time"),
    ("interchange_control_reference", "BG415A/IntConRef", "interchange control reference"),
    ("message_id", "BG415A/MessageId", "message ID"),
    ("message_type", "BG415A/MessageType", "message type"),
)

_DECHEA_REQUIRED_FIELDS: Final = (
    ("declaration_code", "BG415A/DECHEA/DeclarationCode", "declaration code"),
    ("lrn", "BG415A/DECHEA/Lrn", "LRN"),
    ("declaration_type", "BG415A/DECHEA/DeclarationType", "declaration type"),
    ("additional_declaration_type", "BG415A/DECHEA/AddDeclarationType", "additional declaration type"),
    ("invoice_currency", "BG415A/DECHEA/InvoiceCurrency", "invoice currency"),
    ("total_gross_mass_kg", "BG415A/DECHEA/TotalGrossMassKg", "total gross mass"),
    ("total_number_of_items", "BG415A/DECHEA/TotalNumberOfItems", "total number of items"),
)

_PROCEDURE_REQUIRED_FIELDS: Final = (
    (
        "requested_procedure",
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/requestedProcedure",
        "requested procedure",
    ),
    (
        "previous_procedure",
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure/previousProcedure",
        "previous procedure",
    ),
)

_NOT_CHECKED_SCOPE_STATUSES: Final = frozenset(
    {
        Bg415ADraftCheckStatus.NOT_CHECKED,
        Bg415ADraftCheckStatus.DEFERRED,
        Bg415ADraftCheckStatus.OUT_OF_SCOPE,
    }
)

_MAPPER_FIELD_PATHS: Final = {
    "message_header.sender": "BG415A/Sender",
    "declaration_metadata.lodging_office_code": "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode",
    "party_metadata.declarant_tin": "BG415A/CUSDEC/DECLARANT/TIN",
    "party_metadata.importer_tin": "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN",
    "line.commodity_code": "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/CommodityCode",
    "line.gross_mass": "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg",
    "line.net_mass": "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/NetMassKg",
    "line.procedure": "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Procedure",
    "line.package_type": "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/PACKAGING/TypeOfPackages",
}

_MAPPER_ACTIONS: Final = {
    "message_header.sender": "Provide synthetic message sender metadata.",
    "declaration_metadata.lodging_office_code": "Provide a valid lodging office code.",
    "party_metadata.declarant_tin": "Provide declarant party metadata.",
    "party_metadata.importer_tin": "Provide importer party metadata.",
    "line.commodity_code": "Provide a valid 10-digit TARIC code for the goods item.",
    "line.gross_mass": "Provide a goods-item gross mass greater than zero.",
    "line.net_mass": "Correct or remove the goods-item net mass.",
    "line.procedure": "Provide requested, previous, and additional procedure codes.",
    "line.package_type": "Provide the goods-item package type code.",
}

_CATALOG_BY_PATH: Final = {entry.xml_path: entry for entry in get_bg415a_field_catalog()}

__all__ = [
    "Bg415AReadinessIssue",
    "Bg415AReadinessIssueSeverity",
    "Bg415AReadinessIssueStatus",
    "Bg415AReadinessNotChecked",
    "Bg415AReadinessResult",
    "Bg415AReadinessStatus",
    "evaluate_bg415a_readiness",
]
