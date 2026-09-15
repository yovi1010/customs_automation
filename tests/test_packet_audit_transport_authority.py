"""Populated transport forms remain evidence even with printed terms."""

import pytest

from customs_assistant.batch.document_intelligence import DocumentType
from customs_assistant.batch.document_intelligence.segment_authority import segment_hard_negative_reason


@pytest.mark.parametrize("title", ["BILL OF LADING", "SEA WAYBILL", "NON-NEGOTIABLE WAYBILL"])
def test_cargo_front_is_not_discarded_as_carriage_terms(title):
    text = f"{title}\nShipper: Synthetic Exporter\nConsignee: Synthetic Buyer\nVessel: Example\nPort of loading: Alpha\nGross weight: 1200 KG\nContainer no: TEST1234567\nTerms and conditions of carriage apply."
    assert segment_hard_negative_reason(text, document_type=DocumentType.BILL_OF_LADING) is None


def test_reverse_terms_remain_excluded():
    text = "BILL OF LADING\nReverse side\nConditions of carriage\nCarrier liability and definitions"
    assert segment_hard_negative_reason(text, document_type=DocumentType.BILL_OF_LADING)


def test_reverse_definitions_are_not_populated_shipment_fields():
    text = "BILL OF LADING\nTerms and conditions of carriage\nShipper means the sender.\nConsignee means the receiver.\nThe vessel may call at any port of loading."
    assert segment_hard_negative_reason(text, document_type=DocumentType.BILL_OF_LADING)


def test_arrival_notification_clause_does_not_rename_bill_of_lading():
    from customs_assistant.batch.document_intelligence import DocumentReconciler

    bundle = DocumentReconciler().reconcile_text(
        "BILL OF LADING\nShipper: Example Export\nConsignee: Example Import\n"
        "Vessel: Example\nPort of loading: Alpha\nGoods: 20 bags polymer\n"
        "The carrier shall send an arrival notice to the consignee.", filename="transport.pdf",
    )
    assert bundle.documents[0].document_type == DocumentType.BILL_OF_LADING


def test_form_title_after_address_columns_still_authorizes_cargo_front():
    text = "\n".join(["Shipper: Example", "Consignee: Example", "Vessel: Example"] + ["Form label"] * 23 + [
        "SEA WAYBILL No.", "TEST123", "Terms and conditions of carriage apply.",
    ])
    assert segment_hard_negative_reason(text, document_type=DocumentType.SEA_WAYBILL) is None


def test_sea_waybill_clause_does_not_rename_bill_of_lading():
    from customs_assistant.batch.document_intelligence import DocumentReconciler

    bundle = DocumentReconciler().reconcile_text(
        "# BILL OF LADING\nShipper: Synthetic Exporter\nConsignee: Synthetic Buyer\n"
        "If issued as a sea waybill, reasonable proof of identity is required.", filename="transport.pdf",
    )
    assert bundle.documents[0].document_type == DocumentType.BILL_OF_LADING
