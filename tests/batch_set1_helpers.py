"""Shared SET_1 regression fixture helpers for BATCH tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, Field

from customs_assistant.batch.decision_synthesis import (
    BatchDecisionSynthesis,
    BatchLineDecisionSynthesis,
    EvidenceTableEntry,
    RejectedAlternativeSynthesis,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceIndicator,
    ClassificationEvidenceProfile,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    CurrencyDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PackageDeclarationFacts,
    PartyDeclarationFacts,
    TransportDeclarationFacts,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR
from customs_assistant.batch.models import ItemStatus, ProcessedLineItem
from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.core.models import (
    Alternative,
    ClassificationResult,
    ConfidenceLevel,
    EvidenceProvenance,
    Item,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "batch" / "set_1_hostalen_hdpe"

TModel = TypeVar("TModel", bound=BaseModel)


class FixtureFact(BaseModel):
    """A compact extracted fact with provenance."""

    field: str
    value: str
    page_number: int | None = None
    excerpt: str = ""

    @property
    def key(self) -> str:
        """Return the stable fact key used by newer regression tests."""

        return self.field


class DocumentSegmentFixture(BaseModel):
    """Expected triage result for one logical segment."""

    page_range: list[int]
    document_type: DocumentType
    role: DocumentRole
    evidence_uses: list[DocumentEvidenceUse] = Field(default_factory=list)


class DocumentFixture(BaseModel):
    """Expected triage result for one source file."""

    filename: str
    document_type: DocumentType
    role: DocumentRole
    evidence_uses: list[DocumentEvidenceUse] = Field(default_factory=list)
    legal_function: str
    ocr_snippets: list[str] = Field(default_factory=list)
    extracted_facts: list[FixtureFact] = Field(default_factory=list)
    segments: list[DocumentSegmentFixture] = Field(default_factory=list)

    @property
    def expected_primary_type(self) -> DocumentType:
        """Return the expected primary document type."""

        return self.document_type

    @property
    def expected_primary_role(self) -> DocumentRole:
        """Return the expected primary document role."""

        return self.role

    @property
    def expected_segments(self) -> list[DocumentSegmentFixture]:
        """Return logical segments, when this fixture has any."""

        return self.segments

    @property
    def key_excerpts(self) -> list[str]:
        """Return representative OCR snippets for compatibility with tests."""

        return self.ocr_snippets


class DocumentSetFixture(BaseModel):
    """SET_1 document triage and extracted-fact fixture."""

    case_id: str
    schema_version: int
    documents: list[DocumentFixture]


class OriginEvidenceFixture(BaseModel):
    """Origin evidence expectation from a source document."""

    source_document: str
    value: str
    normalized_value: str
    legal_function: str

    @property
    def evidence_kind(self) -> Literal["product_origin", "movement"]:
        """Return whether this source supplies origin or movement evidence."""

        if "movement" in self.legal_function.lower() or self.source_document.startswith("A_TR"):
            return "movement"
        return "product_origin"

    @property
    def country(self) -> str:
        """Return the country value represented by this source."""

        return self.value

    @property
    def used_for_origin_country(self) -> bool:
        """Return whether this evidence can set product origin."""

        return self.evidence_kind == "product_origin"


class DeclarationFactsFixture(BaseModel):
    """Reconciled declaration facts for the SET_1 golden case."""

    case_id: str
    schema_version: int
    shipment_id: str
    product_trade_name: str
    commercial_description: str
    material_family: str
    density_g_cm3: Decimal
    package_presentation: str
    bag_count: int
    pallet_count: int
    net_weight_kg: Decimal
    gross_weight_kg: Decimal
    invoice_value: Decimal
    currency: str
    unit_price_eur_per_mt: Decimal
    incoterm: str
    incoterm_named_place: str
    document_supplied_hs: str
    origin_country: str
    normalized_origin_country: str
    atr_legal_function: str
    absent_finished_pipe_indicators: list[str]
    origin_evidence: list[OriginEvidenceFixture]
    normalized_line: NormalizedDeclarationLine

    @property
    def polymer_type(self) -> str:
        """Return the polymer subtype inferred from the fixture material family."""

        return "HDPE" if "hdpe" in self.material_family.lower() else self.material_family

    @property
    def grade_or_application(self) -> str:
        """Return the application wording present in the commercial description."""

        return "pipe grade/application wording"


class RejectedAlternativeFixture(BaseModel):
    """Expected rejected classification alternative."""

    code: str
    description: str = ""
    reason: str


class ExpectedClassificationFixture(BaseModel):
    """Expected classification outcome for SET_1."""

    selected_taric: str
    formatted_taric: str
    source_document_hs: str
    selected_description: str
    reasoning: list[str]
    rejected_alternatives: list[RejectedAlternativeFixture]
    reviewer_explanation: str

    @property
    def selected_heading(self) -> str:
        """Return the selected four-digit heading."""

        return self.selected_taric[:4]

    @property
    def document_supplied_hs(self) -> str:
        """Return the document-supplied CN/HS code."""

        return self.source_document_hs

    @property
    def document_supplied_taric_expansion(self) -> str:
        """Return the expected 10-digit TARIC expansion for SET_1."""

        return self.selected_taric


class ExpectedOriginFixture(BaseModel):
    """Expected origin outcome for SET_1."""

    origin_country: str
    normalized_origin_country: str
    basis: str
    atr_legal_function: str

    @property
    def not_origin_country(self) -> list[str]:
        """Return countries not inferred from A.TR movement evidence."""

        return ["Turkey"]


class ExpectedValuationFixture(BaseModel):
    """Expected valuation outcome for SET_1."""

    customs_value: Decimal
    currency: str
    valuation_method: str
    incoterm: str
    incoterm_named_place: str
    basis: str
    warnings: list[str] = Field(default_factory=list)

    @property
    def excluded_documents(self) -> list[str]:
        """Return support documents excluded from goods customs value."""

        return ["custom_import_inv.pdf"]


class ExpectedReadinessFixture(BaseModel):
    """Expected readiness outcome for SET_1."""

    classification_ready: bool
    origin_ready: bool
    valuation_ready: bool
    export_declaration_generation_ready: bool
    export_declaration_generation_note: str

    @property
    def classification_blockers(self) -> list[str]:
        """Return classification blockers for compatibility with regression tests."""

        return [] if self.classification_ready else [self.export_declaration_generation_note]

    @property
    def origin_blockers(self) -> list[str]:
        """Return origin blockers for compatibility with regression tests."""

        return [] if self.origin_ready else [self.export_declaration_generation_note]

    @property
    def valuation_blockers(self) -> list[str]:
        """Return valuation blockers for compatibility with regression tests."""

        return [] if self.valuation_ready else [self.export_declaration_generation_note]

    @property
    def warnings_allowed(self) -> list[str]:
        """Return non-blocking warnings allowed by the fixture."""

        return [self.export_declaration_generation_note]


class ExpectedDecisionFixture(BaseModel):
    """Expected broker-style decision fixture for SET_1."""

    case_id: str
    schema_version: int
    classification: ExpectedClassificationFixture
    origin: ExpectedOriginFixture
    valuation: ExpectedValuationFixture
    readiness: ExpectedReadinessFixture


class FakeClassifier:
    """Async classifier fake that records BATCH classification input."""

    def __init__(self, result: ClassificationResult) -> None:
        self.result = result
        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the configured result and retain the supplied item.

        Args:
            item: Classification item passed by the BATCH workflow.

        Returns:
            The configured fake classification result.
        """

        self.items.append(item)
        return self.result


def _load_json_model(path: Path, model_type: type[TModel]) -> TModel:
    with path.open("r", encoding="utf-8") as handle:
        return model_type.model_validate(json.load(handle))


def load_documents() -> DocumentSetFixture:
    """Load SET_1 extracted document fixture."""

    return _load_json_model(FIXTURE_DIR / "extracted_documents.json", DocumentSetFixture)


def load_facts() -> DeclarationFactsFixture:
    """Load SET_1 reconciled declaration facts fixture."""

    return _load_json_model(FIXTURE_DIR / "declaration_facts.json", DeclarationFactsFixture)


def load_decision() -> ExpectedDecisionFixture:
    """Load SET_1 expected broker decision fixture."""

    return _load_json_model(FIXTURE_DIR / "expected_decision.json", ExpectedDecisionFixture)


def document_by_filename(filename: str) -> DocumentFixture:
    """Return a document fixture by filename."""

    for document in load_documents().documents:
        if document.filename == filename:
            return document
    raise AssertionError(f"SET_1 fixture document not found: {filename}")


def segment_for(filename: str) -> DocumentFixture:
    """Return the primary document record for a source file."""

    return document_by_filename(filename)


def fixture_alternative_for_pipe() -> RejectedAlternativeFixture:
    """Return the expected rejected pipe alternative."""

    decision = load_decision()
    for alternative in decision.classification.rejected_alternatives:
        if alternative.code == "3917211010":
            return alternative
    raise AssertionError("Expected SET_1 pipe alternative 3917211010 was not found")


def hostalen_document_bundle() -> DocumentBundle:
    """Return a deterministic SET_1 document bundle for processor tests."""

    facts = load_facts()
    documents = load_documents()
    expected_line = hostalen_line_with_classification_evidence()
    evidence = expected_line.classification_evidence
    if evidence is None:
        raise AssertionError("SET_1 helper line must include classification evidence")
    document_records = [_document_record_from_fixture(document) for document in documents.documents]
    supporting_documents = [
        document.filename
        for document in documents.documents
        if document.role not in {DocumentRole.PRIMARY_GOODS_INVOICE, DocumentRole.IGNORE}
    ]

    goods_line = DeclarationGoodsLine(
        line_id=facts.normalized_line.source_line_id,
        description=_declaration_fact(
            "goods.description",
            DeclarationFactCategory.GOODS,
            facts.commercial_description,
            field_path="goods.description",
            excerpt=facts.commercial_description,
        ),
        quantity=_declaration_fact(
            "goods.quantity",
            DeclarationFactCategory.GOODS,
            str(facts.normalized_line.quantity),
            field_path="goods.quantity",
        ),
        unit=_declaration_fact("goods.unit", DeclarationFactCategory.GOODS, facts.normalized_line.unit or "MT"),
        value=_declaration_fact(
            "goods.value",
            DeclarationFactCategory.GOODS,
            f"{facts.invoice_value} {facts.currency}",
            field_path="goods.value",
            excerpt=f"Invoice line value {facts.invoice_value} {facts.currency}",
        ),
        currency=_declaration_fact("goods.currency", DeclarationFactCategory.GOODS, facts.currency),
        origin_country=_declaration_fact(
            "goods.origin_country",
            DeclarationFactCategory.COUNTRY,
            facts.normalized_origin_country,
            source_document="certificat_origin.pdf",
            source_type="certificate_of_origin",
            field_path="country.origin_country",
            excerpt="Country of origin: Germany",
        ),
        hs_code=_declaration_fact(
            "goods.hs_code",
            DeclarationFactCategory.GOODS,
            facts.document_supplied_hs,
            source_document="Bill_of_Landing.pdf",
            source_type="bill_of_lading",
            field_path="goods.hs_code",
            excerpt="HS Code: 39012090",
        ),
        package_count=_declaration_fact(
            "goods.package_count",
            DeclarationFactCategory.PACKAGE,
            str(facts.bag_count),
            source_document="packing_list.pdf",
            source_type="packing_list",
            excerpt="935 bags / 17 pallets",
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    declaration_facts = DeclarationFactBundle(
        parties=PartyDeclarationFacts(
            seller=_declaration_fact("party.seller", DeclarationFactCategory.PARTY, "Seller GmbH"),
            buyer=_declaration_fact("party.buyer", DeclarationFactCategory.PARTY, "Buyer Sofia Ltd"),
        ),
        invoice=InvoiceDeclarationFacts(
            invoice_number=_declaration_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-SET1"),
            invoice_date=_declaration_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2024-02-09"),
            goods_value=_declaration_fact(
                "invoice.goods_value",
                DeclarationFactCategory.INVOICE,
                f"{facts.invoice_value} {facts.currency}",
            ),
            total_amount=_declaration_fact(
                "invoice.total_amount",
                DeclarationFactCategory.INVOICE,
                f"{facts.invoice_value} {facts.currency}",
            ),
        ),
        currencies=CurrencyDeclarationFacts(
            transaction_currency=_declaration_fact(
                "currency.transaction_currency", DeclarationFactCategory.CURRENCY, facts.currency
            )
        ),
        incoterms=IncotermDeclarationFacts(
            incoterm=_declaration_fact("incoterm.incoterm", DeclarationFactCategory.INCOTERM, facts.incoterm),
            named_place=_declaration_fact(
                "incoterm.named_place",
                DeclarationFactCategory.INCOTERM,
                facts.incoterm_named_place,
            ),
        ),
        countries=CountryDeclarationFacts(
            origin_country=_declaration_fact(
                "country.origin_country",
                DeclarationFactCategory.COUNTRY,
                facts.normalized_origin_country,
                source_document="certificat_origin.pdf",
                source_type="certificate_of_origin",
            ),
            destination_country=_declaration_fact("country.destination_country", DeclarationFactCategory.COUNTRY, "BG"),
        ),
        transport=TransportDeclarationFacts(
            route_to=_declaration_fact(
                "transport.route_to",
                DeclarationFactCategory.TRANSPORT,
                "Sofia, Bulgaria",
                source_document="CMR.pdf",
                source_type=DocumentType.CMR.value,
                excerpt="Place designated for delivery: Sofia, Bulgaria",
            ),
            direct_transport=_declaration_fact(
                "transport.direct_transport",
                DeclarationFactCategory.TRANSPORT,
                "Bill of lading and CMR link the shipment to Sofia.",
                source_document="CMR.pdf",
                source_type=DocumentType.CMR.value,
                excerpt="Place designated for delivery: Sofia, Bulgaria",
            ),
        ),
        packages=PackageDeclarationFacts(
            package_count=_declaration_fact(
                "package.package_count",
                DeclarationFactCategory.PACKAGE,
                str(facts.bag_count),
                source_document="packing_list.pdf",
                source_type=DocumentType.PACKING_LIST.value,
                excerpt="935 BAGS",
            ),
            package_type=_declaration_fact(
                "package.package_type",
                DeclarationFactCategory.PACKAGE,
                "bags",
                source_document="packing_list.pdf",
                source_type=DocumentType.PACKING_LIST.value,
                excerpt="935 BAGS",
            ),
            net_weight=_declaration_fact(
                "package.net_weight",
                DeclarationFactCategory.PACKAGE,
                f"{facts.net_weight_kg} kg",
                source_document="packing_list.pdf",
                source_type=DocumentType.PACKING_LIST.value,
                excerpt="NET WEIGHT 23.375 MT",
            ),
            gross_weight=_declaration_fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                f"{facts.gross_weight_kg} kg",
                source_document="packing_list.pdf",
                source_type=DocumentType.PACKING_LIST.value,
                excerpt="GROSS WEIGHT 23.923 MT",
            ),
        ),
        goods=GoodsDeclarationFacts(lines=[goods_line]),
        alternatives=[
            _declaration_fact(
                "goods.trade_name",
                DeclarationFactCategory.GOODS,
                evidence.trade_name or facts.product_trade_name,
                source_document="inspection_certificate.pdf",
                source_type=DocumentType.INSPECTION_CERTIFICATE.value,
                excerpt="Product: Hostalen CRP 100 Black",
            ),
            _declaration_fact(
                "goods.material_family",
                DeclarationFactCategory.GOODS,
                evidence.material_family or facts.material_family,
                source_document="inspection_certificate.pdf",
                source_type=DocumentType.INSPECTION_CERTIFICATE.value,
                excerpt="Material: HDPE polyethylene compound",
            ),
            _declaration_fact(
                "goods.polymer_type",
                DeclarationFactCategory.GOODS,
                evidence.polymer_type or "HDPE",
                source_document="inspection_certificate.pdf",
                source_type=DocumentType.INSPECTION_CERTIFICATE.value,
                excerpt="Material: HDPE polyethylene compound",
            ),
            _declaration_fact(
                "goods.product_form",
                DeclarationFactCategory.GOODS,
                evidence.physical_form or "polyethylene compound",
                source_document="inspection_certificate.pdf",
                source_type=DocumentType.INSPECTION_CERTIFICATE.value,
                excerpt="HDPE polyethylene compound",
            ),
            _declaration_fact(
                "goods.grade_or_application",
                DeclarationFactCategory.GOODS,
                evidence.grade_or_application or facts.grade_or_application,
                source_document="commercial_invoice.pdf",
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                excerpt=facts.commercial_description,
            ),
            _declaration_fact(
                "goods.density_value",
                DeclarationFactCategory.GOODS,
                str(evidence.density_value or facts.density_g_cm3),
                source_document="inspection_certificate.pdf",
                source_type="inspection_certificate",
                excerpt="Density 0.959 g/cm3",
            ),
            _declaration_fact(
                "goods.density_unit",
                DeclarationFactCategory.GOODS,
                evidence.density_unit or "g/cm3",
                source_document="inspection_certificate.pdf",
                source_type="inspection_certificate",
                excerpt="Density 0.959 g/cm3",
            ),
            _declaration_fact(
                "goods.primary_form_indicators",
                DeclarationFactCategory.GOODS,
                "bags, pallets, compound",
                source_document="packing_list.pdf",
                source_type="packing_list",
                excerpt="935 bags / 17 pallets",
            ),
            _declaration_fact(
                "goods.finished_article_indicators",
                DeclarationFactCategory.GOODS,
                "not present",
                source_document="commercial_invoice.pdf",
                source_type="commercial_invoice",
                excerpt="No finished pipe dimensions visible",
            ),
            _declaration_fact(
                "package.bags_count",
                DeclarationFactCategory.PACKAGE,
                str(facts.bag_count),
                source_document="packing_list.pdf",
                source_type=DocumentType.PACKING_LIST.value,
                excerpt="935 BAGS",
            ),
            _declaration_fact(
                "package.pallet_count",
                DeclarationFactCategory.PACKAGE,
                str(facts.pallet_count),
                source_document="packing_list.pdf",
                source_type=DocumentType.PACKING_LIST.value,
                excerpt="17 PALLETS",
            ),
        ],
    )
    return DocumentBundle(
        bundle_id=facts.shipment_id,
        documents=document_records,
        document_links=_hostalen_document_links(),
        primary_goods_document="commercial_invoice.pdf",
        primary_goods_document_id="set1-document:commercial_invoice.pdf",
        supporting_documents=supporting_documents,
        declaration_facts=declaration_facts,
    )


def _document_record_from_fixture(document: DocumentFixture) -> DocumentRecord:
    return _document_record(
        document.filename,
        document.document_type,
        document.role,
        page_range=_fixture_page_range(document),
    )


def _document_record(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    *,
    page_range: list[int] | None = None,
) -> DocumentRecord:
    return DocumentRecord(
        document_id=f"set1-document:{filename}",
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.95,
        page_range=page_range or [1],
    )


def _fixture_page_range(document: DocumentFixture) -> list[int]:
    if document.segments:
        pages = sorted({page for segment in document.segments for page in segment.page_range})
        return pages or [1]
    pages = sorted({fact.page_number for fact in document.extracted_facts if fact.page_number is not None})
    return pages or [1]


def _hostalen_document_links() -> list[DocumentLink]:
    links = [
        DocumentLink(
            source_filename="packing_list.pdf",
            target_filename="commercial_invoice.pdf",
            relation="same Hostalen shipment; package and mass evidence supports the invoice goods line",
            confidence=0.95,
            usable_for=[DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.VALUATION],
        ),
        DocumentLink(
            source_filename="inspection_certificate.pdf",
            target_filename="commercial_invoice.pdf",
            relation="same Hostalen product; technical material and density evidence supports classification",
            confidence=0.95,
            usable_for=[DocumentEvidenceUse.CLASSIFICATION],
        ),
        DocumentLink(
            source_filename="Bill_of_Landing.pdf",
            target_filename="commercial_invoice.pdf",
            relation="same shipment reference and destination; supplies transport and source HS evidence",
            confidence=0.9,
            usable_for=[
                DocumentEvidenceUse.CLASSIFICATION,
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.VALUATION,
            ],
            classification_code_validated=True,
        ),
        DocumentLink(
            source_filename="CMR.pdf",
            target_filename="commercial_invoice.pdf",
            relation="road transport document confirms delivery place Sofia",
            confidence=0.9,
            usable_for=[DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.VALUATION],
        ),
        DocumentLink(
            source_filename="certificat_origin.pdf",
            target_filename="commercial_invoice.pdf",
            relation="certificate of origin identifies Germany for the Hostalen goods",
            confidence=0.9,
            usable_for=[DocumentEvidenceUse.ORIGIN],
        ),
        DocumentLink(
            source_filename="certificat_origin__2.pdf",
            target_filename="commercial_invoice.pdf",
            relation="second certificate of origin corroborates Germany",
            confidence=0.85,
            usable_for=[DocumentEvidenceUse.ORIGIN],
        ),
        DocumentLink(
            source_filename="A_TR.pdf",
            target_filename="commercial_invoice.pdf",
            relation="movement/free-circulation evidence only; not product-origin proof",
            confidence=0.85,
            usable_for=[
                DocumentEvidenceUse.MOVEMENT,
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ],
        ),
        DocumentLink(
            source_filename="A_TR_DE.pdf",
            target_filename="commercial_invoice.pdf",
            relation="movement/free-circulation evidence only; not product-origin proof",
            confidence=0.85,
            usable_for=[
                DocumentEvidenceUse.MOVEMENT,
                DocumentEvidenceUse.TRANSPORT,
                DocumentEvidenceUse.REVIEW_ONLY,
            ],
        ),
        DocumentLink(
            source_filename="some_helper_custom_doc.pdf",
            target_filename="commercial_invoice.pdf",
            relation="transit support with shipment item list; customs declaration page is review-only",
            confidence=0.8,
            usable_for=[DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.REVIEW_ONLY],
        ),
        DocumentLink(
            source_filename="custom_import_inv.pdf",
            target_filename="commercial_invoice.pdf",
            relation="customs-service invoice, excluded from goods valuation",
            confidence=0.9,
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            exclusion_reasons=["Service invoice is not a commercial goods sale line."],
        ),
        DocumentLink(
            source_filename="declaration_temp_storage.pdf",
            target_filename="commercial_invoice.pdf",
            relation="temporary-storage customs record retained for review only",
            confidence=0.85,
            usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
            exclusion_reasons=["Temporary storage record is not primary goods or valuation evidence."],
        ),
    ]
    return [
        link.model_copy(
            update={
                "evidence": [
                    EvidenceProvenance(
                        source_document=link.source_filename,
                        field_path="fixture.reviewed_relationship",
                        observation_ids=[f"set1-link-observation:{index}"],
                    )
                ]
            }
        )
        for index, link in enumerate(links, start=1)
    ]


def _declaration_fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    *,
    source_document: str = "commercial_invoice.pdf",
    source_type: str = "commercial_invoice",
    field_path: str | None = None,
    excerpt: str | None = None,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.95,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type=source_type,
                field_path=field_path or key,
                excerpt=excerpt or str(value),
                page_number=1,
                confidence=0.95,
            )
        ],
    )


def hostalen_classification_result(selected_code: str = "3901209000") -> ClassificationResult:
    """Create a compact classifier result for SET_1."""

    decision = load_decision()
    pipe_alternative = fixture_alternative_for_pipe()
    return ClassificationResult(
        taric_code=selected_code,
        taric_code_formatted="3901.20.90.00" if selected_code == "3901209000" else "3917.21.10.10",
        confidence=ConfidenceLevel.HIGH,
        reasoning=" ".join(decision.classification.reasoning),
        description=decision.classification.selected_description,
        selection_decision_source=("chapter39_primary_form_guardrail" if selected_code == "3901209000" else None),
        alternatives=[
            Alternative(
                code=pipe_alternative.code,
                description="Tubes, pipes and hoses, rigid, of polymers of ethylene",
                reason_rejected=pipe_alternative.reason,
            )
        ],
    )


def hostalen_line_with_classification_evidence() -> NormalizedDeclarationLine:
    """Return the SET_1 normalized line enriched with classification evidence."""

    facts = load_facts()
    evidence = ClassificationEvidenceProfile(
        line_id=facts.normalized_line.line_id,
        trade_name=facts.product_trade_name,
        material_family=facts.material_family,
        polymer_type=facts.polymer_type,
        grade_or_application=facts.grade_or_application,
        physical_form="polyethylene compound in primary form",
        packaging_summary=f"{facts.bag_count} bags on {facts.pallet_count} pallets",
        package_count=str(facts.bag_count),
        package_type="bags",
        net_weight=f"{facts.net_weight_kg} kg",
        gross_weight=f"{facts.gross_weight_kg} kg",
        density_value=facts.density_g_cm3,
        density_unit="g/cm3",
        document_hs_codes=[
            DocumentSuppliedClassificationCode(
                code=facts.document_supplied_hs,
                normalized_code=facts.document_supplied_hs,
                source_document="Bill_of_Landing.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                page_number=1,
                excerpt="HS Code: 39012090",
                confidence=0.9,
                role="transport",
                source_reliability_for_field="high",
                evidence_strength="decisive",
            )
        ],
        primary_form_indicators=[
            ClassificationEvidenceIndicator(
                indicator_type="primary_form",
                value="bags",
                source_document="packing_list.pdf",
                excerpt="935 bags / 17 pallets",
                confidence=0.95,
            ),
            ClassificationEvidenceIndicator(
                indicator_type="primary_form",
                value="pallets",
                source_document="packing_list.pdf",
                excerpt="935 bags / 17 pallets",
                confidence=0.95,
            ),
            ClassificationEvidenceIndicator(
                indicator_type="primary_form",
                value="compound",
                source_document="inspection_certificate.pdf",
                excerpt="HDPE polyethylene compound",
                confidence=0.92,
            ),
        ],
        intended_use_indicators=[
            ClassificationEvidenceIndicator(
                indicator_type="intended_use",
                value="pipe grade/application wording",
                source_document="commercial_invoice.pdf",
                excerpt="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                confidence=0.85,
            )
        ],
        finished_article_indicators=[],
        summary=(
            "Hostalen CRP 100 Black HDPE/polyethylene compound with density 0.959 "
            "g/cm3, packed as bags on pallets; no finished pipe dimensions evidenced."
        ),
    )
    return facts.normalized_line.model_copy(update={"classification_evidence": evidence}, deep=True)


def hostalen_processed_item() -> ProcessedLineItem:
    """Create a processed item carrying the expected SET_1 decision."""

    facts = load_facts()
    decision = load_decision()
    pipe_alternative = fixture_alternative_for_pipe()
    return ProcessedLineItem(
        line_number=1,
        description=facts.commercial_description,
        quantity=float(facts.net_weight_kg),
        unit="kg",
        taric_code=decision.classification.selected_taric,
        taric_description=decision.classification.selected_description,
        classification_confidence=ConfidenceLevel.HIGH,
        classification_reasoning=" ".join(decision.classification.reasoning),
        alternatives=[
            Alternative(
                code=pipe_alternative.code,
                description="Tubes, pipes and hoses, rigid, of polymers of ethylene",
                reason_rejected=pipe_alternative.reason,
            )
        ],
        origin_country=decision.origin.normalized_origin_country,
        origin_reasoning=decision.origin.basis,
        origin_evidence=[
            decision.origin.basis,
            decision.origin.atr_legal_function,
        ],
        invoice_value=float(decision.valuation.customs_value),
        customs_value=float(decision.valuation.customs_value),
        currency=decision.valuation.currency,
        incoterm=f"{decision.valuation.incoterm} {decision.valuation.incoterm_named_place}",
        valuation_method_used=decision.valuation.valuation_method,
        duty_rate=0.0,
        duty_amount=0.0,
        duty_treatment_basis=EU_TR_CUSTOMS_UNION_ATR,
        duty_treatment_result=DutyTreatmentResult(
            line_id=facts.normalized_line.line_id,
            route="customs_union",
            status="selected",
            treatment_name="EU-Turkiye customs union (A.TR)",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0.00"),
            treatment_basis=EU_TR_CUSTOMS_UNION_ATR,
            evidence=["A.TR movement certificate"],
            evidence_used=["proof=A.TR"],
            notes=["A.TR is movement/free-circulation evidence, not proof of product origin."],
            review_required=False,
        ),
        duty_evidence_used=["A.TR movement certificate"],
        duty_breakdown="Duty treatment: EU-Turkiye customs union (A.TR movement evidence): 0% duty.",
        valuation_review_required_assumptions=decision.valuation.warnings,
        regulatory_warnings=decision.valuation.warnings,
        classification_candidate_confirmed=True,
        status=ItemStatus.SUCCESS,
    )


def hostalen_line_synthesis() -> BatchLineDecisionSynthesis:
    """Create a deterministic line synthesis for the SET_1 fixture."""

    facts = load_facts()
    decision = load_decision()
    rejected = fixture_alternative_for_pipe()
    evidence = [
        EvidenceTableEntry(
            domain="classification",
            fact_key="trade_name",
            value=facts.product_trade_name,
            source_document="inspection_certificate.pdf",
            document_type="inspection_certificate",
            page=1,
            excerpt="HOSTALEN CRP 100 BLACK",
            confidence=0.96,
            used_for_decision=True,
            note="Product identity.",
        ),
        EvidenceTableEntry(
            domain="classification",
            fact_key="material",
            value=facts.material_family,
            source_document="inspection_certificate.pdf",
            document_type="inspection_certificate",
            page=1,
            excerpt="High density polyethylene",
            confidence=0.95,
            used_for_decision=True,
            note="Supports heading 3901 polymer material.",
        ),
        EvidenceTableEntry(
            domain="classification",
            fact_key="density",
            value=f"{facts.density_g_cm3} g/cm3",
            source_document="inspection_certificate.pdf",
            document_type="inspection_certificate",
            page=1,
            excerpt="Density 0.959 g/cm3",
            confidence=0.94,
            used_for_decision=True,
            note="Density supports 3901.20 high-density polyethylene.",
        ),
        EvidenceTableEntry(
            domain="packing",
            fact_key="physical_presentation",
            value=f"{facts.bag_count} bags on {facts.pallet_count} pallets",
            source_document="packing_list.pdf",
            document_type="packing_list",
            page=1,
            excerpt="935 bags / 17 pallets",
            confidence=0.95,
            used_for_decision=True,
            note="Bags and pallets support primary-form presentation.",
        ),
        EvidenceTableEntry(
            domain="classification",
            fact_key="document_hs",
            value=facts.document_supplied_hs,
            source_document="Bill_of_Landing.pdf",
            document_type="bill_of_lading",
            page=1,
            excerpt="HS 39012090",
            confidence=0.9,
            used_for_decision=True,
            note="Document-supplied CN code expands to 3901209000.",
        ),
        EvidenceTableEntry(
            domain="origin",
            fact_key="origin_country",
            value=facts.origin_country,
            source_document="certificat_origin.pdf",
            document_type="certificate_of_origin",
            page=1,
            excerpt="Origin Germany",
            confidence=0.94,
            used_for_decision=True,
            note="Certificate of origin evidence.",
        ),
        EvidenceTableEntry(
            domain="origin",
            fact_key="atr_legal_function",
            value=facts.atr_legal_function,
            source_document="A_TR.pdf",
            document_type="atr_movement_certificate",
            page=1,
            excerpt="A.TR movement certificate",
            confidence=0.9,
            used_for_decision=False,
            note="Movement/free-circulation evidence, not product-origin proof.",
        ),
        EvidenceTableEntry(
            domain="valuation",
            fact_key="customs_value",
            value=f"{decision.valuation.customs_value} {decision.valuation.currency}",
            source_document="commercial_invoice.pdf",
            document_type="commercial_invoice",
            page=1,
            excerpt="Total 25,712.50 EUR",
            confidence=0.97,
            used_for_decision=True,
            note="Commercial invoice goods value.",
        ),
        EvidenceTableEntry(
            domain="valuation",
            fact_key="duty_treatment",
            value="EU-Turkiye customs union (A.TR movement evidence): 0% duty",
            source_document="A_TR.pdf",
            document_type="atr_movement_certificate",
            page=1,
            excerpt="A.TR movement certificate",
            confidence=0.9,
            used_for_decision=True,
            note="A.TR is movement/free-circulation evidence, not proof of product origin.",
        ),
    ]

    return BatchLineDecisionSynthesis(
        line_id=facts.normalized_line.line_id,
        product_identity_summary=(
            f"{facts.product_trade_name} {facts.polymer_type}/polyethylene material, shipped in bags on pallets."
        ),
        classification_decision=(
            "Selected 3901209000. Heading 3901 applies because the goods are polymers of ethylene in primary form."
        ),
        selected_taric_code=decision.classification.selected_taric,
        selected_taric_description=decision.classification.selected_description,
        classification_reasoning=(
            "Density about 0.959 g/cm3 supports subheading 3901.20. 3917211010 is "
            "rejected because no finished pipe dimensions, pieces, coils, bundles, "
            "lengths, or diameters are evidenced."
        ),
        rejected_alternatives=[
            RejectedAlternativeSynthesis(
                code=rejected.code,
                description="Tubes, pipes and hoses, rigid, of polymers of ethylene",
                reason=rejected.reason,
                evidence_refs=["inspection_certificate.pdf", "packing_list.pdf"],
            )
        ],
        origin_summary=decision.origin.basis,
        valuation_summary=(
            f"Customs value {decision.valuation.customs_value} {decision.valuation.currency} "
            "from the commercial invoice. DAP Sofia; no separable post-border deduction "
            "was evidenced. Duty treatment: EU-Turkiye customs union "
            "(A.TR movement evidence): 0% duty."
        ),
        regulatory_summary="No line-level regulatory blockers in the fixture.",
        evidence_table=evidence,
        readiness_status="ready",
        blockers=[],
        reviewer_actions=[],
    )


def hostalen_synthesis() -> BatchDecisionSynthesis:
    """Create a deterministic shipment synthesis for the SET_1 fixture."""

    line = hostalen_line_synthesis()
    return BatchDecisionSynthesis(
        shipment_id="SET_1_HOSTALEN_HDPE",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        line_summaries=[line],
        shipment_summary=(
            "SET_1 Hostalen HDPE pack is ready for classification, origin, and valuation "
            "review with no blocking issues in the golden fixture."
        ),
        remaining_blockers=[],
        warnings=["DAP Sofia with no separable post-border deduction evidenced."],
        evidence_table=line.evidence_table,
    )


def assert_mentions_physical_rejection(reason: str) -> None:
    """Assert a rejection reason explains why finished-pipe treatment is unsafe."""

    lowered = reason.lower()
    assert "3917" in lowered or "pipe" in lowered
    assert "dimension" in lowered
    assert "piece" in lowered or "coil" in lowered or "bundle" in lowered
    assert "bag" in lowered or "pallet" in lowered
