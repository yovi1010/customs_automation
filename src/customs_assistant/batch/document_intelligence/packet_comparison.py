"""Packet comparison matrix powering the diffs review screen.

Projects reconciled bundle facts plus packet consistency issues into one
deterministic, per-field comparison contract: which documents state which
value, whether the values agree, which value is suggested for the draft
declaration, and which fields matched with no action required.

The field list follows the broker checklist: consignor, consignee, goods
description, transport means and identifier, delivery terms, value, gross
and net weight, packages, and origin.
"""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, computed_field

from customs_assistant.batch.document_intelligence.field_evidence import (
    package_evidence_unit,
    party_evidence_rejection, is_ratio_package_evidence,
)

from customs_assistant.batch.document_intelligence.checklist_field_sources import (
    checklist_source_rank,
    filter_checklist_observations,
    source_shipment_linkages,
)
from customs_assistant.batch.document_intelligence.conflicts import (
    normalize_unit_code,
    party_identities_match,
)
from customs_assistant.batch.document_intelligence.measurement_promotion import (
    has_commercial_measurement,
)
from customs_assistant.batch.document_intelligence.models import (
    CURRENT_SHIPMENT_LINKAGES,
    DocumentBundle,
    DocumentRole,
    DocumentShipmentLinkage,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketCheckOutcome,
    PacketConsistencyReport,
    _canonical_field_key,
    _collect_observations,
    _container_detail_weight_keys,
    _decimal_from_value,
    _FactObservation,
    _is_container_detail_weight_observation,
    _normalize_country,
    _normalize_incoterm,
    _normalize_transport_identity,
    _normalize_transport_mode,
    _normalized_text_value,
    _observations_from_declaration_fact,
    _short_excerpt,
    _weight_kg_from_value,
)
from customs_assistant.core.money import normalize_monetary_currency

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


class ComparisonFieldStatus(StrEnum):
    """Cross-document agreement status for one checklist field."""

    MATCH = "match"
    MISMATCH = "mismatch"
    MISSING = "missing"
    NOT_CHECKED = "not_checked"


class ComparisonSourceValue(BaseModel):
    """One document's stated value for a checklist field.

    Args:
        source_document: Source document filename or stable label.
        page_range: One-based page range where the value was found.
        value_text: Normalized display text of the stated value.
        excerpt: Short safe evidence excerpt from the source.
        suggested: Whether this source supports the suggested value.
        calculated: Whether the value was calculated rather than printed.
        evidence_role: Original party role, retained for role confirmation.
        option_id: Value group supported by this evidence.
        source_file_id: Authorized application preview identifier, when known.
    """

    source_document: str = Field(min_length=1)
    page_range: list[int] = Field(default_factory=list)
    value_text: str = ""
    excerpt: str = ""
    suggested: bool = False
    calculated: bool = False
    evidence_role: str = ""
    option_id: str = ""
    source_file_id: int | None = None
    rejection_reason: str = ""


class ComparisonValueOption(BaseModel):
    """One selectable value for a mismatched checklist field.

    Args:
        option_id: Stable option identifier within the field.
        value_text: Display text of the candidate value.
        source_documents: Documents supporting this value.
        suggested: Whether this option is the deterministic suggestion.
        note: Short reviewer-facing note explaining the suggestion ranking.
    """

    option_id: str = Field(min_length=1)
    value_text: str = ""
    source_documents: list[str] = Field(default_factory=list)
    suggested: bool = False
    note: str = ""


class PacketComparisonField(BaseModel):
    """Comparison result for one checklist field across the packet.

    Args:
        field_key: Canonical declaration field key for this row.
        label_en: English reviewer-facing label.
        label_bg: Bulgarian reviewer-facing label.
        status: Cross-document agreement status.
        required: Whether a missing value should be surfaced prominently.
        issue_ids: Related packet consistency issue IDs when present.
        sources: Per-document stated values with provenance.
        options: Selectable values when the field mismatches.
        suggested_option_id: Deterministically suggested option when mismatched.
        selected_value: Reviewer-chosen value text when already resolved.
        agreed_value: The single agreed value when the field matches.
        review_reason: Optional reason for confirmation beyond numeric disagreement.
    """

    field_key: str = Field(min_length=1)
    label_en: str = Field(min_length=1)
    label_bg: str = Field(min_length=1)
    status: ComparisonFieldStatus = ComparisonFieldStatus.NOT_CHECKED
    required: bool = True
    issue_ids: list[str] = Field(default_factory=list)
    sources: list[ComparisonSourceValue] = Field(default_factory=list)
    options: list[ComparisonValueOption] = Field(default_factory=list)
    suggested_option_id: str = ""
    selected_value: str = ""
    agreed_value: str = ""
    review_reason: str = ""
    policy_version: str = "meaningful_review.v3"
    rejected_sources: list[ComparisonSourceValue] = Field(default_factory=list)
    independent_source_count: int | None = None

    @computed_field
    @property
    def comparison_basis(self) -> Literal["missing", "single_source", "corroborated", "different", "not_comparable"]:
        """Describe evidence agreement separately from extraction completeness."""
        count = self.independent_source_count
        if count is None:
            count = len({s.source_document for s in self.sources})
        if not self.sources:
            return "missing"
        if self.status == ComparisonFieldStatus.MISMATCH and len(self.options) > 1:
            if self.review_reason == "party_role_confirmation":
                return "not_comparable"
            if self.field_key == "package.package_count":
                units = {unit for source in self.sources
                         if (unit := package_evidence_unit(source.excerpt))}
                if len(units) > 1:
                    return "not_comparable"
            return "different" if count > 1 else "not_comparable"
        return "corroborated" if count > 1 else "single_source"

    @computed_field
    @property
    def action(self) -> Literal["none", "resolve_difference", "confirm_source", "enter_value"]:
        """Distinguish business differences from source interpretation and missing data."""
        if self.review_reason == "invoice_arithmetic":
            return "confirm_source"
        if self.selected_value.strip():
            return "none"
        if self.status == ComparisonFieldStatus.MISSING:
            return "enter_value" if self.required else "none"
        if self.status == ComparisonFieldStatus.MISMATCH:
            if len(self.options) > 1 and self.comparison_basis == "different":
                return "resolve_difference"
            return "confirm_source"
        return "none"

    @computed_field
    @property
    def requires_question(self) -> bool:
        """Return whether this field warrants interrupting the path to draft."""
        return self.action == "resolve_difference"

    @computed_field
    @property
    def blocking_scope(self) -> Literal["none", "dependent_output"]:
        """Editing stays available while unresolved data gates dependent outputs."""
        return "none" if self.action == "none" else "dependent_output"


class PacketComparisonMatrix(BaseModel):
    """Deterministic packet comparison matrix for the diffs screen.

    Args:
        fields: Ordered checklist field comparisons.
        match_count: Number of fields whose evidence agrees.
        mismatch_count: Number of fields with conflicting evidence.
        missing_count: Number of required fields with no evidence.
        not_checked_count: Number of fields present on only one document.
    """

    fields: list[PacketComparisonField] = Field(default_factory=list)
    check_outcomes: dict[str, PacketCheckOutcome] = Field(default_factory=dict)

    @property
    def question_fields(self) -> list[PacketComparisonField]:
        """Return differences and competing credible values, in stable field order."""
        return [field for field in self.fields if field.requires_question]

    @property
    def repair_fields(self) -> list[PacketComparisonField]:
        """Return missing/ambiguous extraction fields editable from the draft."""
        return [field for field in self.fields if field.action in {"confirm_source", "enter_value"}]
    match_count: int = Field(default=0, ge=0)
    mismatch_count: int = Field(default=0, ge=0)
    missing_count: int = Field(default=0, ge=0)
    not_checked_count: int = Field(default=0, ge=0)

    @property
    def mismatched_fields(self) -> list[PacketComparisonField]:
        """Return fields that need a reviewer value choice."""

        return [
            field
            for field in self.fields
            if field.status == ComparisonFieldStatus.MISMATCH
        ]

    @property
    def matched_fields(self) -> list[PacketComparisonField]:
        """Return fields whose evidence agrees with no action required."""

        return [
            field
            for field in self.fields
            if field.status == ComparisonFieldStatus.MATCH
        ]

    @property
    def missing_fields(self) -> list[PacketComparisonField]:
        """Return required fields with no evidence in the packet."""

        return [
            field
            for field in self.fields
            if field.status == ComparisonFieldStatus.MISSING
        ]


    @property
    def not_checked_fields(self) -> list[PacketComparisonField]:
        """Return fields that exist on only one document or were not compared."""

        return [
            field
            for field in self.fields
            if field.status == ComparisonFieldStatus.NOT_CHECKED
        ]


class _FieldSpec:
    """Internal comparison field specification."""

    def __init__(
        self,
        *,
        field_key: str,
        label_en: str,
        label_bg: str,
        source_keys: tuple[str, ...],
        normalizer: Callable[[object], str],
        required: bool = True,
        issue_prefixes: tuple[str, ...] = (),
        conservative: bool = False,
        numeric_tolerance: tuple[Decimal, Decimal] | None = None,
        numeric_value: Callable[[object], Decimal | None] | None = None,
    ) -> None:
        self.field_key = field_key
        self.label_en = label_en
        self.label_bg = label_bg
        self.source_keys = source_keys
        self.normalizer = normalizer
        self.required = required
        self.issue_prefixes = issue_prefixes
        # Conservative fields (free text such as goods descriptions) only
        # mismatch when a related consistency issue exists; wording variants
        # alone must not force a reviewer choice.
        self.conservative = conservative
        # Numeric fields cluster values within the same absolute/relative
        # tolerances the packet consistency reviewer uses, so the matrix and
        # the issue report never disagree on what counts as a mismatch.
        self.numeric_tolerance = numeric_tolerance
        self.numeric_value = numeric_value


_UNIT_LIKE_CURRENCY_TOKENS = frozenset({"KG", "KGS", "KGM", "CBM", "M3", "MT", "T"})
_WEIGHT_TOLERANCE = (Decimal("0.50"), Decimal("0.01"))
_VALUE_TOLERANCE = (Decimal("1.00"), Decimal("0.02"))
_COUNT_TOLERANCE = (Decimal("0"), Decimal("0"))
_CONSIGNMENT_WEIGHT_TYPES = frozenset(
    {
        DocumentType.BILL_OF_LADING,
        DocumentType.AIR_WAYBILL,
        DocumentType.TRANSPORT_DOCUMENT,
    }
)
_LOGISTICS_FIELD_KEYS = frozenset(
    {
        "package.gross_weight",
        "package.net_weight",
        "package.package_count",
    }
)


def _normalize_amount(value: object) -> str:
    amount = _decimal_from_value(value)
    if amount is None:
        return ""
    text = format(amount.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _normalize_weight(value: object) -> str:
    amount = _weight_kg_from_value(value)
    if amount is None:
        return ""
    text = format(amount.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _normalize_text(value: object) -> str:
    text = _normalized_text_value(value).casefold()
    return "".join(character for character in text if character.isalnum())


def _normalize_quantity_unit(value: object) -> str:
    return normalize_unit_code(str(value)) or _normalize_text(value)


def _normalize_currency(value: object) -> str:
    text = _normalized_text_value(value).strip().upper()
    aliases = {"€": "EUR", "ЕВРО": "EUR", "ЛВ": "BGN", "ЛВ.": "BGN", "$": "USD"}
    token = aliases.get(text, text)
    if token in _UNIT_LIKE_CURRENCY_TOKENS:
        return ""
    normalized = normalize_monetary_currency(token) or normalize_monetary_currency(text)
    if normalized is None:
        return ""
    return normalized

_AMOUNT_ONLY_DESCRIPTION_RE = re.compile(
    r"^\s*[\d\s.,]+\s*(?:EUR|EURO|USD|GBP|BGN|TRY|CHF|CAD|JPY|CNY|RON|"
    r"PLN|SEK|NOK|DKK|ЛВ\.?)\s*$",
    re.IGNORECASE,
)
_PARTY_SEAL_VALUE_RE = re.compile(r"^\s*seal\s*:?\s*\d+\s*$", re.IGNORECASE)
_PARTY_CAPTION_PREFIX_RE = re.compile(
    r"^(?:(?:\d+\s*)?(?:g[öo]nderen|alacak|al[ıi]c[ıi]|absender|"
    r"empfänger|empfaenger|consignee|consignor|sender|shipper|carrier|"
    r"exporter|importer)\s+)?"
    r"\(?\s*(?:name|isim|ad)\s*,?\s*(?:add?ress?e?|anschrift|adres(?:i)?)\s*,?\s*"
    r"(?:country|land|memleket(?:i)?|[üu]lke)\s*\)?\s*",
    re.IGNORECASE,
)
_PARTY_BOILERPLATE_RE = re.compile(
    r"(?:shipper'?s\s+)?load\s*,?\s*stow|"
    r"['\"]?s\s+load\s*,?\s*stow|"
    r"said\s+to\s+(?:weigh|contain)",
    re.IGNORECASE,
)
_PARTY_VAT_ONLY_RE = re.compile(
    r"^\s*(?:ддс|dds|vat|vkn|eik)\s*\.?\s*(?:no|nr|number|#)?\s*:?\s*[a-z]{0,3}\d{5,}\s*$",
    re.IGNORECASE,
)
_NON_COMPARABLE_PARTY_OPTION_TYPES = {
    DocumentType.FREIGHT_INVOICE,
    DocumentType.SERVICE_INVOICE,
    DocumentType.BILL_OF_LADING,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
}
_NON_COMPARABLE_CURRENCY_OPTION_TYPES = {
    DocumentType.FREIGHT_INVOICE,
    DocumentType.SERVICE_INVOICE,
    DocumentType.PACKING_LIST,
    DocumentType.BILL_OF_LADING,
    DocumentType.AIR_WAYBILL,
    DocumentType.TRANSPORT_DOCUMENT,
    DocumentType.CMR,
    DocumentType.ATR_MOVEMENT_CERTIFICATE,
    DocumentType.CERTIFICATE_OF_ORIGIN,
    DocumentType.CUSTOMS_DECLARATION,
    DocumentType.PRIOR_CUSTOMS_CALCULATION,
    DocumentType.CUSTOMS_VALUE_DECLARATION,
    DocumentType.PAYMENT_ORDER,
}
_MARKS_RANGE_PACKAGE_TYPES = frozenset(
    {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.EUR1_MOVEMENT_CERTIFICATE,
        DocumentType.EUR_MED_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.PROOF_OF_ORIGIN,
    }
)
_PACKAGE_MARKS_RANGE_RE = re.compile(
    r"(?<!\d)(\d{1,6})\s*[-–—]\s*(\d{1,6})(?!\d)"
)


def _is_marks_range_package_observation(observation: _FactObservation) -> bool:
    """Return True when an origin-certificate count is a marks range like 1-935."""

    if observation.source_document_type not in _MARKS_RANGE_PACKAGE_TYPES:
        return False
    blob = f"{observation.value} {observation.excerpt}"
    match = _PACKAGE_MARKS_RANGE_RE.search(str(blob))
    if match is None:
        return False
    start = int(match.group(1))
    end = int(match.group(2))
    if end <= start:
        return False
    amount = _decimal_from_value(observation.value)
    if amount is None:
        return True
    try:
        return int(amount) == start
    except (TypeError, ValueError):
        return True


def _clean_party_display(value: object) -> str:
    display = _normalized_text_value(value)
    cleaned = _PARTY_CAPTION_PREFIX_RE.sub("", display, count=1).strip(" ,.;:-()")
    cleaned = re.sub(
        r"\b(?:uluslararas[ıi]\s+hamule\s+senedi|international\s+consignment\s+note|"
        r"lettre\s+de\s+voiture)\b.*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip(" ,.;:-")
    if not cleaned or _PARTY_SEAL_VALUE_RE.fullmatch(cleaned):
        return ""
    if _PARTY_BOILERPLATE_RE.search(cleaned) or _PARTY_VAT_ONLY_RE.fullmatch(cleaned):
        return ""
    return cleaned


def _normalize_goods_description(value: object) -> str:
    text = _normalize_text(value)
    display = _normalized_text_value(value)
    if not text or _AMOUNT_ONLY_DESCRIPTION_RE.fullmatch(display):
        return ""
    return text


def _party_spec_normalizer(value: object) -> str:
    cleaned = _clean_party_display(value)
    if not cleaned:
        return ""
    return _normalize_text(cleaned)


_FIELD_SPECS: tuple[_FieldSpec, ...] = (
    _FieldSpec(
        field_key="party.seller",
        label_en="Seller",
        label_bg="Продавач",
        source_keys=("party.seller",),
        normalizer=_party_spec_normalizer,
        issue_prefixes=("party_mismatch:seller",),
    ),
    _FieldSpec(
        field_key="party.buyer",
        label_en="Buyer",
        label_bg="Купувач",
        source_keys=("party.buyer",),
        normalizer=_party_spec_normalizer,
        issue_prefixes=("party_mismatch:buyer",),
    ),
    _FieldSpec(
        field_key="goods.description",
        label_en="Goods description",
        label_bg="Описание на стоките",
        source_keys=("goods.description",),
        normalizer=_normalize_goods_description,
        issue_prefixes=("semantic_goods_conflict", "line_item_mismatch"),
        conservative=True,
    ),
    _FieldSpec(
        field_key="transport.mode",
        label_en="Transport mode",
        label_bg="Вид транспорт",
        source_keys=("transport.mode",),
        normalizer=_normalize_transport_mode,
        required=False,
        issue_prefixes=("transport_mismatch:mode",),
    ),
    _FieldSpec(
        field_key="transport.vessel_or_vehicle",
        label_en="Vehicle / vessel identifier",
        label_bg="Превозно средство (номер)",
        source_keys=("transport.vessel_or_vehicle",),
        normalizer=_normalize_transport_identity,
        required=False,
        issue_prefixes=("transport_mismatch:vessel_or_vehicle",),
    ),
    _FieldSpec(
        field_key="incoterm.code",
        label_en="Delivery terms (Incoterms)",
        label_bg="Условия на доставка (Инкотермс)",
        source_keys=("incoterm.code",),
        normalizer=_normalize_incoterm,
        issue_prefixes=("incoterm_mismatch",),
    ),
    _FieldSpec(
        field_key="incoterm.named_place",
        label_en="Contractual Incoterm place",
        label_bg="Договорено място по Инкотермс",
        source_keys=("incoterm.named_place",),
        normalizer=_normalize_text,
        required=False,
        issue_prefixes=("incoterm_mismatch:contractual_place",),
    ),
    _FieldSpec(
        field_key="invoice.invoice_number",
        label_en="Invoice number",
        label_bg="Номер на фактурата",
        source_keys=("invoice.invoice_number",),
        normalizer=_normalize_text,
        required=False,
    ),
    _FieldSpec(
        field_key="invoice.total_amount",
        label_en="Invoice value",
        label_bg="Стойност на фактурата",
        source_keys=("invoice.total_amount", "invoice.goods_value"),
        normalizer=_normalize_amount,
        issue_prefixes=("value_mismatch", "total_scope_mismatch"),
        numeric_tolerance=_VALUE_TOLERANCE,
        numeric_value=_decimal_from_value,
    ),
    _FieldSpec(
        field_key="currency.transaction_currency",
        label_en="Currency",
        label_bg="Валута",
        source_keys=("currency.transaction_currency",),
        normalizer=_normalize_currency,
    ),
    _FieldSpec(
        field_key="package.gross_weight",
        label_en="Gross weight",
        label_bg="Бруто тегло",
        source_keys=("package.gross_weight", "goods.gross_weight"),
        normalizer=_normalize_weight,
        issue_prefixes=(
            "weight_mismatch:gross_weight",
            "weight_mismatch:net_exceeds_gross",
            "weight_scope_mismatch:gross_weight",
            "weight_source_gap:gross_weight",
            "package_total_mismatch:gross_weight",
        ),
        numeric_tolerance=_WEIGHT_TOLERANCE,
        numeric_value=_weight_kg_from_value,
    ),
    _FieldSpec(
        field_key="package.net_weight",
        label_en="Net weight",
        label_bg="Нето тегло",
        source_keys=("package.net_weight", "goods.net_weight"),
        normalizer=_normalize_weight,
        issue_prefixes=(
            "weight_mismatch:net_weight",
            "weight_mismatch:net_exceeds_gross",
            "weight_scope_mismatch:net_weight",
            "weight_source_gap:net_weight",
            "package_total_mismatch:net_weight",
        ),
        numeric_tolerance=_WEIGHT_TOLERANCE,
        numeric_value=_weight_kg_from_value,
    ),
    _FieldSpec(
        field_key="package.package_count",
        label_en="Packages",
        label_bg="Колети",
        source_keys=("package.package_count",),
        normalizer=_normalize_amount,
        issue_prefixes=("package_total_mismatch", "package_total_scope_gap"),
        numeric_tolerance=_COUNT_TOLERANCE,
        numeric_value=_decimal_from_value,
    ),
    _FieldSpec(
        field_key="country.origin_country",
        label_en="Country of origin",
        label_bg="Държава на произход",
        source_keys=("country.origin_country",),
        normalizer=_normalize_country,
        issue_prefixes=("origin_mismatch",),
    ),
    _FieldSpec(
        field_key="valuation.freight_amount",
        label_en="Freight to EU border",
        label_bg="Транспортни разходи до граница",
        source_keys=("valuation.freight_amount",),
        normalizer=_normalize_amount,
        required=False,
    ),
    _FieldSpec(
        field_key="valuation.insurance_amount",
        label_en="Insurance",
        label_bg="Застраховка",
        source_keys=("valuation.insurance_amount",),
        normalizer=_normalize_amount,
        required=False,
    ),
)


def build_packet_comparison_matrix(
    bundle: DocumentBundle,
    *,
    consistency_report: PacketConsistencyReport | None = None,
    selected_values: Mapping[str, str] | None = None,
) -> PacketComparisonMatrix:
    """Build the deterministic packet comparison matrix.

    Args:
        bundle: Reconciled shipment document bundle.
        consistency_report: Optional packet consistency report used to link
            issue IDs and to drive conservative free-text field statuses.
        selected_values: Optional reviewer selections keyed by field key.

    Returns:
        Ordered, deterministic comparison matrix for the diffs screen.
    """

    # Include alternatives so disagreeing packing-list / CMR / B/L masses remain
    # selectable on the diffs screen. Current-shipment gating still happens in
    # filter_checklist_observations when entity linkages are present.
    observations = _collect_observations(bundle, include_alternatives=True)
    detail_keys = _container_detail_weight_keys(bundle)
    for fact in (bundle.declaration_facts.packages.net_weight, bundle.declaration_facts.packages.gross_weight):
        if fact is not None:
            for total in _observations_from_declaration_fact(fact):
                # A single container can legitimately equal the shipment total.
                detail_keys.discard((total.source_document, _canonical_field_key(total.field_key),
                                     _weight_kg_from_value(total.value)))
    observations = [o for o in observations if not _is_container_detail_weight_observation(
        o, field_key=_canonical_field_key(o.field_key), detail_keys=detail_keys
    )]
    issue_ids = [issue.issue_id for issue in (consistency_report.issues if consistency_report else [])]
    primary_documents = {
        record.filename
        for record in bundle.documents
        if record.role == DocumentRole.PRIMARY_GOODS_INVOICE and record.filename
    }
    source_linkages = source_shipment_linkages(bundle)
    selected_values = selected_values or {}
    logistics_required = not has_commercial_measurement(bundle.declaration_facts)

    fields: list[PacketComparisonField] = []
    for spec in _FIELD_SPECS:
        if spec.field_key == "goods.description" and len(bundle.declaration_facts.goods.lines) > 1:
            continue
        required = (
            logistics_required
            if spec.field_key in _LOGISTICS_FIELD_KEYS
            else spec.required
        )
        fields.append(
            _build_field(
                spec,
                observations=observations,
                issue_ids=issue_ids,
                primary_documents=primary_documents,
                selected_value=selected_values.get(spec.field_key, ""),
                source_linkages=source_linkages,
                required=required,
            )
        )

    fields.extend(_goods_line_comparisons(bundle, primary_documents, selected_values))
    source_files = {record.filename: record.source_file_id for record in bundle.documents if record.source_file_id}
    for field in fields:
        source_identities = {record.filename: record.source_content_sha256 or record.source_file_id or record.filename
                             for record in bundle.documents}
        field.independent_source_count = len({source_identities.get(s.source_document, s.source_document)
                                             for s in field.sources})
        spec = next((s for s in _FIELD_SPECS if s.field_key == field.field_key), None)
        if spec is not None:
            represented = {(source.source_document, spec.normalizer(source.value_text)) for source in field.sources}
            rejected = [o for o in observations if _canonical_field_key(o.field_key) in spec.source_keys
                        and (not _observation_usable_for_spec(spec, o)
                             or (o.source_document, spec.normalizer(o.value)) not in represented)]
            field.rejected_sources = [ComparisonSourceValue(
                source_document=o.source_document or "bundle", value_text=str(o.value),
                excerpt=o.excerpt, page_range=list(o.page_range),
                rejection_reason=party_evidence_rejection(str(o.value)) or "source_role_or_scope_not_comparable",
            ) for o in rejected]
        for source in (*field.sources, *field.rejected_sources):
            source.source_file_id = source_files.get(source.source_document)
        if field.status != ComparisonFieldStatus.MISSING:
            continue
        for trace in bundle.extraction_run_traces:
            if (
                field.field_key == "country.origin_country"
                and trace.schema_document_type == DocumentType.CERTIFICATE_OF_ORIGIN
                and "input_truncated" in trace.issue_codes
            ):
                field.review_reason = "origin_evidence_truncated"
            elif (
                field.field_key == "party.seller"
                and trace.schema_document_type == DocumentType.COMMERCIAL_INVOICE
                and "coverage_failed" in trace.issue_codes
            ):
                field.review_reason = "invoice_extraction_incomplete"

    return PacketComparisonMatrix(
        fields=fields,
        match_count=sum(
            1 for field in fields if field.status == ComparisonFieldStatus.MATCH
        ),
        mismatch_count=sum(
            1 for field in fields if field.status == ComparisonFieldStatus.MISMATCH
        ),
        missing_count=sum(
            1 for field in fields if field.status == ComparisonFieldStatus.MISSING
        ),
        not_checked_count=sum(
            1 for field in fields if field.status == ComparisonFieldStatus.NOT_CHECKED
        ),
    )


def _goods_line_comparisons(
    bundle: DocumentBundle,
    primary_documents: set[str],
    selected_values: Mapping[str, str],
) -> list[PacketComparisonField]:
    """Compare evidence already linked to the same goods row; never match by position."""
    fields: list[PacketComparisonField] = []
    attributes = (
        ("description", "Description", "Описание"),
        ("quantity", "Quantity", "Количество"),
        ("unit", "Unit", "Мерна единица"),
        ("unit_price_unit", "Unit price basis", "Мерна единица на цената"),
        ("unit_price", "Unit price", "Единична цена"),
        ("line_value", "Line value", "Стойност на реда"),
        ("currency", "Currency", "Валута"),
        ("package_count", "Packages", "Колети"),
        ("net_mass", "Net weight", "Нето тегло"),
        ("gross_mass", "Gross weight", "Бруто тегло"),
    )
    aliases = {"value": "line_value", "net_weight": "net_mass", "gross_weight": "gross_mass"}
    for index, line in enumerate(bundle.declaration_facts.goods.lines, 1):
        for attribute, en, bg in attributes:
            if attribute == "description" and len(bundle.declaration_facts.goods.lines) == 1:
                continue
            key = f"goods-line:{line.line_id}:{attribute}"
            observations = [replace(o, field_key=key)
                for fact in line.facts()
                if aliases.get(fact.key.rsplit(".", 1)[-1], fact.key.rsplit(".", 1)[-1]) == attribute
                for o in _observations_from_declaration_fact(fact, line_id=line.line_id)]
            if not observations and not (attribute == "unit_price_unit" and any(f.key == "goods.unit_price" for f in line.supporting_facts)):
                continue
            numeric = attribute in {"quantity", "unit_price", "line_value", "package_count"}
            weight = attribute in {"net_mass", "gross_mass"}
            normalizer = _normalize_weight if weight else _normalize_amount if numeric else _normalize_text
            if attribute == "unit":
                normalizer = _normalize_quantity_unit
            unit_context = str(line.unit.value) if attribute == "quantity" and line.unit else ""
            if attribute in {"unit_price", "line_value"} and line.currency:
                unit_context = str(line.currency.value)
            suffix = f" ({unit_context})" if unit_context else ""
            spec = _FieldSpec(field_key=key, label_en=f"Item {index} · {en}{suffix}", label_bg=f"Стока {index} · {bg}{suffix}",
                source_keys=(_canonical_field_key(key),), normalizer=normalizer,
                required=False, numeric_tolerance=_WEIGHT_TOLERANCE if weight else (Decimal("0"), Decimal("0")) if numeric else None,
                numeric_value=_weight_kg_from_value if weight else _decimal_from_value if numeric else None)
            field = _build_field(spec, observations=observations, issue_ids=[], primary_documents=primary_documents,
                                 selected_value=selected_values.get(key, ""))
            if field.status == ComparisonFieldStatus.MATCH and len({o.source_document for o in observations}) < 2:
                field.status = ComparisonFieldStatus.NOT_CHECKED
            fields.append(field)
    return fields


def _build_field(
    spec: _FieldSpec,
    *,
    observations: list[_FactObservation],
    issue_ids: list[str],
    primary_documents: set[str],
    selected_value: str,
    source_linkages: Mapping[str, DocumentShipmentLinkage] | None = None,
    required: bool | None = None,
) -> PacketComparisonField:
    """Build one checklist field comparison from packet observations."""

    field_required = spec.required if required is None else required
    candidates = [
        observation
        for observation in observations
        if _canonical_field_key(observation.field_key) in spec.source_keys
        and spec.normalizer(observation.value)
        and _observation_usable_for_spec(spec, observation)
    ]
    if primary_documents and spec.field_key in {"invoice.invoice_number", "party.seller", "party.buyer"}:
        # Separate commercial transactions have their own identifiers and
        # parties. Keep their evidence in rejected_sources, as the merge policy
        # does, rather than resurrecting it as a current-invoice conflict.
        candidates = [observation for observation in candidates if not (
            observation.source_document_type in {
                DocumentType.COMMERCIAL_INVOICE, DocumentType.SERVICE_INVOICE, DocumentType.FREIGHT_INVOICE,
            } and observation.source_document not in primary_documents
        )]
    related_issue_ids = [
        issue_id
        for issue_id in issue_ids
        if any(issue_id.startswith(prefix) for prefix in spec.issue_prefixes)
    ]
    field_observations = filter_checklist_observations(
        spec.field_key,
        candidates,
        primary_documents=primary_documents,
        source_linkages=source_linkages,
    )
    if (
        spec.field_key in {"package.gross_weight", "package.net_weight"}
        and any(issue_id.startswith("weight_scope_mismatch:") for issue_id in related_issue_ids)
    ):
        field_observations = _merge_consignment_weight_observations(
            field_observations,
            candidates,
            source_linkages=source_linkages,
        )

    if not field_observations:
        return PacketComparisonField(
            field_key=spec.field_key,
            label_en=spec.label_en,
            label_bg=spec.label_bg,
            status=ComparisonFieldStatus.MISSING,
            required=field_required,
            issue_ids=related_issue_ids,
            selected_value=selected_value,
        )

    if spec.field_key in {"party.buyer", "party.seller", "invoice.total_amount"}:
        # A delivery recipient/exporter need not be the contractual buyer/seller.
        # When the contractual role is known, compare that role only.
        # Likewise, a goods subtotal is not an alternative to an explicit
        # invoice total that includes tax or other separately checked amounts.
        exact_role = [o for o in field_observations if o.field_key == spec.field_key]
        if exact_role:
            field_observations = exact_role
    groups = _group_observations(spec, field_observations)
    role_review = spec.field_key == "party.seller" and any(
        observation.field_key in {"party.exporter", "party.shipper", "party.consignor"}
        for observation in field_observations
    ) and not any(observation.field_key == "party.seller" for observation in field_observations)
    is_mismatch = len(groups) > 1 and (not spec.conservative or bool(related_issue_ids))
    is_mismatch = is_mismatch or role_review
    if (
        not is_mismatch
        and related_issue_ids
        and spec.field_key in {"package.gross_weight", "package.net_weight"}
    ):
        # Singleton wrong masses (CMR caption, B/L-only while packing list
        # exists, or net > gross) must still open a reviewer choice.
        is_mismatch = True
        if len(groups) == 1 and any(
            issue_id.startswith("weight_source_gap:")
            or issue_id.startswith("weight_mismatch:net_exceeds_gross")
            for issue_id in related_issue_ids
        ):
            # Keep the extracted value as one option and mark it for review.
            pass
    suggested_key = _suggested_group_key(
        groups,
        primary_documents,
        field_key=spec.field_key,
    )

    sources = _sources_from_groups(spec, groups, suggested_key if is_mismatch else "")
    unique_docs = {
        observation.source_document
        for observation in field_observations
        if observation.source_document not in {"", "bundle"}
    }
    if is_mismatch:
        status = ComparisonFieldStatus.MISMATCH
    elif spec.field_key in {"package.gross_weight", "package.net_weight"} and len(unique_docs) < 2:
        status = ComparisonFieldStatus.NOT_CHECKED
    else:
        status = ComparisonFieldStatus.MATCH
    field = PacketComparisonField(
        field_key=spec.field_key,
        label_en=spec.label_en,
        label_bg=spec.label_bg,
        status=status,
        required=field_required,
        issue_ids=related_issue_ids,
        sources=sources,
        selected_value=selected_value,
        review_reason=("party_role_confirmation" if role_review else
                       related_issue_ids[0].split(":", 1)[0]
                       if is_mismatch and len(groups) == 1 and related_issue_ids else ""),
    )
    if is_mismatch:
        field.options = _options_from_groups(spec, groups, suggested_key, primary_documents)
        field.suggested_option_id = f"{spec.field_key}:{suggested_key}"
        if role_review:
            field.suggested_option_id = ""
            for option in field.options:
                option.suggested = False
                option.note = ""
            for source in field.sources:
                source.suggested = False
    elif status == ComparisonFieldStatus.MATCH:
        field.agreed_value = _display_value_for_spec(spec, groups[suggested_key][0])
    return field


def _merge_consignment_weight_observations(
    field_observations: list[_FactObservation],
    candidates: list[_FactObservation],
    *,
    source_linkages: Mapping[str, DocumentShipmentLinkage] | None = None,
) -> list[_FactObservation]:
    """Re-admit B/L-style masses dropped by shipment-linkage gating.

    Weight-scope issues compare packing-list/CMR cargo mass with consignment
    documents. Checklist gating may hide the consignment mass, leaving a
    singleton "documents disagree" card. Put those masses back as options.
    Unlinked / rejected B/Ls stay out: they are not current-shipment evidence.
    """

    seen = {
        (observation.source_document, str(observation.value))
        for observation in field_observations
    }
    merged = list(field_observations)
    for observation in candidates:
        if observation.source_document_type not in _CONSIGNMENT_WEIGHT_TYPES:
            continue
        linkage = (source_linkages or {}).get(observation.source_document)
        if linkage is not None and linkage not in CURRENT_SHIPMENT_LINKAGES:
            continue
        key = (observation.source_document, str(observation.value))
        if key in seen:
            continue
        seen.add(key)
        merged.append(observation)
    return merged


def _observation_usable_for_spec(
    spec: _FieldSpec,
    observation: _FactObservation,
) -> bool:
    """Return whether an observation may appear as a diffs-screen option."""

    if spec.field_key in {"party.seller", "party.buyer"}:
        return (observation.source_document_type not in _NON_COMPARABLE_PARTY_OPTION_TYPES
                and party_evidence_rejection(str(observation.value)) is None)
    if spec.field_key == "currency.transaction_currency":
        return observation.source_document_type not in _NON_COMPARABLE_CURRENCY_OPTION_TYPES
    if spec.field_key == "package.package_count":
        return (not _is_marks_range_package_observation(observation)
                and not is_ratio_package_evidence(str(observation.value), observation.excerpt))
    return True


def _group_observations(
    spec: _FieldSpec,
    observations: list[_FactObservation],
) -> dict[str, list[_FactObservation]]:
    """Group observations by normalized value, with fuzzy party grouping."""

    if spec.field_key.startswith("party."):
        return _group_party_observations(observations)
    if spec.numeric_tolerance is not None and spec.numeric_value is not None:
        return _group_numeric_observations(
            observations,
            numeric_value=spec.numeric_value,
            tolerance=spec.numeric_tolerance,
        )
    grouped: dict[str, list[_FactObservation]] = {}
    for observation in observations:
        normalized = spec.normalizer(observation.value)
        grouped.setdefault(normalized, []).append(observation)
    return {key: _sorted_observations(items) for key, items in sorted(grouped.items())}


def _group_numeric_observations(
    observations: list[_FactObservation],
    *,
    numeric_value: Callable[[object], Decimal | None],
    tolerance: tuple[Decimal, Decimal],
) -> dict[str, list[_FactObservation]]:
    """Cluster numeric observations within reviewer-aligned tolerances."""

    absolute_tolerance, relative_tolerance = tolerance
    clusters: list[tuple[Decimal, list[_FactObservation]]] = []
    valued = [
        (amount, observation)
        for observation in _sorted_observations(observations)
        if (amount := numeric_value(observation.value)) is not None
    ]
    for amount, observation in sorted(valued, key=lambda item: item[0]):
        for representative, members in clusters:
            allowed = max(
                absolute_tolerance,
                max(abs(representative), abs(amount)) * relative_tolerance,
            )
            if abs(representative - amount) <= allowed:
                members.append(observation)
                break
        else:
            clusters.append((amount, [observation]))
    return {
        _format_amount_key(representative): _sorted_observations(members)
        for representative, members in clusters
    }


def _format_amount_key(amount: Decimal) -> str:
    text = format(amount.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _group_party_observations(
    observations: list[_FactObservation],
) -> dict[str, list[_FactObservation]]:
    """Group party observations using identity-aware fuzzy matching."""

    groups: list[tuple[object, list[_FactObservation]]] = []
    for observation in _sorted_observations(observations):
        candidate = _clean_party_display(observation.value) or observation.value
        for representative, members in groups:
            compared = _clean_party_display(representative) or representative
            if party_identities_match(compared, candidate):
                members.append(observation)
                break
        else:
            groups.append((observation.value, [observation]))
    return {
        _normalize_text(representative) or f"group-{index}": members
        for index, (representative, members) in enumerate(groups)
    }


def _sorted_observations(
    observations: list[_FactObservation],
) -> list[_FactObservation]:
    return sorted(
        observations,
        key=lambda observation: (
            observation.source_document,
            observation.field_key,
            observation.line_id,
            observation.page_range,
        ),
    )


def _suggested_group_key(
    groups: dict[str, list[_FactObservation]],
    primary_documents: set[str],
    *,
    field_key: str,
) -> str:
    """Return the deterministically suggested value group.

    Ranking: preferred document family first, then most distinct supporting
    documents, then primary-invoice support, then highest confidence, then
    stable key order.
    """

    order_level_types = {
        DocumentType.PACKING_LIST,
        DocumentType.CMR,
        DocumentType.COMMERCIAL_INVOICE,
    }
    packing_types = {DocumentType.PACKING_LIST}

    def rank(key: str) -> tuple[int, int, int, float, str]:
        members = groups[key]
        documents = {member.source_document for member in members}
        packing_support = 1 if any(
            member.source_document_type in packing_types for member in members
        ) else 0
        order_support = 1 if any(
            member.source_document_type in order_level_types for member in members
        ) else 0
        primary_support = 1 if documents & primary_documents else 0
        confidence = max((member.confidence for member in members), default=0.0)
        source_rank = max(
            (
                checklist_source_rank(
                    field_key,
                    member,
                    primary_documents=primary_documents,
                )
                for member in members
            ),
            default=0,
        )
        return (-source_rank, -len(documents), -primary_support, -confidence, key)

    return sorted(groups, key=rank)[0]


def _sources_from_groups(
    spec: _FieldSpec,
    groups: dict[str, list[_FactObservation]],
    suggested_key: str,
) -> list[ComparisonSourceValue]:
    """Preserve each distinct value and evidence location within a document."""

    ranked: list[tuple[str, _FactObservation, bool]] = []
    for key in sorted(groups):
        for observation in groups[key]:
            document = observation.source_document or "bundle"
            ranked.append((document, observation, bool(suggested_key) and key == suggested_key))
    ranked.sort(
        key=lambda item: (
            item[0],
            0 if item[2] else 1,
            -item[1].confidence,
            item[1].field_key,
        )
    )
    sources: list[ComparisonSourceValue] = []
    seen_documents: set[tuple[object, ...]] = set()
    for document, observation, suggested in ranked:
        evidence_key = (document, str(observation.value), observation.page_range, observation.excerpt)
        if evidence_key in seen_documents:
            continue
        seen_documents.add(evidence_key)
        sources.append(
            ComparisonSourceValue(
                source_document=document,
                page_range=list(observation.page_range),
                value_text=_display_value_for_spec(spec, observation),
                excerpt=_short_excerpt(observation.excerpt),
                suggested=suggested,
                calculated=observation.calculated,
                evidence_role=observation.field_key if observation.field_key.startswith("party.") else "",
                option_id=f"{spec.field_key}:{next(key for key, members in groups.items() if observation in members)}",
            )
        )
    return sources


def _options_from_groups(
    spec: _FieldSpec,
    groups: dict[str, list[_FactObservation]],
    suggested_key: str,
    primary_documents: set[str],
) -> list[ComparisonValueOption]:
    """Return selectable options ordered with the suggestion first."""

    ordered_keys = sorted(groups, key=lambda key: (key != suggested_key, key))
    options: list[ComparisonValueOption] = []
    for key in ordered_keys:
        members = groups[key]
        documents = sorted({member.source_document or "bundle" for member in members})
        suggested = key == suggested_key
        note = ""
        if suggested:
            if len(documents) > 1:
                note = f"Supported by {len(documents)} documents."
            elif set(documents) & primary_documents:
                note = "Supported by the primary invoice."
        elif any(
            member.source_document_type
            in {
                DocumentType.BILL_OF_LADING,
                DocumentType.AIR_WAYBILL,
                DocumentType.TRANSPORT_DOCUMENT,
            }
            for member in members
        ) and any(
            member.source_document_type
            in {
                DocumentType.PACKING_LIST,
                DocumentType.CMR,
                DocumentType.COMMERCIAL_INVOICE,
            }
            for other_members in groups.values()
            for member in other_members
        ):
            note = "May be a larger consignment total than this order."
        options.append(
            ComparisonValueOption(
                option_id=f"{spec.field_key}:{key}",
                value_text=_display_value_for_spec(spec, members[0]),
                source_documents=documents,
                suggested=suggested,
                note=note,
            )
        )
    return options


def _display_value(observation: _FactObservation) -> str:
    return _short_excerpt(_normalized_text_value(observation.value))


def _display_value_for_spec(spec: _FieldSpec, observation: _FactObservation) -> str:
    if spec.field_key.startswith("party."):
        cleaned = _clean_party_display(observation.value)
        if cleaned:
            return _short_excerpt(cleaned)
    return _display_value(observation)
