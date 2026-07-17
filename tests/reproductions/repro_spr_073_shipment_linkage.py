"""Reproduce shipment-linkage routing for upstream and helper documents."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.declaration_lines import normalize_declaration_lines  # noqa: E402
from customs_assistant.batch.document_intelligence.models import (  # noqa: E402
    CountryDeclarationFacts,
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
    GoodsDeclarationFacts,
)
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance  # noqa: E402


def main() -> None:
    """Run the shipment-linkage reproduction."""

    bundle = _shipment_linkage_bundle()
    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    assert len(result.lines) == 1
    line = result.lines[0]

    assert line.value == "25712.50 EUR"
    assert line.origin_country == "DE"
    assert line.classification_evidence is not None
    upstream_codes = [
        code
        for code in line.classification_evidence.document_hs_codes
        if code.source_document == "upstream_inspection.pdf"
    ]
    assert upstream_codes
    assert upstream_codes[0].evidence_strength == "corroborating"

    context = bundle.origin_supporting_context_for_primary()
    assert any("upstream_coo.pdf" in note and "Germany" in note for note in context.get("origin_corroboration", []))

    helper_only = _helper_country_bundle()
    helper_result = normalize_declaration_lines(
        helper_only.declaration_facts,
        source_document_types={document.filename: document.document_type for document in helper_only.documents},
        primary_goods_document=helper_only.primary_goods_document,
        document_links=helper_only.document_links,
    )
    assert helper_result.lines[0].origin_country is None

    unlinked_origin_proof = _unlinked_origin_proof_bundle()
    unlinked_origin_proof_result = normalize_declaration_lines(
        unlinked_origin_proof.declaration_facts,
        source_document_types={
            document.filename: document.document_type for document in unlinked_origin_proof.documents
        },
        primary_goods_document=unlinked_origin_proof.primary_goods_document,
        document_links=unlinked_origin_proof.document_links,
    )
    assert unlinked_origin_proof_result.lines[0].origin_country is None


def _shipment_linkage_bundle() -> DocumentBundle:
    primary_line = DeclarationGoodsLine(
        line_id="current-invoice-line",
        description=_fact(
            "goods.description",
            "HOSTALEN CRP100 BLACK HDPE granules",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        value=_fact(
            "goods.value",
            "25712.50 EUR",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        currency=_fact(
            "goods.currency",
            "EUR",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        origin_country=_fact(
            "goods.origin_country",
            "Germany",
            source_document="current_coo.pdf",
            source_type=DocumentType.CERTIFICATE_OF_ORIGIN,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    upstream_line = DeclarationGoodsLine(
        line_id="upstream-customs-line",
        description=_fact(
            "goods.description",
            "HOSTALEN CRP100 BLACK HDPE granules",
            source_document="upstream_customs.pdf",
            source_type=DocumentType.CUSTOMS_DECLARATION,
        ),
        quantity=_fact(
            "goods.quantity",
            Decimal("198000"),
            source_document="upstream_customs.pdf",
            source_type=DocumentType.CUSTOMS_DECLARATION,
        ),
        value=_fact(
            "goods.value",
            "237600.00 EUR",
            source_document="upstream_customs.pdf",
            source_type=DocumentType.CUSTOMS_DECLARATION,
        ),
        source_document_type=DocumentType.CUSTOMS_DECLARATION,
    )
    bundle = DocumentBundle(
        bundle_id="spr-073",
        documents=[
            _document("current_invoice.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            _document("current_coo.pdf", DocumentType.CERTIFICATE_OF_ORIGIN, DocumentRole.SUPPORTING_ORIGIN),
            _document("upstream_coo.pdf", DocumentType.CERTIFICATE_OF_ORIGIN, DocumentRole.SUPPORTING_ORIGIN),
            _document("upstream_customs.pdf", DocumentType.CUSTOMS_DECLARATION, DocumentRole.SUPPORTING_VALUATION),
            _document(
                "upstream_inspection.pdf", DocumentType.INSPECTION_CERTIFICATE, DocumentRole.SUPPORTING_GOODS_DETAIL
            ),
        ],
        primary_goods_document="current_invoice.pdf",
        primary_goods_document_id="fixture-document:current_invoice.pdf",
        supporting_documents=[
            "current_coo.pdf",
            "upstream_coo.pdf",
            "upstream_customs.pdf",
            "upstream_inspection.pdf",
        ],
        document_links=[
            DocumentLink(
                source_filename="current_coo.pdf",
                target_filename="current_invoice.pdf",
                relation="current certificate for the invoice shipment",
                confidence=0.94,
                usable_for=[DocumentEvidenceUse.ORIGIN],
                shipment_linkage="primary_current_shipment",
            ),
            DocumentLink(
                source_filename="upstream_coo.pdf",
                target_filename="current_invoice.pdf",
                relation="upstream supplier-chain certificate corroborates product origin",
                confidence=0.76,
                usable_for=[DocumentEvidenceUse.ORIGIN],
                shipment_linkage="upstream_supplier_chain",
            ),
            DocumentLink(
                source_filename="upstream_customs.pdf",
                target_filename="current_invoice.pdf",
                relation="upstream customs declaration has same product but different quantity and date",
                confidence=0.68,
                usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
                shipment_linkage="unlinked_review_only",
            ),
            DocumentLink(
                source_filename="upstream_inspection.pdf",
                target_filename="current_invoice.pdf",
                relation="upstream same-product inspection certificate without current-shipment reference",
                confidence=0.72,
                usable_for=[DocumentEvidenceUse.CLASSIFICATION],
                shipment_linkage="upstream_supplier_chain",
            ),
        ],
        declaration_facts=DeclarationFactBundle(
            goods=GoodsDeclarationFacts(lines=[primary_line, upstream_line]),
            alternatives=[
                _fact(
                    "goods.document_hs_code",
                    "39012090",
                    source_document="upstream_inspection.pdf",
                    source_type=DocumentType.INSPECTION_CERTIFICATE,
                    excerpt="CN 39012090 HOSTALEN CRP100 BLACK",
                ),
            ],
        ),
    )
    bundle.origin_evidence.claimed_origin = EvidenceFact(
        key="origin.claimed_origin",
        value="Germany",
        confidence=0.94,
        provenance=[
            EvidenceProvenance(
                source_document="current_coo.pdf",
                source_document_id="fixture-document:current_coo.pdf",
                source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                field_path="origin.country",
                excerpt="Country of Origin: Germany",
                page_number=1,
                confidence=0.94,
            )
        ],
    )
    bundle.origin_evidence.origin_needs_review.append(
        EvidenceFact(
            key="origin.origin_needs_review",
            value="European Union (Germany)",
            confidence=0.76,
            provenance=[
                EvidenceProvenance(
                    source_document="upstream_coo.pdf",
                    source_document_id="fixture-document:upstream_coo.pdf",
                    source_type=DocumentType.CERTIFICATE_OF_ORIGIN.value,
                    field_path="origin.country",
                    excerpt="Origin: European Union (Germany)",
                    page_number=1,
                    confidence=0.76,
                )
            ],
        )
    )
    for index, link in enumerate(bundle.document_links, start=1):
        link.evidence = [
            EvidenceProvenance(
                source_document=link.source_filename,
                source_document_id=f"fixture-document:{link.source_filename}",
                field_path="fixture.reviewed_relationship",
                observation_ids=[f"spr-073-link-observation:{index}"],
            )
        ]
    return bundle


def _helper_country_bundle() -> DocumentBundle:
    primary_line = DeclarationGoodsLine(
        line_id="current-invoice-line",
        description=_fact(
            "goods.description",
            "HOSTALEN CRP100 BLACK HDPE granules",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        value=_fact(
            "goods.value",
            "25712.50 EUR",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        currency=_fact(
            "goods.currency",
            "EUR",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    return DocumentBundle(
        bundle_id="spr-073-helper",
        documents=[
            _document("current_invoice.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            _document("helper_customs.pdf", DocumentType.CUSTOMS_DECLARATION, DocumentRole.UNKNOWN),
        ],
        primary_goods_document="current_invoice.pdf",
        primary_goods_document_id="fixture-document:current_invoice.pdf",
        supporting_documents=["helper_customs.pdf"],
        document_links=[
            DocumentLink(
                source_filename="helper_customs.pdf",
                target_filename="current_invoice.pdf",
                relation="customs helper page contains consignee address country only",
                confidence=0.5,
                usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
                shipment_linkage="customs_helper",
            )
        ],
        declaration_facts=DeclarationFactBundle(
            countries=CountryDeclarationFacts(
                origin_country=_fact(
                    "country.origin_country",
                    "Germany",
                    source_document="helper_customs.pdf",
                    source_type=DocumentType.CUSTOMS_DECLARATION,
                    field_path="party.consignee.address_country",
                    excerpt="Consignee address: Hamburg, Germany",
                )
            ),
            goods=GoodsDeclarationFacts(lines=[primary_line]),
        ),
    )


def _unlinked_origin_proof_bundle() -> DocumentBundle:
    primary_line = DeclarationGoodsLine(
        line_id="current-invoice-line",
        description=_fact(
            "goods.description",
            "HOSTALEN CRP100 BLACK HDPE granules",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        value=_fact(
            "goods.value",
            "25712.50 EUR",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        currency=_fact(
            "goods.currency",
            "EUR",
            source_document="current_invoice.pdf",
            source_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        source_document_type=DocumentType.COMMERCIAL_INVOICE,
    )
    return DocumentBundle(
        bundle_id="spr-073-unlinked-origin-proof",
        documents=[
            _document("current_invoice.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            _document("unlinked_coo.pdf", DocumentType.CERTIFICATE_OF_ORIGIN, DocumentRole.SUPPORTING_ORIGIN),
        ],
        primary_goods_document="current_invoice.pdf",
        primary_goods_document_id="fixture-document:current_invoice.pdf",
        supporting_documents=["unlinked_coo.pdf"],
        document_links=[
            DocumentLink(
                source_filename="unlinked_coo.pdf",
                target_filename="current_invoice.pdf",
                relation="origin proof document has no current-shipment linkage",
                confidence=0.58,
                applicability=DocumentLinkApplicability.UNLINKED,
                usable_for=[DocumentEvidenceUse.ORIGIN],
                shipment_linkage=DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY,
            )
        ],
        declaration_facts=DeclarationFactBundle(
            countries=CountryDeclarationFacts(
                origin_country=_fact(
                    "country.origin_country",
                    "Germany",
                    source_document="unlinked_coo.pdf",
                    source_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                    field_path="origin.country",
                    excerpt="Country of Origin: Germany",
                )
            ),
            goods=GoodsDeclarationFacts(lines=[primary_line]),
        ),
    )


def _document(filename: str, document_type: DocumentType, role: DocumentRole) -> DocumentRecord:
    return DocumentRecord(
        document_id=f"fixture-document:{filename}",
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.9,
    )


def _fact(
    key: str,
    value: object,
    *,
    source_document: str,
    source_type: DocumentType,
    field_path: str | None = None,
    excerpt: str | None = None,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.GOODS,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_document_id=f"fixture-document:{source_document}",
                source_type=source_type.value,
                field_path=field_path or key,
                excerpt=excerpt or str(value),
                page_number=1,
                confidence=0.9,
            )
        ],
    )


if __name__ == "__main__":
    main()
