"""Regression coverage for certificate goods and technical analysis facts."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.declaration_classification import _line_context
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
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
    DocumentType,
    GoodsDeclarationFacts,
    GoodsLineCandidate,
    ReviewFieldCorrection,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    apply_review_corrections,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceProvenance


def test_certificate_and_coa_review_schemas_capture_rows() -> None:
    """Origin certificates and COAs expose their material row columns."""

    certificate_columns = {
        column.key
        for column in get_review_schema(
            DocumentType.CERTIFICATE_OF_ORIGIN
        ).line_item_columns
    }
    analysis_columns = {
        column.key
        for column in get_review_schema(
            DocumentType.CERTIFICATE_OF_ANALYSIS
        ).line_item_columns
    }

    assert {
        "description",
        "quantity",
        "unit",
        "origin_country",
        "document_hs_code",
        "certificate_reference",
        "issuing_authority",
    }.issubset(certificate_columns)
    assert {
        "analyte",
        "analysis_result",
        "analysis_unit",
        "test_method",
        "specification",
        "lot_batch_number",
    }.issubset(analysis_columns)


def test_set8_certificate_and_coa_facts_reach_decision_dossier() -> None:
    """Synthetic SET_8 evidence survives extraction with source provenance."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = _set8_bundle()
    certificate_excerpt = (
        "Certificate COO-CN-2020-88 | Phosphoric Acid | 40000 KG | "
        "Origin China | HS 2809.20 | China Council for the Promotion of International Trade"
    )
    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            line_items=[
                SchemaLineItem(
                    description="Phosphoric Acid 85% Technical Grade",
                    quantity=40000,
                    unit="KG",
                    origin_country="CN",
                    document_hs_code="2809.20",
                    certificate_reference="COO-CN-2020-88",
                    issuing_authority=(
                        "China Council for the Promotion of International Trade"
                    ),
                    source_excerpt=certificate_excerpt,
                    confidence=0.93,
                    source_provenance=[
                        EvidenceProvenance(
                            source_document="certificate_of_origin.pdf",
                            source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                            field_path="certificate.goods_rows[1]",
                            excerpt=certificate_excerpt,
                            page_number=1,
                            table_id="coo-goods-table",
                            row_number=1,
                            confidence=0.93,
                        )
                    ],
                )
            ],
        ),
        filename="certificate_of_origin.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN),
    )

    coa_rows = [
        (
            "Acid content",
            "85.19",
            "%",
            "Titration",
            "min 85.0",
        ),
        (
            "P2O5",
            "61.7",
            "%",
            "Calculated",
            "min 61.5",
        ),
    ]
    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
            role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            line_items=[
                SchemaLineItem(
                    description="Phosphoric Acid 85% Technical Grade",
                    analyte=analyte,
                    analysis_result=result,
                    analysis_unit=unit,
                    test_method=method,
                    specification=specification,
                    lot_batch_number="PA-2020-10-02",
                    source_excerpt=(
                        f"Lot PA-2020-10-02 | {analyte} | {result} {unit} | "
                        f"{method} | {specification}"
                    ),
                    confidence=0.94,
                    source_provenance=[
                        EvidenceProvenance(
                            source_document="certificate_of_analysis.pdf",
                            source_type=DocumentType.CERTIFICATE_OF_ANALYSIS.value,
                            field_path=f"technical.analysis_rows[{index}]",
                            excerpt=(
                                f"Lot PA-2020-10-02 | {analyte} | {result} {unit} | "
                                f"{method} | {specification}"
                            ),
                            page_number=1,
                            table_id="coa-results-table",
                            row_number=index,
                            confidence=0.94,
                        )
                    ],
                )
                for index, (analyte, result, unit, method, specification) in enumerate(
                    coa_rows,
                    start=1,
                )
            ],
        ),
        filename="certificate_of_analysis.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ANALYSIS.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ANALYSIS),
    )

    certificate_row = bundle.declaration_facts.certificate_goods_rows[0]
    assert certificate_row.origin_country == "CN"
    assert certificate_row.description == "Phosphoric Acid 85% Technical Grade"
    assert certificate_row.quantity == Decimal("40000")
    assert certificate_row.unit == "KG"
    assert certificate_row.document_hs_code == "2809.20"
    assert certificate_row.certificate_reference == "COO-CN-2020-88"
    assert "China Council" in certificate_row.issuing_authority
    assert certificate_row.source_provenance[0].page_number == 1
    assert certificate_row.source_provenance[0].table_id == "coo-goods-table"
    assert certificate_row.source_provenance[0].row_number == 1

    technical_rows = bundle.declaration_facts.technical_analysis_rows
    assert [(row.analyte, row.result, row.unit) for row in technical_rows] == [
        ("Acid content", "85.19", "%"),
        ("P2O5", "61.7", "%"),
    ]
    assert technical_rows[0].method == "Titration"
    assert technical_rows[0].specification == "min 85.0"
    assert technical_rows[0].lot_batch_number == "PA-2020-10-02"
    assert technical_rows[1].source_provenance[0].table_id == "coa-results-table"

    bundle = DocumentBundle.model_validate(bundle.model_dump(mode="json"))
    assert bundle.declaration_facts.certificate_goods_rows[0].quantity == Decimal(
        "40000"
    )
    assert bundle.declaration_facts.technical_analysis_rows[1].result == "61.7"

    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    assert len(normalized.lines) == 1
    line = normalized.lines[0]
    evidence = line.classification_evidence
    assert line.origin_country == "CN"
    assert line.hs_code == "280920"  # Evidence candidate; not an approved TARIC code.
    assert evidence is not None
    assert [code.normalized_code for code in evidence.document_hs_codes] == [
        "280920"
    ]
    assert evidence.document_hs_codes[0].evidence_strength == "corroborating"
    assert [row.analyte for row in evidence.technical_analysis_rows] == [
        "Acid content",
        "P2O5",
    ]
    context = _line_context(line)
    assert "Acid content 85.19%" in context
    assert "P2O5 61.7%" in context
    assert "Document HS/CN evidence: 280920" in context


def test_raw_table_html_cannot_become_certificate_authority_or_stamp() -> None:
    """Markup artifacts stay out of authority and stamp fact values."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    raw_html = "<table><tr><td>Issuing authority</td><td>STAMP</td></tr></table>"
    bundle = agent.apply_extraction(
        base_bundle=_set8_bundle(),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            fields=[
                SchemaFieldValue(
                    key="certificate.issuing_authority",
                    value=raw_html,
                    source_excerpt=raw_html,
                    confidence=0.9,
                ),
                SchemaFieldValue(
                    key="certificate.stamp",
                    value="<td>STAMP</td>",
                    source_excerpt=raw_html,
                    confidence=0.9,
                ),
            ],
        ),
        filename="certificate_of_origin.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN),
        ocr_text=raw_html,
    )

    unsafe_keys = {"certificate.issuing_authority", "certificate.stamp"}
    assert not any(
        fact.key in unsafe_keys
        for fact in bundle.declaration_facts.alternatives
    )
    assert any("markup" in issue.casefold() for issue in bundle.missing_information)


def test_certificate_and_analysis_row_corrections_revalidate_and_keep_audit_history() -> None:
    """Human row edits retain provenance, prior values, and revalidation output."""

    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    row_excerpt = "Phosphoric Acid | CN | 2809.20"
    bundle = agent.apply_extraction(
        base_bundle=_set8_bundle(),
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            line_items=[
                SchemaLineItem(
                    description="Phosphoric Acid 85% Technical Grade",
                    origin_country="CN",
                    document_hs_code="2809.20",
                    source_excerpt=row_excerpt,
                    source_provenance=[
                        EvidenceProvenance(
                            source_document="certificate_of_origin.pdf",
                            field_path="certificate.goods_rows[1]",
                            excerpt=row_excerpt,
                            page_number=1,
                            table_id="coo-goods-table",
                            row_number=1,
                        )
                    ],
                )
            ],
        ),
        filename="certificate_of_origin.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN),
    )
    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
            role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            line_items=[
                SchemaLineItem(
                    description="Phosphoric Acid 85% Technical Grade",
                    analyte="Acid content",
                    analysis_result="85.19",
                    analysis_unit="%",
                    lot_batch_number="PA-2020-10-02",
                    source_excerpt="Acid content | 85.19 | %",
                )
            ],
        ),
        filename="certificate_of_analysis.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ANALYSIS.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ANALYSIS),
    )
    provenance_before = bundle.declaration_facts.certificate_goods_rows[
        0
    ].source_provenance[0].model_dump()

    result = apply_review_corrections(
        bundle,
        [
            ReviewFieldCorrection(
                field_key="certificate_goods_rows[0].origin_country",
                corrected_value="US",
                correction_id="correction-origin-1",
                reviewer_id="broker@example.test",
            ),
            ReviewFieldCorrection(
                field_key="technical_analysis_rows[0].result",
                corrected_value="85.20",
                correction_id="correction-analysis-1",
                reviewer_id="broker@example.test",
            ),
        ],
    )

    assert bundle.declaration_facts.certificate_goods_rows[0].origin_country == "CN"
    assert bundle.declaration_facts.technical_analysis_rows[0].result == "85.19"
    assert result.updated_bundle.declaration_facts.certificate_goods_rows[0].origin_country == "US"
    assert result.updated_bundle.declaration_facts.technical_analysis_rows[0].result == "85.20"
    assert [record.previous_value for record in result.applied_corrections] == [
        "CN",
        "85.19",
    ]
    assert [record.corrected_value for record in result.applied_corrections] == [
        "US",
        "85.20",
    ]
    assert [record.correction_id for record in result.applied_corrections] == [
        "correction-origin-1",
        "correction-analysis-1",
    ]
    assert (
        result.updated_bundle.declaration_facts.certificate_goods_rows[
            0
        ].source_provenance[0].model_dump()
        == provenance_before
    )
    assert result.validation_report is not None
    normalized = normalize_declaration_lines(
        result.updated_bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in result.updated_bundle.documents
        },
        primary_goods_document=result.updated_bundle.primary_goods_document,
        document_links=result.updated_bundle.document_links,
    )
    assert normalized.lines[0].origin_country == "US"
    assert "Acid content 85.20%" in _line_context(normalized.lines[0])
    assert "Acid content 85.19%" not in _line_context(normalized.lines[0])


def _set8_bundle() -> DocumentBundle:
    invoice_name = "commercial_invoice.pdf"
    description = "Phosphoric Acid 85% Technical Grade"
    candidate = GoodsLineCandidate(
        description=description,
        value=24000,
        currency="USD",
        quantity=40000,
        unit="KG",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[
            EvidenceProvenance(
                source_document=invoice_name,
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path="goods.description",
                excerpt=f"{description} 40000 KG USD 24000",
                page_number=1,
                row_number=1,
                confidence=0.95,
            )
        ],
    )
    line = DeclarationGoodsLine(
        line_id="invoice-line-001",
        description=_fact("goods.description", description, invoice_name),
        quantity=_fact("goods.quantity", "40000", invoice_name),
        unit=_fact("goods.unit", "KG", invoice_name),
        value=_fact("goods.value", "24000 USD", invoice_name),
        currency=_fact("goods.currency", "USD", invoice_name),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        confidence=0.95,
    )
    return DocumentBundle(
        bundle_id="synthetic-set8",
        documents=[
            DocumentRecord(
                filename=invoice_name,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
            ),
            DocumentRecord(
                filename="certificate_of_origin.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
                confidence=0.93,
            ),
            DocumentRecord(
                filename="certificate_of_analysis.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ANALYSIS,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                confidence=0.94,
            ),
        ],
        document_links=[
            DocumentLink(
                source_filename="certificate_of_origin.pdf",
                target_filename=invoice_name,
                relation="same goods and shipment",
                confidence=0.93,
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[
                    DocumentEvidenceUse.ORIGIN,
                    DocumentEvidenceUse.CLASSIFICATION,
                ],
            ),
            DocumentLink(
                source_filename="certificate_of_analysis.pdf",
                target_filename=invoice_name,
                relation="same product and lot",
                confidence=0.94,
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[DocumentEvidenceUse.CLASSIFICATION],
            ),
        ],
        primary_goods_document=invoice_name,
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate.model_copy(deep=True)],
        declaration_facts=DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=[line]),
        ),
    )


def _fact(key: str, value: str, document: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document=document,
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path=key,
                excerpt=value,
                page_number=1,
                row_number=1,
                confidence=0.95,
            )
        ],
        material=True,
    )
