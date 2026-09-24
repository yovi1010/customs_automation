"""Typed document-reconciliation models for batch ingestion."""

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from customs_assistant.batch.document_intelligence.entity_graph import (
    ChargeAllocationResult,
    EntityGraphLink,
    PacketEntityGraph,
    TransactionEvidenceScope,
    build_transaction_evidence_scope,
)
from customs_assistant.batch.ocr_quality import OcrLayoutArtifact
from customs_assistant.core.models import (
    ConfirmationRequest,
    CustomsMetadataValue,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
    OriginEvidence,
    ReviewSeverity,
    ShipmentRouteLeg,
)
from customs_assistant.core.money import normalize_iso_currency_code
from customs_assistant.core.observations import (
    ExactCustomsNumber,
    ExtractionSourceRowIdentity,
    build_extraction_candidate_id,
    build_extraction_observation_id,
    build_extraction_source_row_id,
)


class DocumentType(StrEnum):
    """Detected customs document family."""

    COMMERCIAL_INVOICE = "commercial_invoice"
    PROFORMA_INVOICE = "proforma_invoice"
    CREDIT_NOTE = "credit_note"
    FREIGHT_INVOICE = "freight_invoice"
    SERVICE_INVOICE = "service_invoice"
    CUSTOMS_VALUE_DECLARATION = "customs_value_declaration"
    PAYMENT_ORDER = "payment_order"
    LETTER_OF_CREDIT = "letter_of_credit"
    PURCHASE_ORDER = "purchase_order"
    SALES_CONTRACT = "sales_contract"
    NOTICE_OF_ARRIVAL = "notice_of_arrival"
    DISPATCH_INSTRUCTION = "dispatch_instruction"
    TRANSPORT_DOCUMENT = "transport_document"
    BILL_OF_LADING = "bill_of_lading"
    SEA_WAYBILL = "sea_waybill"
    CMR = "cmr"
    AIR_WAYBILL = "air_waybill"
    RAIL_WAYBILL = "rail_waybill"
    MULTIMODAL_TRANSPORT_DOCUMENT = "multimodal_transport_document"
    INSURANCE_CERTIFICATE = "insurance_certificate"
    PACKING_LIST = "packing_list"
    DELIVERY_NOTE = "delivery_note"
    WEIGHT_CERTIFICATE = "weight_certificate"
    BILL_OF_MATERIALS = "bill_of_materials"
    CARGO_MANIFEST = "cargo_manifest"
    DANGEROUS_GOODS_DECLARATION = "dangerous_goods_declaration"
    ATA_CARNET = "ata_carnet"
    TIR_CARNET = "tir_carnet"
    PROOF_OF_ORIGIN = "proof_of_origin"
    ATR_MOVEMENT_CERTIFICATE = "atr_movement_certificate"
    EUR1_MOVEMENT_CERTIFICATE = "eur1_movement_certificate"
    EUR_MED_MOVEMENT_CERTIFICATE = "eur_med_movement_certificate"
    CERTIFICATE_OF_ORIGIN = "certificate_of_origin"
    NON_MANIPULATION_STATEMENT = "non_manipulation_statement"
    SUPPLIER_DECLARATION = "supplier_declaration"
    CUSTOMS_DECLARATION = "customs_declaration"
    TEMPORARY_STORAGE_DECLARATION = "temporary_storage_declaration"
    TARIFF_NOTICE = "tariff_notice"
    PRIOR_CUSTOMS_CALCULATION = "prior_customs_calculation"
    TRANSIT_DECLARATION = "transit_declaration"
    TRANSIT_ITEM_LIST = "transit_item_list"
    ENTRY_SUMMARY_DECLARATION = "entry_summary_declaration"
    IMPORT_LICENCE = "import_licence"
    CERTIFICATE_OF_ANALYSIS = "certificate_of_analysis"
    CERTIFICATE_OF_QUALITY = "certificate_of_quality"
    INSPECTION_CERTIFICATE = "inspection_certificate"
    HEALTH_CERTIFICATE = "health_certificate"
    VETERINARY_CERTIFICATE = "veterinary_certificate"
    PHYTOSANITARY_CERTIFICATE = "phytosanitary_certificate"
    CITES_CERTIFICATE = "cites_certificate"
    FUMIGATION_CERTIFICATE = "fumigation_certificate"
    CERTIFICATE_OF_CONFORMITY = "certificate_of_conformity"
    MILL_TEST_CERTIFICATE = "mill_test_certificate"
    SAFETY_DATA_SHEET = "safety_data_sheet"
    CERTIFICATE = "certificate"
    TECHNICAL_SHEET = "technical_sheet"
    RULES_OR_GUIDANCE = "rules_or_guidance"
    INSTRUCTION_PAGE = "instruction_page"
    OTHER = "other"
    UNKNOWN = "unknown"


class DocumentRole(StrEnum):
    """How a document should be used by downstream customs workflows."""

    PRIMARY_GOODS_INVOICE = "primary_goods_invoice"
    SUPPORTING_TRANSPORT = "supporting_transport"
    SUPPORTING_ORIGIN = "supporting_origin"
    SUPPORTING_PACKING = "supporting_packing"
    SUPPORTING_VALUATION = "supporting_valuation"
    SUPPORTING_GOODS_DETAIL = "supporting_goods_detail"
    IGNORE = "ignore"
    UNKNOWN = "unknown"


class SegmentEvidenceAuthority(StrEnum):
    """Whether a reviewed page segment may feed declaration domains."""

    DECLARATION_SOURCE = "declaration_source"
    SUPPORTING_SOURCE = "supporting_source"
    REVIEW_ONLY = "review_only"
    HARD_NEGATIVE = "hard_negative"
    UNKNOWN = "unknown"
    NOT_SEGMENTED = "not_segmented"


class PacketDocumentChecklistStatus(StrEnum):
    """Presence status for one expected packet document family."""

    PRESENT = "present"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    NOT_REQUIRED = "not_required"
    NOT_CHECKED = "not_checked"


class PacketDocumentChecklistItem(BaseModel):
    """Checklist status for one expected customs document family.

    Args:
        key: Stable document-family key used by review and export workflows.
        label: Reviewer-facing document-family label.
        status: Conservative presence status for this document family.
        document_refs: Source document names that appear to match this family.
        issue_id: Stable issue identifier when the checklist item needs review.
        suggested_action: Human reviewer action for missing or ambiguous items.
    """

    key: str
    label: str
    status: PacketDocumentChecklistStatus
    document_refs: list[str] = Field(default_factory=list)
    issue_id: str | None = None
    suggested_action: str = ""


class PacketDocumentChecklist(BaseModel):
    """Packet-level expected document checklist.

    Args:
        items: Ordered checklist items for stable review and job-state
            serialization.
    """

    items: list[PacketDocumentChecklistItem] = Field(default_factory=list)


class DocumentLinkApplicability(StrEnum):
    """Whether a document can support the primary commercial invoice."""

    LINKED = "linked"
    UNLINKED = "unlinked"
    NEEDS_REVIEW = "needs_review"


class DocumentLinkScope(StrEnum):
    """Scope where a supporting document applies."""

    SHIPMENT = "shipment"
    ITEM = "item"
    UNKNOWN = "unknown"


class DocumentShipmentLinkage(StrEnum):
    """How a document relates to the declaration shipment."""

    PRIMARY_CURRENT_SHIPMENT = "primary_current_shipment"
    CURRENT_TRANSPORT_OR_MOVEMENT = "current_transport_or_movement"
    UPSTREAM_SUPPLIER_CHAIN = "upstream_supplier_chain"
    CUSTOMS_HELPER = "customs_helper"
    UNLINKED_REVIEW_ONLY = "unlinked_review_only"


CURRENT_SHIPMENT_LINKAGES = frozenset(
    {
        DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT,
        DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT,
    }
)


class DocumentEvidenceUse(StrEnum):
    """Customs workflows allowed to consume a linked supporting document."""

    CLASSIFICATION = "classification"
    ORIGIN = "origin"
    VALUATION = "valuation"
    TRANSPORT = "transport"
    MOVEMENT = "movement"
    REVIEW_ONLY = "review_only"


EvidenceSourceReliability = Literal["high", "medium", "low", "review_only"]
EvidenceStrength = Literal["decisive", "corroborating", "conflicting", "audit_only"]


class SupportingFactReliability(StrEnum):
    """Reliability and promotion policy for one document fact."""

    AUTHORITATIVE_FOR_FIELD = "authoritative_for_field"
    CORROBORATING = "corroborating"
    REVIEW_ONLY = "review_only"
    AUDIT_ONLY = "audit_only"
    IGNORE = "ignore"


class SupportingEvidenceBucket(StrEnum):
    """Typed supporting-document evidence buckets for packet review."""

    QUANTITY_WEIGHT = "quantity_weight"
    TRANSPORT = "transport"
    INSURANCE = "insurance"
    ORIGIN = "origin"
    MOVEMENT_FREE_CIRCULATION = "movement_free_circulation"
    SERVICE_CHARGES = "service_charges"
    ANALYSIS_CLASSIFICATION = "analysis_classification"
    NOTIFICATION_AUDIT = "notification_audit"
    CUSTOMS_OUTPUT_COMPARISON = "customs_output_comparison"


class SupportingDocumentEvidenceItem(BaseModel):
    """One supporting-document fact or candidate retained for review.

    Args:
        bucket: Functional evidence bucket for reviewer routing.
        kind: Source item kind, such as declaration fact or goods candidate.
        field_key: Stable declaration/review field key.
        source_document: Reviewer-visible document or segment filename.
        source_document_id: Immutable upload/segment identifier used for joins.
        source_document_type: Document family that supplied the item.
        source_role: Document role that supplied the item.
        legal_function: Deterministic legal function for the source document.
        value: JSON-compatible evidence value.
        excerpt: Short safe source excerpt for review.
        provenance: Source anchors for audit.
        usable_for: Workflows allowed to consume this evidence.
        source_reliability_for_field: Field-specific reliability label.
        evidence_strength: Field-specific evidence strength label.
        reliability: Explicit fact-promotion reliability policy.
        requires_review: Whether reviewer confirmation is required before use.
        can_create_goods_line: Whether this item may create a final goods row.
        link_applicability: Relationship to the primary commercial invoice.
        shipment_linkage: Shipment relationship used for decisive-use gating.
        notes: Reviewer-facing explanation.
        use_explanation: Why the fact is or is not eligible for downstream use.
    """

    bucket: SupportingEvidenceBucket
    kind: Literal["declaration_fact", "goods_candidate", "document_record", "document_link"]
    field_key: str
    source_document: str = ""
    source_document_id: str = ""
    source_document_type: DocumentType = DocumentType.UNKNOWN
    source_role: DocumentRole = DocumentRole.UNKNOWN
    legal_function: str = ""
    value: CustomsMetadataValue | None = None
    excerpt: str = ""
    provenance: list[EvidenceProvenance] = Field(default_factory=list)
    usable_for: list[DocumentEvidenceUse] = Field(default_factory=list)
    source_reliability_for_field: EvidenceSourceReliability = "review_only"
    evidence_strength: EvidenceStrength = "audit_only"
    reliability: SupportingFactReliability = SupportingFactReliability.REVIEW_ONLY
    requires_review: bool = True
    can_create_goods_line: bool = False
    link_applicability: DocumentLinkApplicability = DocumentLinkApplicability.UNLINKED
    shipment_linkage: DocumentShipmentLinkage = DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
    notes: str = ""
    use_explanation: str = "Requires reviewer confirmation before downstream use."

    @model_validator(mode="after")
    def stable_identity_matches_provenance(
        self,
    ) -> "SupportingDocumentEvidenceItem":
        """Reject evidence whose immutable item/source identities disagree."""

        if not self.source_document_id:
            return self
        for provenance in self.provenance:
            stable_ids = {
                item
                for item in (
                    provenance.source_document_id,
                    provenance.source_segment_id,
                )
                if item
            }
            if stable_ids and self.source_document_id not in stable_ids:
                raise ValueError("supporting evidence source_document_id does not match provenance")
        return self


def _empty_supporting_evidence_buckets() -> dict[
    SupportingEvidenceBucket,
    list[SupportingDocumentEvidenceItem],
]:
    """Return an empty entry for every supporting evidence bucket."""

    return {bucket: [] for bucket in SupportingEvidenceBucket}


class SupportingDocumentEvidenceStore(BaseModel):
    """Packet-level supporting-document evidence store.

    Args:
        buckets: Evidence items keyed by deterministic supporting-document use.
    """

    buckets: dict[SupportingEvidenceBucket, list[SupportingDocumentEvidenceItem]] = Field(
        default_factory=_empty_supporting_evidence_buckets
    )

    def add_item(self, item: SupportingDocumentEvidenceItem) -> None:
        """Append one evidence item to its bucket."""

        self.buckets.setdefault(item.bucket, []).append(item)

    def items_for(
        self,
        bucket: SupportingEvidenceBucket | str,
    ) -> list[SupportingDocumentEvidenceItem]:
        """Return evidence items for one bucket."""

        resolved = bucket if isinstance(bucket, SupportingEvidenceBucket) else SupportingEvidenceBucket(str(bucket))
        return list(self.buckets.get(resolved, []))

    def all_items(self) -> list[SupportingDocumentEvidenceItem]:
        """Return every stored evidence item preserving bucket order."""

        items: list[SupportingDocumentEvidenceItem] = []
        for bucket in SupportingEvidenceBucket:
            items.extend(self.buckets.get(bucket, []))
        return items


class PriorCustomsOutputField(StrEnum):
    """Typed fields retained from a prepared customs result for comparison."""

    COMMODITY_CODE = "commodity_code"
    DECLARATION_DATE = "declaration_date"
    DUTY_RATE = "duty_rate"
    DUTY_AMOUNT = "duty_amount"
    TAX_RATE = "tax_rate"
    TAX_BASE = "tax_base"
    TAX_AMOUNT = "tax_amount"


class PriorCustomsOutputValue(BaseModel):
    """One advisory value extracted from a prior customs output.

    Args:
        field_key: Comparison field semantic.
        raw_value: Exact bounded value text retained for audit.
        normalized_value: Deterministic normalized display value.
        numeric_value: Decimal monetary value for base/tax fields only.
        currency: Explicit ISO currency printed with a monetary value.
        rate_percent: Decimal percentage for rate fields only.
        provenance: Page/line anchors into the prepared output.
    """

    field_key: PriorCustomsOutputField
    raw_value: str
    normalized_value: str
    numeric_value: Decimal | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    rate_percent: Decimal | None = None
    provenance: list[EvidenceProvenance] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_semantics(self) -> "PriorCustomsOutputValue":
        """Keep rates and money mutually exclusive."""

        rate_fields = {
            PriorCustomsOutputField.DUTY_RATE,
            PriorCustomsOutputField.TAX_RATE,
        }
        money_fields = {
            PriorCustomsOutputField.DUTY_AMOUNT,
            PriorCustomsOutputField.TAX_BASE,
            PriorCustomsOutputField.TAX_AMOUNT,
        }
        if self.field_key in rate_fields:
            if self.rate_percent is None:
                raise ValueError("prior rate field requires rate_percent")
            if self.numeric_value is not None or self.currency is not None:
                raise ValueError("prior rate field cannot carry money semantics")
        elif self.field_key in money_fields and self.numeric_value is None:
            raise ValueError("prior monetary field requires numeric_value")
        return self


class PriorCustomsOutputComparison(BaseModel):
    """Comparison-only facts from one prepared declaration or calculation."""

    source_document: str
    source_document_type: DocumentType
    fields: list[PriorCustomsOutputValue] = Field(default_factory=list)
    advisory_only: Literal[True] = True
    can_satisfy_primary_source: Literal[False] = False

    def value_for(
        self,
        field_key: PriorCustomsOutputField | str,
    ) -> PriorCustomsOutputValue | None:
        """Return the first retained value for one typed comparison field."""

        resolved = (
            field_key if isinstance(field_key, PriorCustomsOutputField) else PriorCustomsOutputField(str(field_key))
        )
        return next((item for item in self.fields if item.field_key == resolved), None)


class CustomsOutputVariance(BaseModel):
    """Three-way source/prior/system comparison for reviewer display and audit."""

    field_key: PriorCustomsOutputField
    label: str
    source_value: str = "not provided"
    prior_value: str = "not provided"
    system_value: str = "not checked"
    status: Literal["match", "different", "incomplete"] = "incomplete"
    selected_value_source: Literal["source", "system", "reviewer", "none"] = "none"
    prior_selectable: Literal[False] = False
    prior_provenance: list[EvidenceProvenance] = Field(default_factory=list)


class DocumentEvidencePolicy(BaseModel):
    """Legal-use policy for one customs document family.

    Args:
        legal_function: Reviewer-facing legal purpose of the document.
        usable_for: Document-level workflows allowed to consume the document.
        field_usable_for: Field-specific overrides keyed by fact path.
        source_reliability_for_field: Field-specific reliability overrides.
        evidence_strength_for_field: Field-specific strength overrides.
    """

    legal_function: str = ""
    usable_for: tuple[DocumentEvidenceUse, ...] = (DocumentEvidenceUse.REVIEW_ONLY,)
    field_usable_for: dict[str, tuple[DocumentEvidenceUse, ...]] = Field(default_factory=dict)
    source_reliability_for_field: dict[str, EvidenceSourceReliability] = Field(default_factory=dict)
    evidence_strength_for_field: dict[str, EvidenceStrength] = Field(default_factory=dict)


class ExtractionProfile(StrEnum):
    """Recommended document-specific extraction workflow."""

    INVOICE = "invoice"
    TRANSPORT = "transport"
    PACKING = "packing"
    ORIGIN = "origin"
    BOM = "bom"
    TECHNICAL = "technical"
    VALUATION = "valuation"
    GENERIC = "generic"
    IGNORE = "ignore"


_ORIGIN_REVIEW_USES = (DocumentEvidenceUse.ORIGIN, DocumentEvidenceUse.REVIEW_ONLY)
_MOVEMENT_REVIEW_USES = (
    DocumentEvidenceUse.MOVEMENT,
    DocumentEvidenceUse.TRANSPORT,
    DocumentEvidenceUse.REVIEW_ONLY,
)
_REVIEW_ONLY_USES = (DocumentEvidenceUse.REVIEW_ONLY,)
_TECHNICAL_GOODS_DETAIL_TYPES = {
    DocumentType.CERTIFICATE_OF_ANALYSIS,
    DocumentType.CERTIFICATE_OF_QUALITY,
    DocumentType.INSPECTION_CERTIFICATE,
    DocumentType.HEALTH_CERTIFICATE,
    DocumentType.TECHNICAL_SHEET,
    DocumentType.OTHER,
}
_TECHNICAL_REVIEW_ONLY_FIELD_PREFIXES = (
    "invoice.",
    "valuation.",
    "currency.",
    "party.",
    "incoterm.",
)
_TECHNICAL_REVIEW_ONLY_FIELD_KEYS = {
    "reference.invoice_number",
}

_DOCUMENT_EVIDENCE_POLICIES: dict[DocumentType, DocumentEvidencePolicy] = {
    DocumentType.ATR_MOVEMENT_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="movement_free_circulation",
        usable_for=_MOVEMENT_REVIEW_USES,
        field_usable_for={
            "origin.proof_type": _MOVEMENT_REVIEW_USES,
            "origin.claimed_origin": _MOVEMENT_REVIEW_USES,
            "origin.dispatch_country": _MOVEMENT_REVIEW_USES,
        },
        source_reliability_for_field={
            "origin.proof_type": "review_only",
            "origin.claimed_origin": "review_only",
        },
        evidence_strength_for_field={
            "origin.proof_type": "audit_only",
            "origin.claimed_origin": "audit_only",
        },
    ),
    DocumentType.CMR: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
        field_usable_for={
            "origin.proof_type": _REVIEW_ONLY_USES,
            "origin.claimed_origin": _REVIEW_ONLY_USES,
            "origin.dispatch_country": (DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
            "transport.route_from": (DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
            "transport.route_to": (DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
        },
        source_reliability_for_field={"origin.proof_type": "review_only"},
        evidence_strength_for_field={"origin.proof_type": "audit_only"},
    ),
    DocumentType.PACKING_LIST: DocumentEvidencePolicy(
        legal_function="packing_weight_presentation_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
        field_usable_for={
            "origin.proof_type": _REVIEW_ONLY_USES,
            "origin.claimed_origin": _REVIEW_ONLY_USES,
            "package.package_count": (DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
            "package.net_weight": (DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
            "package.gross_weight": (DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
        },
        source_reliability_for_field={"origin.proof_type": "review_only"},
        evidence_strength_for_field={"origin.proof_type": "audit_only"},
    ),
    DocumentType.CERTIFICATE_OF_ORIGIN: DocumentEvidencePolicy(
        legal_function="origin-country evidence",
        usable_for=_ORIGIN_REVIEW_USES,
        field_usable_for={
            "origin.proof_type": _ORIGIN_REVIEW_USES,
            "origin.claimed_origin": _ORIGIN_REVIEW_USES,
            "goods.origin_country": _ORIGIN_REVIEW_USES,
            "goods.description": (
                DocumentEvidenceUse.CLASSIFICATION,
                DocumentEvidenceUse.ORIGIN,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "goods.document_hs_code": (
                DocumentEvidenceUse.CLASSIFICATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
        },
        source_reliability_for_field={
            "origin.proof_type": "medium",
            "origin.claimed_origin": "high",
            "goods.origin_country": "high",
            "goods.description": "medium",
            "goods.document_hs_code": "medium",
        },
        evidence_strength_for_field={
            "origin.proof_type": "corroborating",
            "origin.claimed_origin": "corroborating",
            "goods.origin_country": "corroborating",
            "goods.description": "corroborating",
            "goods.document_hs_code": "corroborating",
        },
    ),
    DocumentType.PROOF_OF_ORIGIN: DocumentEvidencePolicy(
        legal_function="product_origin_proof",
        usable_for=_ORIGIN_REVIEW_USES,
        field_usable_for={
            "origin.proof_type": _ORIGIN_REVIEW_USES,
            "origin.claimed_origin": _ORIGIN_REVIEW_USES,
            "origin.supplier_declaration": _ORIGIN_REVIEW_USES,
        },
    ),
    DocumentType.SUPPLIER_DECLARATION: DocumentEvidencePolicy(
        legal_function="product_origin_proof",
        usable_for=_ORIGIN_REVIEW_USES,
        field_usable_for={
            "origin.proof_type": _ORIGIN_REVIEW_USES,
            "origin.claimed_origin": _ORIGIN_REVIEW_USES,
            "origin.supplier_declaration": _ORIGIN_REVIEW_USES,
        },
    ),
    DocumentType.NON_MANIPULATION_STATEMENT: DocumentEvidencePolicy(
        legal_function="direct_transport_non_alteration_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.COMMERCIAL_INVOICE: DocumentEvidencePolicy(
        legal_function="commercial_invoice_field_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.VALUATION),
        field_usable_for={
            "origin.claimed_origin": _ORIGIN_REVIEW_USES,
            "origin.proof_type": _ORIGIN_REVIEW_USES,
            "goods.description": (DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.VALUATION),
            "valuation.goods_value": (DocumentEvidenceUse.VALUATION,),
        },
        source_reliability_for_field={
            "origin.claimed_origin": "medium",
            "origin.proof_type": "medium",
        },
        evidence_strength_for_field={
            "origin.claimed_origin": "corroborating",
            "origin.proof_type": "corroborating",
        },
    ),
    DocumentType.CREDIT_NOTE: DocumentEvidencePolicy(
        legal_function="valuation_adjustment_evidence",
        usable_for=(DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.FREIGHT_INVOICE: DocumentEvidencePolicy(
        legal_function="transport_charge_evidence",
        usable_for=(
            DocumentEvidenceUse.TRANSPORT,
            DocumentEvidenceUse.VALUATION,
            DocumentEvidenceUse.REVIEW_ONLY,
        ),
        field_usable_for={
            "valuation.freight_amount": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "currency.freight_currency": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.route_from": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.route_to": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.route_summary": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "reference.transport_reference": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.container_number": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "reference.container_number": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
        },
    ),
    DocumentType.SERVICE_INVOICE: DocumentEvidencePolicy(
        legal_function="service_charge",
        usable_for=_REVIEW_ONLY_USES,
        field_usable_for={
            "valuation.service_charge": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "valuation.service_amount": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "valuation.service_net_amount": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "valuation.service_tax_amount": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "valuation.service_gross_amount": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "valuation.service_scope": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "valuation.route_leg": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "currency.service_currency": (
                DocumentEvidenceUse.VALUATION,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
        },
    ),
    DocumentType.NOTICE_OF_ARRIVAL: DocumentEvidencePolicy(
        legal_function="transport_arrival_notice",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.DISPATCH_INSTRUCTION: DocumentEvidencePolicy(
        legal_function="transport_dispatch_instruction",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.INSURANCE_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="insurance_cost_evidence",
        usable_for=(DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.CUSTOMS_DECLARATION: DocumentEvidencePolicy(
        legal_function="customs_or_movement_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.TEMPORARY_STORAGE_DECLARATION: DocumentEvidencePolicy(
        legal_function="customs_or_movement_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.TARIFF_NOTICE: DocumentEvidencePolicy(
        legal_function="prior_customs_classification_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.PRIOR_CUSTOMS_CALCULATION: DocumentEvidencePolicy(
        legal_function="prior_customs_classification_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.TRANSIT_DECLARATION: DocumentEvidencePolicy(
        legal_function="customs_or_movement_context",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.TRANSIT_ITEM_LIST: DocumentEvidencePolicy(
        legal_function="customs_or_movement_context",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.TRANSPORT_DOCUMENT: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.BILL_OF_LADING: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.CLASSIFICATION),
        field_usable_for={
            "goods.hs_code": _REVIEW_ONLY_USES,
            "goods.document_hs_code": _REVIEW_ONLY_USES,
            "package.package_count": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.package_type": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.pallet_count": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.bags_count": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.net_weight": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.gross_weight": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.package_form": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "goods.package_form": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "package.physical_presentation": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.route_from": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.route_to": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.route_summary": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "transport.container_number": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "reference.container_number": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
            "reference.transport_reference": (
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ),
        },
        source_reliability_for_field={
            "goods.hs_code": "review_only",
            "goods.document_hs_code": "review_only",
        },
        evidence_strength_for_field={
            "goods.hs_code": "audit_only",
            "goods.document_hs_code": "audit_only",
        },
    ),
    DocumentType.AIR_WAYBILL: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.CERTIFICATE_OF_ANALYSIS: DocumentEvidencePolicy(
        legal_function="technical_quality_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.CERTIFICATE_OF_QUALITY: DocumentEvidencePolicy(
        legal_function="technical_quality_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.INSPECTION_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="technical_quality_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.HEALTH_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="regulatory_health_certificate_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.TECHNICAL_SHEET: DocumentEvidencePolicy(
        legal_function="technical_specification_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.BILL_OF_MATERIALS: DocumentEvidencePolicy(
        legal_function="bill_of_materials_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.ORIGIN),
    ),
    DocumentType.PAYMENT_ORDER: DocumentEvidencePolicy(
        legal_function="payment_audit",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.CERTIFICATE: DocumentEvidencePolicy(
        legal_function="supporting_certificate_review",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.PROFORMA_INVOICE: DocumentEvidencePolicy(
        legal_function="proforma_commercial_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.CUSTOMS_VALUE_DECLARATION: DocumentEvidencePolicy(
        legal_function="customs_value_declaration",
        usable_for=(DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.LETTER_OF_CREDIT: DocumentEvidencePolicy(
        legal_function="payment_audit",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.PURCHASE_ORDER: DocumentEvidencePolicy(
        legal_function="commercial_order_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.SALES_CONTRACT: DocumentEvidencePolicy(
        legal_function="commercial_contract_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.DELIVERY_NOTE: DocumentEvidencePolicy(
        legal_function="packing_identity_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.WEIGHT_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="packing_identity_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.SAFETY_DATA_SHEET: DocumentEvidencePolicy(
        legal_function="technical_specification_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.MILL_TEST_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="technical_quality_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.SEA_WAYBILL: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.RAIL_WAYBILL: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.MULTIMODAL_TRANSPORT_DOCUMENT: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.CARGO_MANIFEST: DocumentEvidencePolicy(
        legal_function="transport_route_evidence",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.DANGEROUS_GOODS_DECLARATION: DocumentEvidencePolicy(
        legal_function="dangerous_goods_declaration",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.ATA_CARNET: DocumentEvidencePolicy(
        legal_function="temporary_admission_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.TIR_CARNET: DocumentEvidencePolicy(
        legal_function="customs_or_movement_context",
        usable_for=(DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.EUR1_MOVEMENT_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="preferential_origin_evidence",
        usable_for=(DocumentEvidenceUse.ORIGIN, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.EUR_MED_MOVEMENT_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="preferential_origin_evidence",
        usable_for=(DocumentEvidenceUse.ORIGIN, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.ENTRY_SUMMARY_DECLARATION: DocumentEvidencePolicy(
        legal_function="customs_or_movement_context",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.IMPORT_LICENCE: DocumentEvidencePolicy(
        legal_function="import_licence_evidence",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.VETERINARY_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="regulatory_health_certificate_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.PHYTOSANITARY_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="regulatory_health_certificate_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.CITES_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="regulatory_permit_evidence",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.FUMIGATION_CERTIFICATE: DocumentEvidencePolicy(
        legal_function="packing_treatment_evidence",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.CERTIFICATE_OF_CONFORMITY: DocumentEvidencePolicy(
        legal_function="technical_quality_evidence",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.RULES_OR_GUIDANCE: DocumentEvidencePolicy(
        legal_function="review_only_guidance",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.INSTRUCTION_PAGE: DocumentEvidencePolicy(
        legal_function="review_only_guidance",
        usable_for=_REVIEW_ONLY_USES,
    ),
    DocumentType.OTHER: DocumentEvidencePolicy(
        legal_function="reviewer_other_goods_context",
        usable_for=(DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.REVIEW_ONLY),
    ),
    DocumentType.UNKNOWN: DocumentEvidencePolicy(
        legal_function="unknown",
        usable_for=_REVIEW_ONLY_USES,
    ),
}


def document_legal_function(document_type: DocumentType) -> str:
    """Return the legal function attached to a document family.

    Args:
        document_type: Detected or confirmed document type.

    Returns:
        Stable legal-function label, or an empty string when unspecified.
    """

    return _DOCUMENT_EVIDENCE_POLICIES.get(document_type, DocumentEvidencePolicy()).legal_function


def document_evidence_uses(
    document_type: DocumentType,
    role: DocumentRole = DocumentRole.UNKNOWN,
) -> list[DocumentEvidenceUse]:
    """Return legal document-level evidence uses.

    Args:
        document_type: Detected or confirmed document type.
        role: Reviewer/downstream role used as fallback for unlisted types.

    Returns:
        Ordered list of permitted downstream uses.
    """

    policy = _DOCUMENT_EVIDENCE_POLICIES.get(document_type)
    if policy is not None:
        return list(policy.usable_for)
    uses: list[DocumentEvidenceUse] = []
    if role in {
        DocumentRole.SUPPORTING_GOODS_DETAIL,
        DocumentRole.SUPPORTING_PACKING,
    }:
        uses.append(DocumentEvidenceUse.CLASSIFICATION)
    if role == DocumentRole.SUPPORTING_ORIGIN:
        uses.append(DocumentEvidenceUse.ORIGIN)
    if role in {
        DocumentRole.SUPPORTING_VALUATION,
        DocumentRole.SUPPORTING_TRANSPORT,
    }:
        uses.append(DocumentEvidenceUse.VALUATION)
    if role == DocumentRole.SUPPORTING_TRANSPORT:
        uses.append(DocumentEvidenceUse.TRANSPORT)
    return _dedupe_document_uses(uses) or [DocumentEvidenceUse.REVIEW_ONLY]


def document_field_evidence_uses(
    document_type: DocumentType,
    field_path: str,
    *,
    value: object | None = None,
    role: DocumentRole = DocumentRole.UNKNOWN,
) -> list[DocumentEvidenceUse]:
    """Return legal field-level evidence uses.

    Args:
        document_type: Detected or confirmed document type.
        field_path: Stable fact path, such as ``origin.proof_type``.
        value: Optional extracted value used for A.TR reference gating.
        role: Reviewer/downstream role used as fallback for unlisted types.

    Returns:
        Ordered list of permitted downstream uses for this field.
    """

    normalized_field = _normalized_field_path(field_path)
    if normalized_field.startswith("origin.") and _is_atr_reference_value(value):
        if document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
            return list(_MOVEMENT_REVIEW_USES)
        return [DocumentEvidenceUse.REVIEW_ONLY]

    policy = _DOCUMENT_EVIDENCE_POLICIES.get(document_type)
    if policy is not None:
        field_uses = policy.field_usable_for.get(normalized_field)
        if field_uses is not None:
            return list(field_uses)
        if document_type == DocumentType.BILL_OF_LADING and _is_hs_code_field(normalized_field):
            return [DocumentEvidenceUse.REVIEW_ONLY]
        if document_type == DocumentType.FREIGHT_INVOICE:
            return [DocumentEvidenceUse.REVIEW_ONLY]
        if document_type in _TECHNICAL_GOODS_DETAIL_TYPES and _is_technical_review_only_field(normalized_field):
            return [DocumentEvidenceUse.REVIEW_ONLY]
        if normalized_field.startswith("origin.") and DocumentEvidenceUse.ORIGIN not in policy.usable_for:
            return [DocumentEvidenceUse.REVIEW_ONLY]
        return list(policy.usable_for)
    return document_evidence_uses(document_type, role)


def document_source_reliability_for_field(
    document_type: DocumentType,
    field_path: str,
    *,
    value: object | None = None,
    role: DocumentRole = DocumentRole.UNKNOWN,
) -> EvidenceSourceReliability:
    """Return source reliability for one document field.

    Args:
        document_type: Detected or confirmed document type.
        field_path: Stable fact path.
        value: Optional extracted value used for A.TR reference gating.
        role: Reviewer/downstream role used as fallback for unlisted types.

    Returns:
        Reliability label used by downstream review workbenches.
    """

    uses = document_field_evidence_uses(document_type, field_path, value=value, role=role)
    if uses == [DocumentEvidenceUse.REVIEW_ONLY]:
        return "review_only"
    policy = _DOCUMENT_EVIDENCE_POLICIES.get(document_type)
    normalized_field = _normalized_field_path(field_path)
    if policy is not None and normalized_field in policy.source_reliability_for_field:
        return policy.source_reliability_for_field[normalized_field]
    if DocumentEvidenceUse.ORIGIN in uses and document_type == DocumentType.CERTIFICATE_OF_ORIGIN:
        return "high"
    if DocumentEvidenceUse.CLASSIFICATION in uses and document_type == DocumentType.COMMERCIAL_INVOICE:
        return "high"
    return "medium" if DocumentEvidenceUse.REVIEW_ONLY not in uses else "low"


def document_evidence_strength_for_field(
    document_type: DocumentType,
    field_path: str,
    *,
    value: object | None = None,
    role: DocumentRole = DocumentRole.UNKNOWN,
) -> EvidenceStrength:
    """Return evidence strength for one document field.

    Args:
        document_type: Detected or confirmed document type.
        field_path: Stable fact path.
        value: Optional extracted value used for A.TR reference gating.
        role: Reviewer/downstream role used as fallback for unlisted types.

    Returns:
        Evidence strength label used by downstream review workbenches.
    """

    reliability = document_source_reliability_for_field(
        document_type,
        field_path,
        value=value,
        role=role,
    )
    if reliability == "review_only":
        return "audit_only"
    policy = _DOCUMENT_EVIDENCE_POLICIES.get(document_type)
    normalized_field = _normalized_field_path(field_path)
    if policy is not None and normalized_field in policy.evidence_strength_for_field:
        return policy.evidence_strength_for_field[normalized_field]
    uses = document_field_evidence_uses(document_type, field_path, value=value, role=role)
    if DocumentEvidenceUse.CLASSIFICATION in uses and reliability == "high":
        return "decisive"
    return "corroborating"


_AUDIT_ONLY_DOCUMENT_TYPES = {
    DocumentType.CUSTOMS_DECLARATION,
    DocumentType.TEMPORARY_STORAGE_DECLARATION,
    DocumentType.TARIFF_NOTICE,
    DocumentType.PRIOR_CUSTOMS_CALCULATION,
    DocumentType.TRANSIT_DECLARATION,
    DocumentType.TRANSIT_ITEM_LIST,
    DocumentType.PAYMENT_ORDER,
}
_IGNORED_DOCUMENT_TYPES = {
    DocumentType.RULES_OR_GUIDANCE,
    DocumentType.INSTRUCTION_PAGE,
    DocumentType.UNKNOWN,
}
_AUTHORITATIVE_SUPPORT_FIELDS: dict[DocumentType, tuple[str, ...]] = {
    DocumentType.FREIGHT_INVOICE: (
        "valuation.freight_amount",
        "currency.freight_currency",
    ),
    DocumentType.SERVICE_INVOICE: (
        "valuation.service_charge",
        "valuation.service_amount",
        "valuation.service_net_amount",
        "valuation.service_tax_amount",
        "valuation.service_gross_amount",
        "valuation.service_scope",
        "valuation.route_leg",
        "currency.service_currency",
    ),
    DocumentType.INSURANCE_CERTIFICATE: (
        "insurance.",
        "valuation.insurance_amount",
        "currency.insurance_currency",
    ),
}


def document_fact_reliability(
    document_type: DocumentType,
    field_path: str,
    *,
    value: object | None = None,
    role: DocumentRole = DocumentRole.UNKNOWN,
    allowed_uses: list[DocumentEvidenceUse] | None = None,
) -> SupportingFactReliability:
    """Return the explicit promotion reliability for one document fact.

    Args:
        document_type: Document family that supplied the fact.
        field_path: Stable fact path.
        value: Optional value used by field-level legal-use policy.
        role: Document role within the current packet.
        allowed_uses: Effective uses after shipment-link gating, when known.

    Returns:
        One deterministic reliability level used by review and audit contracts.
    """

    normalized_field = _normalized_field_path(field_path)
    uses = (
        list(allowed_uses)
        if allowed_uses is not None
        else document_field_evidence_uses(
            document_type,
            normalized_field,
            value=value,
            role=role,
        )
    )

    if document_type in _IGNORED_DOCUMENT_TYPES:
        return SupportingFactReliability.IGNORE
    if document_type in _AUDIT_ONLY_DOCUMENT_TYPES:
        if (
            document_type
            in {
                DocumentType.TRANSIT_DECLARATION,
                DocumentType.TRANSIT_ITEM_LIST,
            }
            and DocumentEvidenceUse.TRANSPORT in uses
            and _is_transport_evidence_field(normalized_field)
        ):
            return SupportingFactReliability.CORROBORATING
        return SupportingFactReliability.AUDIT_ONLY
    authoritative_fields = _AUTHORITATIVE_SUPPORT_FIELDS.get(document_type, ())
    if uses != [DocumentEvidenceUse.REVIEW_ONLY] and any(
        normalized_field == configured or (configured.endswith(".") and normalized_field.startswith(configured))
        for configured in authoritative_fields
    ):
        return SupportingFactReliability.AUTHORITATIVE_FOR_FIELD
    policy = _DOCUMENT_EVIDENCE_POLICIES.get(document_type)
    if policy is not None and policy.source_reliability_for_field.get(normalized_field) == "review_only":
        return SupportingFactReliability.REVIEW_ONLY
    if uses == [DocumentEvidenceUse.REVIEW_ONLY] or not uses:
        return SupportingFactReliability.REVIEW_ONLY

    if document_type == DocumentType.COMMERCIAL_INVOICE:
        if role != DocumentRole.PRIMARY_GOODS_INVOICE:
            return SupportingFactReliability.REVIEW_ONLY
        if normalized_field.startswith("origin."):
            return SupportingFactReliability.CORROBORATING
        return SupportingFactReliability.AUTHORITATIVE_FOR_FIELD

    return SupportingFactReliability.CORROBORATING


def _normalized_field_path(field_path: str) -> str:
    return (field_path or "").strip().casefold()


def _is_hs_code_field(normalized_field: str) -> bool:
    return normalized_field in {"hs_code", "document_hs_code"} or normalized_field.endswith(
        (".hs_code", ".document_hs_code")
    )


def _is_atr_reference_value(value: object | None) -> bool:
    text = str(value or "").casefold()
    if not text:
        return False
    collapsed = "".join(char for char in text if char.isalnum())
    ascii_collapsed = collapsed.replace("\u015f", "s").replace("\u0131", "i")
    return "atr" in collapsed or "dolasimbelgesi" in ascii_collapsed


def _is_technical_review_only_field(normalized_field: str) -> bool:
    """Return whether a technical certificate field is outside goods details."""

    return normalized_field in _TECHNICAL_REVIEW_ONLY_FIELD_KEYS or normalized_field.startswith(
        _TECHNICAL_REVIEW_ONLY_FIELD_PREFIXES
    )


def _dedupe_document_uses(values: list[DocumentEvidenceUse]) -> list[DocumentEvidenceUse]:
    deduped: list[DocumentEvidenceUse] = []
    for value in values:
        if value not in deduped:
            deduped.append(value)
    return deduped


def _is_transport_evidence_field(normalized_field: str) -> bool:
    """Return whether a field belongs to shipment transport evidence."""

    return normalized_field.startswith("transport.") or normalized_field in {
        "reference.transport_reference",
        "reference.container_number",
        "valuation.freight_amount",
        "currency.freight_currency",
    }


def _is_atr_movement_reference_field(normalized_field: str) -> bool:
    """Return whether a field may identify A.TR movement evidence by value."""

    return normalized_field.startswith("movement.") or normalized_field in {
        "origin.proof_type",
        "origin.movement_certificate_number",
        "reference.atr_number",
        "reference.movement_certificate_number",
    }


def supporting_evidence_bucket_for_field(
    document_type: DocumentType,
    field_key: str,
    *,
    value: object | None = None,
    legal_function: str = "",
) -> SupportingEvidenceBucket:
    """Return the evidence-store bucket for a supporting document field.

    Args:
        document_type: Document family that supplied the evidence.
        field_key: Stable declaration/review field key.
        value: Optional extracted value for A.TR movement routing.
        legal_function: Optional document legal-function label.

    Returns:
        Supporting evidence bucket used by review and export contracts.
    """

    normalized = (field_key or "").strip().casefold()
    function = (legal_function or document_legal_function(document_type)).casefold()
    if document_type in {
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    } and _is_transport_evidence_field(normalized):
        return SupportingEvidenceBucket.TRANSPORT
    if document_type in {
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TARIFF_NOTICE,
        DocumentType.PRIOR_CUSTOMS_CALCULATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    }:
        return SupportingEvidenceBucket.CUSTOMS_OUTPUT_COMPARISON
    if document_type == DocumentType.SERVICE_INVOICE or "service_charge" in function:
        return SupportingEvidenceBucket.SERVICE_CHARGES
    if (
        document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE
        or "movement" in function
        or (_is_atr_movement_reference_field(normalized) and _is_atr_reference_value(value))
    ):
        return SupportingEvidenceBucket.MOVEMENT_FREE_CIRCULATION
    if normalized.startswith("document."):
        if document_type == DocumentType.PACKING_LIST:
            return SupportingEvidenceBucket.QUANTITY_WEIGHT
        if document_type in {
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.NOTICE_OF_ARRIVAL,
            DocumentType.DISPATCH_INSTRUCTION,
            DocumentType.BILL_OF_LADING,
            DocumentType.SEA_WAYBILL,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
            DocumentType.FREIGHT_INVOICE,
        }:
            return SupportingEvidenceBucket.TRANSPORT
        if document_type == DocumentType.INSURANCE_CERTIFICATE:
            return SupportingEvidenceBucket.INSURANCE
        if document_type in {
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.NON_MANIPULATION_STATEMENT,
            DocumentType.SUPPLIER_DECLARATION,
        }:
            return SupportingEvidenceBucket.ORIGIN
        if document_type in _TECHNICAL_GOODS_DETAIL_TYPES or document_type == DocumentType.BILL_OF_MATERIALS:
            return SupportingEvidenceBucket.ANALYSIS_CLASSIFICATION
    if (
        normalized.startswith("package.")
        or any(token in normalized for token in ("quantity", "weight", "package"))
        or (document_type == DocumentType.PACKING_LIST and normalized.startswith("goods."))
    ):
        return SupportingEvidenceBucket.QUANTITY_WEIGHT
    if _is_transport_evidence_field(normalized):
        return SupportingEvidenceBucket.TRANSPORT
    if normalized.startswith("insurance.") or normalized == "valuation.insurance_amount":
        return SupportingEvidenceBucket.INSURANCE
    if normalized.startswith("origin.") or normalized in {
        "country.origin_country",
        "country.dispatch_country",
        "goods.origin_country",
    }:
        return SupportingEvidenceBucket.ORIGIN
    if normalized.startswith("goods.") or document_type in {
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.HEALTH_CERTIFICATE,
        DocumentType.TECHNICAL_SHEET,
        DocumentType.BILL_OF_MATERIALS,
    }:
        return SupportingEvidenceBucket.ANALYSIS_CLASSIFICATION
    if document_type in {
        DocumentType.PAYMENT_ORDER,
        DocumentType.RULES_OR_GUIDANCE,
        DocumentType.INSTRUCTION_PAGE,
        DocumentType.OTHER,
        DocumentType.UNKNOWN,
    }:
        return SupportingEvidenceBucket.NOTIFICATION_AUDIT
    return SupportingEvidenceBucket.NOTIFICATION_AUDIT


class DocumentSegmentPageText(BaseModel):
    """Raw and normalized OCR text retained for one segment page.

    Args:
        page_number: One-based source page number.
        raw_text: Original OCR page text before segmentation normalization.
        normalized_text: Plain normalized page text used for triage and
            fallback line extraction.
    """

    page_number: int = Field(ge=1)
    raw_text: str = ""
    normalized_text: str = ""


class DocumentSegmentTableMetadata(BaseModel):
    """Bounded OCR table metadata retained through page segmentation.

    Args:
        page_number: One-based source page number.
        table_index: One-based table index within the page text.
        table_id: Provider or markup table identifier when available.
        source_format: Source markup family used to detect the table.
        row_count: Number of detected table rows.
        max_column_count: Maximum detected cell count in any row.
        cell_count: Total detected cells across rows.
        checksum_sha256: SHA-256 checksum of normalized table cell text.
    """

    page_number: int = Field(ge=1)
    table_index: int = Field(default=1, ge=1)
    table_id: str = ""
    source_format: Literal["html", "markdown"] = "html"
    row_count: int = Field(default=0, ge=0)
    max_column_count: int = Field(default=0, ge=0)
    cell_count: int = Field(default=0, ge=0)
    checksum_sha256: str = ""


class DocumentInput(BaseModel):
    """OCR text for one uploaded shipment document.

    Args:
        filename: Source file name.
        text: OCR or user-verified text.
        file_id: Upload/cache identifier when available.
        is_primary: Whether a reviewer explicitly marked the document as the
            primary goods invoice.
        tentative_primary: Upload-order or file-level primary hint. This is
            not authoritative without corroborating invoice evidence.
        primary_selection_intent: Whether the reviewer explicitly selected the
            parent upload before post-triage eligibility was known. Unlike a
            tentative hint, an ineligible explicit selection must be surfaced
            for review rather than silently replaced.
        source_type: Source label such as ocr_verified or ocr_cache.
        source_file_id: Parent uploaded file id when this input is a page
            segment from a bundled PDF.
        parent_filename: Parent uploaded filename when this input is a page
            segment from a bundled PDF.
        segment_id: Stable segment identifier for reviewer/audit references.
        page_range: One-based pages included in this document segment.
        confirmed_document_type: Reviewer-confirmed document type, when set.
        confirmed_role: Reviewer-confirmed role, when set.
        reviewer_confirmed: Whether reviewer controls supplied this segment.
        page_source_summary: OCR source summary for pages in this segment.
        quality_warnings: OCR quality warnings carried from page intake.
        quality_score: Conservative OCR quality score for the segment.
        triage_disagreement_scope: Structured deterministic-vs-LLM
            disagreement dimensions from cached triage, when available.
        triage_audits: Optional two-opinion audit trails from cached triage.
        source_page_texts: Raw and normalized OCR page text retained from
            page segmentation.
        table_metadata: Bounded table shape and checksum metadata retained from
            raw OCR table markup.
        segment_authority: Authoritative downstream-use state for a reviewed
            page segment.
        segment_hard_negative_reason: Deterministic reason the segment is
            barred from declaration-domain fact routing.
        source_content_sha256: Immutable source-upload content hash retained
            with primary-invoice resolution audit metadata.
        source_revision: Immutable OCR review-draft revision retained with
            primary-invoice resolution audit metadata.
        triage_confidence: Confidence of the page-triage classification that
            supplied this input, when page triage was available.
        triage_candidate_margin: Score difference between the leading and
            runner-up document-family candidates, when available.
        triage_needs_human_review: Whether page triage or OCR-quality routing
            requires a reviewer before the input can be selected automatically.
    """

    filename: str
    text: str
    file_id: int | None = None
    is_primary: bool = False
    tentative_primary: bool = False
    primary_selection_intent: bool = False
    source_type: str = "ocr"
    source_file_id: int | None = None
    parent_filename: str = ""
    segment_id: str = ""
    page_range: list[int] = Field(default_factory=list)
    confirmed_document_type: DocumentType | None = None
    confirmed_role: DocumentRole | None = None
    reviewer_confirmed: bool = False
    page_source_summary: str = ""
    quality_warnings: list[str] = Field(default_factory=list)
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    triage_disagreement_scope: list[str] = Field(default_factory=list)
    triage_audits: "list[TriageDecisionAudit]" = Field(default_factory=list)
    source_page_texts: list[DocumentSegmentPageText] = Field(default_factory=list)
    table_metadata: list[DocumentSegmentTableMetadata] = Field(default_factory=list)
    layout_artifacts: list[OcrLayoutArtifact] = Field(default_factory=list)
    segment_authority: SegmentEvidenceAuthority = SegmentEvidenceAuthority.NOT_SEGMENTED
    segment_hard_negative_reason: str = ""
    source_content_sha256: str = ""
    source_revision: int | None = Field(default=None, ge=0)
    triage_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    triage_candidate_margin: float | None = Field(default=None, ge=0.0)
    triage_needs_human_review: bool = False


class DocumentTriageDecision(BaseModel):
    """Typed page or document classification decision.

    Args:
        filename: Source file name.
        document_type: Detected customs document family.
        role: Recommended downstream document role.
        confidence: Classification confidence from 0.0 to 1.0.
        page_range: One-based source page numbers represented by the decision.
        evidence_snippets: Short OCR excerpts supporting the decision.
        missing_signals: Expected signals missing or ambiguous in the document.
        recommended_extraction_profile: Extraction workflow to route the document
            through after triage.
        needs_human_review: Whether the reviewer should confirm the type/role.
        rationale: Short audit-facing explanation without hidden chain-of-thought.
        source: Classifier source, such as deterministic or llm.
        text_truncated: Whether OCR text was truncated before an LLM prompt.
        input_chars_original: Original OCR character count for this decision.
        input_chars_sent_to_llm: Character count sent to the LLM, or 0 when no
            LLM call was made.
        triage_disagreement_scope: Structured deterministic-vs-LLM disagreement
            dimensions that affected review routing.
        triage_audit: Optional two-opinion audit trail preserving deterministic,
            LLM, and final decisions without storing full OCR text.
    """

    filename: str = ""
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    page_range: list[int] = Field(default_factory=list)
    evidence_snippets: list[str] = Field(default_factory=list)
    missing_signals: list[str] = Field(default_factory=list)
    recommended_extraction_profile: ExtractionProfile = ExtractionProfile.GENERIC
    needs_human_review: bool = True
    rationale: str = ""
    source: str = "deterministic"
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    legal_function: str = ""
    usable_for: list[DocumentEvidenceUse] = Field(default_factory=list)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used for triage")
    model_id: str = Field(default="", description="LLM model identifier used for triage")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the triage system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of triage decision")
    text_truncated: bool = False
    input_chars_original: int = Field(default=0, ge=0)
    input_chars_sent_to_llm: int = Field(default=0, ge=0)
    detected_languages: list[str] = Field(default_factory=list)
    language_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    applied_language_packs: list[str] = Field(default_factory=list)
    triage_disagreement_scope: list[str] = Field(default_factory=list)
    triage_audit: "TriageDecisionAudit | None" = None
    signal_explanation: "TriageSignalExplanation" = Field(default_factory=lambda: TriageSignalExplanation())
    candidates: list["DocumentTriageCandidate"] = Field(default_factory=list)
    applied_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    candidate_margin: float | None = Field(default=None, ge=0.0)
    abstained: bool = False


class DocumentTriageCandidate(BaseModel):
    """Ranked reviewable page-family candidate."""

    document_type: DocumentType
    role: DocumentRole
    score: float = Field(ge=0.0)
    confidence: float = Field(ge=0.0, le=1.0)
    source: str = "deterministic"
    evidence_snippets: list[str] = Field(default_factory=list)


class TriageSignalExplanation(BaseModel):
    """Deterministic document-family scoring explanation.

    Args:
        family_scores: Weighted score by document family.
        primary_signals: High-confidence header/title/table signals.
        secondary_signals: Lower-weight body signals.
        escalation_reason: Reason LLM fallback is allowed, when present.
    """

    family_scores: dict[str, float] = Field(default_factory=dict)
    primary_signals: list[str] = Field(default_factory=list)
    secondary_signals: list[str] = Field(default_factory=list)
    escalation_reason: str = ""


class TriageDecisionAudit(BaseModel):
    """Reviewable deterministic/LLM/final triage decision trail.

    Args:
        deterministic: Local deterministic classifier decision.
        llm: Optional LLM second-opinion decision when fallback ran.
        final: Final decision returned to existing triage consumers.
        disagreement_scope: Structured dimensions where the opinions diverged.
        final_decision_reason: Machine-readable reason the final decision was
            selected.
    """

    deterministic: DocumentTriageDecision
    llm: DocumentTriageDecision | None = None
    final: DocumentTriageDecision
    disagreement_scope: list[str] = Field(default_factory=list)
    final_decision_reason: str = ""


class DocumentTriageGroup(BaseModel):
    """Consecutive page group with the same triage classification.

    Args:
        filename: Source file name.
        document_type: Detected customs document family.
        role: Recommended downstream document role.
        confidence: Conservative aggregate confidence for the grouped pages.
        page_range: One-based source page numbers in the group.
        evidence_snippets: Deduplicated supporting excerpts from grouped pages.
        missing_signals: Deduplicated missing/ambiguous signals.
        recommended_extraction_profile: Extraction workflow for the page group.
        needs_human_review: Whether any grouped page needs confirmation.
        rationale: Short audit-facing summary.
        source: Combined source label for the grouped decisions.
        text_truncated: Whether any grouped page was truncated for an LLM prompt.
        input_chars_original: Aggregate original OCR character count.
        input_chars_sent_to_llm: Aggregate LLM prompt character count.
        triage_disagreement_scope: Structured disagreement dimensions carried
            from grouped page-level decisions.
        triage_audits: Page-level two-opinion audit trails included in the group.
        candidates: Ranked deterministic/LLM family alternatives for review.
        candidate_margin: Score gap between the top two alternatives.
        abstained: Whether automatic family acceptance was withheld.
    """

    filename: str = ""
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    page_range: list[int] = Field(default_factory=list)
    evidence_snippets: list[str] = Field(default_factory=list)
    missing_signals: list[str] = Field(default_factory=list)
    recommended_extraction_profile: ExtractionProfile = ExtractionProfile.GENERIC
    needs_human_review: bool = True
    rationale: str = ""
    source: str = "deterministic"
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    legal_function: str = ""
    usable_for: list[DocumentEvidenceUse] = Field(default_factory=list)
    decision_id: str = Field(default="", description="Stable audit decision identifier for this group")
    source_decision_ids: list[str] = Field(default_factory=list)
    model_provider: str = Field(default="", description="LLM provider used for grouped triage")
    model_id: str = Field(default="", description="LLM model identifier used for grouped triage")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the triage system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of grouped triage decision")
    text_truncated: bool = False
    input_chars_original: int = Field(default=0, ge=0)
    input_chars_sent_to_llm: int = Field(default=0, ge=0)
    detected_languages: list[str] = Field(default_factory=list)
    language_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    applied_language_packs: list[str] = Field(default_factory=list)
    triage_disagreement_scope: list[str] = Field(default_factory=list)
    triage_audits: list[TriageDecisionAudit] = Field(default_factory=list)
    signal_explanation: TriageSignalExplanation = Field(default_factory=TriageSignalExplanation)
    candidates: list[DocumentTriageCandidate] = Field(default_factory=list)
    candidate_margin: float | None = Field(default=None, ge=0.0)
    abstained: bool = False


class DocumentTriageResult(BaseModel):
    """Page-level and grouped classification result for one uploaded document.

    Args:
        filename: Source file name.
        page_decisions: One decision per OCR page.
        groups: Consecutive page groups with the same document type and role.
        needs_human_review: Whether any decision/group needs reviewer attention.
        warnings: Classifier warnings to surface in review context.
    """

    filename: str = ""
    page_decisions: list[DocumentTriageDecision] = Field(default_factory=list)
    groups: list[DocumentTriageGroup] = Field(default_factory=list)
    needs_human_review: bool = False
    warnings: list[str] = Field(default_factory=list)


class DocumentLink(BaseModel):
    """Relationship between two shipment documents.

    Args:
        source_filename: Source document.
        target_filename: Related document.
        relation: Relationship label.
        confidence: Link confidence.
        evidence: Source evidence supporting the link.
        applicability: Whether the source document may be used as evidence for
            the target document.
        scope: Whether the relationship applies to the whole shipment or a
            particular item.
        usable_for: Domain workflows allowed to consume the evidence.
        classification_code_validated: Whether a reviewer or deterministic
            validator has confirmed source HS/CN/TARIC codes from this link
            may feed classification candidates.
        shipment_linkage: Per-shipment linkage class used to gate decisive
            fact extraction.
        exclusion_reasons: Reviewer-facing reasons the document was not used.
    """

    source_filename: str
    target_filename: str
    relation: str
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    evidence: list[EvidenceProvenance] = Field(default_factory=list)
    applicability: DocumentLinkApplicability = DocumentLinkApplicability.LINKED
    scope: DocumentLinkScope = DocumentLinkScope.SHIPMENT
    usable_for: list[DocumentEvidenceUse] = Field(default_factory=list)
    classification_code_validated: bool = False
    shipment_linkage: DocumentShipmentLinkage = DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
    exclusion_reasons: list[str] = Field(default_factory=list)


class DocumentRecord(BaseModel):
    """Detected document with reviewer-visible role and evidence.

    Args:
        filename: Source file name.
        document_type: Detected document type.
        role: Recommended downstream document role.
        confidence: Detection confidence.
        title: Document title or heading.
        facts: Key facts detected in the document.
        warnings: Reviewer-facing document warnings.
        provenance: Evidence supporting the type/role decision.
        source_file_id: Parent uploaded file id when the record represents a
            segment from a bundled upload.
        parent_filename: Parent uploaded filename when the record represents a
            segment from a bundled upload.
        segment_id: Stable segment identifier for reviewer/audit references.
        page_range: One-based pages represented by the record.
        page_source_summary: OCR source summary for pages in this record.
        quality_warnings: OCR quality warnings carried from page intake.
        quality_score: Conservative OCR quality score for this record.
        reviewer_confirmed: Whether the reviewer confirmed this record's
            type/role after triage.
        triage_disagreement_scope: Structured deterministic-vs-LLM
            disagreement dimensions carried from triage or page segments.
        triage_audits: Optional two-opinion audit trails carried from triage or
            page segments.
        primary_invoice_selection_score: Deterministic evidence score used when
            this record competed for primary invoice selection.
        primary_invoice_selection_reasons: Short reason tags explaining the
            primary invoice score.
        primary_invoice_selection_decision: Stable audit label explaining why
            this record was selected, rejected, or excluded from candidacy.
        primary_invoice_selection_source: Source of the selection decision,
            such as explicit reviewer choice or deterministic evidence.
        primary_invoice_rejected_candidate_ids: Stable document or segment
            identifiers that did not win this selection decision.
        source_content_sha256: Immutable source-upload content hash associated
            with this selection record.
        source_revision: Immutable OCR review-draft revision associated with
            this selection record.
        triage_confidence: Page-triage confidence used by the automatic
            primary-invoice eligibility gate.
        triage_candidate_margin: Triage family-candidate margin used by the
            automatic primary-invoice eligibility gate.
        triage_needs_human_review: Whether triage required reviewer
            confirmation before automatic primary-invoice selection.
    """

    document_id: str = ""
    filename: str = ""
    document_type: DocumentType = DocumentType.UNKNOWN
    other_label: str = ""
    role: DocumentRole = DocumentRole.UNKNOWN
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    title: str = ""
    facts: list[EvidenceFact] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    provenance: list[EvidenceProvenance] = Field(default_factory=list)
    legal_function: str = ""
    usable_for: list[DocumentEvidenceUse] = Field(default_factory=list)
    detected_languages: list[str] = Field(default_factory=list)
    language_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    applied_language_packs: list[str] = Field(default_factory=list)
    matched_alias: str | None = None
    matched_alias_span: tuple[int, int] | None = None
    source_file_id: int | None = None
    parent_filename: str = ""
    segment_id: str = ""
    page_range: list[int] = Field(default_factory=list)
    page_source_summary: str = ""
    quality_warnings: list[str] = Field(default_factory=list)
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    reviewer_confirmed: bool = False
    triage_disagreement_scope: list[str] = Field(default_factory=list)
    triage_audits: list[TriageDecisionAudit] = Field(default_factory=list)
    primary_invoice_selection_score: float | None = Field(default=None, ge=0.0)
    primary_invoice_selection_reasons: list[str] = Field(default_factory=list)
    primary_invoice_selection_decision: str = ""
    primary_invoice_selection_source: str = ""
    primary_invoice_rejected_candidate_ids: list[str] = Field(default_factory=list)
    source_content_sha256: str = ""
    source_revision: int | None = Field(default=None, ge=0)
    triage_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    triage_candidate_margin: float | None = Field(default=None, ge=0.0)
    triage_needs_human_review: bool = False
    source_artifact_ids: list[str] = Field(default_factory=list)
    source_page_ids: list[str] = Field(default_factory=list)
    source_table_ids: list[str] = Field(default_factory=list)
    segment_authority: SegmentEvidenceAuthority = SegmentEvidenceAuthority.NOT_SEGMENTED
    segment_hard_negative_reason: str = ""


class DocumentPageSegment(BaseModel):
    """Reviewer-visible page segment detected inside one uploaded file.

    Args:
        segment_id: Stable segment identifier.
        source_file_id: Uploaded file id.
        parent_filename: Uploaded filename.
        filename: Segment filename used as source document in provenance.
        text: Combined OCR text for pages in the segment.
        page_range: One-based page numbers in the segment.
        document_type: Detected or reviewer-confirmed document type.
        role: Detected or reviewer-confirmed document role.
        confidence: Detection confidence.
        evidence_snippets: Short OCR excerpts supporting the segment decision.
        needs_human_review: Whether reviewer confirmation is needed.
        is_primary: Whether reviewer marked this segment as primary goods
            invoice.
        tentative_primary: Whether the parent upload was marked primary before
            page evidence selection.
        primary_selection_intent: Whether the reviewer explicitly selected the
            parent upload before post-triage eligibility was known.
        reviewer_confirmed: Whether reviewer controls explicitly changed this
            segment's type, role, page range, primary status, or inclusion.
        ignored: Whether reviewer excluded the segment from downstream use.
        page_source_summary: OCR source summary for pages in the segment.
        quality_warnings: OCR quality warnings carried from page intake.
        quality_score: Conservative OCR quality score for the segment.
        triage_disagreement_scope: Structured deterministic-vs-LLM
            disagreement dimensions included in this segment.
        triage_audits: Page-level two-opinion audit trails included in the
            segment.
        source_page_texts: Raw and normalized OCR page text included in this
            segment.
        table_metadata: Bounded table shape and checksum metadata retained from
            raw OCR table markup.
        evidence_authority: Authoritative downstream-use state for the segment.
        hard_negative_reason: Deterministic reason the segment cannot create
            declaration-domain facts.
        candidates: Ranked type/role alternatives retained for reviewer override.
        candidate_margin: Score gap between the top two alternatives.
        abstained: Whether automatic family acceptance was withheld.
    """

    segment_id: str
    source_file_id: int
    parent_filename: str
    filename: str
    text: str
    page_range: list[int] = Field(default_factory=list)
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    evidence_snippets: list[str] = Field(default_factory=list)
    needs_human_review: bool = True
    is_primary: bool = False
    tentative_primary: bool = False
    primary_selection_intent: bool = False
    reviewer_confirmed: bool = False
    ignored: bool = False
    page_source_summary: str = ""
    quality_warnings: list[str] = Field(default_factory=list)
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    triage_disagreement_scope: list[str] = Field(default_factory=list)
    triage_audits: list[TriageDecisionAudit] = Field(default_factory=list)
    source_page_texts: list[DocumentSegmentPageText] = Field(default_factory=list)
    table_metadata: list[DocumentSegmentTableMetadata] = Field(default_factory=list)
    layout_artifacts: list[OcrLayoutArtifact] = Field(default_factory=list)
    evidence_authority: SegmentEvidenceAuthority = SegmentEvidenceAuthority.UNKNOWN
    hard_negative_reason: str = ""
    candidates: list[DocumentTriageCandidate] = Field(default_factory=list)
    candidate_margin: float | None = Field(default=None, ge=0.0)
    abstained: bool = False


class DocumentFileRoleSummary(BaseModel):
    """Read-only file-role summary derived from authoritative segments."""

    summary_role: DocumentRole = DocumentRole.UNKNOWN
    segment_roles: dict[str, DocumentRole] = Field(default_factory=dict)
    declaration_segment_ids: list[str] = Field(default_factory=list)
    supporting_segment_ids: list[str] = Field(default_factory=list)
    review_only_segment_ids: list[str] = Field(default_factory=list)
    hard_negative_segment_ids: list[str] = Field(default_factory=list)
    unknown_segment_ids: list[str] = Field(default_factory=list)


class FieldVerificationVerdict(StrEnum):
    """Stable verifier outcome for one material extraction field."""

    CONFIRMED = "confirmed"
    DISPUTED = "disputed"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    NOT_CHECKED = "not_checked"


class FieldValueOrigin(StrEnum):
    """How a material value entered the reviewable declaration workflow."""

    PRINTED = "printed"
    CALCULATED = "calculated"
    INFERRED = "inferred"
    MISSING = "missing"
    REVIEWER = "reviewer"


class GoodsLineCandidate(BaseModel):
    """Potential classifiable goods line extracted from uploaded documents.

    Args:
        description: Goods description to send to classification after review.
        value: Commercial goods value when present.
        currency: Currency for value.
        quantity: Quantity when present.
        unit: Quantity unit.
        unit_price: Unit price shown on the source row, when present.
        origin_country: Origin or dispatch country if explicitly evidenced.
        source_document_type: Document type where the line was found.
        confidence: Extraction confidence.
        provenance: Source evidence.
        supporting_facts: Additional row-scoped customs facts that do not fit
            the base goods-candidate shape but should survive into declaration
            normalization.
        missing_information: Data required before declaration completion.
        requires_confirmation: Whether the user should confirm before use.
        strategy_name: Invoice line extraction strategy that produced the row.
        strategy_reason: Reviewer/debug reason for accepting the candidate.
    """

    candidate_id: str = ""
    description: str
    value: float | None = None
    exact_value: ExactCustomsNumber | None = None
    currency: str = ""
    quantity: float | None = None
    exact_quantity: ExactCustomsNumber | None = None
    unit: str | None = None
    unit_price: float | None = None
    exact_unit_price: ExactCustomsNumber | None = None
    unit_price_unit: str | None = Field(default=None, description="Explicit price denominator, e.g. tonne for USD/tonne; separate from quantity unit.")
    origin_country: str | None = None
    source_document_type: DocumentType = DocumentType.UNKNOWN
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    provenance: list[EvidenceProvenance] = Field(default_factory=list)
    observation_ids: list[str] = Field(default_factory=list)
    supporting_facts: list["DeclarationFact"] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    requires_confirmation: bool = False
    unit_price_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    line_value_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    verification_status: FieldVerificationVerdict = FieldVerificationVerdict.NOT_CHECKED
    strategy_name: str = "deterministic_goods_extractor"
    strategy_reason: str = ""

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_numbers(cls, value: object) -> object:
        """Populate exact contracts when loading legacy binary-float payloads."""

        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        currency = str(migrated.get("currency") or "").upper() or None
        for legacy_key, exact_key in (
            ("value", "exact_value"),
            ("quantity", "exact_quantity"),
            ("unit_price", "exact_unit_price"),
        ):
            legacy = migrated.get(legacy_key)
            if legacy is None or isinstance(legacy, bool) or migrated.get(exact_key) is not None:
                continue
            target_currency = currency if legacy_key != "quantity" else None
            try:
                if isinstance(legacy, float):
                    migrated[exact_key] = ExactCustomsNumber.from_legacy_float(
                        legacy,
                        currency=target_currency,
                        emit_warning=False,
                    )
                elif isinstance(legacy, (str, int, Decimal)):
                    canonical = format(Decimal(str(legacy)), "f")
                    migrated[exact_key] = ExactCustomsNumber.parse(
                        canonical,
                        locale="en",
                        currency=target_currency,
                    )
            except (ArithmeticError, ValueError):
                continue
        return migrated


class StructuredDocumentLineItem(BaseModel):
    """LLM-normalized line item extracted from OCR markdown.

    Args:
        description: Human-readable goods description.
        quantity: Quantity shown on the document, when present.
        unit: Quantity unit shown on the document, when present.
        unit_price: Unit price shown on the document, when present.
        line_value: Line goods value before document-level tax, when clear.
        currency: Currency for the line value.
        origin_country: Origin country explicitly shown for the row.
        document_hs_code: HS/CN/TARIC code printed on the source row.
        trade_name: Product trade or grade name printed on the row.
        material_family: Material family, such as polyethylene or steel.
        polymer_type: Polymer abbreviation or type, such as HDPE.
        product_form: Physical product form, such as granules, resin, or pipe.
        grade_or_application: Grade, model, standard, or intended application.
        package_form: Visible package form for the row.
        invoice_reference: Invoice number printed as the row/document linkage.
        weight_unit: Unit applying to row-level net and gross weights.
        article_dimensions_present: Whether finished-article dimensions are visible.
        finished_article_indicators: Visible cues for finished articles.
        primary_form_indicators: Visible cues for primary-form goods.
        source_excerpt: Short OCR excerpt supporting the row.
        confidence: Extraction confidence from 0.0 to 1.0.
    """

    description: str = ""
    quantity: float | None = None
    unit: str | None = None
    unit_price: float | None = None
    line_value: float | None = None
    currency: str | None = None
    origin_country: str | None = None
    document_hs_code: str | None = None
    trade_name: str | None = None
    material_family: str | None = None
    polymer_type: str | None = None
    product_form: str | None = None
    grade_or_application: str | None = None
    package_form: str | None = None
    package_count: Decimal | None = Field(default=None, ge=0)
    pallet_count: Decimal | None = Field(default=None, ge=0)
    bags_count: Decimal | None = Field(default=None, ge=0)
    net_weight: Decimal | None = Field(default=None, ge=0)
    gross_weight: Decimal | None = Field(default=None, ge=0)
    weight_unit: str | None = None
    invoice_reference: str | None = None
    article_dimensions_present: bool | None = None
    finished_article_indicators: list[str] = Field(default_factory=list)
    primary_form_indicators: list[str] = Field(default_factory=list)
    source_excerpt: str = ""
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)


class StructuredDocumentExtraction(BaseModel):
    """Canonical document fields extracted from OCR markdown by a constrained agent.

    Args:
        document_type: Customs document family using repository enum values.
        role: Recommended document role using repository enum values.
        invoice_number: Invoice or document number.
        invoice_date: Invoice date as printed or ISO-normalized.
        seller: Seller/exporter name and address if present.
        buyer: Buyer/importer/recipient name and address if present.
        currency: Transaction currency.
        incoterm: Incoterm code if present.
        origin_country: Origin country if explicitly stated.
        goods_value: Net goods/transaction value, including currency when known.
        invoice_total: Total payable or invoice total, including currency when known.
        freight_total: Freight/transport amount, including currency when known.
        line_items: Goods rows found in invoice-like tables.
        source_notes: Short reviewer-facing notes about ambiguity.
        confidence: Overall extraction confidence from 0.0 to 1.0.
    """

    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    invoice_number: str | None = None
    invoice_date: str | None = None
    seller: str | None = None
    buyer: str | None = None
    currency: str | None = None
    incoterm: str | None = None
    origin_country: str | None = None
    goods_value: str | None = None
    invoice_total: str | None = None
    freight_total: str | None = None
    line_items: list[StructuredDocumentLineItem] = Field(default_factory=list)
    source_notes: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)


class ReviewFieldType(StrEnum):
    """Primitive value types used by schema-aware OCR review fields."""

    TEXT = "text"
    DATE = "date"
    MONEY = "money"
    CURRENCY = "currency"
    COUNTRY = "country"
    INCOTERM = "incoterm"
    QUANTITY = "quantity"
    NUMBER = "number"
    RATE = "rate"
    PERCENTAGE = "percentage"
    IDENTIFIER = "identifier"
    PACKAGE_COUNT = "package_count"
    PACKAGE_TYPE = "package_type"


class ReviewUiSection(StrEnum):
    """UI section where a schema field should be reviewed."""

    SUMMARY = "summary"
    PARTIES = "parties"
    TOTALS = "totals"
    TRANSPORT = "transport"
    PACKING = "packing"
    ORIGIN = "origin"
    GOODS = "goods"


class ReviewTotalsMode(StrEnum):
    """Arithmetic validation behavior for a review schema."""

    NONE = "none"
    COMMERCIAL_INVOICE = "commercial_invoice"
    FREIGHT = "freight"


class ReviewFieldSpec(BaseModel):
    """One schema-aware field shown or extracted in OCR review.

    Args:
        key: Stable declaration field key, such as invoice.invoice_number.
        label: Human-readable fallback label.
        field_type: Primitive validation type.
        required: Whether missing values should stay visible in compact review.
        material: Whether the value can affect customs processing.
        ui_section: Review section where the field belongs.
        source_priority: Preferred document types for this field.
        agent_fill_allowed: Whether the schema agent may populate the field.
        form_field: Stable FastHTML form field name.
    """

    key: str
    label: str
    field_type: ReviewFieldType = ReviewFieldType.TEXT
    required: bool = False
    material: bool = False
    ui_section: ReviewUiSection = ReviewUiSection.SUMMARY
    source_priority: list[DocumentType] = Field(default_factory=list)
    agent_fill_allowed: bool = True
    form_field: str = ""


class ReviewLineItemColumnSpec(BaseModel):
    """One editable line-item column in schema-aware OCR review.

    Args:
        key: Stable column key.
        label: Human-readable fallback label.
        field_type: Primitive validation type.
        required: Whether the column is expected for every row.
        material: Whether the value can affect customs processing.
        form_suffix: Existing FastHTML goods-candidate form suffix.
        agent_fill_allowed: Whether the schema agent may populate the column.
    """

    key: str
    label: str
    field_type: ReviewFieldType = ReviewFieldType.TEXT
    required: bool = False
    material: bool = False
    form_suffix: str = ""
    agent_fill_allowed: bool = True


class ReviewTotalsPolicy(BaseModel):
    """Document-type arithmetic policy for OCR review.

    Args:
        mode: Totals validation mode.
        compare_field_keys: Candidate document total fields to compare to rows.
        allow_freight_total: Whether freight can explain invoice-total deltas.
        allow_tax_total: Whether tax can explain invoice-total deltas.
        require_balanced: Whether arithmetic mismatch should require review.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: ReviewTotalsMode = ReviewTotalsMode.NONE
    compare_field_keys: tuple[str, ...] = ()
    allow_freight_total: bool = False
    allow_tax_total: bool = False
    require_balanced: bool = False


class DocumentReviewSchema(BaseModel):
    """Schema-aware OCR review contract for one document type.

    Args:
        document_type: Document type this schema applies to.
        role: Default downstream document role.
        title: Human-readable schema title.
        fields: Summary/supporting fields expected for this document.
        line_item_columns: Editable line item columns for goods-bearing docs.
        totals_policy: Arithmetic reconciliation policy.
    """

    document_type: DocumentType
    role: DocumentRole = DocumentRole.UNKNOWN
    title: str = ""
    fields: list[ReviewFieldSpec] = Field(default_factory=list)
    line_item_columns: list[ReviewLineItemColumnSpec] = Field(default_factory=list)
    totals_policy: ReviewTotalsPolicy = Field(default_factory=ReviewTotalsPolicy)

    def field_by_key(self, key: str) -> ReviewFieldSpec | None:
        """Return a field spec by stable key.

        Args:
            key: Stable field key to find.

        Returns:
            Matching field spec, or None.
        """

        return next((field for field in self.fields if field.key == key), None)


class SchemaFieldValue(BaseModel):
    """One value produced by the schema-aware extraction agent.

    Args:
        key: Stable review field key.
        value: Extracted JSON-compatible value.
        source_excerpt: Short OCR text supporting this value.
        confidence: Extraction confidence.
    """

    key: str
    value: CustomsMetadataValue = None
    source_excerpt: str = ""
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    value_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    verification_status: FieldVerificationVerdict = FieldVerificationVerdict.NOT_CHECKED


class SchemaLineItem(BaseModel):
    """One line item produced by the schema-aware extraction agent.

    Args:
        description: Goods description.
        quantity: Quantity shown for the row.
        unit: Unit shown for the row.
        unit_price: Unit price shown for the row.
        line_value: Net line value.
        currency: ISO currency code.
        origin_country: Explicit row-level origin country.
        document_hs_code: HS/CN/TARIC code printed on the source row.
        trade_name: Product trade or grade name printed on the row.
        material_family: Material family, such as polyethylene or steel.
        polymer_type: Polymer abbreviation or type, such as HDPE.
        product_form: Physical product form, such as granules, resin, or pipe.
        grade_or_application: Grade, model, standard, or intended application.
        package_form: Visible package form for the row.
        invoice_reference: Invoice number printed as the row/document linkage.
        weight_unit: Unit applying to row-level net and gross weights.
        article_dimensions_present: Whether finished-article dimensions are visible.
        finished_article_indicators: Visible cues for finished articles.
        primary_form_indicators: Visible cues for primary-form goods.
        certificate_reference: Certificate number linked to an origin goods row.
        issuing_authority: Authority that issued the certificate.
        analyte: Substance or property tested on a technical certificate row.
        analysis_result: Result exactly as reported by the laboratory.
        analysis_unit: Unit printed for the reported result.
        test_method: Test or calculation method printed for the analyte.
        specification: Acceptance range or specification printed for the analyte.
        lot_batch_number: Product lot or batch linked to the result row.
        source_excerpt: Short OCR row supporting the item.
        confidence: Extraction confidence.
    """

    candidate_id: str = ""
    observation_ids: list[str] = Field(default_factory=list)
    not_found_keys: list[str] = Field(default_factory=list)
    unresolved_keys: list[str] = Field(default_factory=list)
    description: str = ""
    quantity: float | None = None
    exact_quantity: ExactCustomsNumber | None = None
    unit: str | None = None
    unit_price: float | None = None
    exact_unit_price: ExactCustomsNumber | None = None
    unit_price_unit: str | None = Field(default=None, description="Explicit price denominator, e.g. tonne for USD/tonne; separate from quantity unit.")
    line_value: float | None = None
    exact_line_value: ExactCustomsNumber | None = None
    currency: str | None = None
    origin_country: str | None = None
    document_hs_code: str | None = None
    trade_name: str | None = None
    material_family: str | None = None
    polymer_type: str | None = None
    product_form: str | None = None
    grade_or_application: str | None = None
    package_form: str | None = None
    package_count: Decimal | None = Field(default=None, ge=0)
    pallet_count: Decimal | None = Field(default=None, ge=0)
    bags_count: Decimal | None = Field(default=None, ge=0)
    net_weight: Decimal | None = Field(default=None, ge=0)
    gross_weight: Decimal | None = Field(default=None, ge=0)
    weight_unit: str | None = None
    article_dimensions_present: bool | None = None
    finished_article_indicators: list[str] = Field(default_factory=list)
    primary_form_indicators: list[str] = Field(default_factory=list)
    certificate_reference: str | None = None
    issuing_authority: str | None = None
    invoice_reference: str | None = None
    analyte: str | None = None
    analysis_result: str | None = None
    analysis_unit: str | None = None
    test_method: str | None = None
    specification: str | None = None
    lot_batch_number: str | None = None
    source_excerpt: str = ""
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    unit_price_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    line_value_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    verification_status: FieldVerificationVerdict = FieldVerificationVerdict.NOT_CHECKED
    requires_confirmation: bool = False
    source_line_index: int | None = Field(default=None, ge=1)

    @model_validator(mode="before")
    @classmethod
    def preserve_exact_numbers(cls, value: object) -> object:
        """Capture exact companions before coercing the legacy float view."""

        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        currency = str(migrated.get("currency") or "").strip().upper() or None
        for legacy_key, exact_key in (
            ("quantity", "exact_quantity"),
            ("unit_price", "exact_unit_price"),
            ("line_value", "exact_line_value"),
        ):
            raw = migrated.get(legacy_key)
            if raw is None or migrated.get(exact_key) is not None:
                continue
            try:
                target_currency = currency if legacy_key != "quantity" else None
                if isinstance(raw, float):
                    migrated[exact_key] = ExactCustomsNumber.from_legacy_float(
                        raw,
                        currency=target_currency,
                        emit_warning=False,
                    )
                else:
                    canonical = format(Decimal(str(raw)), "f")
                    migrated[exact_key] = ExactCustomsNumber.parse(
                        canonical,
                        locale="en",
                        currency=target_currency,
                    )
            except (ArithmeticError, ValueError):
                continue
        return migrated


class SchemaValidationIssue(BaseModel):
    """Validation issue emitted before merging agent values.

    Args:
        field_key: Stable field or line-item key.
        message: Reviewer-facing validation message.
        severity: Review severity.
        source_excerpt: Source excerpt related to the issue.
        line_index: One-based line index when issue belongs to a row.
    """

    field_key: str
    message: str
    severity: ReviewSeverity = "warning"
    source_excerpt: str = ""
    line_index: int | None = None
    rule_id: str = Field(default="", exclude=True)


class FieldVerificationResult(BaseModel):
    """Verifier result for one deterministic material field.

    Args:
        field_key: Stable declaration or review field key being checked.
        deterministic_value: Existing deterministic extraction value.
        verifier_value: Value proposed by the verifier when different or clearer.
        verdict: Stable verification outcome.
        evidence_excerpt: Short source excerpt supporting the verifier outcome.
        reason: Reviewer-facing explanation of the verifier decision.
        confidence: Verifier confidence from 0.0 to 1.0.
        needs_human_review: Whether the result should be routed to a reviewer.
        source_document: Source document name or logical identifier.
        page_range: One-based source pages consulted by the verifier.
        source_provenance: Structured source anchors behind the verdict.
    """

    candidate_id: str = ""
    field_key: str
    field_path: str = ""
    line_index: int | None = Field(default=None, ge=1)
    deterministic_value: CustomsMetadataValue = None
    verifier_value: CustomsMetadataValue = None
    verdict: FieldVerificationVerdict = FieldVerificationVerdict.NOT_CHECKED
    evidence_excerpt: str = ""
    reason: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_human_review: bool = False
    source_document: str = ""
    page_range: list[int] = Field(default_factory=list)
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)


class FieldVerificationBatch(BaseModel):
    """Collection of material-field verification results for one document.

    Args:
        document_id: Stable document identifier when available.
        filename: Source filename shown to reviewers.
        results: Verification outcomes for material fields in this document.
        review_issues: Review-required issues derived from verifier outcomes.
    """

    document_id: str = ""
    filename: str = ""
    results: list[FieldVerificationResult] = Field(default_factory=list)
    review_issues: list[SchemaValidationIssue] = Field(default_factory=list)


class ExtractionRunStatus(StrEnum):
    """Terminal and per-stage statuses for one extraction attempt."""

    NOT_CHECKED = "not_checked"
    COMPLETE = "complete"
    NEEDS_REVIEW = "needs_review"
    BLOCKED = "blocked"
    FAILED = "failed"


class InvoiceLineExtractionState(StrEnum):
    """Conservative completeness state for invoice-row extraction."""

    COMPLETE = "complete"
    PARTIAL_NEEDS_RECOVERY = "partial_needs_recovery"
    AMBIGUOUS_NEEDS_REVIEW = "ambiguous_needs_review"
    BLOCKED = "blocked"


DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION = "invoice-row-disposition.v1"
_DETERMINISTIC_PROVEN_ROW_EXCLUSION_CODES = frozenset(
    {
        "blank_row",
        "column_header",
        "duplicate_parser_representation",
        "non_goods_packaging_note",
        "repeated_table_header",
        "separator_row",
        "subtotal_row",
        "table_header",
        "table_separator",
        "total_row",
    }
)


class ExtractionRowInventoryItem(BaseModel):
    """One source row and its candidate/observation disposition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_row_id: str = Field(min_length=1)
    source_sequence: int = Field(ge=1)
    candidate_ids: tuple[str, ...] = ()
    conflicting_candidate_ids: tuple[str, ...] = ()
    source_observation_ids: tuple[str, ...] = Field(min_length=1)
    disposition: Literal[
        "accepted",
        "duplicate",
        "excluded",
        "unresolved",
    ]
    reason_codes: tuple[str, ...] = ()
    disposition_proof_origin: (
        Literal[
            "deterministic_source_semantics",
            "canonical_parser_representation",
        ]
        | None
    ) = None
    disposition_proof_version: str = ""

    @model_validator(mode="after")
    def _validate_inventory_identity(self) -> "ExtractionRowInventoryItem":
        if len(self.candidate_ids) != len(set(self.candidate_ids)):
            raise ValueError("row candidate_ids must be unique")
        if len(self.conflicting_candidate_ids) != len(set(self.conflicting_candidate_ids)):
            raise ValueError("row conflicting_candidate_ids must be unique")
        if set(self.candidate_ids) & set(self.conflicting_candidate_ids):
            raise ValueError("row owned and conflicting candidate IDs must be disjoint")
        if self.conflicting_candidate_ids and self.disposition != "unresolved":
            raise ValueError("candidate ownership conflicts require an unresolved disposition")
        if len(self.source_observation_ids) != len(set(self.source_observation_ids)):
            raise ValueError("row source_observation_ids must be unique")
        if self.disposition in {"accepted", "duplicate"} and not self.candidate_ids:
            raise ValueError("accepted or duplicate rows require a candidate_id")
        if any(not _EXTRACTION_TRACE_CODE_RE.fullmatch(code) for code in self.reason_codes):
            raise ValueError("row reason_codes must be stable machine codes")
        if bool(self.disposition_proof_origin) != bool(self.disposition_proof_version):
            raise ValueError("row disposition proof origin and version must be set together")
        if self.disposition_proof_origin == "deterministic_source_semantics":
            if self.disposition != "excluded":
                raise ValueError("deterministic disposition proof applies only to excluded rows")
        elif self.disposition_proof_origin == "canonical_parser_representation" and self.disposition != "duplicate":
            raise ValueError("parser-representation proof applies only to duplicate rows")
        if self.disposition_proof_origin is not None and (
            self.disposition_proof_version != DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
        ):
            raise ValueError("unsupported row disposition proof version")
        return self


class ExtractionCoverageIssue(BaseModel):
    """One deterministic failure or warning from extraction coverage checks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issue_id: str = Field(min_length=1)
    code: str = Field(min_length=1)
    severity: ReviewSeverity
    affected_candidate_ids: tuple[str, ...] = ()
    field_keys: tuple[str, ...] = ()
    source_row_ids: tuple[str, ...] = ()
    source_observation_ids: tuple[str, ...] = ()
    suggested_action: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_stable_references(self) -> "ExtractionCoverageIssue":
        collections = (
            self.affected_candidate_ids,
            self.field_keys,
            self.source_row_ids,
            self.source_observation_ids,
        )
        if any(len(values) != len(set(values)) for values in collections):
            raise ValueError("coverage issue references must be unique")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", self.code):
            raise ValueError("coverage issue code must be a stable machine code")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}", self.issue_id):
            raise ValueError("coverage issue_id must be a stable technical identifier")
        return self


class ExtractionCoverageFieldDecision(BaseModel):
    """Typed origin and review state for one evaluated material field."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str = ""
    field_key: str = Field(min_length=1)
    origin: FieldValueOrigin
    value_present: bool
    requires_confirmation: bool = False
    observation_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_origin_semantics(self) -> "ExtractionCoverageFieldDecision":
        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError("coverage field observation_ids must be unique")
        if self.origin is FieldValueOrigin.MISSING and self.value_present:
            raise ValueError("missing coverage fields cannot carry a value")
        if self.origin is not FieldValueOrigin.MISSING and not self.value_present:
            raise ValueError("non-missing coverage fields require a value")
        if (
            self.origin
            in {
                FieldValueOrigin.CALCULATED,
                FieldValueOrigin.INFERRED,
            }
            and not self.requires_confirmation
        ):
            raise ValueError("calculated or inferred fields require confirmation")
        return self


class ExtractionCoverageLegacyShadow(BaseModel):
    """Prior evaluator decision retained for versioned shadow comparison."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evaluator_version: str = "legacy"
    input_sha256: str = ""
    status: ExtractionRunStatus = ExtractionRunStatus.NOT_CHECKED
    line_state: InvoiceLineExtractionState = InvoiceLineExtractionState.BLOCKED
    coverage_invariants_passed: bool = False
    unresolved_gap_codes: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_shadow_decision(self) -> "ExtractionCoverageLegacyShadow":
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}",
            self.evaluator_version,
        ):
            raise ValueError("legacy evaluator_version must be a stable technical label")
        if self.input_sha256 and not re.fullmatch(r"[0-9a-f]{64}", self.input_sha256):
            raise ValueError("legacy coverage input_sha256 must be a SHA-256 digest")
        if len(self.unresolved_gap_codes) != len(set(self.unresolved_gap_codes)):
            raise ValueError("legacy unresolved_gap_codes must be unique")
        if any(not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", code) for code in self.unresolved_gap_codes):
            raise ValueError("legacy unresolved_gap_codes must be stable machine codes")
        if self.coverage_invariants_passed and (
            self.status is not ExtractionRunStatus.COMPLETE
            or self.line_state is not InvoiceLineExtractionState.COMPLETE
        ):
            raise ValueError("legacy passed invariants require complete coverage")
        return self


class ExtractionCoverageReport(BaseModel):
    """Versioned coverage decision serialized beside extracted values."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "extraction_coverage.v1"
    evaluator_version: str = ""
    input_sha256: str = ""
    issues: tuple[ExtractionCoverageIssue, ...] = ()
    field_decisions: tuple[ExtractionCoverageFieldDecision, ...] = ()
    legacy_shadow: ExtractionCoverageLegacyShadow | None = None
    status: ExtractionRunStatus = ExtractionRunStatus.NOT_CHECKED
    line_state: InvoiceLineExtractionState = InvoiceLineExtractionState.BLOCKED
    invoice_signal_count: int = Field(default=0, ge=0)
    source_table_count: int = Field(default=0, ge=0)
    source_row_signal_count: int = Field(default=0, ge=0)
    candidate_row_count: int = Field(default=0, ge=0)
    accepted_row_count: int = Field(default=0, ge=0)
    duplicate_candidate_count: int = Field(default=0, ge=0)
    header_required_missing: tuple[str, ...] = ()
    material_field_missing: tuple[str, ...] = ()
    unresolved_gap_codes: tuple[str, ...] = ()
    quantity_price_checks_passed: bool | None = None
    line_total_check_passed: bool | None = None
    currency_check_passed: bool | None = None
    source_anchor_check_passed: bool = False
    candidate_row_ids: tuple[str, ...] = ()
    accepted_candidate_ids: tuple[str, ...] = ()
    duplicate_candidate_ids: tuple[str, ...] = ()
    input_observation_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_coverage_contract(self) -> "ExtractionCoverageReport":
        semantic_lists = (
            self.header_required_missing,
            self.material_field_missing,
            self.unresolved_gap_codes,
            self.candidate_row_ids,
            self.accepted_candidate_ids,
            self.duplicate_candidate_ids,
            self.input_observation_ids,
        )
        if any(len(values) != len(set(values)) for values in semantic_lists):
            raise ValueError("coverage identity and gap lists must be unique")
        if bool(self.evaluator_version) != bool(self.input_sha256):
            raise ValueError("coverage evaluator_version and input_sha256 must be set together")
        if self.evaluator_version and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}",
            self.evaluator_version,
        ):
            raise ValueError("coverage evaluator_version must be a stable technical label")
        if self.input_sha256 and not re.fullmatch(r"[0-9a-f]{64}", self.input_sha256):
            raise ValueError("coverage input_sha256 must be a SHA-256 digest")
        issue_ids = [issue.issue_id for issue in self.issues]
        if len(issue_ids) != len(set(issue_ids)):
            raise ValueError("coverage issue_ids must be unique")
        decision_keys = [(decision.candidate_id, decision.field_key) for decision in self.field_decisions]
        if len(decision_keys) != len(set(decision_keys)):
            raise ValueError("coverage field decisions must be unique per candidate and field")
        known_candidates = set(self.candidate_row_ids)
        unknown_accepted = set(self.accepted_candidate_ids) - known_candidates
        unknown_duplicates = set(self.duplicate_candidate_ids) - known_candidates
        if unknown_accepted or unknown_duplicates:
            raise ValueError("coverage references an unknown candidate_id")
        if set(self.accepted_candidate_ids) & set(self.duplicate_candidate_ids):
            raise ValueError("accepted and duplicate candidate IDs must be disjoint")
        known_observations = set(self.input_observation_ids)
        for issue in self.issues:
            if set(issue.affected_candidate_ids) - known_candidates:
                raise ValueError("coverage issue references an unknown candidate_id")
            if set(issue.source_observation_ids) - known_observations:
                raise ValueError("coverage issue references an unknown observation_id")
        for decision in self.field_decisions:
            if decision.candidate_id and decision.candidate_id not in known_candidates:
                raise ValueError("coverage field decision references an unknown candidate_id")
            if set(decision.observation_ids) - known_observations:
                raise ValueError("coverage field decision references an unknown observation_id")
        unresolved_issue_codes = {
            issue.code for issue in self.issues if issue.severity in {"review_required", "blocked"}
        }
        if self.evaluator_version and unresolved_issue_codes - set(self.unresolved_gap_codes):
            raise ValueError("coverage failures must appear in unresolved_gap_codes")
        if self.candidate_row_count != len(self.candidate_row_ids):
            raise ValueError("candidate_row_count must match candidate_row_ids")
        if self.accepted_row_count != len(self.accepted_candidate_ids):
            raise ValueError("accepted_row_count must match accepted_candidate_ids")
        if self.duplicate_candidate_count != len(self.duplicate_candidate_ids):
            raise ValueError("duplicate_candidate_count must match duplicate_candidate_ids")
        if self.status == ExtractionRunStatus.COMPLETE:
            if self.line_state != InvoiceLineExtractionState.COMPLETE:
                raise ValueError("complete coverage requires complete line state")
            if (
                self.invoice_signal_count
                or self.source_table_count
                or self.source_row_signal_count
                or self.candidate_row_count
            ) and not self.accepted_candidate_ids:
                raise ValueError("signal-bearing complete coverage requires an accepted candidate")
            if self.header_required_missing or self.material_field_missing or self.unresolved_gap_codes:
                raise ValueError("complete coverage cannot retain unresolved gaps")
            if not self.source_anchor_check_passed:
                raise ValueError("complete coverage requires source anchors")
            if any(
                check is False
                for check in (
                    self.quantity_price_checks_passed,
                    self.line_total_check_passed,
                    self.currency_check_passed,
                )
            ):
                raise ValueError("complete coverage cannot retain failed checks")
            if any(issue.severity in {"review_required", "blocked"} for issue in self.issues):
                raise ValueError("complete coverage cannot retain unresolved issues")
            if any(decision.requires_confirmation for decision in self.field_decisions):
                raise ValueError("complete coverage cannot retain unconfirmed field decisions")
            if (set(self.accepted_candidate_ids) | set(self.duplicate_candidate_ids)) != known_candidates:
                raise ValueError("complete coverage must account for every candidate disposition")
        elif self.status == ExtractionRunStatus.NEEDS_REVIEW and self.line_state not in {
            InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY,
            InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW,
        }:
            raise ValueError("needs-review coverage requires a review line state")
        elif (
            self.status
            in {
                ExtractionRunStatus.BLOCKED,
                ExtractionRunStatus.FAILED,
            }
            and self.line_state != InvoiceLineExtractionState.BLOCKED
        ):
            raise ValueError("blocked or failed coverage requires blocked line state")
        elif self.status == ExtractionRunStatus.NOT_CHECKED and self.line_state != InvoiceLineExtractionState.BLOCKED:
            raise ValueError("not-checked coverage requires blocked line state")
        return self


def stamp_goods_candidate_source_identity(
    candidate: GoodsLineCandidate,
    *,
    document_id: str,
    segment_id: str | None,
    source_sequence: int,
    force_recompute: bool = False,
) -> ExtractionRowInventoryItem | None:
    """Stamp a goods candidate from stable source coordinates, never its value.

    Existing IDs are retained only when they are valid derivations of the
    current source row. Forced recomputation is used after authoritative source
    metadata changes and replaces both candidate and observation identities.
    """

    identity = _source_row_identity_from_provenance(
        candidate.provenance,
        document_id=document_id,
        segment_id=segment_id,
    )
    if identity is None:
        return None
    canonical_candidate_id = build_extraction_candidate_id(
        identity,
        candidate_kind="source_row",
    )
    valid_candidate_ids = {
        canonical_candidate_id,
        build_extraction_candidate_id(identity, candidate_kind="goods_line"),
        build_extraction_candidate_id(identity, candidate_kind="schema_line"),
    }
    candidate_id_is_valid = candidate.candidate_id in valid_candidate_ids
    expected_observation_id = build_extraction_observation_id(identity)
    existing_observation_ids = list(
        dict.fromkeys(
            [
                *candidate.observation_ids,
                *(
                    observation_id
                    for provenance in candidate.provenance
                    for observation_id in provenance.observation_ids
                ),
            ]
        )
    )
    preserve_existing = (
        not force_recompute and candidate_id_is_valid and expected_observation_id in existing_observation_ids
    )
    if preserve_existing:
        observation_ids = existing_observation_ids
    else:
        candidate.candidate_id = canonical_candidate_id
        observation_ids = _source_observation_ids(
            candidate.provenance,
            identity=identity,
            force_recompute=True,
        )
    if not candidate.candidate_id:
        candidate.candidate_id = canonical_candidate_id
    candidate.observation_ids = observation_ids
    return ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(identity),
        source_sequence=source_sequence,
        candidate_ids=[candidate.candidate_id],
        source_observation_ids=observation_ids,
        disposition="accepted",
        reason_codes=["source_row_candidate"],
    )


def stamp_schema_line_source_identity(
    item: SchemaLineItem,
    *,
    document_id: str,
    segment_id: str | None,
    source_sequence: int,
) -> ExtractionRowInventoryItem | None:
    """Stamp a schema line from stable source coordinates, never its value."""

    identity = _source_row_identity_from_provenance(
        item.source_provenance,
        document_id=document_id,
        segment_id=segment_id,
        fallback_line_number=item.source_line_index,
    )
    if identity is None:
        return None
    observation_ids = _source_observation_ids(
        item.source_provenance,
        identity=identity,
    )
    item.candidate_id = build_extraction_candidate_id(
        identity,
        candidate_kind="source_row",
    )
    item.observation_ids = observation_ids
    return ExtractionRowInventoryItem(
        source_row_id=build_extraction_source_row_id(identity),
        source_sequence=source_sequence,
        candidate_ids=[item.candidate_id],
        source_observation_ids=observation_ids,
        disposition="accepted",
        reason_codes=["source_row_candidate"],
    )


def _source_row_identity_from_provenance(
    provenance_items: list[EvidenceProvenance],
    *,
    document_id: str,
    segment_id: str | None,
    fallback_line_number: int | None = None,
) -> ExtractionSourceRowIdentity | None:
    """Return the first provenance item carrying a stable row position."""

    for provenance in provenance_items or [EvidenceProvenance()]:
        row_number = provenance.row_number
        line_number = provenance.line_number or fallback_line_number
        if row_number is None and line_number is None and not provenance.cell_ids:
            continue
        applied_document_id = provenance.source_document_id or document_id
        if not applied_document_id:
            continue
        page_number = provenance.page_number if provenance.page_number and provenance.page_number > 0 else None
        return ExtractionSourceRowIdentity(
            document_id=applied_document_id,
            segment_id=provenance.source_segment_id or segment_id,
            page_id=(provenance.page_id or (f"page-{page_number}" if page_number is not None else None)),
            page_number=page_number,
            table_id=provenance.table_id,
            row_number=row_number if row_number and row_number > 0 else None,
            line_number=line_number if line_number and line_number > 0 else None,
            cell_ids=tuple(sorted(set(provenance.cell_ids))),
        )
    return None


def _source_observation_ids(
    provenance_items: list[EvidenceProvenance],
    *,
    identity: ExtractionSourceRowIdentity,
    force_recompute: bool = False,
) -> list[str]:
    """Return cited observation IDs or one deterministic row observation ID."""

    if force_recompute:
        for provenance in provenance_items:
            provenance.observation_ids = []
    existing = list(
        dict.fromkeys(
            observation_id
            for provenance in provenance_items
            for observation_id in provenance.observation_ids
            if observation_id
        )
    )
    if existing and not force_recompute:
        return existing
    generated = build_extraction_observation_id(identity)
    if provenance_items:
        provenance_items[0].observation_ids = [generated]
    return [generated]


class ExtractionStage(StrEnum):
    """Ordered stages entered by schema-aware document extraction."""

    ELIGIBILITY = "eligibility"
    EVIDENCE_PACK = "evidence_pack"
    CLASSIFICATION = "classification"
    CLASSIFICATION_RESTART = "classification_restart"
    FIELD_EDIT = "field_edit"
    GENERATION = "generation"
    PARSE = "parse"
    VALIDATION = "validation"
    FUSION = "fusion"
    REPAIR = "repair"
    PROMOTION = "promotion"


_EXTRACTION_CANDIDATE_COUNT_KEYS = frozenset(
    {
        "accepted_fields",
        "accepted_repair_operations",
        "accepted_rows",
        "deterministic_fields",
        "deterministic_rows",
        "evidence_chunks",
        "evidence_regions",
        "generated_fields",
        "generated_chunks",
        "generated_rows",
        "grid_table_rows",
        "html_ocr_table",
        "label_value_split_form",
        "layout_schema_line_items",
        "parsed_fields",
        "parsed_chunks",
        "parsed_rows",
        "provider_failures",
        "plain_row",
        "rejected_fields",
        "rejected_repair_operations",
        "rejected_rows",
        "reviewer_rescue_candidates",
        "repair_attempts",
        "repair_input_tokens",
        "repair_output_tokens",
        "schema_line_item",
        "validation_issues",
        "inventoried_rows",
        "fallback_single_line_invoice",
    }
)
_EXTRACTION_TRACE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,95}$")
_EXTRACTION_ERROR_CLASS_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,127}$")
_EXTRACTION_TECH_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}$")
_EXTRACTION_TRACE_CODES = frozenset(
    {
        "agent_not_invoked_authoritative_path",
        "all_candidates_rejected",
        "candidate_fusion_completed",
        "candidate_fusion_failed",
        "candidate_provider_failed",
        "candidate_provider_partial",
        "candidate_chunks_generated",
        "candidate_chunks_aggregated",
        "candidate_aggregation_review_required",
        "candidate_coverage_requires_review",
        "classification_confirmed",
        "classification_other",
        "classification_restart",
        "classification_unknown",
        "coverage_failed",
        "eligible_sparse_deterministic",
        "editor_parse_failed",
        "evidence_pack_built",
        "evidence_pack_failed",
        "evidence_chunk_unchecked",
        "evidence_chunk_conflict",
        "extraction_disabled",
        "field_edit_completed",
        "field_edit_rejected",
        "input_empty",
        "input_truncated",
        "layout_geometry_partially_unavailable",
        "layout_geometry_unavailable",
        "non_material_content_excluded",
        "no_candidates_promoted",
        "not_eligible_complete_deterministic",
        "parse_completed",
        "parse_failed",
        "partial_candidate_promotion",
        "promoted",
        "provider_completed",
        "provider_failed",
        "plain_text_fallback_used",
        "repair_exhausted",
        "repair_candidate_projected",
        "repair_no_improvement",
        "repair_not_eligible",
        "repair_operation_rejected",
        "repair_parse_failed",
        "repair_provider_failed",
        "repair_repeated_failure",
        "repair_repeated_signature",
        "repair_scope_too_large",
        "repair_succeeded",
        "repair_unresolved",
        "restart_required",
        "schema_has_no_line_columns",
        "source_image_recovery_attempted",
        "target_document_unresolved",
        "type_locked",
        "validated",
        "validation_failed",
    }
)


class ExtractionStageEvent(BaseModel):
    """PII-safe outcome for one entered extraction stage.

    The contract intentionally permits only controlled labels, counts, timing,
    and an exception class. It has no field capable of storing OCR, prompt,
    response, filename, value, or evidence text.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    sequence: int = Field(ge=1)
    stage: ExtractionStage
    status: ExtractionRunStatus
    reason_codes: list[str] = Field(default_factory=list)
    started_at: datetime
    completed_at: datetime
    duration_ms: int = Field(ge=0)
    candidate_counts: dict[str, int] = Field(default_factory=dict)
    error_class: str | None = None
    response_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    response_byte_count: int | None = Field(default=None, ge=0)
    validation_error_paths: tuple[str, ...] = Field(default=(), max_length=32)

    @field_validator("reason_codes")
    @classmethod
    def _validate_reason_codes(cls, value: list[str]) -> list[str]:
        if any(not _EXTRACTION_TRACE_CODE_RE.fullmatch(code) or code not in _EXTRACTION_TRACE_CODES for code in value):
            raise ValueError("reason_codes must contain stable machine codes")
        if len(value) != len(set(value)):
            raise ValueError("reason_codes must not contain duplicates")
        return value

    @field_validator("error_class")
    @classmethod
    def _validate_error_class(cls, value: str | None) -> str | None:
        if value is not None and not _EXTRACTION_ERROR_CLASS_RE.fullmatch(value):
            raise ValueError("error_class must be a controlled class label")
        return value

    @field_validator("candidate_counts")
    @classmethod
    def _validate_candidate_counts(cls, value: dict[str, int]) -> dict[str, int]:
        unknown = set(value) - _EXTRACTION_CANDIDATE_COUNT_KEYS
        if unknown:
            raise ValueError("candidate_counts contains unsupported keys: " + ", ".join(sorted(unknown)))
        if any(isinstance(count, bool) or count < 0 for count in value.values()):
            raise ValueError("candidate_counts values must be non-negative integers")
        return value

    @field_validator("validation_error_paths")
    @classmethod
    def _validate_error_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        safe_path = re.compile(r"^[A-Za-z0-9_$.*\[\].-]{1,160}$")
        if any(not safe_path.fullmatch(path) for path in value):
            raise ValueError("validation_error_paths must contain technical paths only")
        if len(value) != len(set(value)):
            raise ValueError("validation_error_paths must not contain duplicates")
        return value

    @model_validator(mode="after")
    def _validate_timing(self) -> "ExtractionStageEvent":
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        return self


class ExtractionRunTrace(BaseModel):
    """Persisted PII-safe audit trace for one document extraction attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    prior_run_id: str | None = None
    packet_snapshot_id: str | None = None
    document_id: str
    segment_id: str | None = None
    schema_document_type: DocumentType
    schema_role: DocumentRole
    provider: str | None = None
    model_id: str | None = None
    prompt_version: str
    extractor_version: str
    extraction_profile_version: str = "legacy.v1"
    input_artifact_ids: list[str] = Field(default_factory=list)
    input_character_count: int = Field(default=0, ge=0)
    input_page_count: int = Field(default=0, ge=0)
    truncated: bool = False
    terminal_status: ExtractionRunStatus
    first_failing_stage: ExtractionStage | None = None
    events: list[ExtractionStageEvent] = Field(default_factory=list)
    issue_codes: list[str] = Field(default_factory=list)
    unchecked_evidence_chunk_indexes: list[int] = Field(default_factory=list)
    unresolved_evidence_field_conflicts: dict[str, list[int]] = Field(default_factory=dict)
    total_latency_ms: int | None = Field(default=None, ge=0)
    # Historical whole-payload traces may contain two or three attempts. New
    # runtime policy is enforced by the extraction agent and emits at most one.
    repair_attempt_count: int = Field(default=0, ge=0, le=3)
    failure_error_class: str | None = None

    @field_validator("run_id", "prior_run_id", mode="before")
    @classmethod
    def _normalize_run_ids(cls, value: object) -> object:
        return _opaque_extraction_id(value, namespace="extract", digest_length=32)

    @field_validator("packet_snapshot_id", mode="before")
    @classmethod
    def _normalize_snapshot_id(cls, value: object) -> object:
        return _opaque_extraction_id(value, namespace="snapshot", digest_length=24)

    @field_validator("document_id", mode="before")
    @classmethod
    def _normalize_document_id(cls, value: object) -> object:
        return _opaque_extraction_id(value, namespace="doc", digest_length=24)

    @field_validator("segment_id", mode="before")
    @classmethod
    def _normalize_segment_id(cls, value: object) -> object:
        return _opaque_extraction_id(value, namespace="segment", digest_length=24)

    @field_validator("input_artifact_ids", mode="before")
    @classmethod
    def _normalize_artifact_ids(cls, value: object) -> object:
        if not isinstance(value, list | tuple | set | frozenset):
            return value
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else value
        return [
            _opaque_extraction_id(
                item,
                namespace="artifact",
                digest_length=24,
            )
            for item in items
        ]

    @field_validator(
        "provider",
        "model_id",
        "prompt_version",
        "extractor_version",
        "extraction_profile_version",
    )
    @classmethod
    def _validate_technical_labels(cls, value: str | None) -> str | None:
        if value is not None and not _EXTRACTION_TECH_LABEL_RE.fullmatch(value):
            raise ValueError("trace identity labels must be controlled technical tokens")
        return value

    @field_validator("issue_codes")
    @classmethod
    def _validate_issue_codes(cls, value: list[str]) -> list[str]:
        if any(not _EXTRACTION_TRACE_CODE_RE.fullmatch(code) or code not in _EXTRACTION_TRACE_CODES for code in value):
            raise ValueError("issue_codes must contain stable machine codes")
        if len(value) != len(set(value)):
            raise ValueError("issue_codes must not contain duplicates")
        return value

    @field_validator("unchecked_evidence_chunk_indexes")
    @classmethod
    def _validate_unchecked_evidence_chunk_indexes(cls, value: list[int]) -> list[int]:
        if any(isinstance(index, bool) or index < 1 for index in value):
            raise ValueError("unchecked evidence chunk indexes must be positive integers")
        if len(value) != len(set(value)):
            raise ValueError("unchecked evidence chunk indexes must be unique")
        return sorted(value)

    @field_validator("unresolved_evidence_field_conflicts")
    @classmethod
    def _validate_unresolved_evidence_field_conflicts(cls, value: dict[str, list[int]]) -> dict[str, list[int]]:
        normalized: dict[str, list[int]] = {}
        for key, indexes in sorted(value.items()):
            if not key or any(isinstance(index, bool) or index < 1 for index in indexes):
                raise ValueError("unresolved evidence conflicts require field keys and positive chunk indexes")
            if len(indexes) < 2 or len(indexes) != len(set(indexes)):
                raise ValueError("unresolved evidence conflicts require unique indexes from multiple chunks")
            normalized[key] = sorted(indexes)
        return normalized

    @field_validator("failure_error_class")
    @classmethod
    def _validate_failure_error_class(cls, value: str | None) -> str | None:
        if value is not None and not _EXTRACTION_ERROR_CLASS_RE.fullmatch(value):
            raise ValueError("failure_error_class must be a controlled class label")
        return value

    @model_validator(mode="after")
    def _validate_event_order(self) -> "ExtractionRunTrace":
        sequences = [event.sequence for event in self.events]
        if sequences != list(range(1, len(sequences) + 1)):
            raise ValueError("events must have consecutive sequence numbers starting at one")
        expected_first_failure = next(
            (event.stage for event in self.events if event.status != ExtractionRunStatus.COMPLETE),
            None,
        )
        if self.events and self.first_failing_stage != expected_first_failure:
            raise ValueError("first_failing_stage must match the first non-complete event")
        return self


def _opaque_extraction_id(
    value: object,
    *,
    namespace: str,
    digest_length: int,
) -> object:
    """Normalize caller-supplied trace identity into an opaque stable token."""

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    expected = re.fullmatch(
        rf"{re.escape(namespace)}-[0-9a-f]{{{digest_length}}}",
        text,
    )
    if expected is not None:
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:digest_length]
    return f"{namespace}-{digest}"


class SchemaExtractionResult(BaseModel):
    """Schema-aware JSON payload returned by the constrained OCR agent.

    Args:
        document_type: Document type used for schema extraction.
        role: Recommended role used for schema extraction.
        fields: Selected field values.
        line_items: Selected line items.
        totals: Selected total values, kept separate in the prompt for clarity.
        alternatives: Non-selected candidates retained for review.
        source_notes: Short reviewer-facing ambiguity notes.
        validation_issues: Issues found while validating the extraction.
        confidence: Overall extraction confidence.
    """

    schema_version: Literal[
        "schema_extraction_result.v1",
        "schema_extraction_result.v2",
    ] = "schema_extraction_result.v1"
    run_id: str | None = None
    document_id: str = ""
    segment_id: str | None = None
    input_artifact_ids: list[str] = Field(default_factory=list)
    input_observation_ids: list[str] = Field(default_factory=list)
    extractor_profile_version: str = ""
    status: ExtractionRunStatus = ExtractionRunStatus.NOT_CHECKED
    coverage: ExtractionCoverageReport = Field(default_factory=ExtractionCoverageReport)
    requested_keys: list[str] = Field(default_factory=list)
    not_found_keys: list[str] = Field(default_factory=list)
    unresolved_keys: list[str] = Field(default_factory=list)
    row_inventory: list[ExtractionRowInventoryItem] = Field(default_factory=list)
    migration_issue_codes: list[str] = Field(default_factory=list)
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    fields: list[SchemaFieldValue] = Field(default_factory=list)
    line_items: list[SchemaLineItem] = Field(default_factory=list)
    totals: list[SchemaFieldValue] = Field(default_factory=list)
    alternatives: list[SchemaFieldValue] = Field(default_factory=list)
    source_notes: list[str] = Field(default_factory=list)
    validation_issues: list[SchemaValidationIssue] = Field(default_factory=list)
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    decision_id: str = Field(default="", description="Stable audit decision identifier")
    model_provider: str = Field(default="", description="LLM provider used for schema extraction")
    model_id: str = Field(default="", description="LLM model identifier used for schema extraction")
    prompt_sha: str = Field(default="", description="SHA-256[:12] of the extraction system prompt")
    taric_version: str = Field(default="", description="TARIC dataset version date")
    decided_at: datetime = Field(default_factory=datetime.now, description="Timestamp of extraction decision")

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_coverage(cls, value: object) -> object:
        """Keep legacy values but prevent uncomputed coverage from claiming success."""

        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        version = migrated.get("schema_version")
        if version == "schema_extraction_result.v2":
            if "coverage" not in migrated or "status" not in migrated:
                raise ValueError("current schema extraction requires status and coverage")
            if "legacy_schema_coverage_not_recomputed" in set(migrated.get("migration_issue_codes") or []):
                raise ValueError("legacy schema migration marker is reserved")
            return migrated
        if version not in {None, "schema_extraction_result.v1"}:
            raise ValueError("unsupported schema extraction schema_version")
        migrated["schema_version"] = "schema_extraction_result.v1"
        migrated["status"] = ExtractionRunStatus.NOT_CHECKED
        migrated["coverage"] = ExtractionCoverageReport().model_dump(mode="json")
        issues = list(migrated.get("migration_issue_codes") or [])
        if "legacy_schema_coverage_not_recomputed" not in issues:
            issues.append("legacy_schema_coverage_not_recomputed")
        migrated["migration_issue_codes"] = issues
        migrated["input_observation_ids"] = []
        migrated["requested_keys"] = []
        migrated["not_found_keys"] = []
        migrated["unresolved_keys"] = []
        migrated["row_inventory"] = []
        legacy_rows = migrated.get("line_items")
        if isinstance(legacy_rows, list):
            migrated["line_items"] = [
                {
                    **(row.model_dump(mode="python") if isinstance(row, SchemaLineItem) else row),
                    "candidate_id": "",
                    "observation_ids": [],
                    "not_found_keys": [],
                    "unresolved_keys": [],
                }
                for row in legacy_rows
                if isinstance(row, (dict, SchemaLineItem))
            ]
        return migrated

    @model_validator(mode="after")
    def _validate_current_coverage(self) -> "SchemaExtractionResult":
        """Validate exhaustive keys and candidate/observation references."""

        _require_unique_contract_values(
            requested_keys=self.requested_keys,
            not_found_keys=self.not_found_keys,
            unresolved_keys=self.unresolved_keys,
            input_artifact_ids=self.input_artifact_ids,
            input_observation_ids=self.input_observation_ids,
            migration_issue_codes=self.migration_issue_codes,
        )
        if self.status != self.coverage.status:
            raise ValueError("schema extraction status must match coverage status")
        if self.schema_version == "schema_extraction_result.v1":
            if "legacy_schema_coverage_not_recomputed" not in self.migration_issue_codes:
                raise ValueError("legacy schema extraction requires migration issue")
            if self.status != ExtractionRunStatus.NOT_CHECKED:
                raise ValueError("legacy schema extraction must remain not_checked")
            return self
        if self.migration_issue_codes and any(
            not _EXTRACTION_TRACE_CODE_RE.fullmatch(code) for code in self.migration_issue_codes
        ):
            raise ValueError("migration_issue_codes must be stable machine codes")

        candidate_ids = [item.candidate_id for item in self.line_items]
        if (
            not candidate_ids or any(not candidate_id for candidate_id in candidate_ids)
        ) and self.coverage.candidate_row_count:
            raise ValueError("current row candidates require stable candidate_ids")
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("schema line candidate_ids must be unique")
        if set(candidate_ids) != set(self.coverage.candidate_row_ids):
            raise ValueError("coverage candidate inventory must match schema line items")
        known_observations = set(self.coverage.input_observation_ids)
        if set(self.input_observation_ids) != known_observations:
            raise ValueError("result and coverage observation inventories must match")
        for item in self.line_items:
            if not item.observation_ids:
                raise ValueError("current schema rows require source observation_ids")
            if set(item.observation_ids) - known_observations:
                raise ValueError("schema row references an unknown observation_id")
            _require_unique_contract_values(
                row_not_found_keys=item.not_found_keys,
                row_unresolved_keys=item.unresolved_keys,
            )
            if set(item.not_found_keys) & set(item.unresolved_keys):
                raise ValueError("schema row dispositions cannot overlap")
        _validate_row_inventory(
            self.row_inventory,
            candidate_ids=set(candidate_ids),
            observation_ids=known_observations,
        )
        _validate_inventory_coverage_dispositions(self.row_inventory, self.coverage)
        if self.status is ExtractionRunStatus.COMPLETE:
            if any(
                item.disposition == "excluded" and not _inventory_exclusion_has_deterministic_proof(item)
                for item in self.row_inventory
            ):
                raise ValueError("complete invoice extraction requires proven excluded rows")
            if any(
                item.disposition == "duplicate"
                and not (
                    item.disposition_proof_origin == "canonical_parser_representation"
                    and item.disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
                )
                for item in self.row_inventory
            ):
                raise ValueError("complete invoice extraction requires proven duplicate rows")
        _validate_canonical_row_source_identities(
            rows=[
                (
                    item.candidate_id,
                    item.observation_ids,
                    item.source_provenance,
                    item.source_line_index,
                )
                for item in self.line_items
            ],
            inventory=self.row_inventory,
            document_id=self.document_id,
            segment_id=self.segment_id,
        )
        selected_key_items = [
            item.key for item in [*self.fields, *self.totals] if _extraction_value_present(item.value)
        ]
        if len(selected_key_items) != len(set(selected_key_items)):
            raise ValueError("selected schema field keys must be unique")
        alternative_key_items = [item.key for item in self.alternatives if _extraction_value_present(item.value)]
        selected_keys = _selected_schema_result_keys(self)
        alternative_keys = set(alternative_key_items)
        if selected_keys & alternative_keys:
            raise ValueError("selected and alternative schema keys must be disjoint")
        not_found = set(self.not_found_keys)
        unresolved = set(self.unresolved_keys)
        requested = set(self.requested_keys)
        if (not_found | unresolved) - requested:
            raise ValueError("not-found and unresolved keys must be requested")
        if not_found & (selected_keys | alternative_keys | unresolved):
            raise ValueError("not-found keys cannot overlap another disposition")
        if unresolved & (selected_keys | alternative_keys):
            raise ValueError("unresolved keys cannot overlap selected or alternative keys")
        for item in self.line_items:
            row_prefix = f"line_items[{item.candidate_id}]."
            row_not_found = {f"{row_prefix}{key}" for key in item.not_found_keys}
            row_unresolved = {f"{row_prefix}{key}" for key in item.unresolved_keys}
            if not row_not_found <= not_found:
                raise ValueError("schema row not-found dispositions must match result coverage")
            if not row_unresolved <= unresolved:
                raise ValueError("schema row unresolved dispositions must match result coverage")
            if (row_not_found | row_unresolved) & selected_keys:
                raise ValueError("schema row dispositions cannot overlap selected values")
        unaccounted = requested - (selected_keys | alternative_keys | not_found | unresolved)
        if unaccounted:
            raise ValueError("requested extraction key is unaccounted: " + sorted(unaccounted)[0])
        return self

    @computed_field
    @property
    def content_sha256(self) -> str:
        """Return deterministic value-plus-coverage content identity."""

        return _extraction_result_sha256(self)


class OcrTableRow(BaseModel):
    """One normalized OCR table row used for deterministic line extraction.

    Args:
        cells: Row cells after OCR cleanup.
        source_format: Source shape, such as html, markdown, or plain.
        excerpt: Reviewer-facing raw row excerpt.
        page_number: One-based source page number when available.
        line_number: One-based source line number when known.
        row_number: One-based row number within the extracted table.
    """

    cells: list[str] = Field(default_factory=list)
    source_format: str = "plain"
    excerpt: str = ""
    page_number: int | None = None
    line_number: int | None = None
    row_number: int | None = None


class OcrTable(BaseModel):
    """Normalized OCR table candidate for deterministic goods extraction.

    Args:
        table_id: Stable local table identifier.
        source_format: Source shape, such as html, markdown, or plain.
        rows: OCR table rows in source order.
    """

    table_id: str
    source_format: str
    rows: list[OcrTableRow] = Field(default_factory=list)


class InvoiceLineStrategyAttempt(BaseModel):
    """Diagnostics for one invoice line extraction strategy attempt.

    Args:
        strategy_name: Stable strategy identifier.
        status: Attempt outcome, such as accepted, no_candidates, or skipped.
        candidate_count: Candidates returned by the strategy before de-dupe.
        accepted_count: Candidates accepted into the extraction result.
        rejected_count: Candidates rejected or de-duplicated.
        reason: Reviewer-safe explanation of the outcome.
        warnings: Non-fatal strategy diagnostics.
    """

    strategy_name: str
    status: str = "not_checked"
    candidate_count: int = Field(default=0, ge=0)
    accepted_count: int = Field(default=0, ge=0)
    rejected_count: int = Field(default=0, ge=0)
    reason: str = ""
    warnings: list[str] = Field(default_factory=list)


InvoiceLineCandidateSourceKind = Literal[
    "reviewer",
    "layout",
    "deterministic",
    "schema_agent",
    "unknown",
]


class InvoiceLineCandidateBatch(BaseModel):
    """Candidate proposals emitted by one invoice extraction strategy."""

    source_kind: InvoiceLineCandidateSourceKind = "unknown"
    strategy_name: str
    candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    candidate_identity_aliases: list[str] = Field(default_factory=list)
    status: Literal["available", "failed"] = "available"
    reason: str = ""

    @model_validator(mode="after")
    def validate_candidate_identity_aliases(self) -> "InvoiceLineCandidateBatch":
        """Require an explicit alias disposition for every candidate or none."""

        if self.candidate_identity_aliases and len(self.candidate_identity_aliases) != len(self.candidates):
            raise ValueError("candidate_identity_aliases must align with candidates")
        return self


class InvoiceLineFusionInput(BaseModel):
    """Persisted proposal and its deterministic fusion disposition."""

    input_candidate_id: str
    source_kind: InvoiceLineCandidateSourceKind
    strategy_name: str
    source_row_id: str = ""
    source_identity_alias_id: str = ""
    source_priority: int = Field(ge=0)
    candidate: GoodsLineCandidate
    disposition: Literal[
        "selected",
        "merged",
        "duplicate",
        "alternative",
    ] = "selected"
    output_candidate_ids: tuple[str, ...] = ()


class InvoiceLineCandidateAlternative(BaseModel):
    """Reviewable material-value alternative for one physical source row."""

    alternative_id: str
    selected_candidate_id: str
    input_candidate_id: str
    candidate: GoodsLineCandidate
    conflicting_fields: tuple[str, ...] = ()
    reason_code: str = "candidate_material_conflict"


InvoiceCoverageAmountField = Literal[
    "declared_total",
    "declared_subtotal",
    "discount_amount",
    "credit_amount",
    "tax_amount",
    "freight_amount",
    "insurance_amount",
]


class InvoiceCoverageAmountSource(BaseModel):
    """Immutable source lineage for one persisted invoice amount.

    Source coordinates and observation IDs are stored together so a replayed
    total or adjustment remains tied to the immutable OCR evidence from which
    it was selected.  The field is additive to the v1 replay contract; callers
    that have not yet captured typed lineage can continue to omit it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    amount_field: InvoiceCoverageAmountField
    source_identities: tuple[ExtractionSourceRowIdentity, ...] = Field(min_length=1)
    observation_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_source_lineage(self) -> "InvoiceCoverageAmountSource":
        if len(self.source_identities) != len(set(self.source_identities)):
            raise ValueError("coverage amount source identities must be unique")
        if len(self.observation_ids) != len(set(self.observation_ids)):
            raise ValueError("coverage amount observation_ids must be unique")
        expected_observation_ids = {build_extraction_observation_id(identity) for identity in self.source_identities}
        if set(self.observation_ids) != expected_observation_ids:
            raise ValueError("coverage amount observation_ids must match source identities")
        return self


def _exact_decimal_linear_combination(
    terms: tuple[tuple[int, Decimal], ...],
) -> Decimal:
    """Return an exact signed sum without using ambient Decimal precision."""

    if not terms:
        return Decimal(0)
    if any(multiplier not in {-1, 1} for multiplier, _ in terms):
        raise ValueError("exact decimal multipliers must be -1 or 1")
    if any(not value.is_finite() for _, value in terms):
        raise ValueError("exact decimal terms must be finite")

    common_exponent = min(int(value.as_tuple().exponent) for _, value in terms)
    total_coefficient = 0
    for multiplier, value in terms:
        decimal_tuple = value.as_tuple()
        coefficient = int("".join(str(digit) for digit in decimal_tuple.digits) or "0")
        if decimal_tuple.sign:
            coefficient = -coefficient
        coefficient *= 10 ** (int(decimal_tuple.exponent) - common_exponent)
        total_coefficient += multiplier * coefficient

    digits = tuple(int(digit) for digit in str(abs(total_coefficient))) or (0,)
    return Decimal((int(total_coefficient < 0), digits, common_exponent))


class InvoiceCoverageReplayInputs(BaseModel):
    """Persisted source values and policy needed to replay invoice coverage.

    Calculated or inferred totals remain available for audit and UI display but
    are deliberately ineligible to prove the line-total invariant. Only exact
    printed or reviewer-confirmed values can become active evaluator inputs.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["invoice_coverage_replay_inputs.v1"] = "invoice_coverage_replay_inputs.v1"
    declared_total: ExactCustomsNumber | None = None
    declared_total_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    declared_subtotal: ExactCustomsNumber | None = None
    declared_subtotal_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    discount_amount: ExactCustomsNumber | None = None
    discount_amount_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    credit_amount: ExactCustomsNumber | None = None
    credit_amount_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    tax_amount: ExactCustomsNumber | None = None
    tax_amount_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    freight_amount: ExactCustomsNumber | None = None
    freight_amount_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    insurance_amount: ExactCustomsNumber | None = None
    insurance_amount_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    transaction_currency: str | None = None
    transaction_currency_origin: FieldValueOrigin = FieldValueOrigin.MISSING
    totals_policy: ReviewTotalsPolicy = Field(default_factory=ReviewTotalsPolicy)
    amount_sources: tuple[InvoiceCoverageAmountSource, ...] = ()
    explicit_currency_conversion: bool = False
    allow_negative_rows: bool = False

    @field_validator("transaction_currency", mode="before")
    @classmethod
    def _normalize_replay_currency(cls, value: object) -> str | None:
        text = str(value or "").strip().upper()
        if not text:
            return None
        if not re.fullmatch(r"[A-Z]{3}", text):
            raise ValueError("coverage replay currency must be a three-letter code")
        return text

    @model_validator(mode="after")
    def _validate_replay_origins(self) -> "InvoiceCoverageReplayInputs":
        for field_name, origin in (
            ("declared_total", self.declared_total_origin),
            ("declared_subtotal", self.declared_subtotal_origin),
            ("discount_amount", self.discount_amount_origin),
            ("credit_amount", self.credit_amount_origin),
            ("tax_amount", self.tax_amount_origin),
            ("freight_amount", self.freight_amount_origin),
            ("insurance_amount", self.insurance_amount_origin),
            ("transaction_currency", self.transaction_currency_origin),
        ):
            present = getattr(self, field_name) is not None
            if present == (origin is FieldValueOrigin.MISSING):
                raise ValueError(f"{field_name} and its value origin must agree on presence")
        if len(self.totals_policy.compare_field_keys) != len(set(self.totals_policy.compare_field_keys)):
            raise ValueError("coverage replay total comparison keys must be unique")
        source_fields = [source.amount_field for source in self.amount_sources]
        if len(source_fields) != len(set(source_fields)):
            raise ValueError("coverage replay amount source fields must be unique")
        for source in self.amount_sources:
            if getattr(self, source.amount_field) is None:
                raise ValueError("coverage amount source requires its persisted amount value")
        return self

    @property
    def evaluation_declared_subtotal(self) -> ExactCustomsNumber | None:
        """Return the exact line-sum target allowed by the totals policy."""

        if self.totals_policy.mode is not ReviewTotalsMode.COMMERCIAL_INVOICE:
            return None
        if self.total_reconciliation_gap_code is not None:
            return None
        printed_subtotal = self._authoritative_exact(
            self.declared_subtotal,
            self.declared_subtotal_origin,
        )
        if printed_subtotal is not None and "invoice.goods_value" in self.totals_policy.compare_field_keys:
            return printed_subtotal
        return self._adjusted_authoritative_total_target()

    @property
    def evaluation_declared_total(self) -> ExactCustomsNumber | None:
        """Return an independent adjusted-total target when a subtotal also applies.

        A total-only invoice keeps the historical single-target behavior through
        :attr:`evaluation_declared_subtotal`.  When the source also prints an
        authoritative subtotal, this second target makes the adjusted document
        total independently visible to the coverage evaluator.
        """

        if (
            self.totals_policy.mode is not ReviewTotalsMode.COMMERCIAL_INVOICE
            or self.total_reconciliation_gap_code is not None
        ):
            return None
        printed_subtotal = self._authoritative_exact(
            self.declared_subtotal,
            self.declared_subtotal_origin,
        )
        if printed_subtotal is None or "invoice.goods_value" not in self.totals_policy.compare_field_keys:
            return None
        return self._adjusted_authoritative_total_target()

    def _adjusted_authoritative_total_target(
        self,
    ) -> ExactCustomsNumber | None:
        """Return the authoritative total adjusted to a goods-line target."""

        document_total = self._authoritative_exact(
            self.declared_total,
            self.declared_total_origin,
        )
        if document_total is None or "invoice.total_amount" not in self.totals_policy.compare_field_keys:
            return None
        adjustments = {
            "discount": self._authoritative_optional_amount(
                self.discount_amount,
                self.discount_amount_origin,
            ),
            "credit": self._authoritative_optional_amount(
                self.credit_amount,
                self.credit_amount_origin,
            ),
            "tax": (
                self._authoritative_optional_amount(
                    self.tax_amount,
                    self.tax_amount_origin,
                )
                if self.totals_policy.allow_tax_total
                else Decimal("0")
            ),
            "freight": (
                self._authoritative_optional_amount(
                    self.freight_amount,
                    self.freight_amount_origin,
                )
                if self.totals_policy.allow_freight_total
                else Decimal("0")
            ),
            "insurance": (
                self._authoritative_optional_amount(
                    self.insurance_amount,
                    self.insurance_amount_origin,
                )
                if self.totals_policy.allow_freight_total
                else Decimal("0")
            ),
        }
        target = _exact_decimal_linear_combination(
            (
                (1, document_total.value),
                (1, adjustments["discount"]),
                (1, adjustments["credit"]),
                (-1, adjustments["tax"]),
                (-1, adjustments["freight"]),
                (-1, adjustments["insurance"]),
            )
        )
        return ExactCustomsNumber.parse(
            format(target, "f"),
            locale="en",
            currency=(document_total.currency or self.evaluation_transaction_currency),
        )

    @property
    def total_reconciliation_gap_code(self) -> str | None:
        """Return a stable gap when a present total component is not usable."""

        if self.tax_amount is not None and not self.totals_policy.allow_tax_total:
            return "invoice_total_tax_adjustment_not_permitted"
        if self.freight_amount is not None and not self.totals_policy.allow_freight_total:
            return "invoice_total_freight_adjustment_not_permitted"
        if self.insurance_amount is not None and not self.totals_policy.allow_freight_total:
            return "invoice_total_insurance_adjustment_not_permitted"
        transaction_currency = self.evaluation_transaction_currency
        if transaction_currency and normalize_iso_currency_code(transaction_currency) is None:
            return "invoice_transaction_currency_unsupported"
        for field_name, value in (
            ("subtotal", self.declared_subtotal),
            ("total", self.declared_total),
        ):
            currency_gap = self._amount_currency_gap(value)
            if currency_gap is not None:
                return f"invoice_declared_{field_name}_currency_{currency_gap}"
        for value in (
            self.discount_amount,
            self.credit_amount,
            self.tax_amount,
            self.freight_amount,
            self.insurance_amount,
        ):
            currency_gap = self._amount_currency_gap(value)
            if currency_gap is not None:
                return f"invoice_total_adjustment_currency_{currency_gap}"
        authoritative_subtotal = self._authoritative_exact(
            self.declared_subtotal,
            self.declared_subtotal_origin,
        )
        authoritative_total = self._authoritative_exact(
            self.declared_total,
            self.declared_total_origin,
        )
        if self.declared_total is not None and authoritative_total is None:
            return "invoice_declared_total_not_authoritative"
        if self.declared_subtotal is not None and authoritative_subtotal is None and authoritative_total is None:
            return "invoice_declared_subtotal_not_authoritative"

        authoritative_adjustments: list[ExactCustomsNumber] = []
        for value, origin in (
            (self.discount_amount, self.discount_amount_origin),
            (self.credit_amount, self.credit_amount_origin),
            (self.tax_amount, self.tax_amount_origin),
            (self.freight_amount, self.freight_amount_origin),
            (self.insurance_amount, self.insurance_amount_origin),
        ):
            if value is None:
                continue
            authoritative = self._authoritative_exact(value, origin)
            if authoritative is None:
                return "invoice_total_adjustment_not_authoritative"
            if authoritative.value < 0:
                return "invoice_total_adjustment_sign_ambiguous"
            authoritative_adjustments.append(authoritative)

        reference_currency = normalize_iso_currency_code(self.evaluation_transaction_currency)
        for field_name, value in (
            ("subtotal", authoritative_subtotal),
            ("total", authoritative_total),
        ):
            if value is None or not value.currency:
                continue
            value_currency = normalize_iso_currency_code(value.currency)
            if value_currency is None:
                return f"invoice_declared_{field_name}_currency_unsupported"
            if reference_currency is None:
                reference_currency = value_currency
                continue
            if value_currency != reference_currency:
                return f"invoice_declared_{field_name}_currency_conflict"
        for value in authoritative_adjustments:
            if not value.currency:
                continue
            value_currency = normalize_iso_currency_code(value.currency)
            if value_currency is None:
                return "invoice_total_adjustment_currency_unsupported"
            if reference_currency is None:
                reference_currency = value_currency
            elif value_currency != reference_currency:
                return "invoice_total_adjustment_currency_conflict"
        return None

    @property
    def evaluation_transaction_currency(self) -> str | None:
        """Return an explicit source-authoritative transaction currency."""

        if self.transaction_currency_origin not in {
            FieldValueOrigin.PRINTED,
            FieldValueOrigin.REVIEWER,
        }:
            return None
        return self.transaction_currency

    @staticmethod
    def _authoritative_exact(
        value: ExactCustomsNumber | None,
        origin: FieldValueOrigin,
    ) -> ExactCustomsNumber | None:
        if origin not in {FieldValueOrigin.PRINTED, FieldValueOrigin.REVIEWER}:
            return None
        if value is None or value.value is None:
            return None
        if (
            value.ambiguous
            or value.requires_review
            or value.currency_mismatch
            or value.rounding_applied
            or value.migrated_from_float
            or (bool(value.currency) and normalize_iso_currency_code(value.currency) is None)
        ):
            return None
        return value

    @staticmethod
    def _amount_currency_gap(
        value: ExactCustomsNumber | None,
    ) -> Literal["conflict", "unsupported"] | None:
        """Return an explicit gap for unsafe source currency evidence."""

        if value is None:
            return None
        if value.currency_mismatch:
            return "conflict"
        if value.currency and normalize_iso_currency_code(value.currency) is None:
            return "unsupported"
        return None

    @classmethod
    def _authoritative_optional_amount(
        cls,
        value: ExactCustomsNumber | None,
        origin: FieldValueOrigin,
    ) -> Decimal:
        if value is None:
            return Decimal("0")
        authoritative = cls._authoritative_exact(value, origin)
        return authoritative.value if authoritative is not None else Decimal("0")


class InvoiceCoverageEvaluationInput(BaseModel):
    """Versioned, deterministic inputs to invoice coverage evaluation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["invoice_coverage_evaluation_input.v1"] = "invoice_coverage_evaluation_input.v1"
    evaluator_version: str = "invoice_coverage.v1"
    document_id: str = Field(min_length=1)
    segment_id: str | None = None
    candidates: tuple[GoodsLineCandidate, ...] = ()
    row_inventory: tuple[ExtractionRowInventoryItem, ...] = ()
    candidate_alternatives: tuple[InvoiceLineCandidateAlternative, ...] = ()
    invoice_signal_count: int = Field(default=0, ge=0)
    source_table_count: int = Field(default=0, ge=0)
    declared_total: ExactCustomsNumber | None = None
    declared_subtotal: ExactCustomsNumber | None = None
    amount_sources: tuple[InvoiceCoverageAmountSource, ...] = ()
    transaction_currency: str | None = None
    explicit_currency_conversion: bool = False
    allow_negative_rows: bool = False
    require_balanced: bool = False
    required_line_fields: tuple[str, ...] = ()
    material_line_fields: tuple[str, ...] = ()
    explicit_not_found_keys: tuple[str, ...] = ()
    prior_gap_codes: tuple[str, ...] = ()
    cross_document_warning_codes: tuple[str, ...] = ()
    status_override: ExtractionRunStatus | None = None
    legacy_coverage: ExtractionCoverageReport | None = None
    legacy_coverage_invariants_passed: bool = False

    @field_validator("transaction_currency", mode="before")
    @classmethod
    def _normalize_transaction_currency(cls, value: object) -> str | None:
        text = str(value or "").strip().upper()
        if not text:
            return None
        if not re.fullmatch(r"[A-Z]{3}", text):
            raise ValueError("transaction_currency must be a three-letter currency code")
        return text

    @model_validator(mode="after")
    def _validate_evaluation_input(self) -> "InvoiceCoverageEvaluationInput":
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}",
            self.evaluator_version,
        ):
            raise ValueError("evaluator_version must be a stable technical label")
        semantic_collections = (
            self.required_line_fields,
            self.material_line_fields,
            self.explicit_not_found_keys,
            self.prior_gap_codes,
            self.cross_document_warning_codes,
        )
        if any(len(values) != len(set(values)) for values in semantic_collections):
            raise ValueError("coverage evaluation semantic inputs must be unique")
        if any(not field_key.strip() for field_key in (*self.required_line_fields, *self.material_line_fields)):
            raise ValueError("coverage evaluation field keys must be non-empty")
        if any(
            not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", code)
            for code in (*self.prior_gap_codes, *self.cross_document_warning_codes)
        ):
            raise ValueError("coverage evaluation gap codes must be stable machine codes")
        row_ids = [item.source_row_id for item in self.row_inventory]
        sequences = [item.source_sequence for item in self.row_inventory]
        if len(row_ids) != len(set(row_ids)) or len(sequences) != len(set(sequences)):
            raise ValueError("coverage input row IDs and sequences must be unique")
        populated_candidate_ids = [candidate.candidate_id for candidate in self.candidates if candidate.candidate_id]
        if len(populated_candidate_ids) != len(self.candidates):
            raise ValueError("coverage input candidates require stable candidate_ids")
        if len(populated_candidate_ids) != len(set(populated_candidate_ids)):
            raise ValueError("coverage input candidate_ids must be unique when present")
        amount_source_fields = [source.amount_field for source in self.amount_sources]
        if len(amount_source_fields) != len(set(amount_source_fields)):
            raise ValueError("coverage input amount source fields must be unique")
        known_candidates = set(populated_candidate_ids)
        for scoped_key in self.explicit_not_found_keys:
            match = re.fullmatch(
                r"line_items\[([^\]]+)\]\.(description|quantity|unit|unit_price|line_value|currency|origin_country)",
                scoped_key,
            )
            if match is None or match.group(1) not in known_candidates:
                raise ValueError("explicit_not_found_keys must reference a known invoice candidate field")
        if any(
            candidate_id not in known_candidates
            for item in self.row_inventory
            for candidate_id in (
                *item.candidate_ids,
                *item.conflicting_candidate_ids,
            )
        ):
            raise ValueError("coverage input row inventory references an unknown candidate_id")
        alternative_ids = [item.alternative_id for item in self.candidate_alternatives]
        if len(alternative_ids) != len(set(alternative_ids)):
            raise ValueError("coverage input alternative IDs must be unique")
        if known_candidates and any(
            item.selected_candidate_id not in known_candidates for item in self.candidate_alternatives
        ):
            raise ValueError("coverage input alternative references an unknown candidate_id")
        if self.legacy_coverage_invariants_passed and (
            self.legacy_coverage is None
            or self.legacy_coverage.status is not ExtractionRunStatus.COMPLETE
            or self.legacy_coverage.line_state is not InvoiceLineExtractionState.COMPLETE
        ):
            raise ValueError("legacy passed invariants require complete legacy coverage")
        if (
            self.legacy_coverage_invariants_passed
            and self.legacy_coverage is not None
            and not self.legacy_coverage.accepted_candidate_ids
        ):
            raise ValueError("legacy passed invoice coverage requires an accepted candidate")
        if self.status_override not in {
            None,
            ExtractionRunStatus.NOT_CHECKED,
            ExtractionRunStatus.FAILED,
        }:
            raise ValueError("coverage status_override must be not_checked or failed")
        return self

    @property
    def content_sha256(self) -> str:
        """Return deterministic identity for active evaluator inputs only."""

        payload = self.model_dump(
            mode="json",
            exclude={
                "legacy_coverage",
                "legacy_coverage_invariants_passed",
            },
        )
        # ``explicit_not_found_keys`` was added additively to the v1 replay
        # contract. Omitting the empty default preserves hashes on historical
        # v1 payloads that predate the field; non-empty repair decisions remain
        # part of the authoritative digest.
        if not payload.get("explicit_not_found_keys"):
            payload.pop("explicit_not_found_keys", None)
        payload["candidates"] = sorted(
            payload["candidates"],
            key=lambda item: (
                str(item.get("candidate_id", "")),
                json.dumps(item, sort_keys=True, separators=(",", ":")),
            ),
        )
        payload["row_inventory"] = sorted(
            payload["row_inventory"],
            key=lambda item: (int(item["source_sequence"]), str(item["source_row_id"])),
        )
        payload["candidate_alternatives"] = sorted(
            payload["candidate_alternatives"],
            key=lambda item: str(item["alternative_id"]),
        )
        payload["amount_sources"] = sorted(
            payload["amount_sources"],
            key=lambda item: str(item["amount_field"]),
        )
        for source in payload["amount_sources"]:
            source["source_identities"] = sorted(
                source["source_identities"],
                key=lambda item: json.dumps(
                    item,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
            source["observation_ids"] = sorted(source["observation_ids"])
        for key in (
            "required_line_fields",
            "material_line_fields",
            "explicit_not_found_keys",
            "prior_gap_codes",
            "cross_document_warning_codes",
        ):
            if key in payload:
                payload[key] = sorted(payload[key])
        serialized = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class InvoiceCoverageEvaluationResult(BaseModel):
    """Pure invoice coverage output used to build the persisted extraction."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidates: tuple[GoodsLineCandidate, ...] = ()
    row_inventory: tuple[ExtractionRowInventoryItem, ...] = ()
    amount_sources: tuple[InvoiceCoverageAmountSource, ...] = ()
    coverage: ExtractionCoverageReport
    requested_keys: tuple[str, ...] = ()
    not_found_keys: tuple[str, ...] = ()
    unresolved_keys: tuple[str, ...] = ()
    coverage_invariants_passed: bool = False

    @model_validator(mode="after")
    def _validate_evaluation_result(self) -> "InvoiceCoverageEvaluationResult":
        semantic_collections = (
            self.requested_keys,
            self.not_found_keys,
            self.unresolved_keys,
        )
        if any(len(values) != len(set(values)) for values in semantic_collections):
            raise ValueError("coverage result key dispositions must be unique")
        requested = set(self.requested_keys)
        not_found = set(self.not_found_keys)
        unresolved = set(self.unresolved_keys)
        if (not_found | unresolved) - requested:
            raise ValueError("coverage result dispositions must be requested")
        if not_found & unresolved:
            raise ValueError("coverage result not-found and unresolved keys must be disjoint")
        candidate_ids = [candidate.candidate_id for candidate in self.candidates]
        if any(not candidate_id for candidate_id in candidate_ids):
            raise ValueError("evaluated candidates require stable candidate_ids")
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("evaluated candidate_ids must be unique")
        amount_source_fields = [source.amount_field for source in self.amount_sources]
        if len(amount_source_fields) != len(set(amount_source_fields)):
            raise ValueError("evaluated amount source fields must be unique")
        known_candidates = set(candidate_ids)
        if known_candidates != set(self.coverage.candidate_row_ids):
            raise ValueError("coverage candidate inventory must match evaluated candidates")
        known_observations = set(self.coverage.input_observation_ids)
        if any(set(candidate.observation_ids) - known_observations for candidate in self.candidates):
            raise ValueError("evaluated candidate references an unknown observation_id")
        _validate_row_inventory(
            list(self.row_inventory),
            candidate_ids=known_candidates,
            observation_ids=known_observations,
        )
        _validate_inventory_coverage_dispositions(
            list(self.row_inventory),
            self.coverage,
        )
        if self.coverage.evaluator_version and self.coverage.source_row_signal_count != len(self.row_inventory):
            raise ValueError("coverage source-row count must match row inventory")
        known_source_rows = {item.source_row_id for item in self.row_inventory} | {
            build_extraction_source_row_id(identity)
            for source in self.amount_sources
            for identity in source.source_identities
        }
        if any(set(issue.source_row_ids) - known_source_rows for issue in self.coverage.issues):
            raise ValueError("coverage issue references an unknown source_row_id")
        amount_observation_ids = {
            observation_id for source in self.amount_sources for observation_id in source.observation_ids
        }
        if amount_observation_ids - known_observations:
            raise ValueError("evaluated amount source references an unknown observation_id")
        expected_passed = (
            self.coverage.status is ExtractionRunStatus.COMPLETE
            and self.coverage.line_state is InvoiceLineExtractionState.COMPLETE
        )
        if expected_passed and not self.coverage.accepted_candidate_ids:
            raise ValueError("complete invoice coverage evaluation requires an accepted candidate")
        if self.coverage_invariants_passed != expected_passed:
            raise ValueError("coverage_invariants_passed must match the authoritative coverage state")
        return self


class InvoiceLineMergeDiagnostic(BaseModel):
    """Diagnostics for candidate merge or de-duplication decisions.

    Args:
        action: Stable decision action, such as deduped or merged.
        strategy_name: Strategy that produced the candidate being handled.
        description: Candidate goods description.
        candidate_key: Stable de-duplication key used for the decision.
        reason: Reviewer-safe explanation of why the decision was taken.
    """

    action: str
    strategy_name: str
    description: str = ""
    candidate_key: str = ""
    reason: str = ""
    input_candidate_ids: tuple[str, ...] = ()
    output_candidate_ids: tuple[str, ...] = ()
    source_row_ids: tuple[str, ...] = ()
    conflict_fields: tuple[str, ...] = ()
    fusion_policy_version: str = ""


class InvoiceLineCandidateFusionResult(BaseModel):
    """Deterministic, coverage-neutral output of candidate fusion."""

    fusion_policy_version: str
    candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    fusion_inputs: list[InvoiceLineFusionInput] = Field(default_factory=list)
    candidate_alternatives: list[InvoiceLineCandidateAlternative] = Field(default_factory=list)
    merge_diagnostics: list[InvoiceLineMergeDiagnostic] = Field(default_factory=list)
    failed_strategy_names: list[str] = Field(default_factory=list)
    unresolved_gap_codes: list[str] = Field(default_factory=list)
    coverage_recompute_required: bool = True


ExtractionRepairOperationKind = Literal[
    "add_candidate",
    "replace_candidate_value",
    "split_candidate",
    "join_row_fragments",
    "mark_not_found",
]
ExtractionRepairFieldKey = Literal[
    "description",
    "quantity",
    "unit",
    "unit_price",
    "unit_price_unit",
    "line_value",
    "currency",
    "origin_country",
]


class ExtractionRepairCandidatePayload(BaseModel):
    """Source-cited candidate values proposed by a targeted repair pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = Field(min_length=1, max_length=1_000)
    quantity: str | None = Field(default=None, max_length=500)
    unit: str | None = Field(default=None, max_length=500)
    unit_price: str | None = Field(default=None, max_length=500)
    unit_price_unit: str | None = Field(default=None, max_length=500)
    line_value: str | None = Field(default=None, max_length=500)
    currency: str | None = Field(default=None, max_length=500)
    origin_country: str | None = Field(default=None, max_length=500)
    source_observation_ids: tuple[str, ...] = Field(min_length=1)
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)

    @field_validator(
        "description",
        "quantity",
        "unit",
        "unit_price",
        "unit_price_unit",
        "line_value",
        "currency",
        "origin_country",
        mode="before",
    )
    @classmethod
    def _normalize_source_strings(cls, value: object) -> object:
        """Trim source strings while preserving their visible content."""

        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @model_validator(mode="after")
    def _validate_candidate_citations(self) -> "ExtractionRepairCandidatePayload":
        if len(self.source_observation_ids) != len(set(self.source_observation_ids)):
            raise ValueError("repair candidate observation IDs must be unique")
        if any(not item.strip() for item in self.source_observation_ids):
            raise ValueError("repair candidate observation IDs must be non-empty")
        if any(not item.startswith("obs-") or len(item) > 128 for item in self.source_observation_ids):
            raise ValueError("repair candidate citations must be opaque observation IDs")
        return self


class ExtractionRepairOperation(BaseModel):
    """One constrained, source-cited mutation proposed against candidate state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}$",
    )
    operation: ExtractionRepairOperationKind
    target_candidate_id: str | None = None
    related_candidate_ids: tuple[str, ...] = ()
    field_key: ExtractionRepairFieldKey | None = None
    proposed_value: str | None = Field(default=None, max_length=1_000)
    proposed_candidates: tuple[ExtractionRepairCandidatePayload, ...] = ()
    source_observation_ids: tuple[str, ...] = Field(min_length=1)
    reason_code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,95}$")
    confidence: float = Field(default=0.65, ge=0.0, le=1.0)

    @field_validator("target_candidate_id", "proposed_value", mode="before")
    @classmethod
    def _normalize_optional_text(cls, value: object) -> object:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @model_validator(mode="after")
    def _validate_operation_payload(self) -> "ExtractionRepairOperation":
        if len(self.related_candidate_ids) != len(set(self.related_candidate_ids)):
            raise ValueError("repair related candidate IDs must be unique")
        if self.target_candidate_id in set(self.related_candidate_ids):
            raise ValueError("repair target cannot also be a related candidate")
        if len(self.source_observation_ids) != len(set(self.source_observation_ids)):
            raise ValueError("repair source observation IDs must be unique")
        if any(not item.strip() for item in self.source_observation_ids):
            raise ValueError("repair source observation IDs must be non-empty")
        candidate_references = tuple(
            item for item in (self.target_candidate_id, *self.related_candidate_ids) if item is not None
        )
        if any(not item.startswith("candidate-") or len(item) > 128 for item in candidate_references):
            raise ValueError("repair targets must be opaque candidate IDs")
        if any(not item.startswith("obs-") or len(item) > 128 for item in self.source_observation_ids):
            raise ValueError("repair citations must be opaque observation IDs")
        if any(
            set(candidate.source_observation_ids) - set(self.source_observation_ids)
            for candidate in self.proposed_candidates
        ):
            raise ValueError("repair candidate citations must be declared by the operation")

        no_field_value = self.field_key is None and self.proposed_value is None
        if self.operation == "add_candidate":
            if (
                self.target_candidate_id is not None
                or self.related_candidate_ids
                or not no_field_value
                or len(self.proposed_candidates) != 1
            ):
                raise ValueError("add_candidate requires exactly one cited candidate")
        elif self.operation == "replace_candidate_value":
            if (
                self.target_candidate_id is None
                or self.field_key is None
                or self.proposed_value is None
                or self.related_candidate_ids
                or self.proposed_candidates
            ):
                raise ValueError("replace_candidate_value requires a target, field, and value")
        elif self.operation == "split_candidate":
            if (
                self.target_candidate_id is None
                or self.related_candidate_ids
                or not no_field_value
                or len(self.proposed_candidates) < 2
            ):
                raise ValueError("split_candidate requires a target and at least two candidates")
        elif self.operation == "join_row_fragments":
            if self.target_candidate_id is None or not no_field_value or len(self.proposed_candidates) != 1:
                raise ValueError("join_row_fragments requires a target and one candidate")
        elif (
            self.target_candidate_id is None
            or self.field_key is None
            or self.proposed_value is not None
            or self.related_candidate_ids
            or self.proposed_candidates
        ):
            raise ValueError("mark_not_found requires only a target and field")
        return self


class ExtractionRepairResponse(BaseModel):
    """Strict versioned provider response containing targeted operations only."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["extraction_repair_response.v1"] = "extraction_repair_response.v1"
    operations: tuple[ExtractionRepairOperation, ...] = ()

    @model_validator(mode="after")
    def _validate_unique_operations(self) -> "ExtractionRepairResponse":
        operation_ids = [item.operation_id for item in self.operations]
        if len(operation_ids) != len(set(operation_ids)):
            raise ValueError("repair operation IDs must be unique")
        return self


class ExtractionRepairRejection(BaseModel):
    """PII-safe reason why one repair operation was not projected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_id: str = "response"
    operation: ExtractionRepairOperationKind | None = None
    reason_code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,95}$")
    target_candidate_ids: tuple[str, ...] = ()
    source_observation_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_safe_references(self) -> "ExtractionRepairRejection":
        for values in (self.target_candidate_ids, self.source_observation_ids):
            if len(values) != len(set(values)):
                raise ValueError("repair rejection references must be unique")
        return self


ExtractionRepairAttemptStatus = Literal[
    "not_eligible",
    "parse_failed",
    "provider_failed",
    "rejected",
    "projected",
    "no_improvement",
    "repeated_signature",
]


class ExtractionRepairAttemptDiagnostic(BaseModel):
    """PII-safe before/after diagnostics for the single targeted repair pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["extraction_repair_attempt.v1"] = "extraction_repair_attempt.v1"
    attempt_number: Literal[1] = 1
    status: ExtractionRepairAttemptStatus
    repair_signature: str = Field(default="", pattern=r"^(?:|[0-9a-f]{64})$")
    before_input_sha256: str = Field(default="", pattern=r"^(?:|[0-9a-f]{64})$")
    after_input_sha256: str = Field(default="", pattern=r"^(?:|[0-9a-f]{64})$")
    before_issue_ids: tuple[str, ...] = ()
    before_issue_codes: tuple[str, ...] = ()
    after_issue_ids: tuple[str, ...] = ()
    after_issue_codes: tuple[str, ...] = ()
    accepted_operation_ids: tuple[str, ...] = ()
    rejections: tuple[ExtractionRepairRejection, ...] = ()
    improved: bool = False
    duration_ms: int = Field(default=0, ge=0)
    provider_call_count: int = Field(default=0, ge=0, le=1)
    input_token_estimate: int = Field(default=0, ge=0)
    output_token_estimate: int = Field(default=0, ge=0)
    estimated_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)

    @model_validator(mode="after")
    def _validate_attempt_diagnostics(self) -> "ExtractionRepairAttemptDiagnostic":
        collections = (
            self.before_issue_ids,
            self.before_issue_codes,
            self.after_issue_ids,
            self.after_issue_codes,
            self.accepted_operation_ids,
        )
        if any(len(values) != len(set(values)) for values in collections):
            raise ValueError("repair diagnostic identifiers must be unique")
        if self.status == "projected" and not self.accepted_operation_ids:
            raise ValueError("projected repair requires an accepted operation")
        if self.status != "projected" and self.improved:
            raise ValueError("only a projected repair may claim improvement")
        return self


def _invoice_payload_claims_complete(payload: dict[str, object]) -> bool:
    """Return whether persisted v2 status fields coherently claim completion."""

    coverage = payload.get("coverage")
    if isinstance(coverage, ExtractionCoverageReport):
        coverage_status: object = coverage.status
        coverage_line_state: object = coverage.line_state
    elif isinstance(coverage, dict):
        coverage_status = coverage.get("status")
        coverage_line_state = coverage.get("line_state")
    else:
        return False

    def _is_complete(value: object) -> bool:
        return value == ExtractionRunStatus.COMPLETE or value == "complete"

    return all(
        _is_complete(value)
        for value in (
            payload.get("status"),
            payload.get("state"),
            coverage_status,
            coverage_line_state,
        )
    )


def _invoice_payload_has_evaluator_metadata(payload: dict[str, object]) -> bool:
    """Return whether persisted coverage identifies its evaluator and input."""

    coverage = payload.get("coverage")
    if isinstance(coverage, ExtractionCoverageReport):
        return bool(coverage.evaluator_version and coverage.input_sha256)
    if not isinstance(coverage, dict):
        return False
    return bool(coverage.get("evaluator_version") and coverage.get("input_sha256"))


def _invoice_payload_has_replay_policy(payload: dict[str, object]) -> bool:
    """Return whether v2 explicitly persisted coverage replay policy inputs."""

    replay = payload.get("coverage_inputs")
    if isinstance(replay, InvoiceCoverageReplayInputs):
        return True
    return isinstance(replay, dict) and "totals_policy" in replay


def _downgrade_legacy_invoice_payload(
    payload: dict[str, object],
) -> dict[str, object]:
    """Conservatively migrate an invoice payload whose coverage is untrusted."""

    migrated = dict(payload)
    migrated["schema_version"] = "invoice_line_extraction_result.v1"
    migrated["status"] = ExtractionRunStatus.NOT_CHECKED
    migrated["coverage"] = ExtractionCoverageReport().model_dump(mode="json")
    migrated["coverage_inputs"] = InvoiceCoverageReplayInputs().model_dump(mode="json")
    migrated["state"] = InvoiceLineExtractionState.BLOCKED
    migrated["coverage_invariants_passed"] = False
    issues = list(migrated.get("migration_issue_codes") or [])
    if "legacy_invoice_coverage_not_recomputed" not in issues:
        issues.append("legacy_invoice_coverage_not_recomputed")
    migrated["migration_issue_codes"] = issues
    migrated["input_observation_ids"] = []
    migrated["requested_keys"] = []
    migrated["not_found_keys"] = []
    migrated["unresolved_keys"] = []
    migrated["row_inventory"] = []
    legacy_candidates = migrated.get("candidates")
    if isinstance(legacy_candidates, list):
        migrated["candidates"] = [
            {
                **(candidate.model_dump(mode="python") if isinstance(candidate, GoodsLineCandidate) else candidate),
                "candidate_id": "",
                "observation_ids": [],
            }
            for candidate in legacy_candidates
            if isinstance(candidate, (dict, GoodsLineCandidate))
        ]
    return migrated


class InvoiceLineExtractionResult(BaseModel):
    """Deterministic invoice-line extraction result.

    Args:
        candidates: Goods candidates recovered from structured invoice rows.
        tables: Parsed OCR tables considered during extraction.
        warnings: Non-fatal extraction notes for debugging and calibration.
        strategy_attempts: Ordered strategy attempt diagnostics.
        merge_diagnostics: Candidate merge and de-duplication diagnostics.
    """

    schema_version: Literal[
        "invoice_line_extraction_result.v1",
        "invoice_line_extraction_result.v2",
    ] = "invoice_line_extraction_result.v1"
    run_id: str | None = None
    document_id: str = ""
    segment_id: str | None = None
    input_artifact_ids: list[str] = Field(default_factory=list)
    input_observation_ids: list[str] = Field(default_factory=list)
    extractor_profile_version: str = ""
    status: ExtractionRunStatus = ExtractionRunStatus.NOT_CHECKED
    coverage: ExtractionCoverageReport = Field(default_factory=ExtractionCoverageReport)
    coverage_inputs: InvoiceCoverageReplayInputs = Field(default_factory=InvoiceCoverageReplayInputs)
    coverage_evaluation_input: InvoiceCoverageEvaluationInput | None = None
    requested_keys: list[str] = Field(default_factory=list)
    not_found_keys: list[str] = Field(default_factory=list)
    unresolved_keys: list[str] = Field(default_factory=list)
    row_inventory: list[ExtractionRowInventoryItem] = Field(default_factory=list)
    migration_issue_codes: list[str] = Field(default_factory=list)
    candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    tables: list[OcrTable] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    strategy_attempts: list[InvoiceLineStrategyAttempt] = Field(default_factory=list)
    merge_diagnostics: list[InvoiceLineMergeDiagnostic] = Field(default_factory=list)
    fusion_policy_version: str = ""
    fusion_inputs: list[InvoiceLineFusionInput] = Field(default_factory=list)
    candidate_alternatives: list[InvoiceLineCandidateAlternative] = Field(default_factory=list)
    repair_attempts: list[ExtractionRepairAttemptDiagnostic] = Field(default_factory=list)
    state: InvoiceLineExtractionState = InvoiceLineExtractionState.BLOCKED
    coverage_invariants_passed: bool = False
    unresolved_gaps: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_coverage(cls, value: object) -> object:
        """Preserve legacy rows but invalidate legacy completeness claims."""

        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        version = migrated.get("schema_version")
        if version == "invoice_line_extraction_result.v2":
            if "legacy_invoice_coverage_not_recomputed" in set(migrated.get("migration_issue_codes") or []):
                raise ValueError("legacy invoice migration marker is reserved")
            if _invoice_payload_claims_complete(migrated) and not (
                _invoice_payload_has_evaluator_metadata(migrated) and _invoice_payload_has_replay_policy(migrated)
            ):
                return _downgrade_legacy_invoice_payload(migrated)
            if "coverage" not in migrated or "status" not in migrated:
                raise ValueError("current invoice extraction requires status and coverage")
            return migrated
        if version not in {None, "invoice_line_extraction_result.v1"}:
            raise ValueError("unsupported invoice extraction schema_version")
        return _downgrade_legacy_invoice_payload(migrated)

    @model_validator(mode="after")
    def _validate_current_coverage(self) -> "InvoiceLineExtractionResult":
        """Validate current row identities, observations, and coverage status."""

        _require_unique_contract_values(
            requested_keys=self.requested_keys,
            not_found_keys=self.not_found_keys,
            unresolved_keys=self.unresolved_keys,
            input_artifact_ids=self.input_artifact_ids,
            input_observation_ids=self.input_observation_ids,
            migration_issue_codes=self.migration_issue_codes,
        )
        if len(self.repair_attempts) > 1:
            raise ValueError("invoice extraction permits at most one repair attempt")
        if self.status != self.coverage.status:
            raise ValueError("invoice extraction status must match coverage status")
        if self.schema_version == "invoice_line_extraction_result.v1":
            if "legacy_invoice_coverage_not_recomputed" not in self.migration_issue_codes:
                raise ValueError("legacy invoice extraction requires migration issue")
            if self.status != ExtractionRunStatus.NOT_CHECKED:
                raise ValueError("legacy invoice extraction must remain not_checked")
            return self
        if self.migration_issue_codes and any(
            not _EXTRACTION_TRACE_CODE_RE.fullmatch(code) for code in self.migration_issue_codes
        ):
            raise ValueError("migration_issue_codes must be stable machine codes")
        expected_status = (
            self.status
            if self.status in {ExtractionRunStatus.FAILED, ExtractionRunStatus.NOT_CHECKED}
            and self.state == InvoiceLineExtractionState.BLOCKED
            else {
                InvoiceLineExtractionState.COMPLETE: ExtractionRunStatus.COMPLETE,
                InvoiceLineExtractionState.PARTIAL_NEEDS_RECOVERY: (ExtractionRunStatus.NEEDS_REVIEW),
                InvoiceLineExtractionState.AMBIGUOUS_NEEDS_REVIEW: (ExtractionRunStatus.NEEDS_REVIEW),
                InvoiceLineExtractionState.BLOCKED: ExtractionRunStatus.BLOCKED,
            }[self.state]
        )
        if self.status != expected_status:
            raise ValueError("invoice line state and extraction status disagree")
        if self.status is ExtractionRunStatus.COMPLETE and not self.coverage.accepted_candidate_ids:
            raise ValueError("complete invoice extraction requires an accepted candidate")
        candidate_ids = [candidate.candidate_id for candidate in self.candidates]
        if any(not candidate_id for candidate_id in candidate_ids):
            raise ValueError("current invoice candidates require stable candidate_ids")
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("invoice candidate_ids must be unique")
        _validate_invoice_fusion_references(
            fusion_policy_version=self.fusion_policy_version,
            fusion_inputs=self.fusion_inputs,
            alternatives=self.candidate_alternatives,
            diagnostics=self.merge_diagnostics,
            candidate_ids=set(candidate_ids),
        )
        if set(candidate_ids) != set(self.coverage.candidate_row_ids):
            raise ValueError("coverage candidate inventory must match invoice candidates")
        known_observations = set(self.coverage.input_observation_ids)
        if set(self.input_observation_ids) != known_observations:
            raise ValueError("result and coverage observation inventories must match")
        replay_observation_ids = {
            observation_id
            for source in self.coverage_inputs.amount_sources
            for observation_id in source.observation_ids
        }
        if replay_observation_ids - known_observations:
            raise ValueError("coverage amount source references an unknown observation_id")
        for candidate in self.candidates:
            if not candidate.observation_ids:
                raise ValueError("current invoice rows require source observation_ids")
            if set(candidate.observation_ids) - known_observations:
                raise ValueError("invoice row references an unknown observation_id")
        _validate_row_inventory(
            self.row_inventory,
            candidate_ids=set(candidate_ids),
            observation_ids=known_observations,
        )
        _validate_inventory_coverage_dispositions(self.row_inventory, self.coverage)
        if self.status is ExtractionRunStatus.COMPLETE:
            if any(
                item.disposition == "excluded" and not _inventory_exclusion_has_deterministic_proof(item)
                for item in self.row_inventory
            ):
                raise ValueError("complete invoice extraction requires proven excluded rows")
            if any(
                item.disposition == "duplicate"
                and not (
                    item.disposition_proof_origin == "canonical_parser_representation"
                    and item.disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
                )
                for item in self.row_inventory
            ):
                raise ValueError("complete invoice extraction requires proven duplicate rows")
            _validate_complete_invoice_exclusion_sources(self)
        _validate_canonical_row_source_identities(
            rows=[
                (
                    candidate.candidate_id,
                    candidate.observation_ids,
                    candidate.provenance,
                    None,
                )
                for candidate in self.candidates
            ],
            inventory=self.row_inventory,
            document_id=self.document_id,
            segment_id=self.segment_id,
        )
        selected = _selected_invoice_result_keys(self)
        requested = set(self.requested_keys)
        not_found = set(self.not_found_keys)
        unresolved = set(self.unresolved_keys)
        if (not_found | unresolved) - requested:
            raise ValueError("invoice not-found and unresolved keys must be requested")
        if not_found & (selected | unresolved):
            raise ValueError("invoice not-found keys cannot overlap another disposition")
        if unresolved & selected:
            raise ValueError("invoice unresolved keys cannot overlap selected values")
        unaccounted = requested - (selected | not_found | unresolved)
        if unaccounted:
            raise ValueError("requested invoice extraction key is unaccounted: " + sorted(unaccounted)[0])
        if self.status != ExtractionRunStatus.COMPLETE and self.coverage_invariants_passed:
            raise ValueError("non-complete invoice extraction cannot pass coverage invariants")
        _validate_invoice_coverage_evaluator_replay(self)
        return self

    @computed_field
    @property
    def content_sha256(self) -> str:
        """Return deterministic invoice-row value-plus-coverage identity."""

        return _extraction_result_sha256(self)


class TargetedExtractionRepairResult(BaseModel):
    """Pure targeted-repair projection and PII-safe operation diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    projection: InvoiceLineExtractionResult
    accepted_operation_ids: tuple[str, ...] = ()
    rejected_operations: tuple[ExtractionRepairRejection, ...] = ()
    diagnostic: ExtractionRepairAttemptDiagnostic

    @model_validator(mode="after")
    def _validate_result_metadata(self) -> "TargetedExtractionRepairResult":
        if len(self.accepted_operation_ids) != len(set(self.accepted_operation_ids)):
            raise ValueError("accepted repair operation IDs must be unique")
        if self.accepted_operation_ids != self.diagnostic.accepted_operation_ids:
            raise ValueError("repair result and diagnostic accepted IDs disagree")
        if self.rejected_operations != self.diagnostic.rejections:
            raise ValueError("repair result and diagnostic rejections disagree")
        return self


def _require_unique_contract_values(**collections: list[str]) -> None:
    """Reject duplicate values in set-like extraction contract lists."""

    for field_name, values in collections.items():
        if len(values) != len(set(values)):
            raise ValueError(f"{field_name} must contain unique values")


def _validate_invoice_coverage_evaluator_replay(
    result: InvoiceLineExtractionResult,
) -> None:
    """Replay persisted evaluator input and reject stale or forged decisions."""

    evaluation_input = result.coverage_evaluation_input
    if not result.coverage.evaluator_version:
        if evaluation_input is not None:
            raise ValueError("coverage evaluator input requires evaluator metadata")
        return
    if evaluation_input is None:
        raise ValueError("evaluated invoice coverage requires replay input")
    if evaluation_input.evaluator_version != result.coverage.evaluator_version:
        raise ValueError("coverage evaluator version disagrees with replay input")
    if evaluation_input.content_sha256 != result.coverage.input_sha256:
        raise ValueError("coverage evaluator input digest mismatch")

    # Local import avoids a module cycle: the pure evaluator imports these
    # contracts, while persisted result validation must independently replay it.
    from customs_assistant.batch.document_intelligence.extraction_coverage import (
        evaluate_invoice_line_coverage,
    )

    replayed = evaluate_invoice_line_coverage(evaluation_input)
    replayed_coverage = replayed.coverage.model_copy(
        update={
            "legacy_shadow": result.coverage.legacy_shadow,
            # Reviewer-facing issue details and field decisions may retain
            # richer first-pass source context. The authoritative gate is the
            # replayed status, counts, checks, IDs, and unresolved code set.
            "issues": result.coverage.issues,
            "field_decisions": result.coverage.field_decisions,
        },
        deep=True,
    )
    if result.status is ExtractionRunStatus.COMPLETE and replayed_coverage != result.coverage:
        differing_fields = sorted(
            field_name
            for field_name in ExtractionCoverageReport.model_fields
            if getattr(replayed_coverage, field_name) != getattr(result.coverage, field_name)
        )
        raise ValueError("persisted invoice coverage disagrees with evaluator replay: " + ",".join(differing_fields))
    if list(replayed.candidates) != result.candidates:
        raise ValueError("coverage evaluator input digest mismatch: persisted candidates changed")
    if list(replayed.row_inventory) != result.row_inventory:
        raise ValueError("coverage evaluator input digest mismatch: persisted row inventory changed")
    if replayed.amount_sources != result.coverage_inputs.amount_sources:
        raise ValueError("persisted amount sources disagree with evaluator replay")
    if list(replayed.requested_keys) != result.requested_keys:
        raise ValueError("persisted requested keys disagree with evaluator replay")
    if list(replayed.not_found_keys) != result.not_found_keys:
        raise ValueError("persisted not-found keys disagree with evaluator replay")
    if list(replayed.unresolved_keys) != result.unresolved_keys:
        raise ValueError("persisted unresolved keys disagree with evaluator replay")
    if replayed.coverage_invariants_passed != result.coverage_invariants_passed:
        raise ValueError("persisted coverage gate disagrees with evaluator replay")
    if result.status != replayed.coverage.status or result.state != replayed.coverage.line_state:
        raise ValueError("persisted invoice state disagrees with evaluator replay")
    if result.status is ExtractionRunStatus.COMPLETE and (
        evaluation_input.declared_total != result.coverage_inputs.evaluation_declared_total
        or evaluation_input.declared_subtotal != result.coverage_inputs.evaluation_declared_subtotal
        or (
            result.coverage_inputs.evaluation_transaction_currency is not None
            and evaluation_input.transaction_currency != result.coverage_inputs.evaluation_transaction_currency
        )
        or evaluation_input.explicit_currency_conversion != result.coverage_inputs.explicit_currency_conversion
        or evaluation_input.allow_negative_rows != result.coverage_inputs.allow_negative_rows
        or evaluation_input.require_balanced != result.coverage_inputs.totals_policy.require_balanced
    ):
        raise ValueError("persisted coverage policy disagrees with evaluator replay")


def _validate_complete_invoice_exclusion_sources(
    result: InvoiceLineExtractionResult,
) -> None:
    """Reject persisted packaging-note proof contradicted by table values."""

    packaging_rows = [
        item
        for item in result.row_inventory
        if item.disposition == "excluded" and "non_goods_packaging_note" in item.reason_codes
    ]
    if not packaging_rows:
        return

    rows_by_source_id: dict[str, list[OcrTableRow]] = {}
    rows_by_sequence: list[OcrTableRow] = []
    for table in result.tables:
        for row_index, row in enumerate(table.rows):
            rows_by_sequence.append(row)
            page_number = row.page_number if row.page_number is not None and row.page_number > 0 else None
            identity = ExtractionSourceRowIdentity(
                document_id=result.document_id,
                segment_id=result.segment_id,
                page_id=(f"page-{page_number}" if page_number is not None else None),
                page_number=page_number,
                table_id=table.table_id,
                row_number=(row.row_number if row.row_number is not None and row.row_number > 0 else row_index + 1),
                line_number=(row.line_number if row.line_number is not None and row.line_number > 0 else None),
            )
            rows_by_source_id.setdefault(
                build_extraction_source_row_id(identity),
                [],
            ).append(row)

    for inventory_item in packaging_rows:
        source_rows = rows_by_source_id.get(inventory_item.source_row_id, [])
        if not source_rows and inventory_item.source_sequence <= len(rows_by_sequence):
            source_rows = [rows_by_sequence[inventory_item.source_sequence - 1]]
        if not source_rows or not all(_persisted_packaging_note_row_is_safe(row) for row in source_rows):
            raise ValueError("packaging-note exclusion proof conflicts with source row values")


def _persisted_packaging_note_row_is_safe(row: OcrTableRow) -> bool:
    """Return whether a source table row is only an explicit note label."""

    populated_cells = [re.sub(r"\s+", " ", cell).strip() for cell in row.cells if cell and cell.strip()]
    if len(populated_cells) != 1:
        return False
    return bool(
        re.match(
            r"^(?:packaging|packing|package)\s+"
            r"(?:note|notes|remark|remarks|information)\s*:",
            populated_cells[0].casefold(),
        )
    )


def _validate_invoice_fusion_references(
    *,
    fusion_policy_version: str,
    fusion_inputs: list[InvoiceLineFusionInput],
    alternatives: list[InvoiceLineCandidateAlternative],
    diagnostics: list[InvoiceLineMergeDiagnostic],
    candidate_ids: set[str],
) -> None:
    """Reject broken audit references in persisted candidate fusion state."""

    diagnostic_fusion_state = any(
        diagnostic.input_candidate_ids or diagnostic.output_candidate_ids or diagnostic.fusion_policy_version
        for diagnostic in diagnostics
    )
    if not (fusion_inputs or alternatives or fusion_policy_version or diagnostic_fusion_state):
        return
    if not fusion_policy_version:
        raise ValueError("persisted invoice fusion state requires a policy version")
    input_ids = [item.input_candidate_id for item in fusion_inputs]
    if any(not input_id for input_id in input_ids) or len(input_ids) != len(set(input_ids)):
        raise ValueError("invoice fusion input IDs must be non-empty and unique")
    known_input_ids = set(input_ids)
    referenced_output_ids: set[str] = set()
    alternative_ids = [item.alternative_id for item in alternatives]
    if any(not alternative_id for alternative_id in alternative_ids) or len(alternative_ids) != len(
        set(alternative_ids)
    ):
        raise ValueError("invoice fusion alternative IDs must be non-empty and unique")
    for item in fusion_inputs:
        if not item.output_candidate_ids:
            raise ValueError("invoice fusion input requires a selected output candidate")
        if set(item.output_candidate_ids) - candidate_ids:
            raise ValueError("invoice fusion input references an unknown output candidate")
        referenced_output_ids.update(item.output_candidate_ids)
    if referenced_output_ids != candidate_ids:
        raise ValueError("every selected invoice candidate requires fusion input lineage")
    for alternative in alternatives:
        if alternative.input_candidate_id not in known_input_ids:
            raise ValueError("invoice fusion alternative references an unknown input")
        if alternative.selected_candidate_id not in candidate_ids:
            raise ValueError("invoice fusion alternative references an unknown selected candidate")
    for diagnostic in diagnostics:
        if set(diagnostic.input_candidate_ids) - known_input_ids:
            raise ValueError("invoice fusion diagnostic references an unknown input")
        if set(diagnostic.output_candidate_ids) - candidate_ids:
            raise ValueError("invoice fusion diagnostic references an unknown output candidate")


def _validate_row_inventory(
    inventory: list[ExtractionRowInventoryItem],
    *,
    candidate_ids: set[str],
    observation_ids: set[str],
) -> None:
    """Reject duplicate source rows and references outside result inventories."""

    row_ids = [item.source_row_id for item in inventory]
    sequences = [item.source_sequence for item in inventory]
    if len(row_ids) != len(set(row_ids)) or len(sequences) != len(set(sequences)):
        raise ValueError("row inventory source IDs and sequences must be unique")
    referenced_candidates: set[str] = set()
    candidate_owners: dict[str, str] = {}
    for item in inventory:
        if set(item.candidate_ids) - candidate_ids:
            raise ValueError("row inventory references an unknown candidate_id")
        if set(item.conflicting_candidate_ids) - candidate_ids:
            raise ValueError("row inventory conflict references an unknown candidate_id")
        if set(item.source_observation_ids) - observation_ids:
            raise ValueError("row inventory references an unknown observation_id")
        for candidate_id in item.candidate_ids:
            if candidate_id in candidate_owners:
                raise ValueError("candidate_id must belong to exactly one source inventory row")
            candidate_owners[candidate_id] = item.source_row_id
            referenced_candidates.add(candidate_id)
    if referenced_candidates != candidate_ids:
        raise ValueError("row inventory must reference every candidate_id")


def _validate_inventory_coverage_dispositions(
    inventory: list[ExtractionRowInventoryItem],
    coverage: ExtractionCoverageReport,
) -> None:
    """Cross-check source-row dispositions against coverage candidate sets."""

    inventory_accepted = {
        candidate_id for item in inventory if item.disposition == "accepted" for candidate_id in item.candidate_ids
    }
    inventory_duplicates = {
        candidate_id for item in inventory if item.disposition == "duplicate" for candidate_id in item.candidate_ids
    }
    if inventory_accepted != set(coverage.accepted_candidate_ids):
        raise ValueError("row inventory accepted dispositions disagree with coverage")
    if inventory_duplicates != set(coverage.duplicate_candidate_ids):
        raise ValueError("row inventory duplicate dispositions disagree with coverage")


def _inventory_exclusion_has_deterministic_proof(
    item: ExtractionRowInventoryItem,
) -> bool:
    """Return whether an excluded row carries trusted, versioned proof."""

    return bool(
        not item.candidate_ids
        and item.disposition_proof_origin == "deterministic_source_semantics"
        and item.disposition_proof_version == DETERMINISTIC_ROW_DISPOSITION_PROOF_VERSION
        and _DETERMINISTIC_PROVEN_ROW_EXCLUSION_CODES & set(item.reason_codes)
    )


def _validate_canonical_row_source_identities(
    *,
    rows: list[
        tuple[
            str,
            list[str],
            list[EvidenceProvenance],
            int | None,
        ]
    ],
    inventory: list[ExtractionRowInventoryItem],
    document_id: str,
    segment_id: str | None,
) -> None:
    """Reject row IDs that are not derived from their source coordinates."""

    inventory_by_candidate = {candidate_id: item for item in inventory for candidate_id in item.candidate_ids}
    for candidate_id, observation_ids, provenance_items, fallback_line_number in rows:
        identities = _canonical_source_identities(
            provenance_items,
            document_id=document_id,
            segment_id=segment_id,
            fallback_line_number=fallback_line_number,
        )
        if not identities:
            raise ValueError("current row identity requires positioned source provenance")
        primary_identity = identities[0]
        valid_candidate_ids = {
            build_extraction_candidate_id(
                primary_identity,
                candidate_kind=candidate_kind,
            )
            for candidate_kind in (
                "source_row",
                "schema_line",
                "goods_line",
            )
        }
        if candidate_id not in valid_candidate_ids:
            raise ValueError("candidate_id is not derived from current source provenance")

        canonical_observation_ids = {build_extraction_observation_id(identity) for identity in identities}
        actual_observation_ids = set(observation_ids)
        primary_observation_id = build_extraction_observation_id(primary_identity)
        if (
            primary_observation_id not in actual_observation_ids
            or not actual_observation_ids <= canonical_observation_ids
        ):
            raise ValueError("observation_ids are not derived from current source provenance")
        provenance_observation_ids = {
            observation_id
            for provenance in provenance_items
            for observation_id in provenance.observation_ids
            if observation_id
        }
        if provenance_observation_ids != actual_observation_ids:
            raise ValueError("row observation_ids must match positioned source provenance")

        inventory_item = inventory_by_candidate[candidate_id]
        if inventory_item.source_row_id != build_extraction_source_row_id(primary_identity):
            raise ValueError("source_row_id is not derived from current source provenance")
        if set(inventory_item.source_observation_ids) != actual_observation_ids:
            raise ValueError("row inventory observation_ids must match the value-bearing row")


def _canonical_source_identities(
    provenance_items: list[EvidenceProvenance],
    *,
    document_id: str,
    segment_id: str | None,
    fallback_line_number: int | None,
) -> list[ExtractionSourceRowIdentity]:
    """Return unique positioned identities represented by row provenance."""

    identities: list[ExtractionSourceRowIdentity] = []
    seen: set[str] = set()
    for provenance in provenance_items:
        identity = _source_row_identity_from_provenance(
            [provenance],
            document_id=document_id,
            segment_id=segment_id,
            fallback_line_number=fallback_line_number,
        )
        if identity is None:
            continue
        identity_key = json.dumps(
            identity.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        if identity_key in seen:
            continue
        seen.add(identity_key)
        identities.append(identity)
    return identities


def _selected_schema_result_keys(result: SchemaExtractionResult) -> set[str]:
    """Return selected document and row-scoped keys from a schema result."""

    selected = {item.key for item in [*result.fields, *result.totals] if _extraction_value_present(item.value)}
    excluded = {
        "candidate_id",
        "observation_ids",
        "not_found_keys",
        "unresolved_keys",
        "source_excerpt",
        "confidence",
        "source_provenance",
        "unit_price_origin",
        "line_value_origin",
        "verification_status",
        "requires_confirmation",
        "source_line_index",
    }
    for item in result.line_items:
        for key, value in item.model_dump(exclude=excluded).items():
            if key.startswith("exact_") or not _extraction_value_present(value):
                continue
            selected.add(f"line_items[{item.candidate_id}].{key}")
    return selected


def _selected_invoice_result_keys(result: InvoiceLineExtractionResult) -> set[str]:
    """Return selected row-scoped business keys from an invoice result."""

    selected: set[str] = set()
    for candidate in result.candidates:
        prefix = f"line_items[{candidate.candidate_id}]"
        values = {
            "description": candidate.description,
            "quantity": (
                candidate.exact_quantity.value if candidate.exact_quantity is not None else candidate.quantity
            ),
            "unit": candidate.unit,
            "unit_price": (
                candidate.exact_unit_price.value if candidate.exact_unit_price is not None else candidate.unit_price
            ),
            "line_value": (candidate.exact_value.value if candidate.exact_value is not None else candidate.value),
            "currency": candidate.currency,
            "origin_country": candidate.origin_country,
        }
        selected.update(f"{prefix}.{key}" for key, value in values.items() if _extraction_value_present(value))
    return selected


def _extraction_value_present(value: object) -> bool:
    """Return whether a value is present without treating zero/false as absent."""

    return value is not None and value != "" and value != []


def _extraction_result_sha256(
    result: SchemaExtractionResult | InvoiceLineExtractionResult,
) -> str:
    """Return canonical content identity excluding volatile execution metadata."""

    payload = result.model_dump(
        mode="json",
        exclude={
            "content_sha256",
            "decided_at",
            "run_id",
            "model_provider",
            "model_id",
            # Repair diagnostics are execution/audit metadata. Any accepted
            # semantic change is already represented by candidates, coverage,
            # row inventory, and the canonical evaluator input.
            "repair_attempts",
        },
    )
    evaluation_input = payload.get("coverage_evaluation_input")
    if isinstance(evaluation_input, dict) and not evaluation_input.get("explicit_not_found_keys"):
        evaluation_input.pop("explicit_not_found_keys", None)
    for key in ("fields", "totals", "alternatives"):
        values = payload.get(key)
        if isinstance(values, list):
            payload[key] = sorted(
                values,
                key=lambda item: json.dumps(
                    item,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                ),
            )
    canonical = _canonical_extraction_value(payload)
    serialized = json.dumps(
        canonical,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


_EXTRACTION_SET_LIST_KEYS = frozenset(
    {
        "accepted_candidate_ids",
        "candidate_ids",
        "candidate_row_ids",
        "conflicting_candidate_ids",
        "duplicate_candidate_ids",
        "header_required_missing",
        "input_artifact_ids",
        "input_observation_ids",
        "issues",
        "material_field_missing",
        "migration_issue_codes",
        "not_found_keys",
        "observation_ids",
        "reason_codes",
        "requested_keys",
        "amount_sources",
        "field_decisions",
        "source_identities",
        "source_observation_ids",
        "unresolved_gap_codes",
        "unresolved_keys",
    }
)


def _canonical_extraction_value(value: object, *, parent_key: str = "") -> object:
    """Canonicalize semantic sets while preserving source-row list order."""

    if isinstance(value, dict):
        return {key: _canonical_extraction_value(item, parent_key=key) for key, item in sorted(value.items())}
    if isinstance(value, list):
        normalized = [_canonical_extraction_value(item, parent_key=parent_key) for item in value]
        if parent_key in _EXTRACTION_SET_LIST_KEYS:
            return sorted(
                normalized,
                key=lambda item: json.dumps(
                    item,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                ),
            )
        return normalized
    return value


class DeclarationFactCategory(StrEnum):
    """Declaration fact families extracted from shipment documents."""

    SHIPMENT = "shipment"
    PARTY = "party"
    PACKAGE = "package"
    TRANSPORT = "transport"
    INVOICE = "invoice"
    CURRENCY = "currency"
    INCOTERM = "incoterm"
    COUNTRY = "country"
    REFERENCE_NUMBER = "reference_number"
    GOODS = "goods"


class DeclarationSourceAnchor(BaseModel):
    """Page, row, or line location supporting one declaration fact.

    Args:
        source_document: File name or logical document identifier.
        source_type: OCR/cache/excel/user source family.
        field_path: Stable declaration field key supported by the anchor.
        excerpt: Short source text shown to reviewers.
        page_number: One-based page number when available.
        row_number: One-based row number within the page or sheet when available.
        line_number: One-based normalized line number across the source text.
        table_id: OCR table or sheet identifier when available.
        confidence: Anchor confidence from 0.0 to 1.0.
        source_document_type: Document family that supplied this fact after
            packet triage/review.
        source_role: Document role that supplied this fact after
            packet triage/review.
        excerpt_hash: SHA-256 hash prefix for the excerpt, used in sanitized
            audit trails.
        authority_reason: Source-authority decision that selected or retained
            this fact.
        source_segment_id: Stable page-segment identifier when available.
        source_region: Stable page-local region label.
    """

    source_document: str = ""
    source_document_id: str = ""
    source_type: str = "ocr"
    field_path: str = ""
    excerpt: str = ""
    page_number: int | None = None
    row_number: int | None = None
    line_number: int | None = None
    table_id: str | None = None
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    source_document_type: DocumentType = DocumentType.UNKNOWN
    source_role: DocumentRole = DocumentRole.UNKNOWN
    excerpt_hash: str = ""
    authority_reason: str = ""
    source_segment_id: str = ""
    source_region: str = ""
    cell_ids: list[str] = Field(default_factory=list)
    observation_ids: list[str] = Field(default_factory=list)

    def to_provenance(self) -> EvidenceProvenance:
        """Convert the anchor into the shared evidence provenance contract.

        Returns:
            Evidence provenance with page, table, and line anchors preserved.
        """

        return EvidenceProvenance(
            source_document=self.source_document,
            source_document_id=self.source_document_id,
            source_type=self.source_type,
            field_path=self.field_path,
            excerpt=self.excerpt,
            page_number=self.page_number,
            table_id=self.table_id,
            row_number=self.row_number,
            line_number=self.line_number,
            source_segment_id=self.source_segment_id,
            source_region=self.source_region,
            cell_ids=self.cell_ids, observation_ids=self.observation_ids,
            confidence=self.confidence,
        )


class DeclarationMissingSourceWarning(BaseModel):
    """Warning that a declaration fact lacks an expected corroborating source.

    Args:
        field_key: Declaration field affected by the missing source.
        message: Reviewer-facing warning.
        expected_sources: Document families expected to support the fact.
        severity: Review severity.
        related_fact_keys: Existing fact keys related to the warning.
    """

    field_key: str
    message: str
    expected_sources: list[DocumentType] = Field(default_factory=list)
    severity: ReviewSeverity = "warning"
    related_fact_keys: list[str] = Field(default_factory=list)


class LogisticsFactRejection(BaseModel):
    """Rejected logistics candidate with a stable reason and source anchor.

    Args:
        field_key: Declaration field the candidate was barred from populating.
        candidate_value: Source value retained for human review.
        reason_code: Stable machine-readable rejection reason.
        anchor: Document/page/row evidence for the rejected candidate.
    """

    field_key: str
    candidate_value: str
    reason_code: str = Field(pattern=r"^[a-z][a-z0-9_]{0,95}$")
    anchor: DeclarationSourceAnchor


class DeclarationFact(BaseModel):
    """Single typed declaration fact with reviewable source anchors.

    Args:
        key: Stable declaration field key.
        category: Declaration fact family.
        value: JSON-compatible fact value.
        label: User-facing label.
        confidence: Extraction confidence from 0.0 to 1.0.
        anchors: Source anchors supporting the fact.
        material: Whether the fact can affect declaration completion.
        requires_confirmation: Whether a reviewer should confirm the fact.
        contradictions: Contradictions attached directly to this fact.
        missing_source_warnings: Missing-source warnings attached to this fact.
        notes: Reviewer-facing explanation.
    """

    key: str
    category: DeclarationFactCategory
    value: CustomsMetadataValue
    label: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    anchors: list[DeclarationSourceAnchor] = Field(default_factory=list)
    material: bool = False
    requires_confirmation: bool = False
    value_origin: FieldValueOrigin = FieldValueOrigin.PRINTED
    verification_status: FieldVerificationVerdict = FieldVerificationVerdict.NOT_CHECKED
    contradictions: list[str] = Field(default_factory=list)
    missing_source_warnings: list[DeclarationMissingSourceWarning] = Field(default_factory=list)
    notes: str = ""

    def to_evidence_fact(self) -> EvidenceFact:
        """Convert to the shared evidence fact contract.

        Returns:
            EvidenceFact with all anchors preserved as provenance records.
        """

        return EvidenceFact(
            key=self.key,
            value=self.value,
            label=self.label,
            confidence=self.confidence,
            provenance=[anchor.to_provenance() for anchor in self.anchors],
            material=self.material,
            requires_confirmation=self.requires_confirmation,
            notes=self.notes,
        )


class DeclarationAmountSemanticLevel(StrEnum):
    """Aggregation scope carried by an extracted monetary or packing value."""

    LINE = "line"
    SUBTOTAL = "subtotal"
    DOCUMENT_TOTAL = "document_total"
    PACKET_TOTAL = "packet_total"
    ADJUSTMENT = "adjustment"


class DeclarationAmountRecord(BaseModel):
    """One invoice amount with explicit aggregation scope and provenance.

    Args:
        record_id: Stable source-derived amount identifier.
        semantic_level: Whether the amount is a line, subtotal, document total,
            or packet total.
        amount: Extracted amount fact with source anchors.
        complete: Whether the source says the amount covers its stated scope.
        related_line_ids: Goods line identifiers represented by the amount.
        notes: Reviewer-facing scope explanation.
    """

    record_id: str = Field(min_length=1)
    semantic_level: DeclarationAmountSemanticLevel
    amount: DeclarationFact
    complete: bool = True
    related_line_ids: list[str] = Field(default_factory=list)
    notes: str = ""


class PackageContainerRow(BaseModel):
    """Package, mass, container, and marks facts linked to one source row.

    Args:
        row_id: Stable source-derived row identifier.
        semantic_level: Detail-row or aggregate scope stated by the source.
        container_number: Container identifier linked to this row.
        package_count: Package count linked to this row.
        package_type: Package type linked to this row.
        net_weight: Net mass linked to this row.
        gross_weight: Gross mass linked to this row.
        shipping_marks: Shipping marks linked to this row.
        complete: Whether the row contains enough facts for safe aggregation.
        notes: Reviewer-facing scope explanation.
    """

    row_id: str = Field(min_length=1)
    semantic_level: DeclarationAmountSemanticLevel = DeclarationAmountSemanticLevel.LINE
    container_number: DeclarationFact | None = None
    package_count: DeclarationFact | None = None
    package_type: DeclarationFact | None = None
    net_weight: DeclarationFact | None = None
    gross_weight: DeclarationFact | None = None
    weight_unit: DeclarationFact | None = None
    shipping_marks: DeclarationFact | None = None
    complete: bool = True
    notes: str = ""

    def facts(self) -> list[DeclarationFact]:
        """Return populated facts linked to this package row."""

        return _present_facts(
            self.container_number,
            self.package_count,
            self.package_type,
            self.net_weight,
            self.gross_weight,
            self.weight_unit,
            self.shipping_marks,
        )


class ShipmentDeclarationFacts(BaseModel):
    """Shipment-level declaration facts."""

    shipment_reference: DeclarationFact | None = None
    shipment_date: DeclarationFact | None = None
    route_summary: DeclarationFact | None = None

    def facts(self) -> list[DeclarationFact]:
        """Return populated shipment facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(
            self.shipment_reference,
            self.shipment_date,
            self.route_summary,
        )


class PartyDeclarationFacts(BaseModel):
    """Seller, buyer, declaration-party, and transport party facts."""

    seller: DeclarationFact | None = None
    buyer: DeclarationFact | None = None
    exporter: DeclarationFact | None = None
    importer: DeclarationFact | None = None
    declarant: DeclarationFact | None = None
    representative: DeclarationFact | None = None
    consignee: DeclarationFact | None = None
    shipper: DeclarationFact | None = None
    carrier: DeclarationFact | None = None

    def facts(self) -> list[DeclarationFact]:
        """Return populated party facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(
            self.seller,
            self.buyer,
            self.exporter,
            self.importer,
            self.declarant,
            self.representative,
            self.consignee,
            self.shipper,
            self.carrier,
        )


class PackageDeclarationFacts(BaseModel):
    """Package, quantity, and mass facts for the shipment."""

    package_count: DeclarationFact | None = None
    package_type: DeclarationFact | None = None
    gross_weight: DeclarationFact | None = None
    net_weight: DeclarationFact | None = None
    weight_unit: DeclarationFact | None = None
    rows: list[PackageContainerRow] = Field(default_factory=list)
    review_only_rows: list[PackageContainerRow] = Field(
        default_factory=list,
        description="Unlinked source rows retained for discrepancy review; excluded from declaration totals.",
    )

    def facts(self) -> list[DeclarationFact]:
        """Return populated package facts.

        Returns:
            Non-empty declaration facts.
        """

        facts = _present_facts(
            self.package_count,
            self.package_type,
            self.gross_weight,
            self.net_weight,
            self.weight_unit,
        )
        for row in self.rows:
            facts.extend(row.facts())
        return facts


class TransportDeclarationFacts(BaseModel):
    """Transport route, mode, carrier, equipment, and bill-of-lading facts."""

    mode: DeclarationFact | None = None
    route_from: DeclarationFact | None = None
    route_to: DeclarationFact | None = None
    carrier: DeclarationFact | None = None
    vessel_or_vehicle: DeclarationFact | None = None
    container_number: DeclarationFact | None = None
    container_numbers: list[DeclarationFact] = Field(default_factory=list)
    direct_transport: DeclarationFact | None = None
    bl_number: DeclarationFact | None = None
    voyage: DeclarationFact | None = None
    port_of_loading: DeclarationFact | None = None
    port_of_discharge: DeclarationFact | None = None
    place_of_receipt: DeclarationFact | None = None
    place_of_delivery: DeclarationFact | None = None
    route_legs: list[ShipmentRouteLeg] = Field(default_factory=list)

    def facts(self) -> list[DeclarationFact]:
        """Return populated transport facts.

        Returns:
            Non-empty declaration facts.
        """

        scalar_facts = _present_facts(
            self.mode,
            self.route_from,
            self.route_to,
            self.carrier,
            self.vessel_or_vehicle,
            self.container_number,
            self.direct_transport,
            self.bl_number,
            self.voyage,
            self.port_of_loading,
            self.port_of_discharge,
            self.place_of_receipt,
            self.place_of_delivery,
        )
        scalar_container_keys = (
            {
                (
                    str(self.container_number.value).strip().upper(),
                    self.container_number.anchors[0].source_document if self.container_number.anchors else "",
                )
            }
            if self.container_number is not None
            else set()
        )
        return [
            *scalar_facts,
            *(
                fact
                for fact in self.container_numbers
                if (
                    str(fact.value).strip().upper(),
                    fact.anchors[0].source_document if fact.anchors else "",
                )
                not in scalar_container_keys
            ),
        ]


class InvoiceDeclarationFacts(BaseModel):
    """Commercial invoice facts."""

    invoice_number: DeclarationFact | None = None
    invoice_date: DeclarationFact | None = None
    goods_value: DeclarationFact | None = None
    tax_amount: DeclarationFact | None = None
    total_amount: DeclarationFact | None = None
    amount_records: list[DeclarationAmountRecord] = Field(default_factory=list)

    def facts(self) -> list[DeclarationFact]:
        """Return populated invoice facts.

        Returns:
            Non-empty declaration facts.
        """

        facts = _present_facts(
            self.invoice_number,
            self.invoice_date,
            self.goods_value,
            self.tax_amount,
            self.total_amount,
        )
        facts.extend(record.amount for record in self.amount_records)
        return facts


class CurrencyDeclarationFacts(BaseModel):
    """Currency facts from amounts and currency labels."""

    transaction_currency: DeclarationFact | None = None
    freight_currency: DeclarationFact | None = None

    def facts(self) -> list[DeclarationFact]:
        """Return populated currency facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(self.transaction_currency, self.freight_currency)


class IncotermDeclarationFacts(BaseModel):
    """Incoterm code and named-place facts."""

    incoterm: DeclarationFact | None = None
    named_place: DeclarationFact | None = None

    def facts(self) -> list[DeclarationFact]:
        """Return populated incoterm facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(self.incoterm, self.named_place)


class CountryDeclarationFacts(BaseModel):
    """Country facts relevant to declaration routing and origin review."""

    origin_country: DeclarationFact | None = None
    dispatch_country: DeclarationFact | None = None
    destination_country: DeclarationFact | None = None
    seller_country: DeclarationFact | None = None
    buyer_country: DeclarationFact | None = None

    def facts(self) -> list[DeclarationFact]:
        """Return populated country facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(
            self.origin_country,
            self.dispatch_country,
            self.destination_country,
            self.seller_country,
            self.buyer_country,
        )


class ReferenceNumberDeclarationFacts(BaseModel):
    """Reference numbers used to connect declaration documents."""

    invoice_number: DeclarationFact | None = None
    order_number: DeclarationFact | None = None
    shipment_reference: DeclarationFact | None = None
    transport_reference: DeclarationFact | None = None
    container_number: DeclarationFact | None = None

    def facts(self) -> list[DeclarationFact]:
        """Return populated reference-number facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(
            self.invoice_number,
            self.order_number,
            self.shipment_reference,
            self.transport_reference,
            self.container_number,
        )


class DeclarationGoodsLine(BaseModel):
    """Typed facts for one extracted goods row.

    Args:
        line_id: Stable goods line identifier.
        description: Goods description fact.
        quantity: Quantity fact.
        unit: Unit fact.
        value: Line value fact.
        currency: Line currency fact.
        origin_country: Line origin country fact.
        hs_code: HS/CN/TARIC code fact when present.
        package_count: Package count fact linked to the goods row.
        supporting_facts: Additional classification or packing facts scoped to
            the row.
        source_candidate_ids: Stable extraction candidates used to build the row.
        observation_ids: Immutable source observations supporting the row.
        source_document_type: Document type where the row was found.
        confidence: Aggregate goods-row confidence.
        missing_source_warnings: Row-level missing-source warnings.
    """

    line_id: str
    description: DeclarationFact | None = None
    quantity: DeclarationFact | None = None
    unit: DeclarationFact | None = None
    value: DeclarationFact | None = None
    currency: DeclarationFact | None = None
    origin_country: DeclarationFact | None = None
    hs_code: DeclarationFact | None = None
    package_count: DeclarationFact | None = None
    supporting_facts: list["DeclarationFact"] = Field(default_factory=list)
    source_candidate_ids: list[str] = Field(default_factory=list)
    observation_ids: list[str] = Field(default_factory=list)
    source_document_type: DocumentType = DocumentType.UNKNOWN
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    missing_source_warnings: list[DeclarationMissingSourceWarning] = Field(default_factory=list)

    def facts(self) -> list[DeclarationFact]:
        """Return populated goods-line facts.

        Returns:
            Non-empty declaration facts.
        """

        return _present_facts(
            self.description,
            self.quantity,
            self.unit,
            self.value,
            self.currency,
            self.origin_country,
            self.hs_code,
            self.package_count,
            *self.supporting_facts,
        )


class GoodsDeclarationFacts(BaseModel):
    """Collection of extracted goods lines."""

    lines: list[DeclarationGoodsLine] = Field(default_factory=list)

    def facts(self) -> list[DeclarationFact]:
        """Return all populated goods facts.

        Returns:
            Non-empty goods facts across all lines.
        """

        facts: list[DeclarationFact] = []
        for line in self.lines:
            facts.extend(line.facts())
        return facts


class CertificateOriginGoodsRow(BaseModel):
    """Goods row extracted from a non-preferential origin certificate.

    Args:
        origin_country: Product-origin country printed for the row.
        description: Goods description printed for the row.
        quantity: Exact numeric quantity printed for the row.
        unit: Quantity unit printed for the row.
        document_hs_code: Supplier/authority-printed HS or CN candidate.
        certificate_reference: Certificate number or reference.
        issuing_authority: Issuing chamber or competent authority.
        invoice_reference: Invoice number cited by the certificate.
        package_count: Number of packages linked to the certificate row.
        package_form: Package form printed for the row.
        net_weight: Net weight printed for the row.
        gross_weight: Gross weight printed for the row.
        weight_unit: Unit applying to the row weights.
        source_provenance: Page/table/row anchors supporting the row.
        confidence: Aggregate extraction confidence.
    """

    origin_country: str | None = None
    description: str = ""
    quantity: Decimal | None = None
    unit: str | None = None
    document_hs_code: str | None = None
    certificate_reference: str | None = None
    issuing_authority: str | None = None
    invoice_reference: str | None = None
    package_count: Decimal | None = Field(default=None, ge=0)
    package_form: str | None = None
    net_weight: Decimal | None = Field(default=None, ge=0)
    gross_weight: Decimal | None = Field(default=None, ge=0)
    weight_unit: str | None = None
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


class TechnicalAnalysisRow(BaseModel):
    """One analyte/result row from a COA or quality certificate.

    Args:
        product_description: Product description linked to the analysis row.
        analyte: Substance, component, or property tested.
        result: Result exactly as reported, including comparators when present.
        unit: Unit printed for the result.
        method: Test or calculation method.
        specification: Acceptance range or product specification.
        lot_batch_number: Lot or batch that the row describes.
        source_provenance: Page/table/row anchors supporting the row.
        confidence: Aggregate extraction confidence.
    """

    product_description: str = ""
    analyte: str
    result: str
    unit: str | None = None
    method: str | None = None
    specification: str | None = None
    lot_batch_number: str | None = None
    source_provenance: list[EvidenceProvenance] = Field(default_factory=list)
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)


class DeclarationFactBundle(BaseModel):
    """Typed declaration facts extracted from the shipment document bundle.

    Args:
        shipment: Shipment-level facts.
        parties: Party facts.
        packages: Package and mass facts.
        transport: Transport facts.
        invoice: Invoice facts.
        currencies: Currency facts.
        incoterms: Incoterm facts.
        countries: Country facts.
        reference_numbers: Reference-number facts.
        goods: Goods row facts.
        certificate_goods_rows: Goods rows preserved from origin certificates.
        technical_analysis_rows: COA/quality analyte rows used as technical evidence.
        alternatives: Non-selected source facts retained for review.
        conflicts: Contradictions detected across declaration facts.
        missing_source_warnings: Missing-source warnings across declaration facts.
    """

    shipment: ShipmentDeclarationFacts = Field(default_factory=ShipmentDeclarationFacts)
    parties: PartyDeclarationFacts = Field(default_factory=PartyDeclarationFacts)
    packages: PackageDeclarationFacts = Field(default_factory=PackageDeclarationFacts)
    transport: TransportDeclarationFacts = Field(default_factory=TransportDeclarationFacts)
    invoice: InvoiceDeclarationFacts = Field(default_factory=InvoiceDeclarationFacts)
    currencies: CurrencyDeclarationFacts = Field(default_factory=CurrencyDeclarationFacts)
    incoterms: IncotermDeclarationFacts = Field(default_factory=IncotermDeclarationFacts)
    countries: CountryDeclarationFacts = Field(default_factory=CountryDeclarationFacts)
    reference_numbers: ReferenceNumberDeclarationFacts = Field(default_factory=ReferenceNumberDeclarationFacts)
    goods: GoodsDeclarationFacts = Field(default_factory=GoodsDeclarationFacts)
    certificate_goods_rows: list[CertificateOriginGoodsRow] = Field(default_factory=list)
    technical_analysis_rows: list[TechnicalAnalysisRow] = Field(default_factory=list)
    alternatives: list[DeclarationFact] = Field(default_factory=list)
    logistics_rejections: list[LogisticsFactRejection] = Field(default_factory=list)
    conflicts: list[EvidenceConflict] = Field(default_factory=list)
    missing_source_warnings: list[DeclarationMissingSourceWarning] = Field(default_factory=list)

    def all_facts(self) -> list[DeclarationFact]:
        """Return every extracted declaration fact.

        Returns:
            Flattened list of all populated declaration facts.
        """

        facts: list[DeclarationFact] = []
        for group in (
            self.shipment,
            self.parties,
            self.packages,
            self.transport,
            self.invoice,
            self.currencies,
            self.incoterms,
            self.countries,
            self.reference_numbers,
            self.goods,
        ):
            facts.extend(group.facts())
        return facts


def _present_facts(*facts: DeclarationFact | None) -> list[DeclarationFact]:
    """Return non-empty declaration facts preserving input order."""

    return [fact for fact in facts if fact is not None]


class InsuranceAmountSemanticLevel(StrEnum):
    """Economic meaning of an amount printed on an insurance document."""

    INSURED_VALUE = "insured_value"
    PREMIUM_OR_COST = "premium_or_cost"


class InsuranceCoverageStatus(StrEnum):
    """Whether an insurance document states coverage or a not-insured declaration."""

    COVERED = "covered"
    NOT_INSURED = "not_insured"
    UNKNOWN = "unknown"


class InsuranceInclusionDecision(StrEnum):
    """Human-reviewed treatment of an insurance premium in valuation."""

    PENDING = "pending"
    INCLUDE = "include"
    EXCLUDE = "exclude"
    ALREADY_INCLUDED = "already_included"


class InsuranceMonetaryFact(BaseModel):
    """One insurance amount with explicit semantics and review state.

    Args:
        amount: Source-backed monetary fact.
        currency: Normalized source currency.
        semantic_level: Whether the amount is insured value or premium/cost.
        inclusion_decision: Explicit reviewer treatment; insured values can
            never be marked for inclusion.
        reviewer_command_id: Audit command authorizing a non-pending decision.
    """

    model_config = ConfigDict(validate_assignment=True)

    amount: EvidenceFact
    currency: str = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    semantic_level: InsuranceAmountSemanticLevel
    inclusion_decision: InsuranceInclusionDecision = InsuranceInclusionDecision.PENDING
    reviewer_command_id: str | None = None

    @model_validator(mode="after")
    def validate_inclusion_boundary(self) -> "InsuranceMonetaryFact":
        """Reject unaudited or semantically invalid inclusion decisions."""

        if self.inclusion_decision is not InsuranceInclusionDecision.PENDING and not self.reviewer_command_id:
            raise ValueError("reviewed insurance inclusion decision requires reviewer_command_id")
        if (
            self.semantic_level is InsuranceAmountSemanticLevel.INSURED_VALUE
            and self.inclusion_decision is InsuranceInclusionDecision.INCLUDE
        ):
            raise ValueError("insured value cannot be included as insurance premium or cost")
        if not self.amount.provenance:
            raise ValueError("insurance monetary fact requires source provenance")
        return self


class InsuranceEvidence(BaseModel):
    """Typed facts extracted from one insurance certificate or policy."""

    insured_value: InsuranceMonetaryFact | None = None
    premium_or_cost: InsuranceMonetaryFact | None = None
    coverage_status: InsuranceCoverageStatus = InsuranceCoverageStatus.UNKNOWN
    coverage_start: EvidenceFact | None = None
    invoice_reference: EvidenceFact | None = None
    shipment_reference: EvidenceFact | None = None
    insured_party: EvidenceFact | None = None
    goods_description: EvidenceFact | None = None
    route_from: EvidenceFact | None = None
    route_to: EvidenceFact | None = None

    def facts(self) -> list[EvidenceFact]:
        """Return all source facts carried by this insurance record."""

        facts = [
            self.coverage_start,
            self.invoice_reference,
            self.shipment_reference,
            self.insured_party,
            self.goods_description,
            self.route_from,
            self.route_to,
        ]
        if self.insured_value is not None:
            facts.append(self.insured_value.amount)
        if self.premium_or_cost is not None:
            facts.append(self.premium_or_cost.amount)
        return [fact for fact in facts if fact is not None]


class ValuationEvidence(BaseModel):
    """Valuation-related facts extracted from shipment documents."""

    goods_value: EvidenceFact | None = None
    incoterm: EvidenceFact | None = None
    named_place: EvidenceFact | None = None
    freight_amounts: list[EvidenceFact] = Field(default_factory=list)
    insurance_amounts: list[EvidenceFact] = Field(default_factory=list)
    insurance_documents: list[InsuranceEvidence] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


class DocumentOriginEvidence(BaseModel):
    """Origin-related facts extracted from shipment documents."""

    proofs: list[OriginEvidence] = Field(default_factory=list)
    claimed_origin: EvidenceFact | None = None
    dispatch_country: EvidenceFact | None = None
    proof_type: EvidenceFact | None = None
    supplier_declaration: EvidenceFact | None = None
    origin_needs_review: list[EvidenceFact] = Field(default_factory=list)
    invalid_country_codes: list[EvidenceFact] = Field(default_factory=list)
    bom_facts: list[EvidenceFact] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


class TransportEvidence(BaseModel):
    """Transport-route and freight-cost evidence from shipment documents."""

    route_from: EvidenceFact | None = None
    route_to: EvidenceFact | None = None
    freight_amounts: list[EvidenceFact] = Field(default_factory=list)
    direct_transport_hints: list[EvidenceFact] = Field(default_factory=list)


class FactRoutingSummary(BaseModel):
    """Safe aggregate metadata for declaration fact routing.

    Args:
        extracted_count: Count of extracted declaration facts, including
            retained alternatives.
        applied_count: Count of facts applied to canonical declaration fields.
        suppressed_count: Count of extracted facts or source links retained for
            review but not applied to the canonical fields.
        blocker_count: Count of missing-source or contradiction blockers.
        blocker_resolved_count: Count of blockers explicitly resolved by a
            reviewer or source-routing policy.
        source_document_count: Count of documents participating in routing.
        linked_supporting_document_count: Count of supporting documents linked
            to the primary goods document.
    """

    extracted_count: int = Field(default=0, ge=0)
    applied_count: int = Field(default=0, ge=0)
    suppressed_count: int = Field(default=0, ge=0)
    blocker_count: int = Field(default=0, ge=0)
    blocker_resolved_count: int = Field(default=0, ge=0)
    source_document_count: int = Field(default=0, ge=0)
    linked_supporting_document_count: int = Field(default=0, ge=0)

    def telemetry_metadata(self) -> dict[str, int]:
        """Return low-cardinality scalar telemetry metadata.

        Returns:
            Metadata fields suitable for declaration step telemetry.
        """

        return {
            "fact_routing_extracted_count": self.extracted_count,
            "fact_routing_applied_count": self.applied_count,
            "fact_routing_suppressed_count": self.suppressed_count,
            "fact_routing_blocker_count": self.blocker_count,
            "fact_routing_blocker_resolved_count": self.blocker_resolved_count,
            "fact_routing_source_document_count": self.source_document_count,
            "fact_routing_linked_supporting_document_count": self.linked_supporting_document_count,
        }


class PrimaryInvoiceScopeSegment(BaseModel):
    """One document segment included in the selected primary invoice scope.

    Args:
        document_id: Immutable document or segment identity used for authority.
        filename: Segment or document filename used for presentation.
        parent_filename: Parent uploaded file for bundled packets.
        page_range: One-based page numbers included in this segment.
        document_type: Confirmed or detected document family.
        role: Confirmed or detected downstream role.
        included_for: Why this segment belongs to the primary invoice scope.
    """

    document_id: str = ""
    filename: str
    parent_filename: str = ""
    page_range: list[int] = Field(default_factory=list)
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    included_for: Literal[
        "primary_invoice",
        "invoice_continuation",
        "valuation_adjustment",
    ] = "invoice_continuation"


class PrimaryInvoiceScope(BaseModel):
    """Selected primary commercial invoice and same-parent invoice segments.

    Args:
        parent_filename: Parent uploaded document containing the primary invoice.
        selected_primary_document: Segment selected as the leading commercial
            invoice for goods extraction.
        included_segments: Primary, continuation, and valuation-adjustment
            segments within the same parent invoice scope.
    """

    parent_filename: str = ""
    selected_primary_document: str = ""
    included_segments: list[PrimaryInvoiceScopeSegment] = Field(default_factory=list)


class TechnicalRecoveryAttempt(BaseModel):
    """One bounded recovery attempt per content and extractor identity."""
    identity: str
    source_document: str
    status: Literal["attempted", "recovered", "no_facts", "failed"] = "attempted"
    absent_fields: list[str] = Field(default_factory=list)


class DocumentBundle(BaseModel):
    """Reconciled document intelligence bundle used before customs processing.

    Args:
        bundle_id: Stable bundle identifier.
        documents: Per-document type/role records.
        document_links: Detected relationships between uploaded documents.
        primary_goods_document: File name selected as primary goods document.
        primary_invoice_scope: Parent invoice scope containing selected
            commercial invoice and same-parent continuations or adjustments.
        supporting_documents: Supporting document file names.
        goods_candidates: Potential classifiable goods lines.
        merged_goods_candidates: Deduplicated shipment-level goods lines.
        invoice_line_extraction: Strategy diagnostics for goods line extraction.
        valuation_evidence: Valuation evidence separated from goods candidates.
        origin_evidence: Origin evidence separated from goods candidates.
        transport_evidence: Transport and freight evidence.
        supporting_evidence_store: Typed review store for supporting-document
            facts and candidates that must not auto-create goods rows.
        prior_customs_outputs: Prepared declaration/calculation values retained
            only for source-vs-prior-vs-system comparison.
        declaration_facts: Structured declaration facts with source anchors.
        missing_information: Shipment-level missing fields.
        conflicts: Contradictory evidence requiring review.
        confirmation_requests: Material facts requiring user confirmation.
        field_verifications: Material field verifier batches retained for audit.
        extraction_run_traces: Append-only PII-safe schema extraction attempts.
        schema_extraction_results: Versioned value-plus-coverage artifacts.
    """

    technical_recovery_attempts: list[TechnicalRecoveryAttempt] = Field(default_factory=list)
    bundle_id: str = ""
    documents: list[DocumentRecord] = Field(default_factory=list)
    document_links: list[DocumentLink] = Field(default_factory=list)
    entity_graph: PacketEntityGraph = Field(default_factory=PacketEntityGraph)
    primary_goods_document: str | None = None
    primary_goods_document_id: str | None = None
    primary_invoice_scope: PrimaryInvoiceScope | None = None
    supporting_documents: list[str] = Field(default_factory=list)
    goods_candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    merged_goods_candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    invoice_line_extraction: InvoiceLineExtractionResult = Field(default_factory=InvoiceLineExtractionResult)
    valuation_evidence: ValuationEvidence = Field(default_factory=ValuationEvidence)
    origin_evidence: DocumentOriginEvidence = Field(default_factory=DocumentOriginEvidence)
    transport_evidence: TransportEvidence = Field(default_factory=TransportEvidence)
    supporting_evidence_store: SupportingDocumentEvidenceStore = Field(default_factory=SupportingDocumentEvidenceStore)
    prior_customs_outputs: list[PriorCustomsOutputComparison] = Field(default_factory=list)
    declaration_facts: DeclarationFactBundle = Field(default_factory=DeclarationFactBundle)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[EvidenceConflict] = Field(default_factory=list)
    confirmation_requests: list[ConfirmationRequest] = Field(default_factory=list)
    field_verifications: list[FieldVerificationBatch] = Field(default_factory=list)
    extraction_run_traces: list[ExtractionRunTrace] = Field(default_factory=list)
    schema_extraction_results: list[SchemaExtractionResult] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_unique_extraction_run_ids(self) -> "DocumentBundle":
        run_ids = [trace.run_id for trace in self.extraction_run_traces]
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("extraction_run_traces must have unique run_id values")
        result_ids = [
            (
                result.run_id or result.content_sha256,
                result.document_id,
                result.segment_id,
                result.extractor_profile_version,
            )
            for result in self.schema_extraction_results
        ]
        if len(result_ids) != len(set(result_ids)):
            raise ValueError("schema_extraction_results must have unique identities")
        return self

    def approved_entity_links(self) -> list[EntityGraphLink]:
        """Return only evidence/reviewer-approved entity links for adapters."""

        return self.entity_graph.approved_links()

    def approved_charge_allocations(self) -> list[ChargeAllocationResult]:
        """Return only deterministic approved allocations for valuation."""

        return [item for item in self.entity_graph.charge_allocations if item.decision.value == "approved"]

    def transaction_evidence_scope(
        self,
        transaction_entity_id: str,
    ) -> TransactionEvidenceScope:
        """Return approved and ambiguous evidence for one selected transaction."""

        return build_transaction_evidence_scope(
            self.entity_graph,
            transaction_entity_id,
        )

    def approved_charge_allocations_for_transaction(
        self,
        transaction_entity_id: str,
    ) -> list[ChargeAllocationResult]:
        """Return allocations whose charge and targets belong to one transaction."""

        scope = self.transaction_evidence_scope(transaction_entity_id)
        if not scope.ready:
            return []
        consumable = set(scope.consumable_entity_ids)
        return [
            item
            for item in self.approved_charge_allocations()
            if item.charge_entity_id in consumable
            and item.allocations
            and all(allocation.target_entity_id in consumable for allocation in item.allocations)
        ]

    def fact_routing_summary(self) -> FactRoutingSummary:
        """Return safe aggregate metadata for fact routing observability.

        Returns:
            Counts for extracted/applied/suppressed facts and routing blockers.
        """

        applied_facts = self.declaration_facts.all_facts()
        suppressed_count = len(self.declaration_facts.alternatives)
        suppressed_count += sum(1 for link in self._resolved_entity_graph().links if link.decision.value != "approved")
        blocker_count = (
            len(self.declaration_facts.missing_source_warnings)
            + len(self.declaration_facts.conflicts)
            + len(self.missing_information)
            + len(self.conflicts)
        )
        linked_supporting_document_count = len(self.linked_supporting_documents(DocumentEvidenceUse.ORIGIN))
        return FactRoutingSummary(
            extracted_count=len(applied_facts) + len(self.declaration_facts.alternatives),
            applied_count=len(applied_facts),
            suppressed_count=suppressed_count,
            blocker_count=blocker_count,
            blocker_resolved_count=0,
            source_document_count=len(self.documents),
            linked_supporting_document_count=linked_supporting_document_count,
        )

    @staticmethod
    def _record_source_key(record: DocumentRecord) -> str:
        """Return one record's immutable authority key or legacy display key."""

        return record.document_id or record.segment_id or record.filename

    def _record_for_provenance(
        self,
        provenance: EvidenceProvenance,
    ) -> DocumentRecord | None:
        """Resolve provenance by stable identity, with unique legacy fallback."""

        stable_source_ids = tuple(
            source_id
            for source_id in (
                provenance.source_document_id,
                provenance.source_segment_id,
            )
            if source_id
        )
        if stable_source_ids:
            resolved_records: list[DocumentRecord] = []
            for source_id in stable_source_ids:
                matches = [record for record in self.documents if source_id in {record.document_id, record.segment_id}]
                if len(matches) != 1:
                    return None
                resolved_records.append(matches[0])
            first_record = resolved_records[0]
            if any(record is not first_record for record in resolved_records[1:]):
                return None
            return first_record
        matches = [
            record
            for record in self.documents
            if provenance.source_document
            and provenance.source_document == record.filename
            and not (record.document_id or record.segment_id)
        ]
        return matches[0] if len(matches) == 1 else None

    def _record_for_candidate_provenance(
        self,
        provenance: EvidenceProvenance,
    ) -> DocumentRecord | None:
        """Resolve candidate provenance at the legacy extraction boundary.

        Historical bundles selected their primary invoice by display filename
        before candidate provenance carried immutable IDs. Such provenance may
        be migrated only when the bundle still has filename-only primary scope
        and exactly one packet record owns the display name.
        """

        record = self._record_for_provenance(provenance)
        if record is not None:
            return record
        if provenance.source_document_id or provenance.source_segment_id:
            return None
        if not self.primary_goods_document or self.primary_goods_document_id:
            return None
        if self.primary_invoice_scope is not None and any(
            segment.document_id for segment in self.primary_invoice_scope.included_segments
        ):
            return None
        matches = [record for record in self.documents if record.filename == provenance.source_document]
        return matches[0] if provenance.source_document and len(matches) == 1 else None

    def _primary_invoice_source_keys(self) -> set[str]:
        """Return stable primary/scope invoice keys without ambiguous aliases."""

        keys: set[str] = set()
        if self.primary_goods_document_id:
            keys.add(self.primary_goods_document_id)
        elif self.primary_goods_document:
            primary_id = self._document_id_for_display_name(self.primary_goods_document)
            if primary_id:
                keys.add(primary_id)
        if self.primary_invoice_scope is not None:
            keys.update(
                segment.document_id
                for segment in self.primary_invoice_scope.included_segments
                if segment.document_id and segment.included_for != "valuation_adjustment"
            )
        for filename in self.primary_invoice_scope_documents(include_adjustments=False):
            document_id = self._document_id_for_display_name(filename)
            if document_id:
                keys.add(document_id)
                continue
            matches = [
                record
                for record in self.documents
                if record.filename == filename and not (record.document_id or record.segment_id)
            ]
            if len(matches) == 1:
                keys.add(filename)
        return keys

    def primary_extraction_candidates(self) -> list[GoodsLineCandidate]:
        """Return goods candidates that are authoritative for declaration rows.

        Returns:
            Goods candidates from the selected primary goods document when one is
            available; otherwise all shipment-level candidates so single
            support-document fallback review remains possible.
        """

        source_candidates = self.merged_goods_candidates or self.goods_candidates
        if not self.primary_goods_document and not self.primary_goods_document_id:
            return list(source_candidates)
        primary_source_keys = self._primary_invoice_source_keys()

        primary_candidates = [
            candidate
            for candidate in source_candidates
            if any(
                (record := self._record_for_candidate_provenance(provenance)) is not None
                and self._record_source_key(record) in primary_source_keys
                for provenance in candidate.provenance
            )
        ]
        if primary_candidates:
            return primary_candidates

        return [
            candidate
            for candidate in self.goods_candidates
            if any(
                (record := self._record_for_candidate_provenance(provenance)) is not None
                and self._record_source_key(record) in primary_source_keys
                for provenance in candidate.provenance
            )
        ]

    def primary_invoice_scope_documents(
        self,
        *,
        include_adjustments: bool = True,
    ) -> list[str]:
        """Return document names included in the primary invoice scope.

        Args:
            include_adjustments: Whether credit-note or valuation-adjustment
                segments should be returned with commercial-invoice segments.

        Returns:
            Stable list of scoped document names.
        """

        if self.primary_invoice_scope is None:
            return [self.primary_goods_document] if self.primary_goods_document else []
        names: list[str] = []
        for segment in self.primary_invoice_scope.included_segments:
            if not include_adjustments and segment.included_for == "valuation_adjustment":
                continue
            if segment.filename and segment.filename not in names:
                names.append(segment.filename)
        if self.primary_goods_document and self.primary_goods_document not in names:
            names.insert(0, self.primary_goods_document)
        return names

    def _candidate_is_goods_value_eligible(
        self,
        candidate: GoodsLineCandidate,
    ) -> bool:
        """Return whether a candidate may feed transaction-value extraction.

        Args:
            candidate: Goods candidate with document type and provenance.

        Returns:
            True when the source document is not explicitly review-only or
            disallowed for primary goods value.
        """

        ineligible_types = {
            DocumentType.CREDIT_NOTE,
            DocumentType.FREIGHT_INVOICE,
            DocumentType.SERVICE_INVOICE,
            DocumentType.NOTICE_OF_ARRIVAL,
            DocumentType.DISPATCH_INSTRUCTION,
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentType.TARIFF_NOTICE,
            DocumentType.PRIOR_CUSTOMS_CALCULATION,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentType.CERTIFICATE_OF_QUALITY,
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.HEALTH_CERTIFICATE,
            DocumentType.TECHNICAL_SHEET,
            DocumentType.CERTIFICATE,
            DocumentType.PAYMENT_ORDER,
            DocumentType.RULES_OR_GUIDANCE,
            DocumentType.INSTRUCTION_PAGE,
            DocumentType.OTHER,
            DocumentType.UNKNOWN,
        }

        source_records_by_key: dict[str, DocumentRecord] = {}
        has_source_reference = False
        for provenance in candidate.provenance:
            provenance_has_source = bool(
                provenance.source_document_id or provenance.source_segment_id or provenance.source_document
            )
            has_source_reference = has_source_reference or provenance_has_source
            record = self._record_for_candidate_provenance(provenance)
            if provenance_has_source and record is None:
                return False
            if record is not None:
                source_records_by_key[self._record_source_key(record)] = record
        source_records = list(source_records_by_key.values())
        if not source_records:
            if has_source_reference:
                return False
            return candidate.source_document_type not in ineligible_types

        primary_source_keys = self._primary_invoice_source_keys()
        if any(
            record.document_type == DocumentType.COMMERCIAL_INVOICE
            and record.role != DocumentRole.IGNORE
            and (
                record.role == DocumentRole.PRIMARY_GOODS_INVOICE
                or self._record_source_key(record) in primary_source_keys
            )
            for record in source_records
        ):
            return True
        for record in source_records:
            if record.document_type in ineligible_types:
                return False
            if record.role == DocumentRole.IGNORE:
                return False
            if (
                record.document_type == DocumentType.COMMERCIAL_INVOICE
                and record.role != DocumentRole.PRIMARY_GOODS_INVOICE
                and self._record_source_key(record) not in primary_source_keys
            ):
                return False
        return True

    def extraction_items(self) -> list[dict[str, object]]:
        """Convert goods candidates to legacy extraction item dictionaries.

        Returns:
            Item dictionaries accepted by the current batch processor.
        """

        items: list[dict[str, object]] = []
        source_candidates = [
            candidate
            for candidate in self.primary_extraction_candidates()
            if self._candidate_is_goods_value_eligible(candidate)
        ]
        for candidate in source_candidates:
            items.append(
                {
                    "description": candidate.description,
                    "value": candidate.value,
                    "currency": candidate.currency if candidate.value is not None else "",
                    "incoterm": None,
                    "origin_country": candidate.origin_country,
                    "extraction_confidence": candidate.confidence,
                    "source_provenance": list(candidate.provenance),
                    "missing_information": list(candidate.missing_information),
                    "manual_signoff_required": candidate.requires_confirmation or bool(candidate.missing_information),
                }
            )
        return items

    def origin_supporting_context(self) -> dict[str, object]:
        """Convert document evidence to the batch-origin supporting context.

        Returns:
            Dictionary accepted by
            customs_assistant.batch.origin.build_ocr_fields_from_context().
        """

        return self._origin_supporting_context_for_sources(None)

    def origin_supporting_context_for_primary(self) -> dict[str, object]:
        """Return origin context limited to primary-linked evidence.

        Returns:
            Dictionary accepted by the batch origin bridge. When no primary
            commercial invoice is known, falls back to the full context so
            single-document review behavior is preserved.
        """

        if not self.primary_goods_document and not self.primary_goods_document_id:
            return self.origin_supporting_context()
        primary_name = self.primary_goods_document
        primary_id = self.primary_goods_document_id or (
            self._document_id_for_display_name(primary_name) if primary_name else None
        )
        source_keys = {primary_id} if primary_id is not None else set()
        for link in self._resolved_entity_graph().approved_links():
            if primary_id is None:
                break
            if link.target_entity_id != primary_id:
                continue
            if not {
                DocumentEvidenceUse.ORIGIN.value,
                DocumentEvidenceUse.TRANSPORT.value,
            } & set(link.usable_for):
                continue
            source_keys.add(link.source_entity_id)
        context = self._origin_supporting_context_for_sources(source_keys)
        excluded_notes = self.excluded_supporting_document_notes()
        if excluded_notes:
            context["excluded_supporting_documents"] = excluded_notes
        corroboration_notes = self.upstream_origin_corroboration_notes()
        if corroboration_notes:
            context["origin_corroboration"] = corroboration_notes
        return context

    def origin_supporting_context_for_documents(
        self,
        source_documents: set[str],
    ) -> dict[str, object]:
        """Return origin context limited to explicit source documents.

        Args:
            source_documents: Source document names allowed to contribute
                origin evidence.

        Returns:
            Origin context filtered to the supplied document names.

        Raises:
            None.
        """

        source_keys: set[str] = set()
        known_ids = {key for record in self.documents for key in (record.document_id, record.segment_id) if key}
        for source in source_documents:
            if source in known_ids:
                source_keys.add(source)
                continue
            document_id = self._document_id_for_display_name(source)
            if document_id:
                source_keys.add(document_id)
                continue
            matches = [
                record
                for record in self.documents
                if record.filename == source and not (record.document_id or record.segment_id)
            ]
            if len(matches) == 1:
                source_keys.add(source)
        return self._origin_supporting_context_for_sources(source_keys)

    def linked_supporting_documents(
        self,
        usable_for: DocumentEvidenceUse | None = None,
    ) -> list[str]:
        """Return supporting document names for optional workflow use.

        Args:
            usable_for: Optional workflow filter. Domain-filtered calls return
                approved links only. The legacy unfiltered call also exposes
                stable same-upload segments for review-context extraction.

        Returns:
            File names for supporting documents linked to the primary goods
            document and usable by the requested workflow. Unfiltered
            same-upload candidates remain review-only and must not be treated
            as approved origin, valuation, or classification evidence.
        """

        if not self.primary_goods_document:
            return []
        primary_id = self.primary_goods_document_id
        if primary_id is None:
            return []
        if usable_for is None:
            return self.review_context_supporting_documents()
        documents: list[str] = []
        for link in self._resolved_entity_graph().approved_links():
            if link.target_entity_id != primary_id:
                continue
            if usable_for.value not in link.usable_for:
                continue
            filename = self._display_name_for_document_id(link.source_entity_id)
            if filename and filename not in documents:
                documents.append(filename)
        return documents

    def review_context_supporting_documents(self) -> list[str]:
        """Return approved links plus stable same-upload review candidates.

        This adapter is intentionally limited to reviewer/support-context
        extraction. A candidate is surfaced only when both graph endpoints
        uniquely resolve by immutable segment identity to authoritative,
        disjoint segments of the same uploaded file. Domain adapters must call
        :meth:`linked_supporting_documents` with ``usable_for`` so they consume
        approved links only.
        """

        primary_id = self.primary_goods_document_id
        if not self.primary_goods_document or primary_id is None:
            return []
        documents: list[str] = []
        for link in self._resolved_entity_graph().links:
            if link.target_entity_id != primary_id:
                continue
            if link.decision.value != "approved" and not self._is_stable_same_upload_review_link(link):
                continue
            filename = self._display_name_for_document_id(link.source_entity_id)
            if filename and filename not in documents:
                documents.append(filename)
        return documents

    def _is_stable_same_upload_review_link(self, link: EntityGraphLink) -> bool:
        """Return whether a candidate is safe to expose as review context."""

        if (
            link.decision.value != "candidate"
            or link.link_type != "possible_supporting_document"
            or set(link.usable_for) != {DocumentEvidenceUse.REVIEW_ONLY.value}
        ):
            return False
        primary_matches = [
            record
            for record in self.documents
            if link.target_entity_id in {record.document_id, record.segment_id}
        ]
        supporting_matches = [
            record
            for record in self.documents
            if link.source_entity_id in {record.document_id, record.segment_id}
        ]
        if len(primary_matches) != 1 or len(supporting_matches) != 1:
            return False
        primary = primary_matches[0]
        supporting = supporting_matches[0]
        if (
            not primary.segment_id
            or not supporting.segment_id
            or not primary.page_range
            or not supporting.page_range
            or primary.source_file_id is None
            or primary.source_file_id != supporting.source_file_id
            or not primary.parent_filename
            or primary.parent_filename != supporting.parent_filename
            or set(primary.page_range) & set(supporting.page_range)
        ):
            return False
        return (
            primary.document_type is DocumentType.COMMERCIAL_INVOICE
            and primary.role is DocumentRole.PRIMARY_GOODS_INVOICE
            and primary.segment_authority is SegmentEvidenceAuthority.DECLARATION_SOURCE
            and supporting.role not in {
                DocumentRole.PRIMARY_GOODS_INVOICE,
                DocumentRole.IGNORE,
                DocumentRole.UNKNOWN,
            }
            and supporting.segment_authority is SegmentEvidenceAuthority.SUPPORTING_SOURCE
        )

    def upstream_origin_corroboration_notes(self) -> list[str]:
        """Return upstream origin facts retained as corroboration.

        Returns:
            Reviewer-facing notes for upstream origin evidence that may support
            review but must not drive product-origin selection by itself.
        """

        primary_id = self.primary_goods_document_id
        upstream_documents = {
            link.source_entity_id
            for link in self._resolved_entity_graph().links
            if link.decision.value != "rejected"
            if link.target_entity_id == primary_id
            and link.shipment_linkage == DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN.value
            and DocumentEvidenceUse.ORIGIN.value in link.usable_for
        }
        if not upstream_documents:
            return []

        notes: list[str] = []
        for fact in self.origin_evidence.origin_needs_review:
            if not self._fact_has_allowed_source(fact, upstream_documents):
                continue
            value = self._fact_value_text(fact)
            citation = self._fact_citation(fact)
            if value and citation:
                notes.append(f"Upstream origin corroboration from {citation}: {value}.")
            elif value:
                notes.append(f"Upstream origin corroboration: {value}.")
        return notes

    def excluded_supporting_document_notes(self) -> list[str]:
        """Return reviewer-facing notes for excluded support documents.

        Returns:
            Short notes explaining why uploaded documents were not consumed by
            classification, origin, or valuation.
        """

        notes: list[str] = []
        graph = self._resolved_entity_graph()
        for link in graph.links:
            if link.decision.value == "approved":
                continue
            reason = "; ".join(link.exclusion_reasons) or "relationship requires review"
            filename = self._display_name_for_document_id(link.source_entity_id) or "Unknown document"
            notes.append(f"{filename} was not applied: {reason}.")
        for issue in graph.migration_issues:
            note = f"{issue.filename} was not applied: {issue.message}"
            if note not in notes:
                notes.append(note)
        return notes

    def _resolved_entity_graph(self) -> PacketEntityGraph:
        """Migrate historical storage once at the compatibility read boundary."""

        if self.entity_graph.links or self.entity_graph.migration_issues or not self.document_links:
            return self.entity_graph
        from customs_assistant.batch.document_intelligence.legacy_link_migration import (
            migrate_legacy_document_links,
        )

        return migrate_legacy_document_links(
            packet_id=self.bundle_id or "legacy-unscoped-packet",
            tenant_id=self.entity_graph.tenant_id or "unscoped",
            records=self.documents,
            links=self.document_links,
        ).graph

    def _document_id_for_display_name(self, filename: str) -> str | None:
        """Resolve display metadata only when it maps to one stable document ID."""

        matches = [record.document_id or record.segment_id for record in self.documents if record.filename == filename]
        matches = [item for item in matches if item]
        return matches[0] if len(matches) == 1 else None

    def _display_name_for_document_id(self, document_id: str) -> str | None:
        """Return presentation metadata for one stable graph document identity."""

        matches = [
            record.filename for record in self.documents if (record.document_id or record.segment_id) == document_id
        ]
        return matches[0] if len(matches) == 1 else None

    def _origin_supporting_context_for_sources(
        self,
        source_documents: set[str] | None,
    ) -> dict[str, object]:
        """Build origin context from evidence filtered by source document."""

        context: dict[str, object] = {}
        origin_facts = self.origin_evidence
        origin_evidence: list[str] = []
        origin_citations: list[str] = []

        def add_fact_evidence(label: str, fact: EvidenceFact | None) -> None:
            if not self._fact_has_allowed_source(fact, source_documents):
                return
            value = self._fact_value_text(fact)
            if not value:
                return
            evidence = f"{label}: {value}"
            if evidence not in origin_evidence:
                origin_evidence.append(evidence)
            citation = self._fact_citation(fact)
            if citation and citation not in origin_citations:
                origin_citations.append(citation)

        claimed_origin = self._fact_value_text(origin_facts.claimed_origin)
        if claimed_origin and self._fact_has_allowed_source(
            origin_facts.claimed_origin,
            source_documents,
        ):
            context["claimed_origin_country"] = claimed_origin
            context["country_of_origin"] = claimed_origin
            add_fact_evidence("Claimed origin country", origin_facts.claimed_origin)

        dispatch_country = self._fact_value_text(origin_facts.dispatch_country)
        if dispatch_country and self._fact_has_allowed_source(
            origin_facts.dispatch_country,
            source_documents,
        ):
            context["country_of_dispatch"] = dispatch_country
            context["dispatch_country"] = dispatch_country
            add_fact_evidence("Country of dispatch", origin_facts.dispatch_country)

        proof_type = self._fact_value_text(origin_facts.proof_type)
        if proof_type and self._fact_has_allowed_source(
            origin_facts.proof_type,
            source_documents,
        ):
            certificate: dict[str, object] = {"cert_type": proof_type}
            normalized_proof = proof_type.lower().replace(".", "").replace(" ", "_")
            if normalized_proof in {"atr", "a_tr"}:
                certificate["document_type"] = DocumentType.ATR_MOVEMENT_CERTIFICATE.value
                certificate["proof_subtype"] = "A.TR"
                certificate["legal_function"] = "movement/free-circulation/customs-union evidence"
            elif "certificate_of_origin" in normalized_proof:
                certificate["document_type"] = DocumentType.CERTIFICATE_OF_ORIGIN.value
                certificate["proof_subtype"] = "Certificate of Origin"
                certificate["legal_function"] = "origin-country evidence"
                if claimed_origin:
                    certificate["country_of_origin"] = claimed_origin
            details = self._fact_excerpt(origin_facts.proof_type)
            citation = self._fact_citation(origin_facts.proof_type)
            if details:
                certificate["details"] = details
            if citation:
                certificate["citation"] = citation
            context["origin_certificates"] = [certificate]
            evidence_label = (
                "Movement/free-circulation evidence" if normalized_proof in {"atr", "a_tr"} else "Proof of origin"
            )
            add_fact_evidence(evidence_label, origin_facts.proof_type)

        supplier_declaration = self._fact_value_text(origin_facts.supplier_declaration)
        if supplier_declaration and self._fact_has_allowed_source(
            origin_facts.supplier_declaration,
            source_documents,
        ):
            context["supplier_declarations"] = [supplier_declaration]
            add_fact_evidence(
                "Supplier declaration",
                origin_facts.supplier_declaration,
            )

        bom_components: list[object] = []
        input_hs_codes: list[str] = []
        for fact in origin_facts.bom_facts:
            if not self._fact_has_allowed_source(fact, source_documents):
                continue
            component: object
            if isinstance(fact.value, dict):
                component_dict = dict(fact.value)
                citation = self._fact_citation(fact)
                if citation and not component_dict.get("citation"):
                    component_dict["citation"] = citation
                component = component_dict
                hs_code = component_dict.get("hs_code") or component_dict.get("input_hs_code")
                if isinstance(hs_code, str) and hs_code not in input_hs_codes:
                    input_hs_codes.append(hs_code)
            else:
                component = self._fact_value_text(fact) or ""
            if component:
                bom_components.append(component)
                add_fact_evidence("BOM component", fact)
        if bom_components:
            context["bom_components"] = bom_components
        if input_hs_codes:
            context["input_hs_codes"] = input_hs_codes

        direct_transport_evidence: list[str] = []
        for fact in self.transport_evidence.direct_transport_hints:
            if not self._fact_has_allowed_source(fact, source_documents):
                continue
            value = self._fact_value_text(fact)
            if value and value not in direct_transport_evidence:
                direct_transport_evidence.append(value)
            citation = self._fact_citation(fact)
            if citation and citation not in origin_citations:
                origin_citations.append(citation)
        if direct_transport_evidence:
            context["direct_transport_hint"] = True
            context["direct_transport_evidence"] = direct_transport_evidence

        route_parts = [
            self._fact_value_text(self.transport_evidence.route_from)
            if self._fact_has_allowed_source(
                self.transport_evidence.route_from,
                source_documents,
            )
            else None,
            self._fact_value_text(self.transport_evidence.route_to)
            if self._fact_has_allowed_source(
                self.transport_evidence.route_to,
                source_documents,
            )
            else None,
        ]
        route = " -> ".join(part for part in route_parts if part)
        if route:
            context["shipping_route"] = route
            if route not in direct_transport_evidence:
                direct_transport_evidence.append(route)

        incoterm_fact = (
            self.declaration_facts.incoterms.incoterm.to_evidence_fact()
            if self.declaration_facts.incoterms.incoterm is not None
            else self.valuation_evidence.incoterm
        )
        incoterm = self._fact_value_text(incoterm_fact)
        if incoterm and self._fact_has_allowed_source(incoterm_fact, source_documents):
            context["incoterm_mentioned"] = incoterm

        named_place_fact = (
            self.declaration_facts.incoterms.named_place.to_evidence_fact()
            if self.declaration_facts.incoterms.named_place is not None
            else self.valuation_evidence.named_place
        )
        named_place = self._fact_value_text(named_place_fact)
        if named_place and self._fact_has_allowed_source(named_place_fact, source_documents):
            context["incoterm_named_place"] = named_place

        if origin_evidence:
            context["origin_evidence"] = origin_evidence
        if origin_citations:
            context["origin_citations"] = origin_citations
        if origin_evidence or direct_transport_evidence:
            context["raw_summary"] = "; ".join([*origin_evidence, *direct_transport_evidence])[:3000]
        return context

    def _fact_has_allowed_source(
        self,
        fact: EvidenceFact | None,
        source_documents: set[str] | None,
    ) -> bool:
        """Return whether a fact belongs to one of the allowed sources."""

        if source_documents is None:
            return True
        if fact is None:
            return False
        if not fact.provenance:
            return False
        for provenance in fact.provenance:
            if provenance.source_document_id:
                if provenance.source_document_id in source_documents:
                    return True
                continue
            if provenance.source_segment_id:
                if provenance.source_segment_id in source_documents:
                    return True
                continue
            record = self._record_for_provenance(provenance)
            source_key = self._record_source_key(record) if record is not None else provenance.source_document
            if source_key in source_documents:
                return True
        return False

    @staticmethod
    def _fact_value_text(fact: EvidenceFact | None) -> str | None:
        """Return a scalar text value from an evidence fact."""

        if fact is None or fact.value is None:
            return None
        if isinstance(fact.value, dict):
            value = fact.value.get("component") or fact.value.get("name") or fact.value.get("description")
            return str(value).strip() if value else None
        text = str(fact.value).strip()
        return text or None

    @staticmethod
    def _fact_excerpt(fact: EvidenceFact | None) -> str | None:
        """Return the first source excerpt for an evidence fact."""

        if fact is None or not fact.provenance:
            return None
        excerpt = fact.provenance[0].excerpt.strip()
        return excerpt or None

    @staticmethod
    def _fact_citation(fact: EvidenceFact | None) -> str | None:
        """Return a compact source citation for an evidence fact."""

        if fact is None or not fact.provenance:
            return None
        provenance = fact.provenance[0]
        parts = [provenance.source_document or "document"]
        if provenance.line_number:
            parts.append(f"line {provenance.line_number}")
        citation = " ".join(parts).strip()
        return citation or None


def _link_is_decisive_for(
    link: DocumentLink,
    usable_for: DocumentEvidenceUse | None,
) -> bool:
    """Return whether a document link may drive final fact selection."""

    if link.applicability != DocumentLinkApplicability.LINKED:
        return False
    if usable_for is not None and usable_for not in link.usable_for:
        return False
    return link.shipment_linkage in {
        DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT,
        DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT,
    }
