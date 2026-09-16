"""SET8-002 regression coverage for Certificate of Origin evidence."""

from __future__ import annotations

from decimal import Decimal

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
    DocumentValidationEngine,
    GoodsDeclarationFacts,
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    StructuredDocumentExtraction,
    StructuredDocumentLineItem,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceProvenance


def test_complete_certificate_preserves_identity_linkage_rows_and_dossier_evidence() -> None:
    """Complete COO facts remain anchored, row-scoped, and non-authoritative HS evidence."""

    bundle = _apply_certificate(_invoice_bundle(), _certificate_items())

    rows = bundle.declaration_facts.certificate_goods_rows
    assert len(rows) == 2
    assert {row.origin_country for row in rows} == {"CN"}
    assert {row.certificate_reference for row in rows} == {"COO-CN-2020-88"}
    assert {row.invoice_reference for row in rows} == {"INV-SET8-002"}
    assert [(row.package_count, row.package_form) for row in rows] == [
        (Decimal("20"), "drums"),
        (Decimal("10"), "drums"),
    ]
    assert [(row.net_weight, row.gross_weight, row.weight_unit) for row in rows] == [
        (Decimal("20000"), Decimal("20400"), "KG"),
        (Decimal("10000"), Decimal("10200"), "KG"),
    ]
    assert rows[0].source_provenance[0].table_id == "coo-goods"
    assert rows[1].source_provenance[0].row_number == 2

    country = bundle.declaration_facts.countries.origin_country
    assert country is not None and country.value == "CN"
    assert country.anchors[0].source_document == "certificate_of_origin.pdf"
    assert bundle.declaration_facts.invoice.invoice_number is None
    assert bundle.declaration_facts.reference_numbers.invoice_number is not None
    assert bundle.declaration_facts.reference_numbers.invoice_number.value == "INV-SET8-002"
    assert any(
        fact.key == "certificate.reference" and fact.value == "COO-CN-2020-88"
        for fact in bundle.declaration_facts.alternatives
    )

    report = DocumentValidationEngine().validate(bundle)
    assert not any(issue.issue_id.startswith("certificate_goods_row_coverage:") for issue in report.issues)
    assert not any(issue.issue_id.startswith("certificate_origin_country_conflict:") for issue in report.issues)

    normalized = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    assert [line.origin_country for line in normalized.lines] == ["CN", "CN"]
    assert [line.hs_code for line in normalized.lines] == ["280920", "280920"]
    for line in normalized.lines:
        assert line.classification_evidence is not None
        codes = line.classification_evidence.document_hs_codes
        assert [(code.normalized_code, code.evidence_strength) for code in codes] == [("280920", "corroborating")]


def test_missing_certificate_row_creates_explicit_reviewer_link_question() -> None:
    """Partial COO row coverage is evidence needing review, not absent evidence."""

    bundle = _apply_certificate(_invoice_bundle(), _certificate_items()[:1])
    report = DocumentValidationEngine().validate(bundle)

    issue = next(issue for issue in report.issues if issue.issue_id.startswith("certificate_goods_row_coverage:"))
    assert issue.severity.value == "review_required"
    assert "1 of 2 invoice rows" in issue.message
    assert "reviewer linkage" in issue.message
    assert "no origin evidence" not in issue.message.casefold()

    empty_bundle = _apply_certificate(_invoice_bundle(), [])
    empty_report = DocumentValidationEngine().validate(empty_bundle)
    empty_issue = next(
        issue for issue in empty_report.issues if issue.issue_id.startswith("certificate_goods_row_coverage:")
    )
    assert "0 of 2 invoice rows" in empty_issue.message
    assert empty_issue.severity.value == "review_required"


def test_conflicting_certificate_row_country_requires_review() -> None:
    """A row country that conflicts with the anchored header cannot pass silently."""

    items = _certificate_items()
    items[0] = items[0].model_copy(update={"origin_country": "US"})
    bundle = _apply_certificate(_invoice_bundle(), items)
    report = DocumentValidationEngine().validate(bundle)

    issue = next(issue for issue in report.issues if issue.issue_id.startswith("certificate_origin_country_conflict:"))
    assert issue.severity.value == "review_required"
    assert set(issue.evidence_snippets) == {"CN", "US"}
    assert "remains evidence" in issue.message


def test_certificate_schema_labels_non_preferential_evidence_without_preference_claim() -> None:
    """COO review fields do not introduce preferential-proof or REX semantics."""

    schema = get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN)
    assert schema.role == DocumentRole.SUPPORTING_ORIGIN
    assert "reference.invoice_number" in {field.key for field in schema.fields}
    columns = {column.key for column in schema.line_item_columns}
    assert {
        "invoice_reference",
        "package_count",
        "package_form",
        "net_weight",
        "gross_weight",
        "weight_unit",
    }.issubset(columns)
    assert not any("rex" in key.casefold() or "prefer" in key.casefold() for key in columns)

    legacy = DocumentObjectExtractionAgent(
        enabled=False,
        repair_enabled=False,
    )._legacy_to_schema_extraction(
        StructuredDocumentExtraction(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            line_items=[
                StructuredDocumentLineItem(
                    description="Phosphoric Acid",
                    invoice_reference="INV-SET8-002",
                    weight_unit="KG",
                )
            ],
        ),
        schema,
    )
    assert legacy.line_items[0].invoice_reference == "INV-SET8-002"
    assert legacy.line_items[0].weight_unit == "KG"


def _invoice_bundle() -> DocumentBundle:
    invoice = "commercial_invoice.pdf"
    lines = [
        _line("invoice-line-1", "Phosphoric Acid 85% Grade A", "20000", invoice, 1),
        _line("invoice-line-2", "Phosphoric Acid 85% Grade B", "10000", invoice, 2),
    ]
    return DocumentBundle(
        bundle_id="set8-002",
        documents=[
            DocumentRecord(
                document_id="doc-invoice-set8-002",
                filename=invoice,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
                confidence=0.98,
            ),
            DocumentRecord(
                document_id="doc-coo-set8-002",
                filename="certificate_of_origin.pdf",
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
                confidence=0.94,
            ),
        ],
        primary_goods_document=invoice,
        document_links=[
            DocumentLink(
                source_filename="certificate_of_origin.pdf",
                target_filename=invoice,
                relation="supports_non_preferential_origin_evidence",
                confidence=0.94,
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[
                    DocumentEvidenceUse.ORIGIN,
                    DocumentEvidenceUse.CLASSIFICATION,
                ],
            )
        ],
        declaration_facts=DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=lines),
        ),
    )


def _apply_certificate(
    bundle: DocumentBundle,
    items: list[SchemaLineItem],
) -> DocumentBundle:
    fields = [
        _field("origin.proof_type", "Certificate of Origin", "proof type"),
        _field("country.origin_country", "CN", "Country of origin: China"),
        _field("certificate.reference", "COO-CN-2020-88", "Certificate No COO-CN-2020-88"),
        _field("certificate.issuing_authority", "China Chamber of Commerce", "Issued by China Chamber"),
        _field("reference.invoice_number", "INV-SET8-002", "Invoice INV-SET8-002"),
    ]
    return DocumentObjectExtractionAgent(enabled=False, repair_enabled=False).apply_extraction(
        base_bundle=bundle,
        extraction=SchemaExtractionResult(
            document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
            role=DocumentRole.SUPPORTING_ORIGIN,
            fields=fields,
            line_items=items,
        ),
        filename="certificate_of_origin.pdf",
        source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
        schema=get_review_schema(DocumentType.CERTIFICATE_OF_ORIGIN),
    )


def _certificate_items() -> list[SchemaLineItem]:
    values = [
        ("Phosphoric Acid 85% Grade A", 20000, Decimal("20"), Decimal("20000"), Decimal("20400")),
        ("Phosphoric Acid 85% Grade B", 10000, Decimal("10"), Decimal("10000"), Decimal("10200")),
    ]
    return [
        SchemaLineItem(
            description=description,
            quantity=quantity,
            unit="KG",
            origin_country="CN",
            document_hs_code="2809.20",
            certificate_reference="COO-CN-2020-88",
            issuing_authority="China Chamber of Commerce",
            invoice_reference="INV-SET8-002",
            package_count=package_count,
            package_form="drums",
            net_weight=net_weight,
            gross_weight=gross_weight,
            weight_unit="KG",
            source_excerpt=f"{description} {quantity} KG HS 2809.20 origin China",
            confidence=0.94,
            source_provenance=[
                EvidenceProvenance(
                    source_document="certificate_of_origin.pdf",
                    source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                    field_path=f"certificate.goods_rows[{index}]",
                    excerpt=f"{description} {quantity} KG HS 2809.20 origin China",
                    page_number=1,
                    table_id="coo-goods",
                    row_number=index,
                    confidence=0.94,
                )
            ],
        )
        for index, (description, quantity, package_count, net_weight, gross_weight) in enumerate(
            values,
            start=1,
        )
    ]


def _field(key: str, value: str, excerpt: str) -> SchemaFieldValue:
    return SchemaFieldValue(
        key=key,
        value=value,
        source_excerpt=excerpt,
        confidence=0.94,
        source_provenance=[
            EvidenceProvenance(
                source_document="certificate_of_origin.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path=key,
                excerpt=excerpt,
                page_number=1,
                confidence=0.94,
            )
        ],
    )


def _line(
    line_id: str,
    description: str,
    quantity: str,
    document: str,
    row_number: int,
) -> DeclarationGoodsLine:
    return DeclarationGoodsLine(
        line_id=line_id,
        description=_fact("goods.description", description, document, row_number),
        quantity=_fact("goods.quantity", quantity, document, row_number),
        unit=_fact("goods.unit", "KG", document, row_number),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        confidence=0.96,
    )


def _fact(
    key: str,
    value: str,
    document: str,
    row_number: int,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        confidence=0.96,
        anchors=[
            DeclarationSourceAnchor(
                source_document=document,
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path=key,
                excerpt=value,
                page_number=1,
                row_number=row_number,
                confidence=0.96,
            )
        ],
        material=True,
    )
