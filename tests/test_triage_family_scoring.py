from customs_assistant.batch.document_intelligence import DocumentTriageClassifier, DocumentType


def test_header_dominance_over_body_keyword_mentions() -> None:
    """Commercial invoice headers should dominate incidental freight body text."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    explanation = classifier._score_document_families(
        """
        Commercial Invoice
        Invoice No: INV-1
        Description Quantity Unit Price Total Price
        Fresh oranges 100 12.00 1200.00 EUR
        Freight charge 80.00 EUR
        Gross Weight: 980 kg
        """,
        language_codes=["en"],
    )

    assert explanation.escalation_reason == ""
    assert explanation.family_scores[DocumentType.COMMERCIAL_INVOICE.value] > explanation.family_scores[
        DocumentType.FREIGHT_INVOICE.value
    ]


def test_ambiguity_margin_behavior() -> None:
    """Close primary family scores should explain LLM escalation."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    explanation = classifier._score_document_families(
        """
        Commercial Invoice
        CMR
        Description Quantity Unit Price Total Price
        """,
        language_codes=["en"],
    )

    assert explanation.escalation_reason == "ambiguous_family_scores"


def test_negative_body_signals_do_not_suppress_genuine_transport_docs() -> None:
    """CMR headers should stay transport even with a goods-value body mention."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)
    explanation = classifier._score_document_families(
        """
        CMR International Consignment Note
        Carrier: Road Logistics
        From: Sofia
        To: Vienna
        Goods value noted for customs: 1200.00 EUR
        """,
        language_codes=["en"],
    )

    assert explanation.escalation_reason == ""
    assert explanation.family_scores[DocumentType.CMR.value] > explanation.family_scores[
        DocumentType.COMMERCIAL_INVOICE.value
    ]
