"""Vertical acceptance coverage for the high-value extraction/review path."""

from __future__ import annotations

import pytest

from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentObjectExtractionAgent,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
    PacketConsistencySeverity,
)

SET5_COMMERCIAL_INVOICE = """
COMMERCIAL INVOICE
Seller HUZUR PLASTIK KIMYEVI MADDELER
Buyer BULTEM LTD, Bulgaria
DATE 11 MARCH 2024
COMMERCIAL INVOICE NO CI-TR-24-070
COUNTRY OF ORIGIN: BELGIUM
DELIVERY TERMS: FCA ISTANBUL, INCOTERMS 2020
TOTAL OF 18 BIGBAGS
NET WEIGHT : 22.500,00 KGS
GROSS WEIGHT: 22.840,00 KGS
Description of Goods Quantity/unit Unit-price Amount
PVC INOVYN 267RC 22,50 MT EUR 900,00 EUR 20.250,00
HS CODE : 390410
TOTAL FCA EUR 20.250,00
"""

SET4_CMR = """
CMR
Consignor HUZUR PLASTIK KIMYEVI MADDELER ITHALAT IHRACAT SANAYI VE TICARET LIMITED SIRKETI
Consignee BULTEM LTD, BG:126705405, CITY HASKOVO, BULGARIA
Place of taking over: ISTANBUL, TURKEY, 12.02.2024
18 BIGBAGS PVC INOVYN 267 22.840,00 GROSS
"""

SET4_PACKING_LIST = """
PACKING LIST
SHIPPER/EXPORTER HUZUR PLASTIK KIMYEVI MAD ITH IHR SAN VE TIC LTD STI
CONSIGNEE / IMPORTER BULTEM LTD BG:126705405, Haskovo, Bulgaria
COMMODITY DESCRIPTION NET WEIGHT TOTAL GROSS WEIGHT
PVC INOVYN 267 22.500,00 KGS 22.840,00 KGS
HS CODE : 390410
SIGNED BY
"""


class _InvalidSchemaProvider:
    """Provider double proving that optional schema failure preserves OCR facts."""

    model = "invalid-schema-test-model"

    async def generate(self, **_kwargs: object) -> str:
        return "not-json"


def _pareto_packet():
    return DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text=SET5_COMMERCIAL_INVOICE,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="cmr.pdf",
                text=SET4_CMR,
                confirmed_document_type=DocumentType.CMR,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                reviewer_confirmed=True,
            ),
            DocumentInput(
                filename="packing_list.pdf",
                text=SET4_PACKING_LIST,
                confirmed_document_type=DocumentType.PACKING_LIST,
                confirmed_role=DocumentRole.SUPPORTING_PACKING,
                reviewer_confirmed=True,
            ),
        ]
    )


def test_huzur_packet_has_one_invoice_line_and_no_false_blocker() -> None:
    """Supporting logistics evidence must not duplicate or block the invoice row."""

    bundle = _pareto_packet()
    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in bundle.documents
        },
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    report = PacketConsistencyReviewer().review(bundle)

    assert len(normalization.lines) == 1
    line = normalization.lines[0]
    assert line.description == "PVC INOVYN 267RC"
    assert line.quantity == pytest.approx(22.5)
    assert line.unit == "MT"
    assert line.value == "20250.0 EUR"
    assert bundle.declaration_facts.packages.package_count is not None
    assert bundle.declaration_facts.packages.package_count.value == "18"
    assert bundle.declaration_facts.packages.net_weight is not None
    assert bundle.declaration_facts.packages.net_weight.value == "22.500,00 KGS"
    assert bundle.declaration_facts.packages.gross_weight is not None
    assert bundle.declaration_facts.packages.gross_weight.value == "22.840,00 KGS"
    assert not any(
        issue.severity is PacketConsistencySeverity.BLOCKING
        and issue.issue_id.startswith("package_row_incomplete:")
        for issue in report.issues
    )
    assert not any(
        issue.issue_id.startswith("party_mismatch:")
        for issue in report.issues
    )
    assert not any(
        "40500" in snippet.replace(",", "").replace(".", "")
        for issue in report.issues
        for snippet in issue.evidence_snippets
    )


@pytest.mark.asyncio
async def test_invalid_optional_schema_response_preserves_deterministic_line() -> None:
    """A small-model parse failure remains reviewable and never erases OCR output."""

    base = _pareto_packet()
    enriched = await DocumentObjectExtractionAgent(
        llm_provider=_InvalidSchemaProvider(),
        enabled=True,
        repair_enabled=False,
        verify_material_fields=False,
    ).enrich_bundle(
        ocr_text=SET5_COMMERCIAL_INVOICE,
        base_bundle=base,
        filename="commercial_invoice.pdf",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    normalization = normalize_declaration_lines(
        enriched.declaration_facts,
        source_document_types={
            document.filename: document.document_type
            for document in enriched.documents
        },
        primary_goods_document=enriched.primary_goods_document,
        document_links=enriched.document_links,
    )

    assert len(normalization.lines) == 1
    assert normalization.lines[0].description == "PVC INOVYN 267RC"
    assert enriched.extraction_run_traces[-1].terminal_status.value == "failed"
    assert enriched.extraction_run_traces[-1].events[-1].validation_error_paths == (
        "response_json",
    )
