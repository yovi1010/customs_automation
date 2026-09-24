# ruff: noqa: RUF001 -- Turkish source fixtures intentionally preserve dotless i.
"""Synthetic regressions for meaningful packet questions, without providers."""

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentReconciler,
    DocumentRecord,
    DocumentRole,
    DocumentType,
)
from customs_assistant.batch.document_intelligence.packet_comparison import build_packet_comparison_matrix


def _fact(key: str, value: str, document: str, excerpt: str = "") -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.PARTY if key.startswith("party") else DeclarationFactCategory.PACKAGE,
        value=value,
        confidence=0.78,
        anchors=[DeclarationSourceAnchor(source_document=document, excerpt=excerpt or value, page_number=1)],
    )


def _packet(value: str, *, key: str = "party.seller", other: str = "Example Ltd") -> DocumentBundle:
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            DocumentRecord(filename="cmr.pdf", document_type=DocumentType.CMR, role=DocumentRole.SUPPORTING_TRANSPORT),
        ]
    )
    group = bundle.declaration_facts.parties if key.startswith("party") else bundle.declaration_facts.packages
    setattr(group, key.split(".")[1], _fact(key, other, "invoice.pdf"))
    bundle.declaration_facts.alternatives.append(_fact(key, value, "cmr.pdf"))
    return bundle


def _field(bundle: DocumentBundle, key: str = "party.seller"):
    return next(f for f in build_packet_comparison_matrix(bundle).fields if f.field_key == key)


def test_cmr_conditions_are_not_party_choices() -> None:
    for text in ("Kabul eder", "Case of dangerous goods mention besides the possible certification"):
        field = _field(_packet(text))
        assert not field.options
        assert field.action == "none"
        assert field.comparison_basis == "single_source"
        assert field.rejected_sources


def test_real_same_role_difference_still_requires_question() -> None:
    field = _field(_packet("Different Company Ltd"))
    assert field.action == "resolve_difference"
    assert field.requires_question
    assert len(field.options) == 2


def test_missing_fields_are_draft_repairs_not_difference_questions() -> None:
    matrix = build_packet_comparison_matrix(DocumentBundle())
    assert not matrix.question_fields
    assert any(f.action == "enter_value" for f in matrix.fields)


def test_single_source_is_not_claimed_as_independent_agreement() -> None:
    field = _field(_packet("Example Ltd"))
    assert field.comparison_basis == "corroborated"
    bundle = _packet("Example Ltd")
    bundle.declaration_facts.alternatives.clear()
    assert _field(bundle).comparison_basis == "single_source"


def test_product_ratio_is_not_package_count() -> None:
    reconciler = DocumentReconciler()
    for text, expected in (("SYNTHETIC GRANULES 80/20 BIGBAG 1 TON", None), ("22 BIGBAG", "22")):
        bundle = reconciler.reconcile_text("PACKING LIST\n" + text, filename="packing.pdf",
                                           source_type="synthetic", document_type_override=DocumentType.PACKING_LIST)
        fact = bundle.declaration_facts.packages.package_count
        assert (str(fact.value) if fact is not None else None) == expected


def test_priced_split_invoice_preserves_printed_unit_price() -> None:
    result = DocumentReconciler().reconcile_text(
        "COMMERCIAL INVOICE\nSeller Example Ltd\nBuyer Sample Ltd\n"
        "Description Quantity Unit Price(USD) Total Amount\nSynthetic granules 80/20\n"
        "Truck Loading (CIP Sample) 22.000 KG $0.90000 $19.800,00\n"
        "22.000,00 Total CIP $19.800,00\nQuantity Only: 22 Bigbag 22.000 Net/Kgs",
        filename="synthetic.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    rows = result.invoice_line_extraction.candidates
    assert len(rows) == 1
    assert rows[0].unit_price == 0.9
    assert rows[0].value == 19800


def test_unpromoted_proposal_is_not_an_authoritative_source_row() -> None:
    from customs_assistant.batch.document_intelligence.models import GoodsLineCandidate
    from customs_assistant.batch.line_set_integrity import _authoritative_extraction_candidates

    bundle = DocumentBundle()
    proposal = GoodsLineCandidate(
        candidate_id="proposal",
        description="Synthetic goods",
        quantity=22,
        strategy_name="schema_agent_candidate_r4",
        requires_confirmation=True,
    )
    source = GoodsLineCandidate(candidate_id="source", description="Synthetic goods", quantity=22, value=44)
    bundle.invoice_line_extraction.candidates = [proposal, source]
    bundle.invoice_line_extraction.coverage = bundle.invoice_line_extraction.coverage.model_copy(
        update={"accepted_candidate_ids": ("proposal", "source")}
    )
    assert [c.candidate_id for c in _authoritative_extraction_candidates(bundle)] == ["source"]
    assert len(bundle.invoice_line_extraction.candidates) == 2


def test_cmr_box_identity_survives_conditions_later_on_page() -> None:
    bundle = DocumentReconciler().reconcile_text(
        "CMR\n1 Sender (Name, Address, Country)\nSynthetic Chemicals Ltd\nSample Road 1\n"
        "2 Consignee (Name, Address, Country)\nExample Buyer Ltd\nExample Road 2\n"
        "3 Place of delivery\nExample City\n21 Special transportation conditions\n"
        "Importer - exporter Kabul eder.\nCase of dangerous goods mention besides certification",
        filename="cmr.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.CMR,
    )
    parties = bundle.declaration_facts.parties
    assert parties.shipper is not None and "Synthetic Chemicals Ltd" in str(parties.shipper.value)
    assert parties.consignee is not None and "Example Buyer Ltd" in str(parties.consignee.value)
    assert not parties.seller or "Kabul" not in str(parties.seller.value)


def test_package_levels_need_scope_repair_not_false_difference() -> None:
    bundle = _packet("20", key="package.package_count", other="22")
    bundle.declaration_facts.packages.package_count.anchors[0].excerpt = "22 BIGBAG"
    bundle.declaration_facts.alternatives[0].anchors[0].excerpt = "20 PALLET"
    assert _field(bundle, "package.package_count").action == "confirm_source"


def test_duplicate_document_hash_is_not_independent_agreement() -> None:
    bundle = _packet("Example Ltd")
    for document in bundle.documents:
        document.source_content_sha256 = "a" * 64
    assert _field(bundle).comparison_basis == "single_source"


def test_question_evaluation_counts_misses_and_false_alarms() -> None:
    from customs_assistant.observability.document_ai_quality import (
        ReviewQuestionEvaluation,
        build_document_ai_quality_snapshot,
    )

    evaluations = []
    for value, expected in (("Kabul eder", set()), ("Example Ltd", set()), ("Different Company Ltd", {"party.seller"})):
        matrix = build_packet_comparison_matrix(_packet(value))
        evaluations.append(
            ReviewQuestionEvaluation(
                expected_field_keys=expected, actual_field_keys={f.field_key for f in matrix.question_fields}
            )
        )
    report = build_document_ai_quality_snapshot([], question_evaluations=evaluations)
    assert report.metrics["meaningful_question_precision"].value == 1
    assert report.metrics["meaningful_question_recall"].value == 1
    assert report.metrics["median_recovery_ms"].status == "not_checked"
    bad = build_document_ai_quality_snapshot(
        [],
        question_evaluations=[
            ReviewQuestionEvaluation(expected_field_keys={"party.seller"}, actual_field_keys={"package.package_count"})
        ],
    )
    assert bad.metrics["missed_difference_rate"].value == 1
    assert bad.metrics["unnecessary_question_rate"].value == 1


def test_packaging_summary_cannot_promote_as_an_invoice_goods_row() -> None:
    from customs_assistant.batch.document_intelligence.models import SchemaExtractionResult, SchemaLineItem
    from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent

    item = SchemaLineItem(
        description="Synthetic granules",
        quantity=22,
        source_excerpt="Quantity Only: 22 Bigbag 22.000 Net/Kgs 22.440 Gross/Kgs",
    )
    extraction = SchemaExtractionResult(document_type=DocumentType.COMMERCIAL_INVOICE, line_items=[item])
    bundle = DocumentBundle()
    agent = DocumentObjectExtractionAgent()
    assert (
        agent._apply_line_items(
            bundle, extraction, get_review_schema(DocumentType.COMMERCIAL_INVOICE), "invoice.pdf", "llm_extraction"
        )
        == 0
    )
    assert not bundle.declaration_facts.goods.lines
    assert extraction.line_items == [item]  # Raw proposal remains available for review.


def test_numbered_cmr_boxes_support_unfamiliar_multilingual_layouts() -> None:
    layouts = (
        "1 Sender (Name, Address, Country): Synthetic Sender Ltd\n2 Consignee: Example Receiver Ltd\n3 Place of delivery\nExample City",
        "1. Absender\nSynthetic Sender Ltd\n2. Empfänger\nExample Receiver Ltd\n3 Ort der Auslieferung\nExample City",
        "1 Gönderen\nSynthetic Sender Ltd\n2 Alıcı\nExample Receiver Ltd\n3 Teslim yeri\nExample City",
    )
    for text in layouts:
        bundle = DocumentReconciler().reconcile_text(
            "CMR\n" + text, filename="transport.pdf", source_type="synthetic", document_type_override=DocumentType.CMR
        )
        parties = bundle.declaration_facts.parties
        assert parties.shipper is not None
        assert "Synthetic Sender Ltd" in str(parties.shipper.value)
        assert "Receiver" not in str(parties.shipper.value)
        assert parties.consignee is not None and "Example Receiver Ltd" in str(parties.consignee.value)
        assert "Example City" not in str(parties.consignee.value)


def test_two_references_on_same_invoice_are_a_source_repair() -> None:
    bundle = _packet("Example Ltd")
    bundle.declaration_facts.invoice.invoice_number = _fact(
        "invoice.invoice_number", "SYN-COM-001", "invoice.pdf", "Commercial invoice no: SYN-COM-001"
    )
    bundle.declaration_facts.alternatives.append(
        _fact("invoice.invoice_number", "SYN-REF-02", "invoice.pdf", "Invoice No: SYN-REF-02")
    )
    field = _field(bundle, "invoice.invoice_number")
    assert field.comparison_basis == "not_comparable"
    assert field.action == "confirm_source"
    assert not field.requires_question
    assert len(field.options) == 2


def test_split_invoice_preserves_price_and_detects_ocr_amount_mismatch() -> None:
    reconciler = DocumentReconciler()
    text = """Commercial invoice
Description of goods
Synthetic granules
Truck Loading (CIP Sampletown) 22.000 KG $0.90000 $19.600,00
22.000,00 Total CIP $19.600,00
"""
    candidates = reconciler._extract_description_weight_amount_invoice_candidates(
        text, document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="synthetic.pdf", source_type="synthetic", currency="USD",
    )
    assert len(candidates) == 1
    assert candidates[0].unit_price == 0.9
    assert candidates[0].value == 19600  # Preserve the OCR reading for review.
    assert reconciler._invoice_quantity_price_check(candidates) is False
    bundle = reconciler.reconcile_text(
        text, filename="synthetic.pdf", source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    coverage = bundle.invoice_line_extraction.coverage
    assert coverage.quantity_price_checks_passed is False
    assert any(issue.code == "quantity_price_reconciliation_failed" for issue in coverage.issues)


def test_split_invoice_does_not_invent_a_missing_unit_price() -> None:
    reconciler = DocumentReconciler()
    candidates = reconciler._extract_description_weight_amount_invoice_candidates(
        "Synthetic granules\n22.000 KG\nTotal USD 19,600.00",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        filename="synthetic.pdf", source_type="synthetic", currency="USD",
    )
    assert len(candidates) == 1
    assert candidates[0].unit_price is None
    assert reconciler._invoice_quantity_price_check(candidates) is None


def test_party_role_words_inside_conditions_do_not_create_identities() -> None:
    from customs_assistant.batch.document_intelligence.models import DeclarationFactBundle

    facts = DeclarationFactBundle()
    DocumentReconciler()._extract_party_declaration_facts(
        facts,
        "5. Damage caused during carriage is accepted by the importer - exporter under these conditions.",
        filename="transport.pdf",
        source_type="synthetic",
        line_number=9,
        language_codes=["en"],
    )
    assert facts.parties.importer is None
    assert facts.parties.exporter is None


def test_ocr_spacing_in_product_ratio_is_not_package_evidence() -> None:
    from customs_assistant.batch.document_intelligence.field_evidence import is_ratio_package_evidence

    assert is_ratio_package_evidence("20", "Product 80 / 20 BIGBAG")
    assert not is_ratio_package_evidence("20", "Product 80 / 20 BIGBAG; Total: 20 BIGBAG")
