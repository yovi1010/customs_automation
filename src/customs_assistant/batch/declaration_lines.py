"""Normalize extracted declaration facts into declaration line items."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from customs_assistant.batch.document_intelligence import (
    CertificateOriginGoodsRow,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentLinkApplicability,
    DocumentRecord,
    DocumentShipmentLinkage,
    DocumentType,
    PriorCustomsOutputComparison,
    PriorCustomsOutputField,
    TechnicalAnalysisRow,
)
from customs_assistant.batch.document_intelligence.entity_graph import LinkDecision, PacketEntityGraph
from customs_assistant.batch.document_intelligence.models import (
    document_evidence_strength_for_field,
    document_field_evidence_uses,
    document_legal_function,
)
from customs_assistant.batch.document_intelligence.source_priority import source_rank
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.measurement_units import format_kg, to_kg
from customs_assistant.core.log_safety import safe_document_log_id
from customs_assistant.core.models import EvidenceConflict, EvidenceProvenance
from customs_assistant.core.money import normalize_monetary_currency, parse_money_amount
from customs_assistant.core.observations import ExactCustomsNumber

logger = logging.getLogger(__name__)

_FOOTER_GOODS_LINE_RE = re.compile(
    r"\b(we\s+hereby\s+certify|true\s+and\s+correct|signature|cachet|signed\s+by)\b"
    r"|\btotal\s+(?:cfr|cif|cip|cpt|dap|exw|fca|fob)\b",
    re.IGNORECASE,
)

_PAYMENT_BANK_TAX_OR_INCOTERM_RE = re.compile(
    r"\b("
    r"bank|iban|swift|payment|tax|vat|kdv|incoterms?|"
    r"cfr|cif|cip|cpt|dap|exw|fca|fob|"
    r"service|services|charge|charges|handling|clearance|brokerage|terminal"
    r")\b",
    re.IGNORECASE,
)
_CUSTOMS_VALUE_TOTAL_CONTEXT_RE = re.compile(
    r"\b("
    r"total\s+(?:cif|cfr|cip|cpt)|"
    r"(?:net\s+)?(?:cif|cfr|cip|cpt)\s+(?:total|value)"
    r")\b",
    re.IGNORECASE,
)
_BORDER_VALUE_INCOTERM_RE = re.compile(r"\b(?:cfr|cif|cip|cpt)\b", re.IGNORECASE)
_PLAIN_TOTAL_CONTEXT_RE = re.compile(
    r"\b(?:total|invoice\s+total|grand\s+total|amount\s+due)\b",
    re.IGNORECASE,
)
_NET_INVOICE_TOTAL_CONTEXT_RE = re.compile(
    r"\b(?:net\s+(?:invoice\s+)?total|invoice\s+net\s+total)\b",
    re.IGNORECASE,
)
_INLINE_NET_MASS_RE = re.compile(
    r"\bnet(?:\s+(?:weight|wt))?\s*[:\-]?\s*([0-9][0-9.,\s']*)\s*"
    r"(kg|kgs|kgm|mt|t|ton|tons|tonne|tonnes)\b",
    re.IGNORECASE,
)
_INLINE_GROSS_MASS_RE = re.compile(
    r"\bgross(?:\s+(?:weight|wt))?\s*[:\-]?\s*([0-9][0-9.,\s']*)\s*"
    r"(kg|kgs|kgm|mt|t|ton|tons|tonne|tonnes)\b",
    re.IGNORECASE,
)

_NET_WEIGHT_DESCRIPTION_TOKENS = {
    "net",
    "nett",
    "net weight",
    "net wt",
    "nett weight",
}

_GROSS_WEIGHT_DESCRIPTION_TOKENS = {
    "gross",
    "gross weight",
    "gross wt",
    "brut",
    "brüt",
}

_WEIGHT_ONLY_DESCRIPTION_TOKENS = {
    *_NET_WEIGHT_DESCRIPTION_TOKENS,
    *_GROSS_WEIGHT_DESCRIPTION_TOKENS,
    "tare",
    "tare weight",
}

_TOTAL_ONLY_DESCRIPTION_TOKENS = {
    "total",
    "subtotal",
    "sub total",
    "grand total",
}

_PACKAGE_ONLY_DESCRIPTION_TOKENS = {
    "bag",
    "bags",
    "big",
    "bigbag",
    "bigbags",
    "container",
    "containers",
    "drum",
    "drums",
    "ibc",
    "ibcs",
    "package",
    "packages",
    "pkg",
    "pkgs",
    "pallet",
    "pallets",
    "carton",
    "cartons",
    "ctn",
    "ctns",
    "tote",
    "totes",
}

_MASS_UNIT_TOKENS = {
    "KG",
    "KGS",
    "KGM",
    "MT",
    "T",
    "TON",
    "TONS",
    "TONNE",
    "TONNES",
}

_PACKAGE_UNIT_TOKENS = {
    "PC",
    "PCS",
    "PX",
    "PIECE",
    "PIECES",
    "UNIT",
    "UNITS",
    "BAG",
    "BAGS",
    "BIGBAG",
    "BIGBAGS",
    "CONTAINER",
    "CONTAINERS",
    "DRUM",
    "DRUMS",
    "IBC",
    "IBCS",
    "PACKAGE",
    "PACKAGES",
    "PKG",
    "PKGS",
    "PALLET",
    "PALLETS",
    "CARTON",
    "CARTONS",
    "CTN",
    "CTNS",
    "TOTE",
    "TOTES",
}

_NON_PRODUCT_DESCRIPTION_TOKENS = {
    "and",
    "bank",
    "brokerage",
    "brut",
    "brüt",
    "certify",
    "charge",
    "charges",
    "clearance",
    "cfr",
    "cif",
    "cip",
    "correct",
    "cpt",
    "dap",
    "exw",
    "fca",
    "fob",
    "gross",
    "handling",
    "hereby",
    "iban",
    "import",
    "incoterm",
    "incoterms",
    "kdv",
    "local",
    "net",
    "nett",
    "package",
    "payment",
    "service",
    "services",
    "signature",
    "subtotal",
    "swift",
    "tare",
    "tax",
    "terminal",
    "total",
    "true",
    "vat",
    "weight",
    *_PACKAGE_ONLY_DESCRIPTION_TOKENS,
    *(token.casefold() for token in _MASS_UNIT_TOKENS),
    *(token.casefold() for token in _PACKAGE_UNIT_TOKENS),
}

_TERSE_PRODUCT_DESCRIPTION_TOKENS = {
    "terminal",
}


@dataclass(frozen=True)
class _OriginCountryCandidate:
    rank: int
    confidence_sort: float
    country: str
    source_document: str
    source_type: str
    field_path: str
    confidence: float
    decision_reason: str


class DeclarationLineControlType(StrEnum):
    """Reviewer controls for normalized declaration lines."""

    SPLIT = "split"
    MERGE = "merge"
    DUPLICATE_REVIEW = "duplicate_review"
    PRODUCT_MASTER_MATCH = "product_master_match"


class ProductMasterRecord(BaseModel):
    """Reusable importer product-master record.

    Args:
        sku: Stable product SKU.
        description: Product-master description.
        taric_code: Previously approved TARIC code.
        origin_country: Default or usual origin country.
        supplier: Default supplier.
        unit: Default quantity unit.
        aliases: Additional normalized labels or supplier names.
    """

    sku: str
    description: str
    taric_code: str | None = None
    origin_country: str | None = None
    supplier: str | None = None
    unit: str | None = None
    aliases: list[str] = Field(default_factory=list)


class ProductMasterMatch(BaseModel):
    """Product-master match attached to a declaration line.

    Args:
        sku: Matched SKU.
        description: Matched product description.
        score: Deterministic token-overlap score.
        matched_by: Matching strategy label.
        taric_code: Prior TARIC code from the master record.
        origin_country: Prior/default origin country from the master record.
        supplier: Prior/default supplier from the master record.
    """

    sku: str
    description: str
    score: float = Field(ge=0.0, le=1.0)
    matched_by: str
    taric_code: str | None = None
    origin_country: str | None = None
    supplier: str | None = None


class DeclarationLineControl(BaseModel):
    """Reviewer control surfaced for a normalized declaration line.

    Args:
        control_type: Control family.
        reason: Reviewer-facing explanation.
        related_line_ids: Other normalized lines involved.
        blocking: Whether the line should wait for reviewer action.
    """

    control_type: DeclarationLineControlType
    reason: str
    related_line_ids: list[str] = Field(default_factory=list)
    blocking: bool = False


class DeclarationDocumentReference(BaseModel):
    """Source document reference for a normalized declaration line.

    Args:
        source_document: Source document file name.
        field_path: Source field path.
        excerpt: Source excerpt.
        page_number: One-based page number when available.
        row_number: One-based row number when available.
        line_number: One-based line number when available.
        confidence: Source confidence.
    """

    source_document: str = ""
    source_document_id: str = ""
    field_path: str = ""
    excerpt: str = ""
    page_number: int | None = None
    row_number: int | None = None
    line_number: int | None = None
    table_id: str | None = None
    source_region: str = ""
    source_segment_id: str = ""
    cell_ids: list[str] = Field(default_factory=list)
    observation_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)

    def to_provenance(self) -> EvidenceProvenance:
        """Return this reference as shared evidence provenance.

        Returns:
            Evidence provenance for audit/export layers.
        """

        return EvidenceProvenance(
            source_document=self.source_document,
            source_document_id=self.source_document_id,
            field_path=self.field_path,
            excerpt=self.excerpt,
            page_number=self.page_number,
            line_number=self.line_number,
            row_number=self.row_number, table_id=self.table_id,
            source_region=self.source_region, source_segment_id=self.source_segment_id,
            cell_ids=self.cell_ids, observation_ids=self.observation_ids,
            confidence=self.confidence,
        )


class DocumentSuppliedClassificationCode(BaseModel):
    """HS/CN/TARIC code printed on a shipment document.

    Args:
        code: Code exactly as extracted from the source document.
        normalized_code: Digit-only normalized code used for comparison.
        source_document: Source document file name or logical identifier.
        document_type: Source document family.
        page_number: One-based source page number when available.
        excerpt: Short source excerpt shown to reviewers.
        confidence: Extraction confidence from 0.0 to 1.0.
        role: Classification role the source document plays.
        source_role: Source document role or legal function, when known.
        shipment_match_status: Whether this fact is linked to the primary
            shipment, retained for review, or unlinked.
        shipment_match_score: Match confidence for the source document.
        usable_for: Workflows allowed to consume this item-level evidence.
        source_reliability_for_field: Field-specific reliability label.
        evidence_strength: Whether the evidence decides, corroborates,
            conflicts, or is audit-only.
        normalization_status: Whether the extracted code normalized cleanly.
        raw_code: Raw source code exactly as extracted.
        jurisdiction_hint: Inferred source jurisdiction or code family.
        candidate_prefixes: Safe candidate inputs derived from the raw code.
        evidence_refs: Page/line provenance supporting the code.
    """

    code: str
    normalized_code: str = ""
    raw_code: str = ""
    source_document: str = ""
    document_type: DocumentType = DocumentType.UNKNOWN
    page_number: int | None = None
    excerpt: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    role: Literal["supporting", "source_declared", "customs_prior", "transport"] = "supporting"
    source_role: str = ""
    shipment_match_status: Literal["linked", "needs_review", "unlinked"] = "linked"
    shipment_match_score: float = Field(default=1.0, ge=0.0, le=1.0)
    usable_for: list[
        Literal[
            "classification",
            "origin",
            "valuation",
            "transport",
            "movement",
            "review_only",
        ]
    ] = Field(default_factory=lambda: ["classification"])
    source_reliability_for_field: Literal["high", "medium", "low", "review_only"] = "medium"
    evidence_strength: Literal["decisive", "corroborating", "conflicting", "audit_only"] = "corroborating"
    normalization_status: Literal["normalized", "invalid", "ambiguous", "missing"] = "normalized"
    jurisdiction_hint: Literal["UNKNOWN", "HS", "EU_CN", "EU_TARIC", "TR_GTIP"] = "UNKNOWN"
    candidate_prefixes: list[str] = Field(default_factory=list)
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_code(self) -> DocumentSuppliedClassificationCode:
        """Populate normalized source-code metadata when the caller omitted it.

        Returns:
            The validated document-supplied code.
        """

        if not self.raw_code:
            self.raw_code = self.code
        if not self.normalized_code:
            self.normalized_code = _digits(self.code)
        if self.jurisdiction_hint == "UNKNOWN":
            self.jurisdiction_hint = _classification_code_jurisdiction_hint(self.normalized_code)
        if not self.candidate_prefixes:
            self.candidate_prefixes = _classification_code_candidate_prefixes(
                self.normalized_code,
                self.jurisdiction_hint,
            )
        return self


class PhysicalFormEvidence(BaseModel):
    """Compact physical presentation facts used for classification.

    Args:
        physical_form: Physical product form such as resin, granules, or article.
        packaging_summary: Reviewer-facing packaging summary.
        package_count: Package count text.
        package_type: Package type text.
        net_weight: Net mass text.
        gross_weight: Gross mass text.
        evidence_refs: Provenance records supporting the physical form.
    """

    physical_form: str | None = None
    packaging_summary: str | None = None
    package_count: str | None = None
    package_type: str | None = None
    net_weight: str | None = None
    gross_weight: str | None = None
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)


class ClassificationEvidenceIndicator(BaseModel):
    """Document-backed indicator for primary form, article form, or use.

    Args:
        indicator_type: Indicator family.
        value: Normalized indicator text.
        source_document: Source document file name or logical identifier.
        field_path: Source field path.
        excerpt: Short source excerpt shown to reviewers.
        page_number: One-based source page number when available.
        confidence: Extraction confidence from 0.0 to 1.0.
        provenance: Provenance records supporting the indicator.
        source_role: Source document role or legal function, when known.
        shipment_match_status: Whether this indicator is linked to the primary
            shipment, retained for review, or unlinked.
        shipment_match_score: Match confidence for the source document.
        usable_for: Workflows allowed to consume this item-level evidence.
        source_reliability_for_field: Field-specific reliability label.
        evidence_strength: Whether the indicator decides, corroborates,
            conflicts, or is audit-only.
        normalization_status: Whether the indicator normalized cleanly.
    """

    indicator_type: Literal["primary_form", "finished_article", "intended_use", "conflict"]
    value: str
    source_document: str = ""
    field_path: str = ""
    excerpt: str = ""
    page_number: int | None = None
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    provenance: list[EvidenceProvenance] = Field(default_factory=list)
    source_role: str = ""
    shipment_match_status: Literal["linked", "needs_review", "unlinked"] = "linked"
    shipment_match_score: float = Field(default=1.0, ge=0.0, le=1.0)
    usable_for: list[
        Literal[
            "classification",
            "origin",
            "valuation",
            "transport",
            "movement",
            "review_only",
        ]
    ] = Field(default_factory=lambda: ["classification"])
    source_reliability_for_field: Literal["high", "medium", "low", "review_only"] = "medium"
    evidence_strength: Literal["decisive", "corroborating", "conflicting", "audit_only"] = "corroborating"
    normalization_status: Literal["normalized", "invalid", "ambiguous", "missing"] = "normalized"


class ClassificationEvidenceProfile(BaseModel):
    """Auditable classification evidence attached to a declaration line.

    Args:
        line_id: Normalized declaration line identifier.
        trade_name: Product trade or grade name.
        material_family: Material family such as polyethylene.
        polymer_type: Polymer subtype such as HDPE.
        grade_or_application: Grade or intended application wording.
        composition: Product composition or concentration wording.
        manufacturer: Manufacturer identity from product evidence.
        technical_standard: Technical specification or standard reference.
        melt_flow_rate: Melt-flow specification when supplied.
        physical_form: Physical product form from documents.
        packaging_summary: Concise packaging and presentation summary.
        package_count: Package count text.
        package_type: Package type text.
        net_weight: Net mass text.
        gross_weight: Gross mass text.
        density_value: Density value when supplied.
        density_unit: Density unit when supplied.
        specific_gravity: Specific gravity when supplied.
        physical_form_evidence: Structured physical form facts.
        document_hs_codes: Document-supplied HS/CN/TARIC code facts.
        prior_customs_codes: Historical customs-output codes retained only for
            reviewer comparison.
        technical_analysis_rows: Product-matched COA/quality analyte rows.
        primary_form_indicators: Evidence pointing to primary-form goods.
        finished_article_indicators: Evidence pointing to finished articles.
        intended_use_indicators: Evidence pointing to grade/application.
        contradictions: Classification-relevant evidence conflicts.
        evidence_refs: Provenance records supporting the profile.
        summary: Compact reviewer-facing evidence summary.
        other_document_notes: Reviewer-Other filenames and short goods context.
        shipment_match_status: Aggregate evidence linkage status.
        shipment_match_score: Aggregate linkage confidence.
    """

    line_id: str
    shipment_match_status: Literal["linked", "needs_review", "unlinked"] = "linked"
    shipment_match_score: float = Field(default=1.0, ge=0.0, le=1.0)
    trade_name: str | None = None
    material_family: str | None = None
    polymer_type: str | None = None
    grade_or_application: str | None = None
    composition: str | None = None
    manufacturer: str | None = None
    technical_standard: str | None = None
    melt_flow_rate: str | None = None
    physical_form: str | None = None
    packaging_summary: str | None = None
    package_count: str | None = None
    package_type: str | None = None
    net_weight: str | None = None
    gross_weight: str | None = None
    density_value: Decimal | None = None
    density_unit: str | None = None
    specific_gravity: Decimal | None = None
    physical_form_evidence: PhysicalFormEvidence | None = None
    document_hs_codes: list[DocumentSuppliedClassificationCode] = Field(default_factory=list)
    prior_customs_codes: list[DocumentSuppliedClassificationCode] = Field(default_factory=list)
    technical_analysis_rows: list[TechnicalAnalysisRow] = Field(default_factory=list)
    primary_form_indicators: list[ClassificationEvidenceIndicator] = Field(default_factory=list)
    finished_article_indicators: list[ClassificationEvidenceIndicator] = Field(default_factory=list)
    intended_use_indicators: list[ClassificationEvidenceIndicator] = Field(default_factory=list)
    contradictions: list[EvidenceConflict] = Field(default_factory=list)
    evidence_refs: list[EvidenceProvenance] = Field(default_factory=list)
    summary: str = ""
    other_document_notes: list[str] = Field(default_factory=list)


class NormalizedDeclarationLine(BaseModel):
    """Declaration line item normalized from extracted goods facts.

    Args:
        line_id: Stable normalized line identifier.
        source_line_id: Source extracted goods line identifier.
        sku: Product SKU from source facts or product-master match.
        description: Declaration goods description.
        quantity: Quantity value.
        unit: Quantity unit.
        net_mass: Net mass text.
        gross_mass: Gross mass text.
        package_count: Package count text.
        package_type: Package type text.
        value: Line value text.
        currency: Currency code.
        origin_country: Goods origin country.
        supplier: Supplier or seller.
        hs_code: Source HS/CN/TARIC code, when present.
        document_references: Source references supporting the line.
        confidence: Aggregate normalized-line confidence.
        duplicate_group_id: Duplicate group identifier.
        duplicate_of_line_id: Canonical duplicate line, if any.
        product_master_match: Best product-master match.
        classification_evidence: Classification evidence profile for downstream review.
        controls: Reviewer split/merge/duplicate controls.
        missing_source_warnings: Missing-source warnings inherited from facts.
    """

    line_id: str
    source_line_id: str
    sku: str | None = None
    description: str
    quantity: float | None = None
    exact_quantity: ExactCustomsNumber | None = None
    unit: str | None = None
    exact_unit_price: ExactCustomsNumber | None = None
    net_mass: str | None = None
    gross_mass: str | None = None
    package_count: str | None = None
    package_type: str | None = None
    value: str | None = None
    exact_value: ExactCustomsNumber | None = None
    currency: str = "EUR"
    origin_country: str | None = None
    supplier: str | None = None
    hs_code: str | None = None
    document_references: list[DeclarationDocumentReference] = Field(default_factory=list)
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    duplicate_group_id: str | None = None
    duplicate_of_line_id: str | None = None
    product_master_match: ProductMasterMatch | None = None
    classification_evidence: ClassificationEvidenceProfile | None = None
    controls: list[DeclarationLineControl] = Field(default_factory=list)
    missing_source_warnings: list[DeclarationMissingSourceWarning] = Field(default_factory=list)
    source_observation_ids: tuple[str, ...] = ()
    review_command_ids: tuple[str, ...] = ()
    approved_snapshot_id: str | None = None
    approved_snapshot_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    approved_line_set_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def classification_eligible_line_hs_code(line: NormalizedDeclarationLine) -> str | None:
    """Return the source code that may participate in classification decisions.

    Audit-only, unlinked, and needs-review document codes remain in the
    classification evidence profile for reviewer inspection, but cannot enter
    the scalar ``hs_code`` field as a source value for downstream decisions.
    A matched product-master TARIC remains an eligible deterministic fallback.
    """

    source_code = line.hs_code
    source_digits = _digits(source_code or "")
    evidence = line.classification_evidence
    if source_digits and evidence is None:
        return source_code
    matching_document_code = False
    if source_digits and evidence is not None:
        for document_code in evidence.document_hs_codes:
            document_digits = _digits(document_code.normalized_code or document_code.code)
            if document_digits != source_digits:
                continue
            matching_document_code = True
            if document_code.normalization_status != "normalized":
                continue
            if document_code.shipment_match_status != "linked":
                continue
            if document_code_may_support_classification(document_code):
                return source_code
    if source_digits and not matching_document_code:
        return source_code

    product_master_code = line.product_master_match.taric_code if line.product_master_match is not None else None
    return product_master_code if _digits(product_master_code or "") else None


def document_code_may_support_classification(document_code: object) -> bool:
    """Return whether a document HS/CN/TARIC code may influence classification."""

    usable_for = set(getattr(document_code, "usable_for", ["classification"]))
    evidence_strength = getattr(document_code, "evidence_strength", "corroborating")
    document_type = getattr(document_code, "document_type", DocumentType.UNKNOWN)
    document_type_value = getattr(document_type, "value", document_type)
    if "classification" not in usable_for:
        return False
    if evidence_strength == "audit_only":
        return False
    if document_type_value == DocumentType.BILL_OF_LADING.value:
        return (
            getattr(document_code, "source_reliability_for_field", "medium") == "high"
            and evidence_strength == "decisive"
        )
    return True


def _single_promotable_document_hs_code(
    profile: ClassificationEvidenceProfile | None,
) -> str | None:
    """Return one linked source document code that can seed classification."""

    if profile is None:
        return None
    eligible: dict[str, str] = {}
    for document_code in profile.document_hs_codes:
        normalized = _digits(document_code.normalized_code or document_code.code)
        if not normalized:
            continue
        if document_code.normalization_status != "normalized":
            continue
        if document_code.shipment_match_status != "linked":
            continue
        if not document_code_may_support_classification(document_code):
            continue
        eligible.setdefault(normalized, normalized)
    if len(eligible) == 1:
        return next(iter(eligible.values()))
    return None


class DeclarationLineNormalizationResult(BaseModel):
    """Result of declaration line-item normalization.

    Args:
        lines: Normalized declaration lines.
        duplicate_groups: Map of duplicate group IDs to line IDs.
        split_merge_controls: Reviewer controls requiring line split or merge review.
        missing_source_warnings: Shipment-level warnings inherited from extraction.
        source_line_ids_in_scope: Source row IDs selected for declaration normalization.
    """

    lines: list[NormalizedDeclarationLine] = Field(default_factory=list)
    duplicate_groups: dict[str, list[str]] = Field(default_factory=dict)
    split_merge_controls: list[DeclarationLineControl] = Field(default_factory=list)
    missing_source_warnings: list[DeclarationMissingSourceWarning] = Field(default_factory=list)
    source_line_ids_in_scope: tuple[str, ...] = ()


def normalize_declaration_lines(
    fact_bundle: DeclarationFactBundle,
    *,
    product_master: list[ProductMasterRecord] | None = None,
    source_document_types: dict[str, DocumentType] | None = None,
    primary_goods_document: str | None = None,
    primary_invoice_scope_documents: list[str] | None = None,
    primary_goods_document_id: str | None = None,
    primary_invoice_scope_document_ids: list[str] | None = None,
    document_links: list[DocumentLink] | None = None,
    entity_graph: PacketEntityGraph | None = None,
    document_records: list[DocumentRecord] | None = None,
) -> DeclarationLineNormalizationResult:
    """Normalize extracted declaration goods facts into declaration lines.

    Args:
        fact_bundle: Extracted declaration fact bundle from document intelligence.
        product_master: Optional product-master records used for SKU reuse.
        source_document_types: Optional filename-to-document-type map used for evidence roles.
        primary_goods_document: Optional authoritative commercial-invoice
            document name. When supplied, only goods lines evidenced by this
            primary document become declaration rows; supporting documents
            remain classification/valuation evidence instead of extra rows.
        primary_invoice_scope_documents: Optional same-parent commercial
            invoice segment names included in the selected primary scope.
        document_links: Optional primary-shipment links used to mark evidence
            as linked, review-only, or unlinked.

    Returns:
        Normalized declaration lines with duplicate/product-master controls.
    """

    records = product_master or []
    primary_invoice_scope_documents = primary_invoice_scope_documents or []
    effective_source_document_types = dict(source_document_types or {})
    document_record_list = document_records or []
    records_by_filename: dict[str, list[DocumentRecord]] = {}
    for record in document_record_list:
        records_by_filename.setdefault(record.filename, []).append(record)
    filename_counts = {filename: len(matching_records) for filename, matching_records in records_by_filename.items()}
    source_facts = (
        *fact_bundle.all_facts(),
        *fact_bundle.alternatives,
    )
    anchor_source_ids_by_filename: dict[str, set[str]] = {}
    for fact in source_facts:
        for anchor in fact.anchors:
            stable_id = anchor.source_document_id or anchor.source_segment_id
            if stable_id and anchor.source_document:
                anchor_source_ids_by_filename.setdefault(
                    anchor.source_document,
                    set(),
                ).add(stable_id)
    graph_native = entity_graph is not None and bool(
        entity_graph.entities or entity_graph.links or entity_graph.migration_issues
    )
    stable_identity_mode = bool(
        graph_native
        or primary_goods_document_id
        or primary_invoice_scope_document_ids
        or any(
            anchor.source_document_id or anchor.source_segment_id for fact in source_facts for anchor in fact.anchors
        )
        or any(record.document_id or record.segment_id for record in document_record_list)
    )
    ambiguous_primary_scope = False
    ambiguous_legacy_names = {filename for filename, count in filename_counts.items() if count > 1} | {
        filename for filename, stable_ids in anchor_source_ids_by_filename.items() if len(stable_ids) > 1
    }

    def unique_legacy_source_key(filename: str | None) -> str | None:
        if not filename:
            return None
        if document_record_list:
            matches = records_by_filename.get(filename, [])
            if len(matches) != 1:
                return None
            record = matches[0]
            return record.document_id or record.segment_id or record.filename
        stable_ids = anchor_source_ids_by_filename.get(filename, set())
        return next(iter(stable_ids)) if len(stable_ids) == 1 else None

    if stable_identity_mode:
        if document_record_list:
            effective_source_document_types = {}
            for record in document_record_list:
                stable_ids = {identity for identity in (record.document_id, record.segment_id) if identity}
                for stable_id in stable_ids:
                    effective_source_document_types[stable_id] = record.document_type
                if filename_counts.get(record.filename) == 1:
                    effective_source_document_types[record.filename] = record.document_type
        else:
            for filename, stable_ids in anchor_source_ids_by_filename.items():
                if len(stable_ids) != 1 or filename not in effective_source_document_types:
                    continue
                effective_source_document_types[next(iter(stable_ids))] = effective_source_document_types[filename]
            for filename in ambiguous_legacy_names:
                effective_source_document_types.pop(filename, None)

        resolved_primary = primary_goods_document_id or unique_legacy_source_key(primary_goods_document)
        resolved_scope = list(dict.fromkeys(primary_invoice_scope_document_ids or []))
        for filename in primary_invoice_scope_documents:
            source_key = unique_legacy_source_key(filename)
            if source_key and source_key not in resolved_scope:
                resolved_scope.append(source_key)

        requested_stable_keys = {key for key in (resolved_primary, *resolved_scope) if key}
        for record in document_record_list:
            record_ids = {identity for identity in (record.document_id, record.segment_id) if identity}
            if (
                record_ids & requested_stable_keys
                and filename_counts.get(record.filename) == 1
                and record.filename not in resolved_scope
            ):
                resolved_scope.append(record.filename)

        if not resolved_primary and not resolved_scope:
            commercial_records = [
                record for record in document_record_list if record.document_type == DocumentType.COMMERCIAL_INVOICE
            ]
            if len(commercial_records) == 1:
                record = commercial_records[0]
                resolved_primary = record.document_id or record.segment_id or record.filename
                if filename_counts.get(record.filename) == 1:
                    resolved_scope.append(record.filename)
            elif (
                len(commercial_records) > 1
                or primary_goods_document in ambiguous_legacy_names
                or set(primary_invoice_scope_documents) & ambiguous_legacy_names
            ):
                ambiguous_primary_scope = True

        primary_goods_document = resolved_primary
        primary_invoice_scope_documents = resolved_scope
    elif document_record_list:
        effective_source_document_types = {
            record.filename: record.document_type
            for record in document_record_list
            if filename_counts.get(record.filename) == 1
        }
        ambiguous_primary_scope = bool(
            primary_goods_document in ambiguous_legacy_names
            or set(primary_invoice_scope_documents) & ambiguous_legacy_names
        )
    fact_bundle = _fact_bundle_with_suppressed_package_facts(fact_bundle)
    selectable_goods_lines = [
        line
        for line in fact_bundle.goods.lines
        if not {
            anchor.source_document
            for fact in line.facts()
            for anchor in fact.anchors
            if not (anchor.source_document_id or anchor.source_segment_id)
        }
        & ambiguous_legacy_names
    ]
    selected_goods_lines = (
        []
        if ambiguous_primary_scope
        else _select_declaration_goods_lines(
            selectable_goods_lines,
            source_document_types=effective_source_document_types,
            primary_goods_document=primary_goods_document,
            primary_invoice_scope_documents=primary_invoice_scope_documents,
        )
    )
    single_line_total_value = _single_line_invoice_total_value(
        selected_goods_lines,
        fact_bundle,
        primary_goods_document=primary_goods_document,
        primary_invoice_scope_documents=primary_invoice_scope_documents,
    )
    links_by_source = _entity_links_by_source(entity_graph, document_record_list)
    if not graph_native and document_links:
        legacy_links_by_source = _links_by_source(document_links)
        links_by_source = dict(legacy_links_by_source)
        for filename, stable_ids in anchor_source_ids_by_filename.items():
            if len(stable_ids) != 1:
                continue
            legacy_link = legacy_links_by_source.get(filename)
            if legacy_link is not None:
                links_by_source[next(iter(stable_ids))] = legacy_link
    goods_with_description = [
        goods_line
        for goods_line in selected_goods_lines
        if goods_line.description is not None
    ]
    allow_shipment_package_fallback = len(goods_with_description) == 1
    lines = [
        _normalize_goods_line(
            goods_line,
            fact_bundle,
            index=index,
            product_master=records,
            source_document_types=effective_source_document_types,
            document_links=document_links or [],
            entity_links_by_source=links_by_source,
            line_value_override=single_line_total_value if index == 1 else None,
            allow_shipment_package_fallback=allow_shipment_package_fallback,
        )
        for index, goods_line in enumerate(selected_goods_lines, 1)
    ]
    _recover_unique_packing_descriptions(lines, fact_bundle, links_by_source)
    _attach_unique_packing_weights(lines, fact_bundle, links_by_source)
    duplicate_groups = _apply_duplicate_controls(lines)
    split_merge_controls = _line_level_controls(lines)
    missing_source_warnings = [warning.model_copy(deep=True) for warning in fact_bundle.missing_source_warnings]
    if not lines:
        rescue_warning = _supporting_goods_line_rescue_warning(fact_bundle.goods.lines)
        if rescue_warning is not None:
            missing_source_warnings.append(rescue_warning)
    if ambiguous_primary_scope or len(selectable_goods_lines) < len(fact_bundle.goods.lines):
        missing_source_warnings.append(
            DeclarationMissingSourceWarning(
                field_key="goods.line_items",
                message=(
                    "Duplicate legacy document names require stable document identity "
                    "before declaration goods lines can be selected."
                ),
                expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                severity="blocked",
                related_fact_keys=["goods.description", "goods.quantity", "goods.value"],
            )
        )
    return DeclarationLineNormalizationResult(
        lines=lines,
        duplicate_groups=duplicate_groups,
        split_merge_controls=split_merge_controls,
        missing_source_warnings=missing_source_warnings,
        source_line_ids_in_scope=tuple(sorted({line.line_id for line in selected_goods_lines})),
    )


def _fact_bundle_with_suppressed_package_facts(
    fact_bundle: DeclarationFactBundle,
) -> DeclarationFactBundle:
    """Attach mass/package facts recovered from suppressed goods-row candidates."""

    package_updates: dict[str, DeclarationFact] = {}
    if fact_bundle.packages.net_weight is None:
        net_weight = _suppressed_weight_fact(
            fact_bundle.goods.lines,
            reason="net_weight_row",
            key="package.net_weight",
            label="Net weight",
        )
        if net_weight is not None:
            package_updates["net_weight"] = net_weight
    if fact_bundle.packages.gross_weight is None:
        gross_weight = _suppressed_weight_fact(
            fact_bundle.goods.lines,
            reason="gross_weight_row",
            key="package.gross_weight",
            label="Gross weight",
        )
        if gross_weight is not None:
            package_updates["gross_weight"] = gross_weight
    package_count, package_type = _suppressed_package_facts(fact_bundle.goods.lines)
    if fact_bundle.packages.package_count is None and package_count is not None:
        package_updates["package_count"] = package_count
    if fact_bundle.packages.package_type is None and package_type is not None:
        package_updates["package_type"] = package_type
    if not package_updates:
        return fact_bundle
    return fact_bundle.model_copy(
        update={
            "packages": fact_bundle.packages.model_copy(update=package_updates),
        }
    )


def _suppressed_weight_fact(
    goods_lines: list[DeclarationGoodsLine],
    *,
    reason: str,
    key: str,
    label: str,
) -> DeclarationFact | None:
    for goods_line in goods_lines:
        if _goods_line_candidate_issue(goods_line) != reason:
            continue
        value = _goods_line_measure_text(goods_line)
        if value is not None:
            return _package_fact_from_goods_line(goods_line, key=key, label=label, value=value)
    return None


def _suppressed_package_facts(
    goods_lines: list[DeclarationGoodsLine],
) -> tuple[DeclarationFact | None, DeclarationFact | None]:
    for goods_line in goods_lines:
        if _goods_line_candidate_issue(goods_line) != "package_only_row":
            continue
        package_count_value = (
            _fact_text(goods_line.quantity) or _fact_text(goods_line.package_count) or _fact_text(goods_line.value)
        )
        package_type_value = _fact_text(goods_line.description) or _fact_text(goods_line.unit)
        package_count = (
            _package_fact_from_goods_line(
                goods_line,
                key="package.package_count",
                label="Package count",
                value=package_count_value,
            )
            if package_count_value is not None
            else None
        )
        package_type = (
            _package_fact_from_goods_line(
                goods_line,
                key="package.package_type",
                label="Package type",
                value=package_type_value,
            )
            if package_type_value is not None
            else None
        )
        return package_count, package_type
    return None, None


def _goods_line_measure_text(goods_line: DeclarationGoodsLine) -> str | None:
    amount = _fact_text(goods_line.quantity) or _fact_text(goods_line.value)
    unit = _fact_text(goods_line.unit) or _fact_text(goods_line.currency)
    if amount and unit:
        return f"{amount} {unit}"
    return amount


def _package_fact_from_goods_line(
    goods_line: DeclarationGoodsLine,
    *,
    key: str,
    label: str,
    value: str,
) -> DeclarationFact:
    anchors = [anchor.model_copy(update={"field_path": key}) for fact in goods_line.facts() for anchor in fact.anchors]
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.PACKAGE,
        value=value,
        label=label,
        confidence=goods_line.confidence,
        anchors=anchors,
        material=True,
    )


def _select_declaration_goods_lines(
    goods_lines: list[DeclarationGoodsLine],
    *,
    source_document_types: dict[str, DocumentType],
    primary_goods_document: str | None,
    primary_invoice_scope_documents: list[str],
) -> list[DeclarationGoodsLine]:
    """Return goods rows allowed to become declaration line items.

    Args:
        goods_lines: Source goods rows extracted from the declaration fact bundle.
        source_document_types: Filename-to-document-type map for source role checks.
        primary_goods_document: Authoritative commercial invoice document name.
        primary_invoice_scope_documents: Segment names included in the selected
            primary commercial invoice scope.

    Returns:
        Goods rows scoped to the primary commercial invoice when that boundary
        is available; otherwise the original rows for legacy/simple inputs.
    """

    if not goods_lines:
        return []

    primary_documents = set(primary_invoice_scope_documents)
    if primary_goods_document:
        primary_documents.add(primary_goods_document)
    if not primary_documents:
        fallback_primary = _single_commercial_invoice_document(source_document_types)
        if fallback_primary:
            primary_documents.add(fallback_primary)
    if not primary_documents:
        if source_document_types:
            commercial_invoice_lines = [
                line for line in goods_lines if line.source_document_type == DocumentType.COMMERCIAL_INVOICE
            ]
            if commercial_invoice_lines:
                return _filter_declaration_goods_lines(commercial_invoice_lines)
            return []
        return _filter_declaration_goods_lines(goods_lines)

    primary_lines = [
        line
        for line in goods_lines
        if _goods_line_matches_primary_documents(line, primary_documents)
        and line.source_document_type == DocumentType.COMMERCIAL_INVOICE
    ]
    if primary_lines:
        return _filter_declaration_goods_lines(primary_lines)

    return _filter_declaration_goods_lines(
        [
            line
            for line in goods_lines
            if line.source_document_type == DocumentType.COMMERCIAL_INVOICE and not _goods_line_source_documents(line)
        ]
    )


def _goods_line_matches_primary_documents(
    goods_line: DeclarationGoodsLine,
    primary_documents: set[str],
) -> bool:
    """Return whether a goods row belongs to the selected invoice scope."""

    source_documents = _goods_line_source_documents(goods_line)
    if source_documents & primary_documents:
        return True
    primary_scope_keys = {_document_scope_key(document) for document in primary_documents if document}
    if not primary_scope_keys:
        return False
    return any(
        _document_scope_key(source_document) in primary_scope_keys
        for source_document in source_documents
        if source_document
    )


def _document_scope_key(document_name: str) -> str:
    """Normalize base document and page-segment names to the same scope key."""

    base = re.sub(r"#pages?=.*$", "", document_name.strip(), flags=re.IGNORECASE)
    return " ".join(base.casefold().split())


def _supporting_goods_line_rescue_warning(
    goods_lines: list[DeclarationGoodsLine],
) -> DeclarationMissingSourceWarning | None:
    """Build a sanitized blocker when only supporting line candidates remain."""

    supporting_candidates = [
        line
        for line in _filter_declaration_goods_lines(goods_lines)
        if line.source_document_type != DocumentType.COMMERCIAL_INVOICE
    ]
    if not supporting_candidates:
        return None
    return DeclarationMissingSourceWarning(
        field_key="goods.line_items",
        message=(
            "Primary commercial invoice did not yield declaration goods lines; "
            f"{len(supporting_candidates)} supporting-document candidate line(s) "
            "require reviewer promotion before processing."
        ),
        expected_sources=[DocumentType.COMMERCIAL_INVOICE],
        severity="blocked",
        related_fact_keys=["goods.description", "goods.quantity", "goods.value"],
    )


def _filter_declaration_goods_lines(
    goods_lines: list[DeclarationGoodsLine],
) -> list[DeclarationGoodsLine]:
    """Drop OCR artifacts that are not declaration goods lines."""

    filtered: list[DeclarationGoodsLine] = []
    for index, line in enumerate(goods_lines, start=1):
        issue = _goods_line_candidate_issue(line)
        if issue is not None:
            _log_goods_line_suppressed(line, line_index=index, reason=issue)
            continue
        filtered.append(line)
    return filtered


def _is_non_declaration_goods_line(goods_line: DeclarationGoodsLine) -> bool:
    return _goods_line_candidate_issue(goods_line) is not None


def _goods_line_candidate_issue(goods_line: DeclarationGoodsLine) -> str | None:
    """Return the suppression reason when a candidate row is not goods."""

    description = _fact_text(goods_line.description) or ""
    normalized_description = _normalized_goods_label(description)
    if normalized_description in _NET_WEIGHT_DESCRIPTION_TOKENS:
        return "net_weight_row"
    if normalized_description in _GROSS_WEIGHT_DESCRIPTION_TOKENS:
        return "gross_weight_row"
    if normalized_description in _WEIGHT_ONLY_DESCRIPTION_TOKENS:
        return "weight_only_row"
    if normalized_description in _TOTAL_ONLY_DESCRIPTION_TOKENS:
        return "total_only_row"
    text = " ".join(
        value
        for value in (
            description,
            _fact_text(goods_line.value) or "",
            _fact_text(goods_line.unit) or "",
            _fact_text(goods_line.currency) or "",
        )
        if value
    )
    if _FOOTER_GOODS_LINE_RE.search(text):
        return "footer_or_certification_text"
    if (
        goods_line.source_document_type == DocumentType.COMMERCIAL_INVOICE
        and goods_identity_requires_review(description)
        and goods_line.quantity is not None
        and goods_line.value is not None
        and _money_amount_for_goods_line(goods_line) is not None
        and _goods_line_currency(goods_line, DeclarationFactBundle())
    ):
        # A priced invoice row is still part of the commercial line set even
        # when its identity needs correction. Do not silently drop its value.
        return None
    if _is_fragmentary_goods_description(description):
        return "fragmentary_description"
    if _is_package_only_goods_line(goods_line, normalized_description):
        return "package_only_row"
    if _is_pure_weight_goods_line(goods_line, normalized_description):
        return "weight_only_row"
    if _is_financial_or_incoterm_only_goods_line(text, goods_line, description):
        return "financial_or_incoterm_row"
    if not _has_credible_goods_description(goods_line, description):
        return "non_goods_description"
    return None


def _normalized_goods_label(value: str) -> str:
    return " ".join(value.casefold().split()).strip(" ,.;:-\"'")


def _is_package_only_goods_line(
    goods_line: DeclarationGoodsLine,
    normalized_description: str,
) -> bool:
    tokens = set(_description_tokens(normalized_description))
    if tokens and tokens <= _PACKAGE_ONLY_DESCRIPTION_TOKENS:
        return True
    unit = _unit_token(_fact_text(goods_line.unit)) or _unit_token(_fact_text(goods_line.currency))
    return (
        unit in _PACKAGE_UNIT_TOKENS
        and _fact_text(goods_line.quantity) is not None
        and not _has_credible_goods_description(goods_line, normalized_description)
    )


def _is_pure_weight_goods_line(
    goods_line: DeclarationGoodsLine,
    normalized_description: str,
) -> bool:
    tokens = set(_description_tokens(normalized_description))
    if tokens and tokens <= _WEIGHT_ONLY_DESCRIPTION_TOKENS | {"weight"}:
        return True
    unit = _unit_token(_fact_text(goods_line.unit)) or _unit_token(_fact_text(goods_line.currency))
    has_weight_label = any(token in tokens for token in {"net", "nett", "gross", "brut", "brüt", "weight"})
    has_weight_value = _fact_text(goods_line.quantity) is not None or _fact_text(goods_line.value) is not None
    has_credible_description = _has_credible_goods_description(goods_line, normalized_description)
    return (
        unit in _MASS_UNIT_TOKENS
        and has_weight_value
        and (has_weight_label or not has_credible_description)
        and not has_credible_description
    )


def _is_financial_or_incoterm_only_goods_line(
    text: str,
    goods_line: DeclarationGoodsLine,
    description: str,
) -> bool:
    if not _PAYMENT_BANK_TAX_OR_INCOTERM_RE.search(text):
        return False
    return not _has_credible_goods_description(goods_line, description)


def _has_credible_goods_description(
    goods_line: DeclarationGoodsLine,
    description: str,
) -> bool:
    if _has_credible_product_description(description):
        return True
    return _is_terse_product_goods_line(goods_line, description)


def _is_terse_product_goods_line(
    goods_line: DeclarationGoodsLine,
    description: str,
) -> bool:
    tokens = _description_tokens(description)
    return (
        len(tokens) == 1
        and tokens[0] in _TERSE_PRODUCT_DESCRIPTION_TOKENS
        and _fact_text(goods_line.quantity) is not None
        and _fact_text(goods_line.value) is not None
    )


def _has_credible_product_description(description: str) -> bool:
    return any(token not in _NON_PRODUCT_DESCRIPTION_TOKENS for token in _description_tokens(description))


def _description_tokens(value: str) -> list[str]:
    return [token.casefold() for token in re.findall(r"[0-9A-Za-z\u0400-\u04FF]{3,}", value)]


def _unit_token(value: str | None) -> str | None:
    token = re.sub(r"[^0-9A-Za-z]", "", value or "").upper()
    return token or None


def _log_goods_line_suppressed(
    goods_line: DeclarationGoodsLine,
    *,
    line_index: int,
    reason: str,
) -> None:
    logger.warning(
        "declaration_goods_line.suppressed",
        extra={
            "event": "declaration_goods_line.suppressed",
            "source_document_id": safe_document_log_id(_primary_goods_line_source_document(goods_line)),
            "line_index": line_index,
            "source_line_id_hash": safe_document_log_id(goods_line.line_id),
            "reason": reason,
            "source_excerpt_hash": _goods_line_excerpt_hash(goods_line),
        },
    )


def _primary_goods_line_source_document(goods_line: DeclarationGoodsLine) -> str:
    source_documents = sorted(_goods_line_source_documents(goods_line))
    return source_documents[0] if source_documents else ""


def _goods_line_excerpt_hash(goods_line: DeclarationGoodsLine) -> str:
    text = _short_text(_goods_line_excerpt(goods_line) or _fact_text(goods_line.description) or "", max_length=512)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _goods_line_excerpt(goods_line: DeclarationGoodsLine) -> str:
    excerpts: list[str] = []
    for fact in goods_line.facts():
        for anchor in fact.anchors:
            if anchor.excerpt:
                excerpts.append(anchor.excerpt)
    return " ".join(excerpts)


def _is_fragmentary_goods_description(description: str) -> bool:
    stripped = description.strip()
    if not stripped:
        return True
    meaningful_tokens = [
        token
        for token in re.findall(r"[0-9A-Za-z\u0400-\u04FF]{3,}", stripped)
        if token.casefold() not in _WEIGHT_ONLY_DESCRIPTION_TOKENS
    ]
    return not meaningful_tokens and any(character in stripped for character in ",;%")


def _single_commercial_invoice_document(
    source_document_types: dict[str, DocumentType],
) -> str | None:
    invoice_documents = [
        document
        for document, document_type in source_document_types.items()
        if document_type == DocumentType.COMMERCIAL_INVOICE
    ]
    return invoice_documents[0] if len(invoice_documents) == 1 else None


def _goods_line_has_source_document(
    goods_line: DeclarationGoodsLine,
    source_document: str,
) -> bool:
    return source_document in _goods_line_source_documents(goods_line)


def _anchor_source_identity(anchor: DeclarationSourceAnchor) -> str:
    """Return a stable source key without falling back past a supplied ID."""

    return anchor.source_document_id or anchor.source_segment_id or anchor.source_document


def _goods_line_source_documents(
    goods_line: DeclarationGoodsLine,
) -> set[str]:
    source_documents: set[str] = set()
    for fact in goods_line.facts():
        for anchor in fact.anchors:
            identity = _anchor_source_identity(anchor)
            if identity:
                source_documents.add(identity)
            if anchor.source_document:
                source_documents.add(anchor.source_document)
    return source_documents


def _origin_country_for_line(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
    *,
    match: ProductMasterMatch | None,
    source_document_types: dict[str, DocumentType],
    document_links: list[DocumentLink],
    entity_links_by_source: dict[str, DocumentLink] | None = None,
) -> str | None:
    """Return the highest-priority product-origin country for a line."""

    links_by_source = entity_links_by_source or _links_by_source(document_links)
    candidates: list[_OriginCountryCandidate] = []
    raw_candidates: list[str] = []
    raw_candidate_sources: set[str] = set()
    for fact, field_key, fallback_document_type in _origin_country_candidate_facts(
        goods_line,
        fact_bundle,
    ):
        raw_value = _fact_value_text(fact)
        field_path = _origin_fact_field_path(fact, fallback=field_key)
        document_type = _origin_fact_document_type(
            fact,
            fallback=fallback_document_type,
            source_document_types=source_document_types,
        )
        source_document = _origin_fact_source_document(fact) or document_type.value
        if raw_value:
            raw_candidates.append(f"{raw_value}({source_document})")
            raw_candidate_sources.add(source_document)
        if not _origin_fact_source_may_decide(
            fact,
            source_document=source_document,
            links_by_source=links_by_source,
            source_document_types=source_document_types,
        ):
            _log_origin_candidate_rejected(
                "shipment_linkage_not_decisive",
                raw_value=raw_value,
                source_document=source_document,
                document_type=document_type,
                field_path=field_path,
                confidence=fact.confidence,
            )
            continue
        if document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
            _log_origin_candidate_rejected(
                "atr_movement_not_product_origin_proof",
                raw_value=raw_value,
                source_document=source_document,
                document_type=document_type,
                field_path=field_path,
                confidence=fact.confidence,
            )
            continue
        origin_country = _normalize_origin_country_text(raw_value)
        if not origin_country:
            continue
        candidates.append(
            _OriginCountryCandidate(
                rank=source_rank(field_key, document_type),
                confidence_sort=-fact.confidence,
                country=origin_country,
                source_document=source_document,
                source_type=document_type.value,
                field_path=field_path,
                confidence=fact.confidence,
                decision_reason=_origin_decision_reason(field_key, document_type),
            )
        )

    if raw_candidates:
        logger.info(
            "origin.candidates_found line_id=%s candidate_count=%s source_count=%s",
            goods_line.line_id,
            len(raw_candidates),
            len(raw_candidate_sources),
        )
        logger.debug(
            "origin.raw_candidates_found line_id=%s values=%s",
            goods_line.line_id,
            ";".join(raw_candidates),
        )
    if candidates:
        selected = sorted(
            candidates,
            key=lambda candidate: (candidate.rank, candidate.confidence_sort),
        )[0]
        logger.info(
            ("origin.product_origin_selected country=%s source_type=%s field_path=%s confidence=%.2f reason=%s"),
            selected.country,
            selected.source_type,
            selected.field_path,
            selected.confidence,
            selected.decision_reason,
        )
        logger.debug(
            "origin.product_origin_selected_source country=%s source=%s field_path=%s",
            selected.country,
            selected.source_document,
            selected.field_path,
        )
        return selected.country
    if match is None:
        return None
    normalized_match_origin = _normalize_origin_country_text(match.origin_country)
    if normalized_match_origin:
        logger.info(
            (
                "origin.product_origin_selected country=%s "
                "source_type=product_master field_path=product_master.origin_country "
                "confidence=%.2f reason=accepted_product_master_origin"
            ),
            normalized_match_origin,
            match.score,
        )
    return normalized_match_origin


def _log_origin_candidate_rejected(
    reason: str,
    *,
    raw_value: str,
    source_document: str,
    document_type: DocumentType,
    field_path: str,
    confidence: float,
) -> None:
    logger.info(
        ("origin.candidate_rejected reason=%s source_type=%s field_path=%s confidence=%.2f"),
        reason,
        document_type.value,
        field_path,
        confidence,
    )
    if raw_value:
        logger.debug(
            "origin.candidate_rejected_raw reason=%s source=%s field_path=%s value=%r",
            reason,
            source_document,
            field_path,
            raw_value,
        )


def _origin_fact_field_path(fact: DeclarationFact, *, fallback: str) -> str:
    for anchor in fact.anchors:
        if anchor.field_path:
            return anchor.field_path
    return fallback


def _origin_decision_reason(field_key: str, document_type: DocumentType) -> str:
    if document_type in {
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.SUPPLIER_DECLARATION,
    }:
        return "accepted_certificate_origin_field"
    if field_key == "goods.origin_country":
        return "accepted_goods_origin_field"
    if field_key == "country.origin_country":
        return "accepted_country_origin_field"
    return "accepted_origin_field"


def _origin_country_candidate_facts(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
) -> list[tuple[DeclarationFact, str, DocumentType]]:
    """Return selected and retained origin facts that may affect a goods line."""

    candidates: list[tuple[DeclarationFact, str, DocumentType]] = []
    if goods_line.origin_country is not None:
        candidates.append((goods_line.origin_country, "goods.origin_country", goods_line.source_document_type))
    for fact in goods_line.supporting_facts:
        if fact.key.casefold() == "goods.origin_country":
            candidates.append((fact, "goods.origin_country", DocumentType.UNKNOWN))
    for row in _certificate_goods_rows_for_line(goods_line, fact_bundle):
        if row.origin_country:
            candidates.append(
                (
                    _certificate_row_fact(
                        row,
                        key="goods.origin_country",
                        value=row.origin_country,
                        label="Certificate goods origin country",
                    ),
                    "goods.origin_country",
                    DocumentType.CERTIFICATE_OF_ORIGIN,
                )
            )
    if fact_bundle.countries.origin_country is not None:
        candidates.append((fact_bundle.countries.origin_country, "country.origin_country", DocumentType.UNKNOWN))
    for fact in fact_bundle.alternatives:
        field_key = _origin_candidate_field_key(fact)
        if field_key is None:
            continue
        candidates.append((fact, field_key, DocumentType.UNKNOWN))
    return candidates


def _origin_candidate_field_key(fact: DeclarationFact) -> str | None:
    """Return the source-priority field key for an origin fact alternative."""

    if fact.key == "country.origin_country":
        return "country.origin_country"
    if fact.key == "origin.claimed_origin":
        return "country.origin_country"
    if fact.key in {"origin.origin_needs_review", "origin.invalid_country_code"}:
        return None
    if fact.key.startswith("goods.") and fact.key.endswith(".origin_country"):
        return "goods.origin_country"
    return None


def _origin_fact_document_type(
    fact: DeclarationFact,
    *,
    fallback: DocumentType,
    source_document_types: dict[str, DocumentType],
) -> DocumentType:
    for anchor in fact.anchors:
        source_identity = _anchor_source_identity(anchor)
        if source_identity in source_document_types:
            return source_document_types[source_identity]
        if anchor.source_type:
            try:
                return DocumentType(anchor.source_type)
            except ValueError:
                continue
    return fallback


def _origin_fact_source_document(fact: DeclarationFact) -> str:
    for anchor in fact.anchors:
        if anchor.source_document:
            return anchor.source_document
    return ""


def _origin_fact_source_may_decide(
    fact: DeclarationFact,
    *,
    source_document: str,
    links_by_source: dict[str, DocumentLink],
    source_document_types: dict[str, DocumentType],
) -> bool:
    """Return whether a source can decide product-origin country."""

    source_documents = {
        _anchor_source_identity(anchor) for anchor in fact.anchors if _anchor_source_identity(anchor)
    } or ({source_document} if source_document else set())
    proof_document = _fact_is_origin_proof_document(
        fact,
        source_document_types=source_document_types,
    )
    for document in source_documents:
        link = links_by_source.get(document)
        if link is None:
            continue
        if link.shipment_linkage in {
            DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN,
            DocumentShipmentLinkage.CUSTOMS_HELPER,
            DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY,
        }:
            return False
        if link.applicability != DocumentLinkApplicability.LINKED:
            return False
        if link.usable_for and DocumentEvidenceUse.ORIGIN not in link.usable_for:
            return False
        if proof_document:
            continue
    return True


def _fact_is_origin_proof_document(
    fact: DeclarationFact,
    *,
    source_document_types: dict[str, DocumentType],
) -> bool:
    """Return whether the fact comes from an origin-proof document family."""

    for anchor in fact.anchors:
        source_identity = _anchor_source_identity(anchor)
        if source_identity in source_document_types and source_document_types[source_identity] in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        }:
            return True
        if not anchor.source_type:
            continue
        try:
            document_type = DocumentType(anchor.source_type)
        except ValueError:
            continue
        if document_type in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        }:
            return True
    return False


def _normalize_origin_country_text(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    stripped_label_text = _strip_origin_country_labels(text)
    if stripped_label_text != text:
        if not stripped_label_text:
            _log_origin_label_fragment_rejected(text)
            return None
        return _normalize_origin_country_text(stripped_label_text)
    direct = normalize_country_code(text)
    if direct:
        return direct
    override = _COUNTRY_TEXT_OVERRIDES.get(_country_text_key(text))
    if override:
        return override
    for parenthetical in reversed(re.findall(r"\(([^()]+)\)", text)):
        normalized = normalize_country_code(parenthetical)
        if normalized:
            return normalized
        override = _COUNTRY_TEXT_OVERRIDES.get(_country_text_key(parenthetical))
        if override:
            return override
    for token in re.split(r"[/,;]", text):
        normalized = normalize_country_code(token.strip())
        if normalized:
            return normalized
        override = _COUNTRY_TEXT_OVERRIDES.get(_country_text_key(token))
        if override:
            return override
    if _is_origin_label_fragment(text):
        _log_origin_label_fragment_rejected(text)
        return None
    if _country_text_key(text) in _EU_ONLY_ORIGIN_VALUES:
        logger.info("origin.origin_needs_review reason=eu_only")
        logger.debug('origin.origin_needs_review_raw value="%s" reason=eu_only', text.strip())
        return None
    if re.fullmatch(r"[A-Z]{2}", text):
        logger.info("origin.invalid_country_code_rejected reason=unsupported_untrusted_iso_token")
        logger.debug('origin.invalid_country_code_rejected_raw value="%s"', text.strip())
        return None
    return None


_ORIGIN_COUNTRY_LABELS = (
    "country",
    "country of origin",
    "declared origin",
    "claimed origin",
    "preferential origin",
    "origin country",
    "origin",
    "ursprung",
    "ursprungsland",
    "pays d'origine",
    "pays d origine",
    "pays origine",
    "origine",
    "държава на произход",
    "страна на произход",
)

_COUNTRY_TEXT_OVERRIDES = {
    "deutschland": "DE",
}

_EU_ONLY_ORIGIN_VALUES = {
    "eu",
    "e u",
    "european union",
}


def _strip_origin_country_labels(value: str) -> str:
    text = re.sub(r"\s+", " ", value).strip(" |,.;:-")
    for _ in range(4):
        previous = text
        for label in sorted(_ORIGIN_COUNTRY_LABELS, key=len, reverse=True):
            text = re.sub(
                rf"^(?:[-:/|]\s*)?{re.escape(label)}\s*[:#-]?\s*",
                "",
                text,
                flags=re.IGNORECASE,
            ).strip(" |,.;:-")
        if text == previous:
            break
    return text


def _is_origin_label_fragment(value: str) -> bool:
    normalized = _country_text_key(value.replace("\u2019", "'"))
    fragments = {
        "country",
        "country of origin",
        "declared origin",
        "claimed origin",
        "preferential origin",
        "origin country",
        "origin",
        "ursprung",
        "ursprungsland",
        "pays d",
        "pays d'origine",
        "pays d origine",
        "pays origine",
        "origine",
    }
    return normalized in fragments


def _log_origin_label_fragment_rejected(value: str) -> None:
    logger.debug(
        'origin.country_label_fragment_rejected reason=label_fragment value="%s"',
        value.strip(),
    )


def _country_text_key(value: str) -> str:
    return " ".join(value.casefold().replace(".", " ").split()).strip(" |,.;:-")


def _normalize_goods_line(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
    *,
    index: int,
    product_master: list[ProductMasterRecord],
    source_document_types: dict[str, DocumentType],
    document_links: list[DocumentLink],
    entity_links_by_source: dict[str, DocumentLink] | None = None,
    line_value_override: str | None = None,
    allow_shipment_package_fallback: bool = True,
) -> NormalizedDeclarationLine:
    raw_description = _fact_text(goods_line.description) or ""
    description = _clean_goods_description(raw_description)
    supplier = _fact_text(fact_bundle.parties.seller) or _fact_text(fact_bundle.parties.exporter)
    match = _match_product_master(description, supplier, product_master)
    sku = _extract_sku(description) or (match.sku if match else None)
    line_id = f"decl-line-{index:03d}"
    unit_price_fact = next(
        (fact for fact in goods_line.supporting_facts if fact.key == "goods.unit_price"),
        None,
    )
    line_currency = _goods_line_currency(goods_line, fact_bundle)
    line_net_mass = _first_fact_text(goods_line.supporting_facts, ("goods.net_weight", "package.net_weight")) or _inline_mass_text(raw_description, "net") or _mass_from_goods_quantity(goods_line)
    if not line_net_mass and allow_shipment_package_fallback:
        line_net_mass = _fact_text(fact_bundle.packages.net_weight)
    line_gross_mass = _first_fact_text(goods_line.supporting_facts, ("goods.gross_weight", "package.gross_weight")) or _inline_mass_text(raw_description, "gross")
    if not line_gross_mass and allow_shipment_package_fallback:
        line_gross_mass = _fact_text(fact_bundle.packages.gross_weight)
    line_package_count = _fact_text(goods_line.package_count) or _first_fact_text(
        goods_line.supporting_facts,
        ("goods.package_count", "package.package_count"),
    )
    if not line_package_count and allow_shipment_package_fallback:
        line_package_count = _fact_text(fact_bundle.packages.package_count)
    classification_evidence = build_classification_evidence_profile(
        line_id=line_id,
        goods_line=goods_line,
        fact_bundle=fact_bundle,
        source_document_types=source_document_types,
        document_links=document_links,
        entity_links_by_source=entity_links_by_source,
    )
    hs_code = (
        _fact_text(goods_line.hs_code)
        or (match.taric_code if match else None)
        or _single_promotable_document_hs_code(classification_evidence)
    )
    line = NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=goods_line.line_id,
        sku=sku,
        description=description,
        quantity=_fact_float(goods_line.quantity),
        exact_quantity=_exact_fact_number(goods_line.quantity),
        unit=_fact_text(goods_line.unit) or (match.unit if match else None),
        exact_unit_price=_exact_fact_number(unit_price_fact, currency=line_currency),
        net_mass=line_net_mass,
        gross_mass=line_gross_mass,
        package_count=line_package_count,
        package_type=(
            _first_fact_text(
                goods_line.supporting_facts,
                ("goods.package_form", "package.package_type", "package.package_form"),
            )
            or _fact_text(fact_bundle.packages.package_type)
        ),
        value=line_value_override or _fact_text(goods_line.value),
        exact_value=_exact_fact_number(
            goods_line.value,
            currency=line_currency,
            override=line_value_override,
        ),
        currency=line_currency,
        origin_country=_origin_country_for_line(
            goods_line,
            fact_bundle,
            match=match,
            source_document_types=source_document_types,
            document_links=document_links,
            entity_links_by_source=entity_links_by_source,
        ),
        supplier=supplier or (match.supplier if match else None),
        hs_code=hs_code,
        document_references=_document_references_for_line(goods_line),
        confidence=_line_confidence(goods_line),
        product_master_match=match,
        classification_evidence=classification_evidence,
        missing_source_warnings=_line_warnings(goods_line),
    )
    if match is not None:
        line.controls.append(
            DeclarationLineControl(
                control_type=DeclarationLineControlType.PRODUCT_MASTER_MATCH,
                reason=f"Matched reusable product master SKU {match.sku}.",
                related_line_ids=[line.line_id],
            )
        )
    return line


def goods_identity_requires_review(description: str) -> bool:
    """Identify missing descriptions and quantity/packaging-only OCR fragments.

    Explicit descriptions of containers sold as goods are not inferred to be
    packaging fragments. No material or product identity is invented here.
    """
    text = re.split(r"\b(?:CIF|CFR|FOB|EXW|DAP|FCA)\b", description, maxsplit=1, flags=re.IGNORECASE)[0]
    text = re.sub(r"\b(?:MT|KG|KGS|PCS|IBC|DRUMS?|BAGS?|PALLETS?|CARTONS?|PACKAGES?)\b", "", text, flags=re.IGNORECASE)
    return not re.search(r"[^\W\d_]", text, flags=re.UNICODE)


def _recover_unique_packing_descriptions(
    lines: list[NormalizedDeclarationLine],
    facts: DeclarationFactBundle,
    links: dict[str, DocumentLink],
) -> None:
    """Recover product identity only from a uniquely associated packing row."""
    matches: dict[int, list[DeclarationGoodsLine]] = {}
    for support in facts.goods.lines:
        description = _fact_text(support.description) or ""
        if support.source_document_type != DocumentType.PACKING_LIST or goods_identity_requires_review(description):
            continue
        count = _fact_float(support.package_count)
        net = _mass_from_goods_quantity(support)
        if count is None or net is None:
            continue
        source_keys = {_anchor_source_identity(a) for a in support.description.anchors}
        if not source_keys:
            continue
        for index, line in enumerate(lines):
            if not all(
                key in links and _classification_status_for_link(links[key]) == "linked"
                and links[key].shipment_linkage == DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
                and links[key].target_filename in {ref.source_document_id or ref.source_document for ref in line.document_references}
                for key in source_keys
            ):
                continue
            try:
                line_count = float(line.package_count or "")
            except ValueError:
                continue
            if line_count == count and to_kg(line.net_mass, line.net_mass) == to_kg(net, net):
                matches.setdefault(index, []).append(support)
    for index, supports in matches.items():
        if len(supports) != 1 or not goods_identity_requires_review(lines[index].description):
            continue
        support = supports[0]
        if sum(any(other.line_id == support.line_id for other in values) for values in matches.values()) != 1:
            continue
        lines[index].description = _fact_text(support.description) or ""
        lines[index].document_references.extend(_document_references_for_line(support))


def _attach_unique_packing_weights(
    lines: list[NormalizedDeclarationLine],
    facts: DeclarationFactBundle,
    links: dict[str, DocumentLink],
) -> None:
    """Attach detail weights only with linked, unique count-and-net matches."""
    matches: dict[int, list[int]] = {}
    for index, row in enumerate(facts.packages.rows):
        if row.semantic_level.value != "line" or not row.complete or row.gross_weight is None:
            continue
        net = _fact_text(row.net_weight)
        net_kg = to_kg(net, f"{net} {_fact_text(row.weight_unit) or ''}") if net else None
        count = _fact_float(row.package_count)
        if net_kg is None or count is None:
            continue
        anchors = [anchor for fact in row.facts() for anchor in fact.anchors]
        if not anchors:
            continue
        for line_index, line in enumerate(lines):
            invoice_sources = {ref.source_document_id or ref.source_document for ref in line.document_references}
            source_keys = {_anchor_source_identity(anchor) for anchor in anchors}
            if not all(
                key in invoice_sources or (
                    key in links
                    and _classification_status_for_link(links[key]) == "linked"
                    and links[key].shipment_linkage == DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
                    and links[key].target_filename in invoice_sources
                ) for key in source_keys
            ):
                continue
            try:
                line_count = float(line.package_count or "")
            except ValueError:
                continue
            if line_count == count and to_kg(line.net_mass, line.net_mass) == net_kg:
                matches.setdefault(line_index, []).append(index)
    for line_index, row_indexes in matches.items():
        line = lines[line_index]
        unique = len(row_indexes) == 1 and sum(row_indexes[0] in values for values in matches.values()) == 1
        row = facts.packages.rows[row_indexes[0]]
        gross_text = _fact_text(row.gross_weight)
        gross = to_kg(gross_text, f"{gross_text or ''} {_fact_text(row.weight_unit) or ''}")
        current = to_kg(line.gross_mass, line.gross_mass) if line.gross_mass else None
        if not unique or gross is None or (current is not None and current != gross):
            line.missing_source_warnings.append(DeclarationMissingSourceWarning(
                field_key="goods.gross_weight", severity="review_required",
                message="Packing weights have an ambiguous row association or conflict; review the source rows.",
                expected_sources=[DocumentType.PACKING_LIST],
            ))
            continue
        if line.gross_mass is None:
            line.gross_mass = format_kg(gross)
            for fact in row.facts():
                for anchor in fact.anchors:
                    reference = DeclarationDocumentReference(
                        source_document=anchor.source_document,
                        source_document_id=anchor.source_document_id or anchor.source_segment_id,
                        field_path=anchor.field_path, excerpt=anchor.excerpt,
                        page_number=anchor.page_number, row_number=anchor.row_number,
                        line_number=anchor.line_number, confidence=anchor.confidence,
                    )
                    if reference not in line.document_references:
                        line.document_references.append(reference)


def _single_line_invoice_total_value(
    goods_lines: list[DeclarationGoodsLine],
    fact_bundle: DeclarationFactBundle,
    *,
    primary_goods_document: str | None = None,
    primary_invoice_scope_documents: list[str] | None = None,
) -> str | None:
    """Return invoice total as the value for a single selected invoice line."""

    if len(goods_lines) != 1 or fact_bundle.invoice.total_amount is None:
        return None
    goods_line = goods_lines[0]
    line_currency = _goods_line_currency(goods_line, fact_bundle)
    total_text = _fact_text(fact_bundle.invoice.total_amount)
    total_money = parse_money_amount(total_text, default_currency=line_currency)
    if total_money is None or total_money.amount <= 0:
        return None
    total_currency = total_money.currency or line_currency
    line_money = parse_money_amount(_fact_text(goods_line.value), default_currency=line_currency)
    if line_money is None and _has_suppressed_financial_amount_lines(
        fact_bundle,
        selected_goods_lines=goods_lines,
        primary_goods_document=primary_goods_document,
        primary_invoice_scope_documents=primary_invoice_scope_documents,
    ):
        return None
    if line_money is not None:
        parsed_line_currency = line_money.currency or line_currency
        if total_currency and parsed_line_currency and total_currency != parsed_line_currency:
            return None
        if total_money.amount == line_money.amount:
            return None
        if total_money.amount > line_money.amount and not _invoice_total_is_customs_value_basis(
            fact_bundle,
            selected_goods_lines=goods_lines,
            primary_goods_document=primary_goods_document,
            primary_invoice_scope_documents=primary_invoice_scope_documents,
        ):
            return None
    if total_currency and line_currency and total_currency != line_currency:
        return None
    return total_text or f"{_format_decimal(total_money.amount)} {total_currency or line_currency}"


def _invoice_total_is_customs_value_basis(
    fact_bundle: DeclarationFactBundle,
    *,
    selected_goods_lines: list[DeclarationGoodsLine],
    primary_goods_document: str | None = None,
    primary_invoice_scope_documents: list[str] | None = None,
) -> bool:
    """Return whether invoice total evidence names a customs-value basis."""

    total_contexts = _fact_contexts(fact_bundle.invoice.total_amount)
    has_suppressed_financial_amounts = _has_suppressed_financial_amount_lines(
        fact_bundle,
        selected_goods_lines=selected_goods_lines,
        primary_goods_document=primary_goods_document,
        primary_invoice_scope_documents=primary_invoice_scope_documents,
    )
    if any(_CUSTOMS_VALUE_TOTAL_CONTEXT_RE.search(context) for context in total_contexts):
        return not has_suppressed_financial_amounts
    if not any(_is_plain_invoice_total_context(context) for context in total_contexts):
        return False
    if has_suppressed_financial_amounts:
        return False
    return _incoterm_evidence_is_customs_value_basis(
        fact_bundle,
        selected_goods_lines=selected_goods_lines,
        primary_goods_document=primary_goods_document,
        primary_invoice_scope_documents=primary_invoice_scope_documents,
    )


def _is_plain_invoice_total_context(context: str) -> bool:
    return _PLAIN_TOTAL_CONTEXT_RE.search(context) is not None and _NET_INVOICE_TOTAL_CONTEXT_RE.search(context) is None


def _incoterm_evidence_is_customs_value_basis(
    fact_bundle: DeclarationFactBundle,
    *,
    selected_goods_lines: list[DeclarationGoodsLine],
    primary_goods_document: str | None = None,
    primary_invoice_scope_documents: list[str] | None = None,
) -> bool:
    invoice_scope_documents = _selected_invoice_scope_documents(
        selected_goods_lines,
        primary_goods_document=primary_goods_document,
        primary_invoice_scope_documents=primary_invoice_scope_documents,
    )
    contexts = [
        *_fact_contexts_in_invoice_scope(
            fact_bundle.incoterms.incoterm,
            invoice_scope_documents,
        ),
        *_fact_contexts_in_invoice_scope(
            fact_bundle.incoterms.named_place,
            invoice_scope_documents,
        ),
    ]
    return any(_BORDER_VALUE_INCOTERM_RE.search(context) for context in contexts)


def _fact_contexts_in_invoice_scope(
    fact: DeclarationFact | None,
    invoice_scope_documents: set[str],
) -> list[str]:
    if fact is None:
        return []
    if not invoice_scope_documents:
        return _fact_contexts(fact)
    if not fact.anchors:
        return []
    matching_anchors = [
        anchor
        for anchor in fact.anchors
        if _source_document_in_invoice_scope(anchor.source_document, invoice_scope_documents)
    ]
    if not matching_anchors:
        return []
    contexts = [_fact_text(fact) or ""]
    contexts.extend(anchor.excerpt for anchor in matching_anchors if anchor.excerpt)
    return [context for context in contexts if context]


def _has_suppressed_financial_amount_lines(
    fact_bundle: DeclarationFactBundle,
    *,
    selected_goods_lines: list[DeclarationGoodsLine],
    primary_goods_document: str | None = None,
    primary_invoice_scope_documents: list[str] | None = None,
) -> bool:
    selected_object_ids = {id(line) for line in selected_goods_lines}
    invoice_scope_documents = _selected_invoice_scope_documents(
        selected_goods_lines,
        primary_goods_document=primary_goods_document,
        primary_invoice_scope_documents=primary_invoice_scope_documents,
    )
    for goods_line in fact_bundle.goods.lines:
        if id(goods_line) in selected_object_ids:
            continue
        if invoice_scope_documents and not _goods_line_in_invoice_scope(goods_line, invoice_scope_documents):
            continue
        if goods_line.source_document_type == DocumentType.CREDIT_NOTE:
            continue
        if _goods_line_candidate_issue(goods_line) != "financial_or_incoterm_row":
            continue
        if _money_amount_for_goods_line(goods_line) is not None:
            return True
    return False


def _selected_invoice_scope_documents(
    selected_goods_lines: list[DeclarationGoodsLine],
    *,
    primary_goods_document: str | None,
    primary_invoice_scope_documents: list[str] | None,
) -> set[str]:
    scope_documents = set(primary_invoice_scope_documents or [])
    if primary_goods_document:
        scope_documents.add(primary_goods_document)
    for line in selected_goods_lines:
        scope_documents.update(_goods_line_source_documents(line))
    return {_document_identity_key(document) for document in scope_documents if document}


def _goods_line_in_invoice_scope(
    goods_line: DeclarationGoodsLine,
    invoice_scope_documents: set[str],
) -> bool:
    source_documents = _goods_line_source_documents(goods_line)
    if not source_documents:
        return True
    return any(
        _source_document_in_invoice_scope(source_document, invoice_scope_documents)
        for source_document in source_documents
        if source_document
    )


def _source_document_in_invoice_scope(
    source_document: str,
    invoice_scope_documents: set[str],
) -> bool:
    if not source_document:
        return False
    scope_has_page_segments = any(_document_has_page_scope(document) for document in invoice_scope_documents)
    scope_base_keys = {_document_scope_key(document) for document in invoice_scope_documents}
    source_key = _document_identity_key(source_document)
    if source_key in invoice_scope_documents:
        return True
    if scope_has_page_segments and _document_has_page_scope(source_document):
        return False
    return _document_scope_key(source_document) in scope_base_keys


def _document_identity_key(document_name: str) -> str:
    return " ".join(document_name.strip().casefold().split())


def _document_has_page_scope(document_name: str) -> bool:
    return re.search(r"#pages?=", document_name, flags=re.IGNORECASE) is not None


def _money_amount_for_goods_line(goods_line: DeclarationGoodsLine) -> Decimal | None:
    currency = _fact_text(goods_line.currency) or _fact_text(goods_line.value) or ""
    for fact in (goods_line.value, goods_line.description):
        money = parse_money_amount(_fact_text(fact), default_currency=currency)
        if money is not None:
            return money.amount
    return None


def _fact_contexts(fact: DeclarationFact | None) -> list[str]:
    if fact is None:
        return []
    contexts = [_fact_text(fact) or ""]
    contexts.extend(anchor.excerpt for anchor in fact.anchors if anchor.excerpt)
    return [context for context in contexts if context]


def _clean_goods_description(description: str) -> str:
    """Remove inline weight clauses while preserving the product label."""

    cleaned = _INLINE_NET_MASS_RE.sub("", description)
    cleaned = _INLINE_GROSS_MASS_RE.sub("", cleaned)
    return " ".join(cleaned.strip(" ,;:-").split()) or description


def _inline_mass_text(
    description: str,
    kind: Literal["net", "gross"],
) -> str | None:
    pattern = _INLINE_NET_MASS_RE if kind == "net" else _INLINE_GROSS_MASS_RE
    match = pattern.search(description)
    if match is None:
        return None
    amount = " ".join(match.group(1).split())
    unit = match.group(2).upper()
    return f"{amount} {unit}"


def _mass_from_goods_quantity(goods_line: DeclarationGoodsLine) -> str | None:
    """Return kilogram net mass when the goods-line unit is a mass family."""

    quantity = goods_line.quantity
    if quantity is None:
        return None
    unit_text = _fact_text(goods_line.unit) or _fact_text(quantity)
    kilograms = to_kg(quantity.value, unit_text)
    if kilograms is None:
        return None
    return format_kg(kilograms)


_PRIMARY_FORM_PATTERN = re.compile(
    r"\b(bags?|pallets?|granules?|resins?|compounds?|pellets?|powders?|primary\s+forms?)\b",
    re.IGNORECASE,
)
_FINISHED_ARTICLE_PATTERN = re.compile(
    r"\b(diameters?|wall\s+thickness|lengths?|pieces?|coils?|bundles?|fittings?|pipe\s+dimensions?)\b",
    re.IGNORECASE,
)
_INTENDED_USE_PATTERN = re.compile(
    r"\b(pipe\s+grade|for\s+pipes?|for\s+pipe\s+production|hdpe\s+pipe|pipe\s+application)\b",
    re.IGNORECASE,
)

_CLASSIFICATION_FACT_KEYS = {
    "goods.description",
    "goods.hs_code",
    "goods.document_hs_code",
    "goods.trade_name",
    "goods.material_family",
    "goods.polymer_type",
    "goods.product_form",
    "goods.grade_or_application",
    "goods.composition",
    "goods.package_form",
    "goods.article_dimensions_present",
    "goods.finished_article_indicators",
    "goods.primary_form_indicators",
    "goods.density",
    "goods.density_value",
    "goods.density_unit",
    "goods.specific_gravity",
    "goods.mfr",
    "goods.melt_flow_rate",
    "goods.technical_standard",
    "package.package_count",
    "package.package_type",
    "package.pallet_count",
    "package.bags_count",
    "package.net_weight",
    "package.gross_weight",
    "package.package_form",
    "package.physical_presentation",
}


def build_classification_evidence_profile(
    *,
    line_id: str,
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
    source_document_types: dict[str, DocumentType] | None = None,
    document_links: list[DocumentLink] | None = None,
    entity_links_by_source: dict[str, DocumentLink] | None = None,
) -> ClassificationEvidenceProfile:
    """Build structured classification evidence for one declaration line.

    Args:
        line_id: Normalized declaration line identifier.
        goods_line: Source goods-line facts.
        fact_bundle: Reconciled declaration fact bundle.
        source_document_types: Optional filename-to-document-type map used for roles.
        document_links: Optional primary-document links used for evidence
            status, score, and workflow use metadata.

    Returns:
        Auditable classification evidence profile for the line.
    """

    links_by_source = entity_links_by_source or _links_by_source(document_links or [])
    facts = _classification_facts(goods_line, fact_bundle, links_by_source=links_by_source)
    trade_name = _first_fact_text(facts, ("goods.trade_name",))
    material_family = _first_fact_text(facts, ("goods.material_family",))
    polymer_type = _first_fact_text(facts, ("goods.polymer_type",))
    grade_or_application = _first_fact_text(facts, ("goods.grade_or_application",))
    composition = _first_fact_text(facts, ("goods.composition",))
    manufacturer = _first_fact_text(facts, ("goods.mfr",))
    technical_standard = _first_fact_text(facts, ("goods.technical_standard",))
    melt_flow_rate = _first_fact_text(facts, ("goods.melt_flow_rate",))
    physical_form = _first_fact_text(
        facts,
        ("goods.product_form",),
    )
    packing_presentation = _first_fact_text(
        facts,
        ("package.physical_presentation", "goods.package_form", "package.package_form"),
    )
    package_count = _fact_text(goods_line.package_count) or _first_fact_text(
        facts, ("package.bags_count", "package.package_count")
    )
    package_type = _first_fact_text(
        facts,
        ("package.package_type", "goods.package_form", "package.package_form"),
    )
    bags_count = _first_fact_text(facts, ("package.bags_count",))
    pallet_count = _first_fact_text(facts, ("package.pallet_count",))
    if bags_count and not package_type:
        package_type = "bags"
    net_weight = _first_fact_text(facts, ("package.net_weight",))
    gross_weight = _first_fact_text(facts, ("package.gross_weight",))
    density_fact = _first_fact(facts, ("goods.density_value", "goods.density"))
    density_value = _decimal_from_fact(density_fact)
    density_unit = _first_fact_text(facts, ("goods.density_unit",)) or _density_unit_from_fact(density_fact)
    specific_gravity = _decimal_from_fact(_first_fact(facts, ("goods.specific_gravity",)))
    packaging_summary = _packaging_summary(
        package_count=package_count,
        package_type=package_type,
        bags_count=bags_count,
        pallet_count=pallet_count,
        physical_form=packing_presentation or physical_form,
    )
    primary_indicators, finished_indicators, intended_use_indicators = _classification_indicators(
        facts,
        links_by_source=links_by_source,
    )
    evidence_refs = _evidence_refs_for_facts(facts)
    physical_form_evidence = PhysicalFormEvidence(
        physical_form=physical_form,
        packaging_summary=packaging_summary,
        package_count=package_count,
        package_type=package_type,
        net_weight=net_weight,
        gross_weight=gross_weight,
        evidence_refs=evidence_refs,
    )
    document_hs_codes = _document_hs_codes(
        goods_line=goods_line,
        facts=facts,
        source_document_types=source_document_types or {},
        links_by_source=links_by_source,
    )
    technical_analysis_rows = _technical_analysis_rows_for_line(
        goods_line,
        fact_bundle,
        links_by_source=links_by_source,
    )
    shipment_match_status, shipment_match_score = _profile_match_summary(
        document_hs_codes,
        primary_indicators,
        finished_indicators,
        intended_use_indicators,
    )
    profile = ClassificationEvidenceProfile(
        line_id=line_id,
        shipment_match_status=shipment_match_status,
        shipment_match_score=shipment_match_score,
        trade_name=trade_name,
        material_family=material_family,
        polymer_type=polymer_type,
        grade_or_application=grade_or_application,
        composition=composition,
        manufacturer=manufacturer,
        technical_standard=technical_standard,
        melt_flow_rate=melt_flow_rate,
        physical_form=physical_form,
        packaging_summary=packaging_summary,
        package_count=package_count,
        package_type=package_type,
        net_weight=net_weight,
        gross_weight=gross_weight,
        density_value=density_value,
        density_unit=density_unit,
        specific_gravity=specific_gravity,
        physical_form_evidence=physical_form_evidence,
        document_hs_codes=document_hs_codes,
        technical_analysis_rows=technical_analysis_rows,
        primary_form_indicators=primary_indicators,
        finished_article_indicators=finished_indicators,
        intended_use_indicators=intended_use_indicators,
        contradictions=_classification_conflicts(fact_bundle.conflicts),
        evidence_refs=evidence_refs,
        other_document_notes=_other_document_classification_notes(
            facts,
            source_document_types=source_document_types or {},
        ),
    )
    profile.summary = _classification_evidence_summary(profile)
    return profile


def attach_prior_customs_classification_evidence(
    lines: list[NormalizedDeclarationLine],
    comparisons: list[PriorCustomsOutputComparison],
) -> list[NormalizedDeclarationLine]:
    """Attach prior customs codes as separate review-only line evidence.

    Historical rates and monetary fields are deliberately ignored. A uniquely
    matching current code scopes the prior evidence to that line; otherwise the
    evidence is shown on every possible line with a needs-review association so
    the workflow never guesses or silently drops a packet-level candidate.

    Args:
        lines: Current normalized declaration lines.
        comparisons: Comparison-only facts extracted from prior customs outputs.

    Returns:
        Copies of the lines with review-only prior classification evidence.
    """

    if not lines or not comparisons:
        return list(lines)

    routed: list[list[DocumentSuppliedClassificationCode]] = [[] for _line in lines]
    seen: list[set[tuple[str, str, int | None, str]]] = [set() for _line in lines]
    for comparison in comparisons:
        for field in comparison.fields:
            if field.field_key is not PriorCustomsOutputField.COMMODITY_CODE:
                continue
            normalized_code = _digits(field.normalized_value or field.raw_value)
            if not normalized_code:
                continue
            target_indexes = _prior_customs_code_target_indexes(normalized_code, lines)
            association_needs_review = len(lines) > 1 and len(target_indexes) != 1
            provenance = list(field.provenance)
            anchor = provenance[0] if provenance else None
            for index in target_indexes:
                key = (
                    normalized_code,
                    comparison.source_document,
                    anchor.page_number if anchor is not None else None,
                    anchor.excerpt if anchor is not None else field.raw_value,
                )
                if key in seen[index]:
                    continue
                seen[index].add(key)
                routed[index].append(
                    DocumentSuppliedClassificationCode(
                        code=field.raw_value,
                        normalized_code=normalized_code,
                        raw_code=field.raw_value,
                        source_document=comparison.source_document,
                        document_type=comparison.source_document_type,
                        page_number=anchor.page_number if anchor is not None else None,
                        excerpt=anchor.excerpt if anchor is not None else field.raw_value,
                        confidence=anchor.confidence if anchor is not None else 0.75,
                        role="customs_prior",
                        source_role="prior_customs_output",
                        shipment_match_status="needs_review" if association_needs_review else "linked",
                        shipment_match_score=0.0 if association_needs_review else 1.0,
                        usable_for=["review_only"],
                        source_reliability_for_field="review_only",
                        evidence_strength="audit_only",
                        evidence_refs=provenance,
                    )
                )

    updated: list[NormalizedDeclarationLine] = []
    for index, line in enumerate(lines):
        additions = routed[index]
        if not additions:
            updated.append(line.model_copy(deep=True))
            continue
        profile = line.classification_evidence or ClassificationEvidenceProfile(line_id=line.line_id)
        prior_codes = list(profile.prior_customs_codes)
        prior_seen = {
            (code.normalized_code, code.source_document, code.page_number, code.excerpt) for code in prior_codes
        }
        for code in additions:
            key = (code.normalized_code, code.source_document, code.page_number, code.excerpt)
            if key not in prior_seen:
                prior_seen.add(key)
                prior_codes.append(code)
        evidence_refs = list(profile.evidence_refs)
        evidence_ref_seen = {
            (ref.source_document, ref.field_path, ref.page_number, ref.line_number, ref.excerpt)
            for ref in evidence_refs
        }
        for code in additions:
            for ref in code.evidence_refs:
                key = (ref.source_document, ref.field_path, ref.page_number, ref.line_number, ref.excerpt)
                if key not in evidence_ref_seen:
                    evidence_ref_seen.add(key)
                    evidence_refs.append(ref)
        profile = profile.model_copy(
            update={"prior_customs_codes": prior_codes, "evidence_refs": evidence_refs},
            deep=True,
        )
        profile.summary = _classification_evidence_summary(profile)
        updated.append(line.model_copy(update={"classification_evidence": profile}, deep=True))
    return updated


def _prior_customs_code_target_indexes(
    normalized_code: str,
    lines: list[NormalizedDeclarationLine],
) -> list[int]:
    """Return a unique code-matched line, or every line as review candidates."""

    matches: list[int] = []
    for index, line in enumerate(lines):
        current_codes = [_digits(line.hs_code or "")]
        if line.classification_evidence is not None:
            current_codes.extend(code.normalized_code for code in line.classification_evidence.document_hs_codes)
        if any(
            current and normalized_code[: min(6, len(current))] == current[: min(6, len(current))]
            for current in current_codes
        ):
            matches.append(index)
    return matches if len(matches) == 1 else list(range(len(lines)))


def _classification_facts(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
    *,
    links_by_source: dict[str, DocumentLink],
) -> list[DeclarationFact]:
    supporting_lines = _product_matched_supporting_goods_lines(
        goods_line,
        fact_bundle.goods.lines,
    )
    facts: list[DeclarationFact] = []
    seen: set[tuple[str, str, str, str, int | None]] = set()
    for fact in (
        *goods_line.facts(),
        *_certificate_classification_facts_for_line(goods_line, fact_bundle),
        *_supporting_classification_facts(
            supporting_lines,
            links_by_source=links_by_source,
        ),
        *fact_bundle.packages.facts(),
        *_classification_alternatives_for_line(
            goods_line,
            fact_bundle,
            supporting_lines=supporting_lines,
            links_by_source=links_by_source,
        ),
    ):
        if not _is_classification_fact(fact):
            continue
        first_anchor = fact.anchors[0] if fact.anchors else None
        key = (
            fact.key,
            _fact_value_text(fact),
            first_anchor.source_document if first_anchor else "",
            first_anchor.field_path if first_anchor else "",
            first_anchor.line_number if first_anchor else None,
        )
        if key in seen:
            continue
        seen.add(key)
        facts.append(fact)
    return facts


def _certificate_classification_facts_for_line(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
) -> list[DeclarationFact]:
    """Return certificate description/code facts for the matching product."""

    facts: list[DeclarationFact] = []
    for row in _certificate_goods_rows_for_line(goods_line, fact_bundle):
        if row.description:
            facts.append(
                _certificate_row_fact(
                    row,
                    key="goods.description",
                    value=row.description,
                    label="Certificate goods description",
                )
            )
        if row.document_hs_code:
            facts.append(
                _certificate_row_fact(
                    row,
                    key="goods.document_hs_code",
                    value=row.document_hs_code,
                    label="Certificate printed HS/CN code",
                )
            )
    return facts


def _certificate_goods_rows_for_line(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
) -> list[CertificateOriginGoodsRow]:
    """Return origin-certificate rows safely matched to one declaration line."""

    description = _fact_text(goods_line.description) or ""
    allow_unscoped = len(fact_bundle.goods.lines) == 1
    return [
        row
        for row in fact_bundle.certificate_goods_rows
        if _certificate_row_matches_goods_line(
            row,
            goods_line,
            description=description,
            allow_unscoped=allow_unscoped,
        )
    ]


def _certificate_row_matches_goods_line(
    row: CertificateOriginGoodsRow,
    goods_line: DeclarationGoodsLine,
    *,
    description: str,
    allow_unscoped: bool,
) -> bool:
    """Return whether certificate row identity fits one declaration line."""

    if row.description:
        if not _product_descriptions_match(description, row.description):
            return False
    elif not allow_unscoped:
        return False
    if row.quantity is not None:
        line_quantity = _decimal_from_fact(goods_line.quantity)
        if line_quantity is None or row.quantity != line_quantity:
            return False
    if row.unit:
        line_unit = " ".join((_fact_text(goods_line.unit) or "").split()).casefold()
        row_unit = " ".join(row.unit.split()).casefold()
        if not line_unit or line_unit != row_unit:
            return False
    return True


def _certificate_row_fact(
    row: CertificateOriginGoodsRow,
    *,
    key: str,
    value: str,
    label: str,
) -> DeclarationFact:
    """Convert a typed certificate row value into anchored decision evidence."""

    anchors = [
        DeclarationSourceAnchor(
            source_document=provenance.source_document,
            source_document_id=provenance.source_document_id,
            source_type=provenance.source_type,
            field_path=key,
            excerpt=provenance.excerpt,
            page_number=provenance.page_number,
            table_id=provenance.table_id,
            row_number=provenance.row_number,
            line_number=provenance.line_number,
            confidence=min(provenance.confidence, row.confidence),
            source_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            authority_reason="Matched origin-certificate goods row.",
        )
        for provenance in row.source_provenance
    ]
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        label=label,
        confidence=row.confidence,
        anchors=anchors,
        material=True,
        notes="Preserved from an origin-certificate goods row.",
    )


def _product_matched_supporting_goods_lines(
    primary_line: DeclarationGoodsLine,
    goods_lines: list[DeclarationGoodsLine],
) -> list[DeclarationGoodsLine]:
    """Return supporting-document goods lines for the same product.

    Args:
        primary_line: Declaration line selected from the primary goods document.
        goods_lines: All goods lines from the reconciled bundle, including
            support documents that are not allowed to create declaration rows.

    Returns:
        Product-matched supporting goods lines.
    """

    supporting_lines: list[DeclarationGoodsLine] = []
    for supporting_line in goods_lines:
        if supporting_line is primary_line:
            continue
        if not _goods_lines_product_match(primary_line, supporting_line):
            continue
        supporting_lines.append(supporting_line)
    return supporting_lines


def _technical_analysis_rows_for_line(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
    *,
    links_by_source: dict[str, DocumentLink],
) -> list[TechnicalAnalysisRow]:
    """Return linked COA/quality rows that describe one declaration product."""

    description = _fact_text(goods_line.description) or ""
    matched: list[TechnicalAnalysisRow] = []
    for row in fact_bundle.technical_analysis_rows:
        if row.product_description and not _product_descriptions_match(
            description,
            row.product_description,
        ):
            continue
        if not _technical_analysis_row_may_enrich(
            row,
            links_by_source=links_by_source,
        ):
            continue
        matched.append(row.model_copy(deep=True))
    return matched


def _product_descriptions_match(left: str, right: str) -> bool:
    """Return whether two product descriptions have a safe lexical match."""

    left_key = _compact_product_key(left)
    right_key = _compact_product_key(right)
    if left_key and right_key and (left_key in right_key or right_key in left_key):
        return True
    left_tokens = set(_product_match_tokens(left))
    right_tokens = set(_product_match_tokens(right))
    if not left_tokens or not right_tokens:
        return False
    shared = left_tokens & right_tokens
    return len(shared) >= 2 and len(shared) / min(len(left_tokens), len(right_tokens)) >= 0.5


def _technical_analysis_row_may_enrich(
    row: TechnicalAnalysisRow,
    *,
    links_by_source: dict[str, DocumentLink],
) -> bool:
    """Return whether shipment linkage permits a technical row to classify."""

    if not links_by_source:
        return True
    source_documents = {
        provenance.source_document for provenance in row.source_provenance if provenance.source_document
    }
    if not source_documents:
        return True
    for source_document in source_documents:
        link = links_by_source.get(source_document)
        if link is None:
            return True
        if link.shipment_linkage == DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY:
            continue
        if link.applicability == DocumentLinkApplicability.UNLINKED:
            continue
        if link.applicability == DocumentLinkApplicability.NEEDS_REVIEW:
            return True
        if DocumentEvidenceUse.CLASSIFICATION in link.usable_for:
            return True
    return False


def _supporting_classification_facts(
    supporting_lines: list[DeclarationGoodsLine],
    *,
    links_by_source: dict[str, DocumentLink],
) -> list[DeclarationFact]:
    """Return usable classification facts from product-matched support lines."""

    supporting_facts: list[DeclarationFact] = []
    for supporting_line in supporting_lines:
        for fact in supporting_line.facts():
            if not _is_classification_fact(fact):
                continue
            if not _supporting_fact_may_enrich_classification_evidence(
                fact,
                links_by_source=links_by_source,
            ):
                continue
            supporting_facts.append(fact)
    return supporting_facts


def _classification_alternatives_for_line(
    primary_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
    *,
    supporting_lines: list[DeclarationGoodsLine],
    links_by_source: dict[str, DocumentLink],
) -> list[DeclarationFact]:
    """Return bundle alternatives that apply to one declaration line."""

    primary_source_documents = _goods_line_source_documents(primary_line)
    supporting_source_documents = {
        source_document
        for supporting_line in supporting_lines
        for source_document in _goods_line_source_documents(supporting_line)
    }
    single_line_context = len(fact_bundle.goods.lines) <= 1
    packet_level_hs_fact_ids = _single_packet_level_hs_fact_ids(fact_bundle.alternatives)
    applicable: list[DeclarationFact] = []
    for fact in fact_bundle.alternatives:
        if not _is_classification_fact(fact):
            continue
        if not _supporting_fact_may_enrich_classification_evidence(
            fact,
            links_by_source=links_by_source,
        ):
            continue
        if id(fact) in packet_level_hs_fact_ids:
            applicable.append(fact)
            continue
        source_documents = {anchor.source_document for anchor in fact.anchors if anchor.source_document}
        if not source_documents:
            if single_line_context:
                applicable.append(fact)
            continue
        if _classification_fact_matches_primary_line(fact, primary_line):
            applicable.append(fact)
            continue
        if source_documents & primary_source_documents:
            applicable.append(fact)
            continue
        if source_documents & supporting_source_documents:
            applicable.append(fact)
            continue
        if single_line_context:
            applicable.append(fact)
    return applicable


def _single_packet_level_hs_fact_ids(facts: list[DeclarationFact]) -> set[int]:
    """Return fact IDs for one clear packet/document-level HS code."""

    candidates: list[DeclarationFact] = []
    normalized_codes: set[str] = set()
    for fact in facts:
        key = fact.key.casefold()
        if not _is_hs_code_field_key(key):
            continue
        if not (_is_document_hs_code_field_key(key) or _fact_has_no_row_scope(fact)):
            continue
        normalized_code = _digits(_fact_value_text(fact))
        if not normalized_code:
            continue
        candidates.append(fact)
        normalized_codes.add(normalized_code)
    if not candidates or len(normalized_codes) != 1:
        return set()
    return {id(fact) for fact in candidates}


def _fact_has_no_row_scope(fact: DeclarationFact) -> bool:
    """Return whether a fact is not tied to one invoice-table row."""

    return all(anchor.row_number is None for anchor in fact.anchors)


def _classification_fact_matches_primary_line(
    fact: DeclarationFact,
    primary_line: DeclarationGoodsLine,
) -> bool:
    """Return whether a classification fact excerpt names the primary product."""

    description = _fact_text(primary_line.description) or ""
    if not description:
        return False
    excerpt = " ".join(anchor.excerpt for anchor in fact.anchors if anchor.excerpt)
    if not excerpt:
        return False
    left_tokens = set(_product_match_tokens(description))
    right_tokens = set(_product_match_tokens(excerpt))
    if not left_tokens or not right_tokens:
        return False
    shared = left_tokens & right_tokens
    if len(shared) >= 2:
        return True
    left_key = _compact_product_key(description)
    right_key = _compact_product_key(excerpt)
    return bool(left_key and right_key and (left_key in right_key or right_key in left_key))


def _supporting_fact_may_enrich_classification_evidence(
    fact: DeclarationFact,
    *,
    links_by_source: dict[str, DocumentLink],
) -> bool:
    """Return whether supporting classification evidence may enrich a line.

    Args:
        fact: Supporting document classification or packing fact.
        links_by_source: Document links keyed by source filename.

    Returns:
        True for linked classification evidence and needs-review candidate
        evidence. Unlinked audit-only facts are suppressed.
    """

    if not links_by_source:
        return True
    source_documents = {anchor.source_document for anchor in fact.anchors if anchor.source_document}
    if not source_documents:
        return True
    for source_document in source_documents:
        link = links_by_source.get(source_document)
        if link is None:
            return True
        if link.shipment_linkage == DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY:
            continue
        if link.applicability == DocumentLinkApplicability.UNLINKED:
            continue
        if (
            link.applicability == DocumentLinkApplicability.LINKED
            and DocumentEvidenceUse.CLASSIFICATION in link.usable_for
        ):
            return True
        if link.applicability == DocumentLinkApplicability.NEEDS_REVIEW:
            return True
    return False


def _goods_lines_product_match(
    left: DeclarationGoodsLine,
    right: DeclarationGoodsLine,
) -> bool:
    left_text = _fact_text(left.description) or ""
    right_text = _fact_text(right.description) or ""
    if not left_text or not right_text:
        return False
    left_key = _compact_product_key(left_text)
    right_key = _compact_product_key(right_text)
    if left_key and right_key and (left_key in right_key or right_key in left_key):
        return True
    left_tokens = set(_product_match_tokens(left_text))
    right_tokens = set(_product_match_tokens(right_text))
    if not left_tokens or not right_tokens:
        return False
    shared = left_tokens & right_tokens
    return len(shared) >= 2 and len(shared) / min(len(left_tokens), len(right_tokens)) >= 0.5


def _compact_product_key(value: str) -> str:
    return "".join(_product_match_tokens(value))


def _product_match_tokens(value: str) -> list[str]:
    normalized = re.sub(r"([A-Za-z])(\d)", r"\1 \2", value)
    normalized = re.sub(r"(\d)([A-Za-z])", r"\1 \2", normalized)
    return [token for token in re.split(r"\W+", normalized.casefold()) if len(token) >= 3 or token.isdigit()]


def _is_classification_fact(fact: DeclarationFact) -> bool:
    key = fact.key.casefold()
    if key in _CLASSIFICATION_FACT_KEYS:
        return True
    return _is_hs_code_field_key(key) or (
        key.startswith(("goods.", "package."))
        and any(
            token in key
            for token in (
                "density",
                "specific_gravity",
                "material",
                "polymer",
                "form",
                "grade",
                "application",
                "indicator",
                "dimension",
                "pallet",
                "bag",
                "weight",
            )
        )
    )


def _first_fact(
    facts: list[DeclarationFact],
    keys: tuple[str, ...],
) -> DeclarationFact | None:
    key_set = {key.casefold() for key in keys}
    for fact in facts:
        if fact.key.casefold() in key_set:
            return fact
    return None


def _first_fact_text(
    facts: list[DeclarationFact],
    keys: tuple[str, ...],
) -> str | None:
    return _fact_text(_first_fact(facts, keys))


def _other_document_classification_notes(
    facts: list[DeclarationFact],
    *,
    source_document_types: dict[str, DocumentType],
) -> list[str]:
    """Return short corroborating notes for reviewer-Other source documents."""

    notes: list[str] = []
    seen: set[str] = set()
    for name, document_type in sorted(source_document_types.items()):
        if document_type is not DocumentType.OTHER or not name:
            continue
        descriptions: list[str] = []
        for fact in facts:
            if fact.key.casefold() not in {
                "goods.description",
                "goods.trade_name",
                "goods.composition",
            }:
                continue
            if not any(
                str(getattr(anchor, "source_document", "") or "") == name
                for anchor in (fact.anchors or [])
            ):
                continue
            text = _fact_text(fact)
            if text:
                descriptions.append(text)
        if descriptions:
            note = f"Reviewer Other ({name}): {descriptions[0][:160]}"
        else:
            note = f"Reviewer Other: {name}"
        if note in seen:
            continue
        seen.add(note)
        notes.append(note)
    return notes


def _document_hs_codes(
    *,
    goods_line: DeclarationGoodsLine,
    facts: list[DeclarationFact],
    source_document_types: dict[str, DocumentType],
    links_by_source: dict[str, DocumentLink],
) -> list[DocumentSuppliedClassificationCode]:
    codes: list[DocumentSuppliedClassificationCode] = []
    seen: set[tuple[str, str]] = set()
    hs_facts = [fact for fact in facts if _is_hs_code_field_key(fact.key)]
    if goods_line.hs_code is not None and goods_line.hs_code not in hs_facts:
        hs_facts.insert(0, goods_line.hs_code)

    for fact in hs_facts:
        normalized_code = _digits(_fact_value_text(fact))
        if not normalized_code:
            continue
        anchors = fact.anchors or [None]
        fallback_document_type = goods_line.source_document_type if fact is goods_line.hs_code else DocumentType.UNKNOWN
        for anchor in anchors:
            source_document = anchor.source_document if anchor is not None else ""
            source_document_identity = _anchor_source_identity(anchor) if anchor is not None else source_document
            key = (normalized_code, source_document_identity)
            if key in seen:
                continue
            seen.add(key)
            document_type = _document_type_for_anchor(
                anchor=anchor,
                fallback=fallback_document_type,
                source_document_types=source_document_types,
            )
            metadata = _classification_evidence_metadata(
                source_document=source_document_identity,
                document_type=document_type,
                field_key=fact.key,
                links_by_source=links_by_source,
            )
            codes.append(
                DocumentSuppliedClassificationCode(
                    code=_fact_value_text(fact),
                    normalized_code=normalized_code,
                    source_document=source_document,
                    document_type=document_type,
                    page_number=anchor.page_number if anchor is not None else None,
                    excerpt=anchor.excerpt if anchor is not None else "",
                    confidence=anchor.confidence if anchor is not None else fact.confidence,
                    role=_classification_code_role(document_type),
                    **metadata,
                )
            )
    return codes


def _document_type_for_anchor(
    *,
    anchor: DeclarationSourceAnchor | None,
    fallback: DocumentType,
    source_document_types: dict[str, DocumentType],
) -> DocumentType:
    if anchor is not None:
        if anchor.source_document_type != DocumentType.UNKNOWN:
            return anchor.source_document_type
        source_identity = _anchor_source_identity(anchor)
        if source_identity in source_document_types:
            return source_document_types[source_identity]
        if anchor.source_type:
            try:
                return DocumentType(anchor.source_type)
            except ValueError:
                pass
    return fallback


def _classification_code_role(
    document_type: DocumentType,
) -> Literal["supporting", "source_declared", "customs_prior", "transport"]:
    if document_type in {
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
    }:
        return "transport"
    if document_type in {
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    }:
        return "customs_prior"
    if document_type in {
        DocumentType.COMMERCIAL_INVOICE,
        DocumentType.PACKING_LIST,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.TECHNICAL_SHEET,
        DocumentType.BILL_OF_MATERIALS,
    }:
        return "source_declared"
    return "supporting"


def _classification_code_jurisdiction_hint(
    normalized_code: str,
) -> Literal["UNKNOWN", "HS", "EU_CN", "EU_TARIC", "TR_GTIP"]:
    """Infer the classification code family from normalized digits.

    Args:
        normalized_code: Digit-only extracted classification code.

    Returns:
        Stable jurisdiction or code-family hint.
    """

    if len(normalized_code) == 12:
        return "TR_GTIP"
    if len(normalized_code) == 10:
        return "EU_TARIC"
    if len(normalized_code) == 8:
        return "EU_CN"
    if len(normalized_code) in {4, 6}:
        return "HS"
    return "UNKNOWN"


def _classification_code_candidate_prefixes(
    normalized_code: str,
    jurisdiction_hint: str,
) -> list[str]:
    """Return safe EU classification candidate inputs for a raw code.

    Args:
        normalized_code: Digit-only extracted classification code.
        jurisdiction_hint: Inferred source jurisdiction or code family.

    Returns:
        Ordered candidate code prefixes to feed classification review.
    """

    if not normalized_code:
        return []
    if jurisdiction_hint == "TR_GTIP" and len(normalized_code) >= 12:
        return [
            normalized_code[:10],
            normalized_code[:8],
            normalized_code[:6],
            normalized_code[:4],
        ]
    if len(normalized_code) in {4, 6, 8, 10}:
        return [normalized_code]
    return []


def _links_by_source(document_links: list[DocumentLink]) -> dict[str, DocumentLink]:
    """Return document links keyed by source filename.

    Args:
        document_links: Shipment document links from the bundle.

    Returns:
        Links keyed by source filename, preferring stronger applicability.
    """

    rank = {
        DocumentLinkApplicability.LINKED: 0,
        DocumentLinkApplicability.NEEDS_REVIEW: 1,
        DocumentLinkApplicability.UNLINKED: 2,
    }
    links: dict[str, DocumentLink] = {}
    for link in document_links:
        if not link.source_filename:
            continue
        existing = links.get(link.source_filename)
        if existing is None or rank[link.applicability] < rank[existing.applicability]:
            links[link.source_filename] = link
    return links


def _entity_links_by_source(
    graph: PacketEntityGraph | None,
    records: list[DocumentRecord],
) -> dict[str, DocumentLink]:
    """Resolve stable graph authorization to current display names at the UI edge."""

    if graph is None:
        return {}
    records_by_id = {
        record.document_id or record.segment_id: record for record in records if record.document_id or record.segment_id
    }
    links: list[DocumentLink] = []
    for item in graph.links:
        source = records_by_id.get(item.source_entity_id)
        target = records_by_id.get(item.target_entity_id)
        if source is None or target is None:
            continue
        links.append(
            DocumentLink(
                source_filename=item.source_entity_id,
                target_filename=item.target_entity_id,
                relation=item.link_type,
                confidence=float(item.confidence),
                applicability={
                    LinkDecision.APPROVED: DocumentLinkApplicability.LINKED,
                    LinkDecision.REJECTED: DocumentLinkApplicability.UNLINKED,
                }.get(item.decision, DocumentLinkApplicability.NEEDS_REVIEW),
                usable_for=[DocumentEvidenceUse(use) for use in item.usable_for],
                classification_code_validated=item.classification_code_validated,
                shipment_linkage=DocumentShipmentLinkage(item.shipment_linkage),
                exclusion_reasons=list(item.exclusion_reasons),
            )
        )
    return _links_by_source(links)


def _classification_evidence_metadata(
    *,
    source_document: str,
    document_type: DocumentType,
    field_key: str,
    links_by_source: dict[str, DocumentLink],
) -> dict[str, object]:
    """Return item-level evidence routing metadata.

    Args:
        source_document: Source document file name.
        document_type: Source document family.
        field_key: Declaration fact key for field-specific reliability.
        links_by_source: Document links keyed by source filename.

    Returns:
        Metadata accepted by classification evidence item models.
    """

    link = links_by_source.get(source_document)
    if document_type == DocumentType.UNKNOWN and link is not None:
        policy_uses = [use.value for use in link.usable_for] or ["review_only"]
    else:
        policy_uses = [
            use.value
            for use in document_field_evidence_uses(
                document_type,
                field_key,
            )
        ]
    validated_document_code_uses = _validated_document_code_classification_uses(
        document_type=document_type,
        field_key=field_key,
        link=link,
    )
    if validated_document_code_uses:
        policy_uses = [DocumentEvidenceUse.CLASSIFICATION.value]
    elif (
        document_type == DocumentType.BILL_OF_LADING
        and _is_hs_code_field_key(field_key)
        and (link is None or not link.classification_code_validated)
    ):
        policy_uses = [DocumentEvidenceUse.REVIEW_ONLY.value]
    if link is None:
        status = "linked"
        score = 1.0
        usable_for = policy_uses or ["review_only"]
        source_role = document_legal_function(document_type)
    else:
        status = _classification_status_for_link(link)
        score = link.confidence
        link_uses = [use.value for use in link.usable_for] or ["review_only"]
        usable_for = [use for use in policy_uses if use in link_uses or use == "review_only"] or ["review_only"]
        source_role = link.relation or document_legal_function(document_type)

    reliability = _source_reliability_for_classification_field(
        document_type=document_type,
        field_key=field_key,
        status=status,
        usable_for=usable_for,
    )
    evidence_strength = _evidence_strength_for_routing(
        status=status,
        usable_for=usable_for,
        reliability=reliability,
    )
    policy_strength = document_evidence_strength_for_field(
        document_type,
        field_key,
    )
    if document_type != DocumentType.UNKNOWN and policy_strength == "audit_only" and not validated_document_code_uses:
        evidence_strength = "audit_only"
    return {
        "source_role": source_role,
        "shipment_match_status": status,
        "shipment_match_score": score,
        "usable_for": usable_for,
        "source_reliability_for_field": reliability,
        "evidence_strength": evidence_strength,
        "normalization_status": "normalized",
    }


def _validated_document_code_classification_uses(
    *,
    document_type: DocumentType,
    field_key: str,
    link: DocumentLink | None,
) -> bool:
    """Return whether a review-only transport code has been validated for classification."""

    if document_type != DocumentType.BILL_OF_LADING or link is None:
        return False
    if not _is_hs_code_field_key(field_key):
        return False
    if link.shipment_linkage == DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY:
        return False
    return link.classification_code_validated and DocumentEvidenceUse.CLASSIFICATION in link.usable_for


def _source_reliability_for_classification_field(
    *,
    document_type: DocumentType,
    field_key: str,
    status: str,
    usable_for: list[str],
) -> Literal["high", "medium", "low", "review_only"]:
    if status == "unlinked" or ("review_only" in usable_for and "classification" not in usable_for):
        return "review_only"
    if status == "needs_review":
        return "low"
    if _is_hs_code_field_key(field_key):
        if document_type in {
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.BILL_OF_LADING,
            DocumentType.PACKING_LIST,
            DocumentType.INSPECTION_CERTIFICATE,
        }:
            return "high"
        if document_type in {
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.TRANSPORT_DOCUMENT,
        }:
            return "medium"
        return "low"
    if document_type in {DocumentType.INSPECTION_CERTIFICATE, DocumentType.TECHNICAL_SHEET}:
        return "high"
    if document_type in {DocumentType.PACKING_LIST, DocumentType.BILL_OF_LADING, DocumentType.COMMERCIAL_INVOICE}:
        return "medium"
    return "low"


def _is_hs_code_field_key(field_key: str) -> bool:
    key = field_key.casefold()
    return key in {"hs_code", "document_hs_code"} or key.endswith((".hs_code", ".document_hs_code"))


def _is_document_hs_code_field_key(field_key: str) -> bool:
    key = field_key.casefold()
    return key == "document_hs_code" or key.endswith(".document_hs_code")


def _classification_status_for_link(
    link: DocumentLink,
) -> Literal["linked", "needs_review", "unlinked"]:
    """Return existing classification status after shipment-linkage gating."""

    if link.shipment_linkage == DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY:
        return "unlinked"
    if link.shipment_linkage == DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN:
        return "needs_review"
    return link.applicability.value


def _evidence_strength_for_routing(
    *,
    status: str,
    usable_for: list[str],
    reliability: str,
) -> Literal["decisive", "corroborating", "conflicting", "audit_only"]:
    if status == "unlinked" or reliability == "review_only":
        return "audit_only"
    if status == "needs_review":
        return "corroborating"
    if "classification" in usable_for and reliability == "high":
        return "decisive"
    return "corroborating"


def _profile_match_summary(
    document_codes: list[DocumentSuppliedClassificationCode],
    primary_indicators: list[ClassificationEvidenceIndicator],
    finished_indicators: list[ClassificationEvidenceIndicator],
    intended_use_indicators: list[ClassificationEvidenceIndicator],
) -> tuple[Literal["linked", "needs_review", "unlinked"], float]:
    """Return aggregate match status for a classification evidence profile."""

    items = [*document_codes, *primary_indicators, *finished_indicators, *intended_use_indicators]
    if not items:
        return "linked", 1.0
    if any(item.shipment_match_status == "linked" for item in items):
        linked_scores = [item.shipment_match_score for item in items if item.shipment_match_status == "linked"]
        return "linked", max(linked_scores) if linked_scores else 1.0
    if any(item.shipment_match_status == "needs_review" for item in items):
        review_scores = [item.shipment_match_score for item in items if item.shipment_match_status == "needs_review"]
        return "needs_review", max(review_scores) if review_scores else 0.5
    unlinked_scores = [item.shipment_match_score for item in items]
    return "unlinked", max(unlinked_scores) if unlinked_scores else 0.0


def _classification_indicators(
    facts: list[DeclarationFact],
    *,
    links_by_source: dict[str, DocumentLink],
) -> tuple[
    list[ClassificationEvidenceIndicator],
    list[ClassificationEvidenceIndicator],
    list[ClassificationEvidenceIndicator],
]:
    primary: list[ClassificationEvidenceIndicator] = []
    finished: list[ClassificationEvidenceIndicator] = []
    intended: list[ClassificationEvidenceIndicator] = []
    seen: set[tuple[str, str, str]] = set()

    for fact in facts:
        key = fact.key.casefold()
        value_text = _fact_value_text(fact)
        scan_text = " ".join([value_text, *[anchor.excerpt for anchor in fact.anchors if anchor.excerpt]])
        if key.endswith("primary_form_indicators") and not _is_negative_indicator_text(value_text):
            _append_indicator(primary, seen, "primary_form", value_text, fact, links_by_source=links_by_source)
        if key.endswith("finished_article_indicators") and not _is_negative_indicator_text(value_text):
            _append_indicator(finished, seen, "finished_article", value_text, fact, links_by_source=links_by_source)
        if key.endswith("article_dimensions_present"):
            if _is_truthy_indicator_text(value_text):
                _append_indicator(
                    finished,
                    seen,
                    "finished_article",
                    "article dimensions present",
                    fact,
                    links_by_source=links_by_source,
                )
            continue

        _append_pattern_indicators(
            primary,
            seen,
            "primary_form",
            _PRIMARY_FORM_PATTERN,
            scan_text,
            fact,
            links_by_source=links_by_source,
        )
        _append_pattern_indicators(
            finished,
            seen,
            "finished_article",
            _FINISHED_ARTICLE_PATTERN,
            scan_text,
            fact,
            links_by_source=links_by_source,
        )
        _append_pattern_indicators(
            intended,
            seen,
            "intended_use",
            _INTENDED_USE_PATTERN,
            scan_text,
            fact,
            links_by_source=links_by_source,
        )
    return primary, finished, intended


def _append_pattern_indicators(
    indicators: list[ClassificationEvidenceIndicator],
    seen: set[tuple[str, str, str]],
    indicator_type: Literal["primary_form", "finished_article", "intended_use"],
    pattern: re.Pattern[str],
    text: str,
    fact: DeclarationFact,
    *,
    links_by_source: dict[str, DocumentLink],
) -> None:
    for match in pattern.finditer(text):
        if _negative_before_match(text, match.start()):
            continue
        _append_indicator(
            indicators,
            seen,
            indicator_type,
            match.group(0),
            fact,
            links_by_source=links_by_source,
        )


def _append_indicator(
    indicators: list[ClassificationEvidenceIndicator],
    seen: set[tuple[str, str, str]],
    indicator_type: Literal["primary_form", "finished_article", "intended_use"],
    value: str,
    fact: DeclarationFact,
    *,
    links_by_source: dict[str, DocumentLink],
) -> None:
    normalized_value = " ".join(value.split()).casefold()
    if not normalized_value:
        return
    first_anchor = fact.anchors[0] if fact.anchors else None
    source_document = first_anchor.source_document if first_anchor is not None else ""
    source_document_identity = _anchor_source_identity(first_anchor) if first_anchor is not None else source_document
    document_type = _document_type_for_anchor(
        anchor=first_anchor,
        fallback=DocumentType.UNKNOWN,
        source_document_types={},
    )
    metadata = _classification_evidence_metadata(
        source_document=source_document_identity,
        document_type=document_type,
        field_key=fact.key,
        links_by_source=links_by_source,
    )
    key = (indicator_type, normalized_value, source_document_identity)
    if key in seen:
        return
    seen.add(key)
    indicators.append(
        ClassificationEvidenceIndicator(
            indicator_type=indicator_type,
            value=normalized_value,
            source_document=source_document,
            field_path=first_anchor.field_path if first_anchor is not None else fact.key,
            excerpt=first_anchor.excerpt if first_anchor is not None else _short_text(_fact_value_text(fact)),
            page_number=first_anchor.page_number if first_anchor is not None else None,
            confidence=first_anchor.confidence if first_anchor is not None else fact.confidence,
            provenance=[anchor.to_provenance() for anchor in fact.anchors],
            **metadata,
        )
    )


def _packaging_summary(
    *,
    package_count: str | None,
    package_type: str | None,
    bags_count: str | None,
    pallet_count: str | None,
    physical_form: str | None,
) -> str | None:
    fragments: list[str] = []
    if bags_count:
        fragments.append(f"{bags_count} bags")
    if pallet_count:
        fragments.append(f"{pallet_count} pallets")
    if not fragments and package_count:
        fragments.append(f"{package_count} {package_type or 'packages'}".strip())
    if len(fragments) == 2 and "bag" in fragments[0].casefold() and "pallet" in fragments[1].casefold():
        summary = f"{fragments[0]} on {fragments[1]}"
    else:
        summary = ", ".join(fragments)
    if physical_form and physical_form.casefold() not in summary.casefold():
        summary = f"{summary}; {physical_form}" if summary else physical_form
    return summary or None


def _classification_conflicts(conflicts: list[EvidenceConflict]) -> list[EvidenceConflict]:
    relevant: list[EvidenceConflict] = []
    for conflict in conflicts:
        key = conflict.field_key.casefold()
        if key.startswith(("goods.", "package.", "classification.")) or any(
            token in key for token in ("taric", "hs", "cn")
        ):
            relevant.append(conflict.model_copy(deep=True))
    return relevant


def _evidence_refs_for_facts(facts: list[DeclarationFact]) -> list[EvidenceProvenance]:
    refs: list[EvidenceProvenance] = []
    seen: set[tuple[str, str, int | None, int | None, str]] = set()
    for fact in facts:
        for anchor in fact.anchors:
            provenance = anchor.to_provenance()
            key = (
                provenance.source_document,
                provenance.field_path,
                provenance.page_number,
                provenance.line_number,
                provenance.excerpt,
            )
            if key in seen:
                continue
            seen.add(key)
            refs.append(provenance)
    return refs


def _classification_evidence_summary(profile: ClassificationEvidenceProfile) -> str:
    fragments: list[str] = []
    if profile.trade_name:
        fragments.append(profile.trade_name)
    material = "/".join(value for value in (profile.material_family, profile.polymer_type) if value)
    if material:
        fragments.append(f"material {material}")
    if profile.grade_or_application:
        fragments.append(f"grade/application {profile.grade_or_application}")
    if profile.composition:
        fragments.append(f"composition {profile.composition}")
    if profile.manufacturer:
        fragments.append(f"manufacturer {profile.manufacturer}")
    if profile.technical_standard:
        fragments.append(f"technical standard {profile.technical_standard}")
    if profile.melt_flow_rate:
        fragments.append(f"melt flow rate {profile.melt_flow_rate}")
    if profile.density_value is not None:
        density = _format_decimal(profile.density_value)
        unit = f" {profile.density_unit}" if profile.density_unit else ""
        fragments.append(f"density {density}{unit}")
    if profile.packaging_summary:
        fragments.append(f"packaging {profile.packaging_summary}")
    if profile.document_hs_codes:
        codes = ", ".join(
            dict.fromkeys(code.normalized_code for code in profile.document_hs_codes if code.normalized_code)
        )
        if codes:
            fragments.append(f"document HS/CN {codes}")
    if profile.prior_customs_codes:
        prior_codes = ", ".join(
            dict.fromkeys(code.normalized_code for code in profile.prior_customs_codes if code.normalized_code)
        )
        if prior_codes:
            fragments.append(f"prior customs codes (review only) {prior_codes}")
    if profile.technical_analysis_rows:
        fragments.append(
            "analysis "
            + "; ".join(f"{row.analyte} {row.result}{row.unit or ''}" for row in profile.technical_analysis_rows[:4])
        )
    if profile.primary_form_indicators:
        fragments.append(
            "primary-form indicators "
            + ", ".join(dict.fromkeys(indicator.value for indicator in profile.primary_form_indicators[:5]))
        )
    if profile.finished_article_indicators:
        fragments.append(
            "finished-article indicators "
            + ", ".join(dict.fromkeys(indicator.value for indicator in profile.finished_article_indicators[:5]))
        )
    elif profile.primary_form_indicators:
        fragments.append("finished-article indicators none evidenced")
    if profile.other_document_notes:
        fragments.append("; ".join(profile.other_document_notes[:3]))
    return "; ".join(fragments)


def _decimal_from_fact(fact: DeclarationFact | None) -> Decimal | None:
    text = _fact_text(fact)
    if text is None:
        return None
    match = re.search(r"\d+(?:[.,]\d+)?", text)
    if match is None:
        return None
    try:
        return Decimal(match.group(0).replace(",", "."))
    except InvalidOperation:
        return None


def _density_unit_from_fact(fact: DeclarationFact | None) -> str | None:
    text = _fact_text(fact)
    if text is None:
        return None
    match = re.search(r"\b(g\s*/\s*cm(?:3|³)|kg\s*/\s*m(?:3|³))\b", text, re.IGNORECASE)
    if match is None:
        return None
    return match.group(0).replace(" ", "").replace("³", "3")


def _format_decimal(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _fact_value_text(fact: DeclarationFact) -> str:
    if isinstance(fact.value, list):
        return ", ".join(str(item) for item in fact.value if str(item).strip())
    if isinstance(fact.value, dict):
        return ", ".join(str(value) for value in fact.value.values() if str(value).strip())
    return str(fact.value).strip()


def _goods_line_currency(
    goods_line: DeclarationGoodsLine,
    fact_bundle: DeclarationFactBundle,
) -> str:
    for candidate in (
        _fact_text(goods_line.currency),
        _fact_text(goods_line.value),
        _fact_text(fact_bundle.currencies.transaction_currency),
        "EUR",
    ):
        normalized = _monetary_currency_token(candidate)
        if normalized is not None:
            return normalized
    return "EUR"


def _monetary_currency_token(value: str | None) -> str | None:
    return normalize_monetary_currency(value)


def _is_negative_indicator_text(text: str) -> bool:
    normalized = " ".join(text.casefold().split())
    return normalized in {"", "false", "no", "none", "n/a", "na", "nil", "not present", "not visible", "absent"} or (
        normalized.startswith(("no ", "not ", "without "))
    )


def _is_truthy_indicator_text(text: str) -> bool:
    return text.casefold().strip() in {"true", "yes", "present", "visible", "1"}


def _negative_before_match(text: str, start: int) -> bool:
    prefix = text[max(0, start - 24) : start].casefold()
    return bool(re.search(r"\b(no|not|without|absent)\s+(?:finished\s+)?$", prefix))


def _short_text(text: str, *, max_length: int = 160) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= max_length else f"{compact[: max_length - 1]}..."


def _apply_duplicate_controls(
    lines: list[NormalizedDeclarationLine],
) -> dict[str, list[str]]:
    groups: dict[str, list[NormalizedDeclarationLine]] = {}
    for line in lines:
        key = _duplicate_key(line)
        groups.setdefault(key, []).append(line)

    duplicate_groups: dict[str, list[str]] = {}
    group_index = 1
    for grouped_lines in groups.values():
        if len(grouped_lines) < 2:
            continue
        group_id = f"dup-{group_index:03d}"
        group_index += 1
        canonical = grouped_lines[0]
        duplicate_groups[group_id] = [line.line_id for line in grouped_lines]
        for line in grouped_lines:
            line.duplicate_group_id = group_id
            if line is not canonical:
                line.duplicate_of_line_id = canonical.line_id
            line.controls.append(
                DeclarationLineControl(
                    control_type=DeclarationLineControlType.DUPLICATE_REVIEW,
                    reason="Potential duplicate declaration line; review before export.",
                    related_line_ids=duplicate_groups[group_id],
                    blocking=True,
                )
            )
    return duplicate_groups


def _line_level_controls(
    lines: list[NormalizedDeclarationLine],
) -> list[DeclarationLineControl]:
    controls: list[DeclarationLineControl] = []
    by_document: dict[str, list[str]] = {}
    for line in lines:
        for reference in line.document_references:
            if reference.source_document:
                by_document.setdefault(reference.source_document, []).append(line.line_id)

        description_lower = line.description.lower()
        if any(separator in description_lower for separator in (" and ", " / ", ";")):
            control = DeclarationLineControl(
                control_type=DeclarationLineControlType.SPLIT,
                reason="Goods description may contain multiple products and should be reviewed for split lines.",
                related_line_ids=[line.line_id],
                blocking=True,
            )
            line.controls.append(control)
            controls.append(control)

    for line_ids in by_document.values():
        unique_ids = list(dict.fromkeys(line_ids))
        if len(unique_ids) < 2:
            continue
        control = DeclarationLineControl(
            control_type=DeclarationLineControlType.MERGE,
            reason="Multiple normalized lines share the same source document; review whether quantities or packages should be merged.",
            related_line_ids=unique_ids,
        )
        controls.append(control)
    return controls


def _match_product_master(
    description: str,
    supplier: str | None,
    product_master: list[ProductMasterRecord],
) -> ProductMasterMatch | None:
    best: ProductMasterMatch | None = None
    for record in product_master:
        candidates = [record.description, *record.aliases]
        for candidate in candidates:
            score = _token_score(description, candidate)
            if supplier and record.supplier and supplier.casefold() == record.supplier.casefold():
                score = min(1.0, score + 0.1)
            if score < 0.5:
                continue
            if best is None or score > best.score:
                best = ProductMasterMatch(
                    sku=record.sku,
                    description=record.description,
                    score=score,
                    matched_by="token_overlap",
                    taric_code=record.taric_code,
                    origin_country=record.origin_country,
                    supplier=record.supplier,
                )
    return best


def _document_references_for_line(
    goods_line: DeclarationGoodsLine,
) -> list[DeclarationDocumentReference]:
    references: list[DeclarationDocumentReference] = []
    seen: set[str] = set()
    for fact in goods_line.facts():
        for anchor in fact.anchors:
            key = anchor.model_dump_json(exclude={"confidence", "authority_reason"})
            if key in seen:
                continue
            seen.add(key)
            references.append(
                DeclarationDocumentReference(
                    source_document=anchor.source_document,
                    source_document_id=(anchor.source_document_id or anchor.source_segment_id),
                    field_path=anchor.field_path,
                    excerpt=anchor.excerpt,
                    page_number=anchor.page_number,
                    row_number=anchor.row_number,
                    table_id=anchor.table_id, source_region=anchor.source_region,
                    source_segment_id=anchor.source_segment_id,
                    cell_ids=anchor.cell_ids, observation_ids=anchor.observation_ids,
                    line_number=anchor.line_number,
                    confidence=anchor.confidence,
                )
            )
    return references


def _line_warnings(
    goods_line: DeclarationGoodsLine,
) -> list[DeclarationMissingSourceWarning]:
    warnings: list[DeclarationMissingSourceWarning] = []
    seen: set[str] = set()
    for fact in goods_line.facts():
        for warning in fact.missing_source_warnings:
            if warning.field_key in seen:
                continue
            seen.add(warning.field_key)
            warnings.append(warning.model_copy(deep=True))
    for warning in goods_line.missing_source_warnings:
        if warning.field_key not in seen:
            warnings.append(warning.model_copy(deep=True))
    return warnings


def _line_confidence(goods_line: DeclarationGoodsLine) -> float:
    facts = goods_line.facts()
    if not facts:
        return goods_line.confidence
    return round(sum(fact.confidence for fact in facts) / len(facts), 3)


def _duplicate_key(line: NormalizedDeclarationLine) -> str:
    return "|".join(
        (
            _normalize_text(line.sku or ""),
            _normalize_text(line.description),
            _normalize_text(line.origin_country or ""),
            _normalize_text(line.value or ""),
            _normalize_text(line.currency),
        )
    )


def _token_score(left: str, right: str) -> float:
    left_tokens = set(_tokens(left))
    right_tokens = set(_tokens(right))
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _tokens(value: str) -> list[str]:
    return [token for token in re.split(r"\W+", value.casefold()) if len(token) > 2]


def _normalize_text(value: str) -> str:
    return " ".join(_tokens(value))


def _extract_sku(description: str) -> str | None:
    match = re.search(r"\bSKU\s*[:#-]?\s*([A-Z0-9][A-Z0-9._/-]{2,})\b", description, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _fact_text(fact: DeclarationFact | None) -> str | None:
    if fact is None or fact.value is None:
        return None
    text = str(fact.value).strip()
    return text or None


def _fact_float(fact: DeclarationFact | None) -> float | None:
    text = _fact_text(fact)
    if text is None:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _exact_fact_number(
    fact: DeclarationFact | None,
    *,
    currency: str | None = None,
    override: str | None = None,
) -> ExactCustomsNumber | None:
    """Return an exact decimal companion for a declaration fact."""

    text = override or _fact_text(fact)
    if text is None:
        return None
    if currency:
        parsed_money = parse_money_amount(text, default_currency=currency)
        if parsed_money is None:
            return None
        text = format(parsed_money.amount, "f")
        currency = parsed_money.currency or currency
    try:
        return ExactCustomsNumber.parse(text.replace(" ", ""), locale="en", currency=currency)
    except ValueError:
        return None


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
