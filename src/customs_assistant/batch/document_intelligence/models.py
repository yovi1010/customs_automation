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


class DocumentInput(BaseModel):
    """OCR text for one uploaded shipment document.

    Args:
        filename: Source file name.
        text: OCR or user-verified text.
        file_id: Upload/cache identifier when available.
        is_primary: Whether the user marked the file as primary.
        source_type: Source label such as ocr_verified or ocr_cache.
    """

    filename: str
    text: str
    file_id: int | None = None
    is_primary: bool = False
    source_type: str = "ocr"


class DocumentLink(BaseModel):
    """Relationship between two shipment documents.

    Args:
        source_filename: Source document.
        target_filename: Related document.
        relation: Relationship label.
        confidence: Link confidence.
        evidence: Source evidence supporting the link.
    """

    source_filename: str
    target_filename: str
    relation: str
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    evidence: list[EvidenceProvenance] = Field(default_factory=list)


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
        bundle_id: Stable bundle identifier.
        documents: Per-document type/role records.
        document_links: Detected relationships between uploaded documents.
        primary_goods_document: File name selected as primary goods document.
        supporting_documents: Supporting document file names.
        goods_candidates: Potential classifiable goods lines.
        merged_goods_candidates: Deduplicated shipment-level goods lines.
        valuation_evidence: Valuation evidence separated from goods candidates.
        origin_evidence: Origin evidence separated from goods candidates.
        transport_evidence: Transport and freight evidence.
        missing_information: Shipment-level missing fields.
        conflicts: Contradictory evidence requiring review.
        confirmation_requests: Material facts requiring user confirmation.
    """

    bundle_id: str = ""
    documents: list[DocumentRecord] = Field(default_factory=list)
    document_links: list[DocumentLink] = Field(default_factory=list)
    primary_goods_document: str | None = None
    supporting_documents: list[str] = Field(default_factory=list)
    goods_candidates: list[GoodsLineCandidate] = Field(default_factory=list)
    merged_goods_candidates: list[GoodsLineCandidate] = Field(default_factory=list)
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
        source_candidates = self.merged_goods_candidates or self.goods_candidates
        for candidate in source_candidates:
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

    def origin_supporting_context(self) -> dict[str, object]:
        """Convert document evidence to the batch-origin supporting context.

        Returns:
            Dictionary accepted by
            customs_assistant.batch.origin.build_ocr_fields_from_context().
        """

        context: dict[str, object] = {}
        origin_facts = self.origin_evidence
        origin_evidence: list[str] = []
        origin_citations: list[str] = []

        def add_fact_evidence(label: str, fact: EvidenceFact | None) -> None:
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
        if claimed_origin:
            context["claimed_origin_country"] = claimed_origin
            context["country_of_origin"] = claimed_origin
            add_fact_evidence("Claimed origin country", origin_facts.claimed_origin)

        dispatch_country = self._fact_value_text(origin_facts.dispatch_country)
        if dispatch_country:
            context["country_of_dispatch"] = dispatch_country
            context["dispatch_country"] = dispatch_country
            add_fact_evidence("Country of dispatch", origin_facts.dispatch_country)

        proof_type = self._fact_value_text(origin_facts.proof_type)
        if proof_type:
            certificate: dict[str, object] = {"cert_type": proof_type}
            details = self._fact_excerpt(origin_facts.proof_type)
            citation = self._fact_citation(origin_facts.proof_type)
            if details:
                certificate["details"] = details
            if citation:
                certificate["citation"] = citation
            context["origin_certificates"] = [certificate]
            add_fact_evidence("Proof of origin", origin_facts.proof_type)

        supplier_declaration = self._fact_value_text(origin_facts.supplier_declaration)
        if supplier_declaration:
            context["supplier_declarations"] = [supplier_declaration]
            add_fact_evidence(
                "Supplier declaration",
                origin_facts.supplier_declaration,
            )

        bom_components: list[object] = []
        input_hs_codes: list[str] = []
        for fact in origin_facts.bom_facts:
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
            self._fact_value_text(self.transport_evidence.route_from),
            self._fact_value_text(self.transport_evidence.route_to),
        ]
        route = " -> ".join(part for part in route_parts if part)
        if route:
            context["shipping_route"] = route
            if route not in direct_transport_evidence:
                direct_transport_evidence.append(route)

        if origin_evidence:
            context["origin_evidence"] = origin_evidence
        if origin_citations:
            context["origin_citations"] = origin_citations
        if origin_evidence or direct_transport_evidence:
            context["raw_summary"] = "; ".join(
                [*origin_evidence, *direct_transport_evidence]
            )[:3000]
        return context

    @staticmethod
    def _fact_value_text(fact: EvidenceFact | None) -> str | None:
        """Return a scalar text value from an evidence fact."""

        if fact is None or fact.value is None:
            return None
        if isinstance(fact.value, dict):
            value = (
                fact.value.get("component")
                or fact.value.get("name")
                or fact.value.get("description")
            )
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
