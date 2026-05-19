"""Typed document-reconciliation models for batch ingestion."""

from enum import Enum

from pydantic import BaseModel, Field

from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)


class DocumentType(str, Enum):
    """Detected customs document family."""

    COMMERCIAL_INVOICE = "commercial_invoice"
    FREIGHT_INVOICE = "freight_invoice"
    TRANSPORT_DOCUMENT = "transport_document"
    PACKING_LIST = "packing_list"
    PROOF_OF_ORIGIN = "proof_of_origin"
    SUPPLIER_DECLARATION = "supplier_declaration"
    OTHER = "other"
    UNKNOWN = "unknown"


class DocumentRole(str, Enum):
    """How a document should be used by downstream customs workflows."""

    PRIMARY_GOODS_INVOICE = "primary_goods_invoice"
    SUPPORTING_TRANSPORT = "supporting_transport"
    SUPPORTING_ORIGIN = "supporting_origin"
    SUPPORTING_PACKING = "supporting_packing"
    SUPPORTING_VALUATION = "supporting_valuation"
    IGNORE = "ignore"
    UNKNOWN = "unknown"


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
    """

    filename: str = ""
    document_type: DocumentType = DocumentType.UNKNOWN
    role: DocumentRole = DocumentRole.UNKNOWN
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    title: str = ""
    facts: list[EvidenceFact] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    provenance: list[EvidenceProvenance] = Field(default_factory=list)


class GoodsLineCandidate(BaseModel):
    """Potential classifiable goods line extracted from uploaded documents.

    Args:
        description: Goods description to send to classification after review.
        value: Commercial goods value when present.
        currency: Currency for value.
        quantity: Quantity when present.
        unit: Quantity unit.
        origin_country: Origin or dispatch country if explicitly evidenced.
        source_document_type: Document type where the line was found.
        confidence: Extraction confidence.
        provenance: Source evidence.
        missing_information: Data required before declaration completion.
        requires_confirmation: Whether the user should confirm before use.
    """

    description: str
    value: float | None = None
    currency: str = "EUR"
    quantity: float | None = None
    unit: str | None = None
    origin_country: str | None = None
    source_document_type: DocumentType = DocumentType.UNKNOWN
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    provenance: list[EvidenceProvenance] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    requires_confirmation: bool = False


class ValuationEvidence(BaseModel):
    """Valuation-related facts extracted from shipment documents."""

    goods_value: EvidenceFact | None = None
    incoterm: EvidenceFact | None = None
    freight_amounts: list[EvidenceFact] = Field(default_factory=list)
    insurance_amounts: list[EvidenceFact] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


class DocumentOriginEvidence(BaseModel):
    """Origin-related facts extracted from shipment documents."""

    claimed_origin: EvidenceFact | None = None
    dispatch_country: EvidenceFact | None = None
    proof_type: EvidenceFact | None = None
    supplier_declaration: EvidenceFact | None = None
    bom_facts: list[EvidenceFact] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


class TransportEvidence(BaseModel):
    """Transport-route and freight-cost evidence from shipment documents."""

    route_from: EvidenceFact | None = None
    route_to: EvidenceFact | None = None
    freight_amounts: list[EvidenceFact] = Field(default_factory=list)
    direct_transport_hints: list[EvidenceFact] = Field(default_factory=list)


class DocumentBundle(BaseModel):
    """Reconciled document intelligence bundle used before customs processing.

    Args:
        documents: Per-document type/role records.
        goods_candidates: Potential classifiable goods lines.
        valuation_evidence: Valuation evidence separated from goods candidates.
        origin_evidence: Origin evidence separated from goods candidates.
        transport_evidence: Transport and freight evidence.
        missing_information: Shipment-level missing fields.
        conflicts: Contradictory evidence requiring review.
        confirmation_requests: Material facts requiring user confirmation.
    """

    documents: list[DocumentRecord] = Field(default_factory=list)
    goods_candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    valuation_evidence: ValuationEvidence = Field(default_factory=ValuationEvidence)
    origin_evidence: DocumentOriginEvidence = Field(default_factory=DocumentOriginEvidence)
    transport_evidence: TransportEvidence = Field(default_factory=TransportEvidence)
    missing_information: list[str] = Field(default_factory=list)
    conflicts: list[EvidenceConflict] = Field(default_factory=list)
    confirmation_requests: list[ConfirmationRequest] = Field(default_factory=list)

    def extraction_items(self) -> list[dict[str, object]]:
        """Convert goods candidates to legacy extraction item dictionaries.

        Returns:
            Item dictionaries accepted by the current batch processor.
        """

        items: list[dict[str, object]] = []
        for candidate in self.goods_candidates:
            items.append(
                {
                    "description": candidate.description,
                    "value": candidate.value,
                    "currency": candidate.currency,
                    "incoterm": None,
                    "origin_country": candidate.origin_country,
                    "missing_information": list(candidate.missing_information),
                    "manual_signoff_required": candidate.requires_confirmation
                    or bool(candidate.missing_information),
                }
            )
        return items
