"""Synthetic golden packet fixtures for packet-review workflow tests."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationReviewAction,
    DeclarationClassificationWorkbench,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceIndicator,
    ClassificationEvidenceProfile,
    DeclarationDocumentReference,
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
    DocumentLinkApplicability,
    DocumentRecord,
    DocumentRole,
    DocumentShipmentLinkage,
    DocumentType,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    GoodsDeclarationFacts,
    GoodsLineCandidate,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PartyDeclarationFacts,
    ReferenceNumberDeclarationFacts,
)
from customs_assistant.core.models import ConfidenceLevel, EvidenceConflict, EvidenceProvenance


@dataclass(frozen=True)
class GoldenPacketFixture:
    """Reusable synthetic packet fixture shape for workflow tests."""

    fixture_id: str
    packet_status: str
    document_bundle: DocumentBundle
    validation_report: DocumentValidationReport
    normalized_lines: list[NormalizedDeclarationLine]
    classification_workbenches: list[DeclarationClassificationWorkbench]


def build_happy_path_golden_packet() -> GoldenPacketFixture:
    """Return a ready synthetic packet with two reusable declaration lines."""

    lines = [
        _normalized_line(
            line_id="decl-line-001",
            source_line_id="goods-001",
            description="Synthetic HDPE resin granules, grade A100",
            quantity=1000.0,
            net_mass="1000 kg",
            value="1250.00 EUR",
            hs_code="39012090",
            density=Decimal("0.958"),
            trade_name="SynPoly A100",
            polymer_type="HDPE",
            packaging_summary="40 bags on 2 pallets",
        ),
        _normalized_line(
            line_id="decl-line-002",
            source_line_id="goods-002",
            description="Synthetic PP resin pellets, grade B200",
            quantity=500.0,
            net_mass="500 kg",
            value="690.00 EUR",
            hs_code="39021000",
            density=None,
            trade_name="SynPoly B200",
            polymer_type="PP",
            packaging_summary="20 bags on 1 pallet",
        ),
    ]
    return GoldenPacketFixture(
        fixture_id="golden_packet_happy_path",
        packet_status="ready",
        document_bundle=_document_bundle(
            bundle_id="golden-happy-packet",
            goods_lines=[
                _goods_line(
                    line_id="goods-001",
                    description="Synthetic HDPE resin granules, grade A100",
                    quantity="1000",
                    value="1250.00",
                    hs_code="39012090",
                    page_number=1,
                    row_number=1,
                ),
                _goods_line(
                    line_id="goods-002",
                    description="Synthetic PP resin pellets, grade B200",
                    quantity="500",
                    value="690.00",
                    hs_code="39021000",
                    page_number=1,
                    row_number=2,
                ),
            ],
        ),
        validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.PASS,
            can_process=True,
        ),
        normalized_lines=lines,
        classification_workbenches=[
            _approved_workbench(
                line=lines[0],
                selected_taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more",
            ),
            _approved_workbench(
                line=lines[1],
                selected_taric_code="3902100000",
                description="Polypropylene in primary forms",
            ),
        ],
    )


def build_review_required_golden_packet() -> GoldenPacketFixture:
    """Return a processable packet with OCR and invoice-review issues."""

    line = _normalized_line(
        line_id="decl-line-review-001",
        source_line_id="goods-review-001",
        description="Synthetic HDPE resin granules, grade A100",
        quantity=1000.0,
        net_mass="1000 kg",
        value="1250.00 EUR",
        hs_code="39012090",
        density=Decimal("0.958"),
        trade_name="SynPoly A100",
        polymer_type="HDPE",
        packaging_summary="40 bags on 2 pallets",
    )
    return GoldenPacketFixture(
        fixture_id="golden_packet_review_required",
        packet_status="needs_review",
        document_bundle=_document_bundle(
            bundle_id="golden-review-packet",
            invoice_quality_score=0.42,
            invoice_quality_warnings=["Page 1 low contrast; verify OCR table totals."],
            goods_value="1250.00",
            total_amount="1450.00",
            goods_lines=[
                _goods_line(
                    line_id="goods-review-001",
                    description="Synthetic HDPE resin granules, grade A100",
                    quantity="1000",
                    value="1250.00",
                    hs_code="39012090",
                    page_number=1,
                    row_number=1,
                )
            ],
            conflicts=[
                EvidenceConflict(
                    field_key="invoice.total_amount",
                    values=["1250.00", "1450.00"],
                    explanation="Synthetic invoice total differs from goods line total.",
                    provenance=[_provenance("synthetic_invoice.pdf", "invoice.total_amount")],
                )
            ],
        ),
        validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.REVIEW_REQUIRED,
            issues=[
                DocumentValidationIssue(
                    issue_id="ocr_quality:synthetic_invoice.pdf",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="ocr.quality",
                    document="synthetic_invoice.pdf",
                    page_range=[1],
                    message="Synthetic invoice OCR quality requires reviewer confirmation.",
                    evidence_snippets=["Page 1 low contrast; verify OCR table totals."],
                    suggested_action="Confirm invoice table values before export.",
                ),
                DocumentValidationIssue(
                    issue_id="invoice_total_mismatch",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="invoice.total_amount",
                    document="synthetic_invoice.pdf",
                    page_range=[1],
                    message="Synthetic invoice total differs from the goods total.",
                    evidence_snippets=["Goods value 1250.00; invoice total 1450.00."],
                    suggested_action="Review whether freight, tax, or discount explains the variance.",
                ),
            ],
            blocking_issue_count=0,
            review_issue_count=2,
            can_process=True,
        ),
        normalized_lines=[line],
        classification_workbenches=[
            _review_workbench(
                line=line,
                selected_taric_code="3901209000",
                action_id="confirm_density_evidence",
                action_label="Confirm density evidence",
                action_reason="Density is present but OCR quality requires reviewer confirmation.",
            )
        ],
    )


def build_blocked_golden_packet() -> GoldenPacketFixture:
    """Return a blocked packet with ambiguous primary-invoice selection."""

    line = _normalized_line(
        line_id="decl-line-blocked-001",
        source_line_id="goods-blocked-001",
        description="Synthetic polymer material, grade pending confirmation",
        quantity=1000.0,
        net_mass="1000 kg",
        value="1250.00 EUR",
        hs_code=None,
        density=None,
        trade_name="SynPoly pending",
        polymer_type=None,
        packaging_summary="40 bags on 2 pallets",
        source_document="synthetic_invoice_a.pdf",
        package_document="synthetic_invoice_a.pdf",
    )
    return GoldenPacketFixture(
        fixture_id="golden_packet_blocked",
        packet_status="blocked",
        document_bundle=_document_bundle(
            bundle_id="golden-blocked-packet",
            primary_goods_document="synthetic_invoice_a.pdf",
            documents=[
                _document_record(
                    filename="synthetic_invoice_a.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    title="Synthetic Commercial Invoice A",
                    page_range=[1],
                ),
                _document_record(
                    filename="synthetic_invoice_b.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    title="Synthetic Commercial Invoice B",
                    page_range=[2],
                    warnings=["Second primary invoice candidate for same packet."],
                ),
            ],
            goods_lines=[
                _goods_line(
                    line_id="goods-blocked-001",
                    description="Synthetic polymer material, grade pending confirmation",
                    quantity="1000",
                    value="1250.00",
                    hs_code=None,
                    source_document="synthetic_invoice_a.pdf",
                    package_document="synthetic_invoice_a.pdf",
                    page_number=1,
                    row_number=1,
                )
            ],
            missing_information=["confirmed_primary_goods_invoice", "document_supplied_hs_code"],
        ),
        validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.BLOCKED,
            issues=[
                DocumentValidationIssue(
                    issue_id="multiple_primary_goods_invoices",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="documents.primary_goods_invoice",
                    document="synthetic_invoice_a.pdf",
                    page_range=[1, 2],
                    message="Two synthetic commercial invoices are marked as primary.",
                    evidence_snippets=[
                        "synthetic_invoice_a.pdf marked primary.",
                        "synthetic_invoice_b.pdf marked primary.",
                    ],
                    suggested_action="Select the primary goods invoice before continuing.",
                ),
                DocumentValidationIssue(
                    issue_id="missing_classification_code:decl-line-blocked-001",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="goods.hs_code",
                    document="synthetic_invoice_a.pdf",
                    page_range=[1],
                    message="Synthetic goods line has no document-supplied HS/CN/TARIC code.",
                    evidence_snippets=["HS/CN/TARIC cell blank in the synthetic row."],
                    suggested_action="Collect or enter a reviewable classification basis.",
                ),
            ],
            blocking_issue_count=2,
            review_issue_count=0,
            can_process=False,
            requires_primary_invoice_confirmation=True,
        ),
        normalized_lines=[line],
        classification_workbenches=[
            DeclarationClassificationWorkbench(
                line_id=line.line_id,
                source_line_id=line.source_line_id,
                description=line.description,
                origin_country=line.origin_country,
                source_hs_code=None,
                candidates=[],
                confidence=ConfidenceLevel.LOW,
                confidence_reasoning="Blocked fixture waits for invoice and classification evidence.",
                missing_classification_attributes=["document-supplied HS/CN/TARIC code"],
                clarification_required=True,
                clarification_question="Which primary invoice and source classification code should be used?",
                review_actions=[
                    DeclarationClassificationReviewAction(
                        action_id="select_primary_invoice",
                        label="Select primary invoice",
                        reason="Downstream classification cannot proceed until one primary invoice is confirmed.",
                        blocking=True,
                    )
                ],
                decision=DeclarationClassificationDecision(
                    status=DeclarationClassificationDecisionStatus.NEEDS_INFO,
                    notes="Awaiting primary-invoice confirmation.",
                ),
                can_advance_to_taric_enrichment=False,
            )
        ],
    )


def build_all_golden_packet_fixtures() -> list[GoldenPacketFixture]:
    """Return all synthetic golden packet fixtures in deterministic order."""

    return [
        build_happy_path_golden_packet(),
        build_review_required_golden_packet(),
        build_blocked_golden_packet(),
    ]


def _document_bundle(
    *,
    bundle_id: str,
    goods_lines: list[DeclarationGoodsLine],
    documents: list[DocumentRecord] | None = None,
    primary_goods_document: str = "synthetic_invoice.pdf",
    invoice_quality_score: float = 0.96,
    invoice_quality_warnings: list[str] | None = None,
    goods_value: str = "1940.00",
    total_amount: str = "1940.00",
    conflicts: list[EvidenceConflict] | None = None,
    missing_information: list[str] | None = None,
) -> DocumentBundle:
    invoice_document = primary_goods_document
    records = documents or [
        _document_record(
            filename=invoice_document,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            role=DocumentRole.PRIMARY_GOODS_INVOICE,
            title="Synthetic Commercial Invoice",
            page_range=[1],
            quality_score=invoice_quality_score,
            quality_warnings=invoice_quality_warnings or [],
        ),
        _document_record(
            filename="synthetic_packing_list.pdf",
            document_type=DocumentType.PACKING_LIST,
            role=DocumentRole.SUPPORTING_PACKING,
            title="Synthetic Packing List",
            page_range=[1],
        ),
        _document_record(
            filename="synthetic_bill_of_lading.pdf",
            document_type=DocumentType.BILL_OF_LADING,
            role=DocumentRole.SUPPORTING_TRANSPORT,
            title="Synthetic Bill of Lading",
            page_range=[1],
        ),
    ]
    document_links = _document_links_for_records(records, invoice_document)
    return DocumentBundle(
        bundle_id=bundle_id,
        documents=records,
        document_links=document_links,
        primary_goods_document=primary_goods_document,
        supporting_documents=[
            record.filename
            for record in records
            if record.filename != primary_goods_document and record.role != DocumentRole.PRIMARY_GOODS_INVOICE
        ],
        goods_candidates=[
            GoodsLineCandidate(
                description=str(line.description.value) if line.description is not None else "",
                value=float(line.value.value) if line.value is not None else None,
                currency="EUR",
                quantity=float(line.quantity.value) if line.quantity is not None else None,
                unit=str(line.unit.value) if line.unit is not None else None,
                origin_country=str(line.origin_country.value) if line.origin_country is not None else None,
                source_document_type=DocumentType.COMMERCIAL_INVOICE,
                confidence=line.confidence,
                provenance=[anchor.to_provenance() for fact in line.facts() for anchor in fact.anchors],
            )
            for line in goods_lines
        ],
        merged_goods_candidates=[
            GoodsLineCandidate(
                description=str(line.description.value) if line.description is not None else "",
                value=float(line.value.value) if line.value is not None else None,
                currency="EUR",
                quantity=float(line.quantity.value) if line.quantity is not None else None,
                unit=str(line.unit.value) if line.unit is not None else None,
                origin_country=str(line.origin_country.value) if line.origin_country is not None else None,
                source_document_type=DocumentType.COMMERCIAL_INVOICE,
                confidence=line.confidence,
                provenance=[anchor.to_provenance() for fact in line.facts() for anchor in fact.anchors],
            )
            for line in goods_lines
        ],
        declaration_facts=DeclarationFactBundle(
            parties=PartyDeclarationFacts(
                seller=_fact(
                    "party.seller",
                    DeclarationFactCategory.PARTY,
                    "Synthetic Seller Ltd.",
                    invoice_document,
                ),
                buyer=_fact(
                    "party.buyer",
                    DeclarationFactCategory.PARTY,
                    "Synthetic Buyer Ltd.",
                    invoice_document,
                ),
            ),
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact(
                    "invoice.invoice_number",
                    DeclarationFactCategory.INVOICE,
                    "SYN-INV-001",
                    invoice_document,
                ),
                invoice_date=_fact(
                    "invoice.invoice_date",
                    DeclarationFactCategory.INVOICE,
                    "2026-06-01",
                    invoice_document,
                ),
                goods_value=_fact(
                    "invoice.goods_value",
                    DeclarationFactCategory.INVOICE,
                    goods_value,
                    invoice_document,
                ),
                total_amount=_fact(
                    "invoice.total_amount",
                    DeclarationFactCategory.INVOICE,
                    total_amount,
                    invoice_document,
                ),
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=_fact(
                    "currency.transaction_currency",
                    DeclarationFactCategory.CURRENCY,
                    "EUR",
                    invoice_document,
                )
            ),
            incoterms=IncotermDeclarationFacts(
                incoterm=_fact(
                    "incoterms.incoterm",
                    DeclarationFactCategory.INCOTERM,
                    "DAP",
                    invoice_document,
                )
            ),
            countries=CountryDeclarationFacts(
                origin_country=_fact(
                    "country.origin_country",
                    DeclarationFactCategory.COUNTRY,
                    "DE",
                    invoice_document,
                )
            ),
            reference_numbers=ReferenceNumberDeclarationFacts(
                invoice_number=_fact(
                    "references.invoice_number",
                    DeclarationFactCategory.REFERENCE_NUMBER,
                    "SYN-INV-001",
                    invoice_document,
                )
            ),
            goods=GoodsDeclarationFacts(lines=goods_lines),
            conflicts=conflicts or [],
        ),
        missing_information=missing_information or [],
        conflicts=conflicts or [],
    )


def _document_record(
    *,
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    title: str,
    page_range: list[int],
    quality_score: float | None = None,
    quality_warnings: list[str] | None = None,
    warnings: list[str] | None = None,
) -> DocumentRecord:
    return DocumentRecord(
        document_id=f"golden-document:{filename}",
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.93,
        title=title,
        warnings=warnings or [],
        provenance=[_provenance(filename, "document.type")],
        usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
        page_range=page_range,
        page_source_summary="synthetic_ocr_fixture",
        quality_warnings=quality_warnings or [],
        quality_score=quality_score,
    )


def _document_links_for_records(
    records: list[DocumentRecord],
    invoice_document: str,
) -> list[DocumentLink]:
    links: list[DocumentLink] = []
    filenames = {record.filename for record in records}
    if invoice_document not in filenames:
        return links

    packing_document = next(
        (record.filename for record in records if record.role == DocumentRole.SUPPORTING_PACKING),
        None,
    )
    if packing_document is not None:
        links.append(
            DocumentLink(
                source_filename=packing_document,
                target_filename=invoice_document,
                relation="supports_goods_lines",
                confidence=0.91,
                evidence=[_provenance(packing_document, "package.count")],
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[DocumentEvidenceUse.CLASSIFICATION, DocumentEvidenceUse.VALUATION],
                shipment_linkage=DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT,
            )
        )

    transport_document = next(
        (record.filename for record in records if record.role == DocumentRole.SUPPORTING_TRANSPORT),
        None,
    )
    if transport_document is not None:
        links.append(
            DocumentLink(
                source_filename=transport_document,
                target_filename=invoice_document,
                relation="supports_transport_reference",
                confidence=0.88,
                evidence=[_provenance(transport_document, "transport.reference")],
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.CLASSIFICATION],
                shipment_linkage=DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT,
            )
        )
    return links


def _goods_line(
    *,
    line_id: str,
    description: str,
    quantity: str,
    value: str,
    hs_code: str | None,
    source_document: str = "synthetic_invoice.pdf",
    package_document: str = "synthetic_packing_list.pdf",
    page_number: int,
    row_number: int,
) -> DeclarationGoodsLine:
    return DeclarationGoodsLine(
        line_id=line_id,
        description=_fact(
            f"goods.{line_id}.description",
            DeclarationFactCategory.GOODS,
            description,
            source_document,
            page_number=page_number,
            row_number=row_number,
        ),
        quantity=_fact(
            f"goods.{line_id}.quantity",
            DeclarationFactCategory.GOODS,
            quantity,
            source_document,
            page_number=page_number,
            row_number=row_number,
        ),
        unit=_fact(
            f"goods.{line_id}.unit",
            DeclarationFactCategory.GOODS,
            "kg",
            source_document,
            page_number=page_number,
            row_number=row_number,
        ),
        value=_fact(
            f"goods.{line_id}.value",
            DeclarationFactCategory.GOODS,
            value,
            source_document,
            page_number=page_number,
            row_number=row_number,
        ),
        currency=_fact(
            f"goods.{line_id}.currency",
            DeclarationFactCategory.GOODS,
            "EUR",
            source_document,
            page_number=page_number,
            row_number=row_number,
        ),
        origin_country=_fact(
            f"goods.{line_id}.origin_country",
            DeclarationFactCategory.GOODS,
            "DE",
            source_document,
            page_number=page_number,
            row_number=row_number,
        ),
        hs_code=(
            _fact(
                f"goods.{line_id}.hs_code",
                DeclarationFactCategory.GOODS,
                hs_code,
                source_document,
                page_number=page_number,
                row_number=row_number,
            )
            if hs_code is not None
            else None
        ),
        package_count=_fact(
            f"goods.{line_id}.package_count",
            DeclarationFactCategory.GOODS,
            "40 bags",
            package_document,
            page_number=1,
            row_number=row_number,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        confidence=0.91,
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    source_document: str,
    *,
    page_number: int = 1,
    row_number: int | None = None,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        label=key.replace(".", " ").replace("_", " ").title(),
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"Synthetic evidence for {key}",
                page_number=page_number,
                row_number=row_number,
                table_id="synthetic-invoice-lines" if row_number is not None else None,
                confidence=0.9,
            )
        ],
        material=True,
    )


def _normalized_line(
    *,
    line_id: str,
    source_line_id: str,
    description: str,
    quantity: float,
    net_mass: str,
    value: str,
    hs_code: str | None,
    density: Decimal | None,
    trade_name: str,
    polymer_type: str | None,
    packaging_summary: str,
    source_document: str = "synthetic_invoice.pdf",
    package_document: str = "synthetic_packing_list.pdf",
) -> NormalizedDeclarationLine:
    document_reference = DeclarationDocumentReference(
        source_document=source_document,
        field_path=f"goods.{source_line_id}.description",
        excerpt=f"Synthetic row for {description}",
        page_number=1,
        row_number=1,
        confidence=0.9,
    )
    return NormalizedDeclarationLine(
        line_id=line_id,
        source_line_id=source_line_id,
        sku=f"SYN-{line_id[-3:]}",
        description=description,
        quantity=quantity,
        unit="kg",
        net_mass=net_mass,
        gross_mass=net_mass,
        package_count=packaging_summary.split(" on ", maxsplit=1)[0],
        package_type="bags on pallets",
        value=value,
        currency="EUR",
        origin_country="DE",
        supplier="Synthetic Supplier Ltd.",
        hs_code=hs_code,
        document_references=[document_reference],
        confidence=0.91 if hs_code else 0.6,
        classification_evidence=ClassificationEvidenceProfile(
            line_id=line_id,
            trade_name=trade_name,
            material_family="polymer resin",
            polymer_type=polymer_type,
            physical_form="granules in bags",
            packaging_summary=packaging_summary,
            package_count=packaging_summary.split(" on ", maxsplit=1)[0],
            package_type="bags on pallets",
            net_weight=net_mass,
            gross_weight=net_mass,
            density_value=density,
            density_unit="g/cm3" if density is not None else None,
            document_hs_codes=(
                [
                    DocumentSuppliedClassificationCode(
                        code=hs_code,
                        source_document=source_document,
                        document_type=DocumentType.COMMERCIAL_INVOICE,
                        page_number=1,
                        excerpt=f"Synthetic source code {hs_code}",
                        confidence=0.9,
                        role="source_declared",
                        source_reliability_for_field="high",
                        evidence_strength="decisive",
                    )
                ]
                if hs_code
                else []
            ),
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="granules in bags",
                    source_document=package_document,
                    field_path="package.physical_presentation",
                    excerpt=packaging_summary,
                    page_number=1,
                    confidence=0.9,
                    evidence_strength="corroborating",
                )
            ],
            evidence_refs=[document_reference.to_provenance()],
            summary="Synthetic polymer resin line with reviewable invoice and packing-list provenance.",
        ),
    )


def _approved_workbench(
    *,
    line: NormalizedDeclarationLine,
    selected_taric_code: str,
    description: str,
) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        origin_country=line.origin_country,
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code=selected_taric_code,
                description=description,
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
                reasoning="Synthetic document code and primary-form evidence support this candidate.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Synthetic document code, physical form, and line evidence align.",
        gir_reasoning="Synthetic fixture expects reviewer-verifiable classification evidence.",
        legal_notes=["Synthetic fixture only; not legal advice."],
        decision=DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.APPROVED,
            selected_taric_code=selected_taric_code,
            reviewer="fixture-reviewer",
            notes="Synthetic golden packet approved candidate.",
        ),
        can_advance_to_taric_enrichment=True,
    )


def _review_workbench(
    *,
    line: NormalizedDeclarationLine,
    selected_taric_code: str,
    action_id: str,
    action_label: str,
    action_reason: str,
) -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        origin_country=line.origin_country,
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code=selected_taric_code,
                description="Polyethylene having a specific gravity of 0.94 or more",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED,
                reasoning="Candidate is plausible but OCR evidence requires review.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.MEDIUM,
        confidence_reasoning=action_reason,
        missing_classification_attributes=["review-confirmed OCR density evidence"],
        gir_reasoning="Review is required before treating the candidate as ready.",
        review_actions=[
            DeclarationClassificationReviewAction(
                action_id=action_id,
                label=action_label,
                reason=action_reason,
                blocking=True,
            )
        ],
        decision=DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.PENDING,
            notes="Synthetic review-required packet.",
        ),
        can_advance_to_taric_enrichment=False,
    )


def _provenance(source_document: str, field_path: str) -> EvidenceProvenance:
    return EvidenceProvenance(
        source_document=source_document,
        source_type="synthetic_fixture",
        field_path=field_path,
        excerpt=f"Synthetic evidence for {field_path}",
        page_number=1,
        confidence=0.9,
    )
