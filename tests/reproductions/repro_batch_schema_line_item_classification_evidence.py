"""Reproduce missing classification evidence propagation from schema extraction."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import sys


ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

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
    SchemaExtractionResult,
    SchemaFieldValue,
    SchemaLineItem,
    get_review_schema,
)
from customs_assistant.batch.document_intelligence.structured_extraction import (
    DocumentObjectExtractionAgent,
)
from customs_assistant.core.models import EvidenceProvenance


def _fact(
    key: str,
    value: object,
    *,
    document: str,
    document_type: DocumentType,
    excerpt: str,
    category: DeclarationFactCategory = DeclarationFactCategory.GOODS,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document=document,
                source_type=document_type.value,
                field_path=key,
                excerpt=excerpt,
                page_number=1,
                line_number=1,
                row_number=1,
                confidence=0.9,
            )
        ],
        material=True,
    )


def _bundle() -> DocumentBundle:
    invoice_document = "commercial_invoice.pdf"
    candidate = GoodsLineCandidate(
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        value=25712.50,
        currency="EUR",
        quantity=23.375,
        unit="MT",
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
        provenance=[
            EvidenceProvenance(
                source_document=invoice_document,
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path="goods.description",
                excerpt="PE - HDPE PIPE - HOSTALEN CRP100 BLACK 23.375 MT EUR 25712.50",
                page_number=1,
                line_number=1,
                confidence=0.92,
            )
        ],
    )
    line = DeclarationGoodsLine(
        line_id="goods-001",
        description=_fact(
            "goods.description",
            "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
            document=invoice_document,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            excerpt="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        ),
        quantity=_fact(
            "goods.quantity",
            "23.375",
            document=invoice_document,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            excerpt="23.375 MT",
        ),
        unit=_fact(
            "goods.unit",
            "MT",
            document=invoice_document,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            excerpt="23.375 MT",
        ),
        value=_fact(
            "goods.value",
            "25712.50 EUR",
            document=invoice_document,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            excerpt="EUR 25712.50",
        ),
        currency=_fact(
            "goods.currency",
            "EUR",
            document=invoice_document,
            document_type=DocumentType.COMMERCIAL_INVOICE,
            excerpt="EUR 25712.50",
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    return DocumentBundle(
        bundle_id="schema-line-evidence-repro",
        documents=[
            DocumentRecord(
                filename=invoice_document,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
            ),
            DocumentRecord(
                filename="packing_list.pdf",
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.SUPPORTING_PACKING,
                confidence=0.9,
            ),
            DocumentRecord(
                filename="Bill_of_Landing.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.9,
            ),
            DocumentRecord(
                filename="inspection_certificate.pdf",
                document_type=DocumentType.INSPECTION_CERTIFICATE,
                role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                confidence=0.9,
            ),
        ],
        document_links=[
            DocumentLink(
                source_filename="packing_list.pdf",
                target_filename=invoice_document,
                relation="same product and shipment",
                confidence=0.9,
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[DocumentEvidenceUse.CLASSIFICATION],
            ),
            DocumentLink(
                source_filename="Bill_of_Landing.pdf",
                target_filename=invoice_document,
                relation="same product and shipment",
                confidence=0.9,
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[DocumentEvidenceUse.CLASSIFICATION],
            ),
            DocumentLink(
                source_filename="inspection_certificate.pdf",
                target_filename=invoice_document,
                relation="same product and shipment",
                confidence=0.9,
                applicability=DocumentLinkApplicability.LINKED,
                usable_for=[DocumentEvidenceUse.CLASSIFICATION],
            ),
        ],
        primary_goods_document=invoice_document,
        goods_candidates=[candidate],
        merged_goods_candidates=[candidate.model_copy(deep=True)],
        declaration_facts=DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=[line]),
        ),
    )


def main() -> int:
    agent = DocumentObjectExtractionAgent(enabled=False, repair_enabled=False)
    bundle = _bundle()

    packing_extraction = SchemaExtractionResult(
        document_type=DocumentType.PACKING_LIST,
        role=DocumentRole.SUPPORTING_PACKING,
        line_items=[
            SchemaLineItem(
                description="Hostalen CRP 100 Black HDPE polyethylene compound",
                document_hs_code="39012090",
                trade_name="Hostalen CRP 100 Black",
                material_family="polyethylene",
                polymer_type="HDPE",
                product_form="compound",
                grade_or_application="pipe grade",
                package_form="bags on pallets",
                primary_form_indicators=["bags", "pallets"],
                source_excerpt="Hostalen CRP 100 Black HDPE polyethylene compound 935 bags on 17 pallets",
                confidence=0.88,
                source_provenance=[
                    EvidenceProvenance(
                        source_document="packing_list.pdf",
                        source_type=DocumentType.PACKING_LIST.value,
                        field_path="goods.line_items",
                        excerpt="Hostalen CRP 100 Black HDPE polyethylene compound 935 bags on 17 pallets",
                        page_number=1,
                        line_number=1,
                        confidence=0.88,
                    )
                ],
            )
        ],
    )
    bill_extraction = SchemaExtractionResult(
        document_type=DocumentType.BILL_OF_LADING,
        role=DocumentRole.SUPPORTING_TRANSPORT,
        fields=[
            SchemaFieldValue(
                key="goods.hs_code",
                value="39012090",
                source_excerpt="HS Code: 39012090",
                confidence=0.84,
            ),
            SchemaFieldValue(
                key="goods.trade_name",
                value="Hostalen CRP 100 Black",
                source_excerpt="Commodity: Hostalen CRP 100 Black",
                confidence=0.84,
            ),
            SchemaFieldValue(
                key="transport.presentation",
                value="bags on pallets",
                source_excerpt="HDPE polyethylene compound in bags on pallets",
                confidence=0.84,
            ),
        ],
    )
    inspection_extraction = SchemaExtractionResult(
        document_type=DocumentType.INSPECTION_CERTIFICATE,
        role=DocumentRole.SUPPORTING_GOODS_DETAIL,
        fields=[
            SchemaFieldValue(
                key="goods.trade_name",
                value="Hostalen CRP 100 Black",
                source_excerpt="Product: Hostalen CRP 100 Black",
                confidence=0.85,
            ),
            SchemaFieldValue(
                key="goods.material_family",
                value="polyethylene",
                source_excerpt="Material: HDPE polyethylene compound",
                confidence=0.85,
            ),
            SchemaFieldValue(
                key="goods.polymer_type",
                value="HDPE",
                source_excerpt="Material: HDPE polyethylene compound",
                confidence=0.85,
            ),
            SchemaFieldValue(
                key="goods.density",
                value="0.959 g/cm3",
                source_excerpt="density 0.959 g/cm3",
                confidence=0.85,
            ),
        ],
    )

    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=packing_extraction,
        filename="packing_list.pdf",
        source_type=DocumentType.PACKING_LIST.value,
        schema=get_review_schema(DocumentType.PACKING_LIST),
    )
    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=bill_extraction,
        filename="Bill_of_Landing.pdf",
        source_type=DocumentType.BILL_OF_LADING.value,
        schema=get_review_schema(DocumentType.BILL_OF_LADING),
    )
    bundle = agent.apply_extraction(
        base_bundle=bundle,
        extraction=inspection_extraction,
        filename="inspection_certificate.pdf",
        source_type=DocumentType.INSPECTION_CERTIFICATE.value,
        schema=get_review_schema(DocumentType.INSPECTION_CERTIFICATE),
    )

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    line = result.lines[0]
    evidence = line.classification_evidence

    if evidence is None:
        print("FAIL: classification_evidence missing")
        return 1

    document_codes = {code.normalized_code for code in evidence.document_hs_codes}
    primary_indicators = {indicator.value for indicator in evidence.primary_form_indicators}
    print("document_hs_codes:", sorted(document_codes))
    print("density_value:", evidence.density_value)
    print("primary_form_indicators:", sorted(primary_indicators))
    print("context:", _line_context(line))

    failures: list[str] = []
    if "39012090" not in document_codes:
        failures.append("document_hs_code from schema extraction did not reach classification evidence")
    if evidence.density_value != Decimal("0.959"):
        failures.append("density did not reach classification evidence")
    if not ({"bags", "pallets"} & primary_indicators):
        failures.append("packing evidence did not create primary-form indicators")

    if failures:
        print("FAIL")
        for failure in failures:
            print("-", failure)
        return 1

    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
