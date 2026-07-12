"""SPR-073 shipment-linkage routing tests."""

from __future__ import annotations

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence.legacy_link_migration import (
    project_bundle_links_for_legacy_normalizer,
)
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentLinkApplicability,
    DocumentReconciler,
    DocumentRole,
    DocumentShipmentLinkage,
    DocumentType,
)
from tests.reproductions.repro_spr_073_shipment_linkage import (
    _helper_country_bundle,
    _shipment_linkage_bundle,
    _unlinked_origin_proof_bundle,
)


def test_upstream_customs_value_does_not_override_current_invoice() -> None:
    """Current invoice value remains decisive over upstream customs values."""

    bundle = _shipment_linkage_bundle()

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )

    assert result.lines[0].value == "25712.50 EUR"


def test_upstream_origin_is_corroborating_not_decisive() -> None:
    """Upstream origin evidence is retained as corroboration."""

    bundle = _shipment_linkage_bundle()

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    context = bundle.origin_supporting_context_for_primary()

    assert result.lines[0].origin_country == "DE"
    assert any("upstream_coo.pdf" in note and "Germany" in note for note in context.get("origin_corroboration", []))


def test_upstream_same_product_without_current_link_is_not_decisive_classification() -> None:
    """Same-product upstream classification evidence cannot decide the line."""

    bundle = _shipment_linkage_bundle()

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )

    evidence = result.lines[0].classification_evidence
    assert evidence is not None
    upstream_code = next(
        code for code in evidence.document_hs_codes if code.source_document == "upstream_inspection.pdf"
    )
    assert upstream_code.evidence_strength == "corroborating"
    assert upstream_code.shipment_match_status == "needs_review"


def test_customs_helper_address_country_is_not_product_origin() -> None:
    """Helper document address countries do not create origin candidates."""

    bundle = _helper_country_bundle()

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )

    assert result.lines[0].origin_country is None


def test_unlinked_origin_proof_document_is_not_decisive_origin() -> None:
    """Unlinked proof documents remain review-only for product origin."""

    bundle = _unlinked_origin_proof_bundle()

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )

    assert result.lines[0].origin_country is None


def test_current_origin_certificate_without_invoice_reference_is_decisive() -> None:
    """Current supporting origin proofs can decide origin without invoice refs."""

    bundle = DocumentReconciler(parallel_enabled=False).reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                file_id=101,
                text=(
                    "Commercial Invoice\n"
                    "Description | Quantity | Value\n"
                    "PE - HDPE PIPE - HOSTALEN CRP100 BLACK | 1000 KG | 100 EUR\n"
                ),
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="certificat_origin.pdf",
                file_id=102,
                text="Certificate of Origin\nCountry of Origin: Germany",
                confirmed_document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                confirmed_role=DocumentRole.SUPPORTING_ORIGIN,
            ),
        ]
    )

    result = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=project_bundle_links_for_legacy_normalizer(bundle),
    )

    certificate_link = next(link for link in bundle.entity_graph.links if link.source_entity_id == "upload:102")
    assert certificate_link.decision.value == "approved"
    assert certificate_link.shipment_linkage == DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT.value
    assert result.lines[0].origin_country == "DE"
