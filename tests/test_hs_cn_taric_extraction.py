"""Deterministic labeled HS/CN/TARIC extraction tests."""

from __future__ import annotations

import pytest

from customs_assistant.batch.declaration_classification import (
    build_declaration_classification_workbench,
)
from customs_assistant.batch.declaration_lines import normalize_declaration_lines
from customs_assistant.batch.document_intelligence import (
    DocumentInput,
    DocumentReconciler,
    DocumentRole,
    DocumentType,
    PriorCustomsOutputField,
)
from customs_assistant.batch.document_intelligence.reconciler.hs_cn_taric import (
    extract_labeled_tariff_code_facts,
    extract_labeled_tariff_codes,
)

from .batch_set1_helpers import hostalen_classification_result


def test_hs_no_plain_text_extracts_normalized_code() -> None:
    """HS-No followed by an 8-digit code is deterministic code evidence."""

    matches = extract_labeled_tariff_codes("HS-No 39012090")

    assert [match.normalized_code for match in matches] == ["39012090"]


@pytest.mark.parametrize(
    "text",
    [
        "HS N° 39012090",
        "G.T.I.P. 39012090",
        "Gümrük Tarife İstatistik Pozisyonu 39012090",
    ],
)
def test_required_symbol_and_turkish_labels_extract_code(text: str) -> None:
    """Required symbol and Turkish label variants are deterministic evidence."""

    matches = extract_labeled_tariff_codes(text)

    assert [match.normalized_code for match in matches] == ["39012090"]


def test_commodity_code_adjacent_table_cell_extracts_code() -> None:
    """A label and code split across adjacent table cells is eligible."""

    matches = extract_labeled_tariff_codes("Commodity Code | 39012090")

    assert [match.normalized_code for match in matches] == ["39012090"]


def test_html_table_cells_extract_labeled_code() -> None:
    """HTML table cell boundaries are treated as adjacent table context."""

    matches = extract_labeled_tariff_codes("<table><tr><td>Commodity Code</td><td>39012090</td></tr></table>")

    assert [match.normalized_code for match in matches] == ["39012090"]


def test_random_invoice_or_mrn_numbers_are_not_tariff_codes() -> None:
    """Unlabeled 8/10-digit numbers must not become HS/CN evidence."""

    matches = extract_labeled_tariff_codes(
        """
        Invoice number 39012090
        MRN 24BG00580712345678
        HSBC reference 39012090
        Container MSDU1234567
        """
    )

    assert matches == []


def test_labeled_code_facts_include_source_and_page_provenance() -> None:
    """Extracted declaration facts retain bounded OCR provenance."""

    facts = extract_labeled_tariff_code_facts(
        "HS-No 39012090",
        filename="bill_of_lading.pdf",
        source_type="ocr",
        page_number=2,
    )

    assert len(facts) == 1
    fact = facts[0]
    assert fact.key == "goods.document_hs_code"
    assert fact.value == "39012090"
    assert fact.anchors[0].source_document == "bill_of_lading.pdf"
    assert fact.anchors[0].page_number == 2
    assert "HS-No 39012090" in fact.anchors[0].excerpt


def test_set1_style_prior_customs_output_does_not_feed_document_hs_codes() -> None:
    """Transport codes enrich the line while prior declaration codes stay advisory."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="commercial_invoice.pdf",
                text="""
                Commercial Invoice
                Product PE - HDPE PIPE - HOSTALEN CRP100 BLACK
                Quantity 23.375 MT Value EUR 25712.50
                """,
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
            ),
            DocumentInput(
                filename="bill_of_lading.pdf",
                text="""
                Bill of Lading
                Commodity: Hostalen CRP 100 Black HDPE polyethylene compound in bags on pallets
                HS-No 39012090
                Net weight 23,375 kg
                """,
                confirmed_document_type=DocumentType.BILL_OF_LADING,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
                page_range=[1],
            ),
            DocumentInput(
                filename="helper.md",
                text="""
                | Description | Commodity Code |
                | --- | --- |
                | Hostalen CRP 100 Black HDPE compound | 39012090 |
                """,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
                page_range=[2],
            ),
            DocumentInput(
                filename="random_numbers.pdf",
                text="""
                Invoice number 39012090
                MRN 24BG00580712345678
                No tariff label appears here.
                """,
                confirmed_document_type=DocumentType.OTHER,
                confirmed_role=DocumentRole.IGNORE,
                page_range=[3],
            ),
        ]
    )

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )

    assert len(normalization.lines) == 1
    evidence = normalization.lines[0].classification_evidence
    assert evidence is not None
    codes = {(code.normalized_code, code.source_document) for code in evidence.document_hs_codes}
    assert ("39012090", "bill_of_lading.pdf") in codes
    assert ("39012090", "helper.md") not in codes
    assert ("39012090", "random_numbers.pdf") not in codes
    assert len(evidence.document_hs_codes) > 0
    prior = next(item for item in bundle.prior_customs_outputs if item.source_document == "helper.md")
    assert prior.value_for(PriorCustomsOutputField.COMMODITY_CODE).normalized_value == "39012090"


def test_conflicting_linked_document_codes_create_review_blocker() -> None:
    """Equal-reliability linked code conflicts block classification approval."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                file_id=1,
                text="Commercial Invoice\nProduct PE - HDPE PIPE - HOSTALEN CRP100 BLACK\nQuantity 23.375 MT",
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="bill_of_lading.pdf",
                file_id=2,
                text="""
                Bill of Lading
                Commodity: Hostalen CRP 100 Black HDPE polyethylene compound in bags on pallets
                HS-No 39012090
                Net weight 23,375 kg
                """,
                confirmed_document_type=DocumentType.BILL_OF_LADING,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
            DocumentInput(
                filename="packing_list.pdf",
                file_id=3,
                text="""
                Packing List
                Goods: Hostalen CRP 100 Black HDPE polyethylene compound in bags on pallets
                Commodity Code | 39172110
                Net weight 23,375 kg
                """,
                confirmed_document_type=DocumentType.PACKING_LIST,
                confirmed_role=DocumentRole.SUPPORTING_PACKING,
            ),
        ]
    )

    normalization = normalize_declaration_lines(
        bundle.declaration_facts,
        source_document_types={document.filename: document.document_type for document in bundle.documents},
        primary_goods_document=bundle.primary_goods_document,
        document_links=bundle.document_links,
    )
    line = normalization.lines[0]
    assert line.classification_evidence is not None
    assert any(
        conflict.field_key == "goods.document_hs_code" for conflict in line.classification_evidence.contradictions
    )

    workbench = build_declaration_classification_workbench(
        line,
        hostalen_classification_result(),
    )

    assert any(
        action.action_id == "competing_tariff_code_conflict" and action.blocking for action in workbench.review_actions
    )


def test_lower_reliability_conflicting_code_is_resolved_by_stronger_source() -> None:
    """A lower-reliability customs code does not conflict with one stronger code."""

    bundle = DocumentReconciler().reconcile_documents(
        [
            DocumentInput(
                filename="invoice.pdf",
                file_id=1,
                text="Commercial Invoice\nProduct PE - HDPE PIPE - HOSTALEN CRP100 BLACK\nQuantity 23.375 MT",
                is_primary=True,
                confirmed_document_type=DocumentType.COMMERCIAL_INVOICE,
                confirmed_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentInput(
                filename="bill_of_lading.pdf",
                file_id=2,
                text="""
                Bill of Lading
                Commodity: Hostalen CRP 100 Black HDPE polyethylene compound in bags on pallets
                HS-No 39012090
                Net weight 23,375 kg
                """,
                confirmed_document_type=DocumentType.BILL_OF_LADING,
                confirmed_role=DocumentRole.SUPPORTING_TRANSPORT,
            ),
            DocumentInput(
                filename="customs_helper.pdf",
                file_id=3,
                text="""
                Customs helper
                Goods: Hostalen CRP 100 Black HDPE polyethylene compound in bags on pallets
                Commodity Code | 39172110
                Net weight 23,375 kg
                """,
                confirmed_document_type=DocumentType.CUSTOMS_DECLARATION,
                confirmed_role=DocumentRole.SUPPORTING_GOODS_DETAIL,
            ),
        ]
    )

    assert not any(conflict.field_key == "goods.document_hs_code" for conflict in bundle.conflicts)
