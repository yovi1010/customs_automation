"""Executable tests for synthetic golden packet fixtures."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    PACKET_DOCUMENT_CHECKLIST_KEYS,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    PacketDocumentChecklist,
    PacketDocumentChecklistItem,
    PacketDocumentChecklistStatus,
    build_packet_document_checklist,
    build_packet_review_summary,
)
from tests.fixtures.golden_packet_fixtures import (
    GoldenPacketFixture,
    build_all_golden_packet_fixtures,
    build_blocked_golden_packet,
    build_happy_path_golden_packet,
    build_review_required_golden_packet,
)


def test_golden_packet_fixture_names_are_stable_and_ordered() -> None:
    """Future tests can rely on deterministic fixture names and order."""

    fixtures = build_all_golden_packet_fixtures()

    assert [fixture.fixture_id for fixture in fixtures] == [
        "golden_packet_happy_path",
        "golden_packet_review_required",
        "golden_packet_blocked",
    ]
    assert [fixture.packet_status for fixture in fixtures] == [
        "ready",
        "needs_review",
        "blocked",
    ]


def test_declared_packet_statuses_match_validation_engine() -> None:
    """Fixture reports must stay consistent with central validation rules."""

    engine = DocumentValidationEngine()

    for fixture in build_all_golden_packet_fixtures():
        engine_report = engine.validate(fixture.document_bundle)

        assert engine_report.status == fixture.validation_report.status
        assert engine_report.can_process == fixture.validation_report.can_process
        assert (
            engine_report.requires_primary_invoice_confirmation
            == fixture.validation_report.requires_primary_invoice_confirmation
        )


def test_happy_path_golden_packet_contains_reviewable_packet_shapes() -> None:
    """Happy-path fixture includes bundle, validation, lines, and workbenches."""

    fixture = build_happy_path_golden_packet()

    _assert_common_fixture_shape(fixture)
    assert fixture.validation_report.status == DocumentValidationStatus.PASS
    assert fixture.validation_report.can_process is True
    assert fixture.validation_report.issues == []
    assert len(fixture.normalized_lines) == 2
    assert [line.line_id for line in fixture.normalized_lines] == [
        "decl-line-001",
        "decl-line-002",
    ]
    assert all(workbench.can_advance_to_taric_enrichment for workbench in fixture.classification_workbenches)
    assert [workbench.decision.selected_taric_code for workbench in fixture.classification_workbenches] == [
        "3901209000",
        "3902100000",
    ]


def test_happy_path_golden_packet_document_checklist_has_no_missing_items() -> None:
    """Complete synthetic packet documents should not create checklist gaps."""

    fixture = build_happy_path_golden_packet()
    report = DocumentValidationEngine().validate(fixture.document_bundle)
    checklist_items = _checklist_by_key(report.document_checklist)

    assert list(checklist_items) == list(PACKET_DOCUMENT_CHECKLIST_KEYS)
    assert checklist_items["commercial_invoice"].status == PacketDocumentChecklistStatus.PRESENT
    assert checklist_items["commercial_invoice"].document_refs == ["synthetic_invoice.pdf"]
    assert checklist_items["packing_list"].status == PacketDocumentChecklistStatus.PRESENT
    assert checklist_items["transport_document"].status == PacketDocumentChecklistStatus.PRESENT
    assert checklist_items["origin_proof"].status == PacketDocumentChecklistStatus.NOT_CHECKED
    assert all(
        item.status
        not in {
            PacketDocumentChecklistStatus.MISSING,
            PacketDocumentChecklistStatus.AMBIGUOUS,
        }
        for item in report.document_checklist.items
    )


def test_missing_commercial_invoice_is_flagged_in_packet_document_checklist() -> None:
    """Missing expected commercial invoices should create a reviewable checklist item."""

    checklist = build_packet_document_checklist(
        DocumentBundle(
            bundle_id="missing-commercial-invoice",
            documents=[
                DocumentRecord(
                    filename="synthetic_packing_list.pdf",
                    document_type=DocumentType.PACKING_LIST,
                    role=DocumentRole.SUPPORTING_PACKING,
                )
            ],
        )
    )
    commercial_invoice = _checklist_by_key(checklist)["commercial_invoice"]

    assert commercial_invoice.status == PacketDocumentChecklistStatus.MISSING
    assert commercial_invoice.document_refs == []
    assert commercial_invoice.issue_id == "document_checklist_missing:commercial_invoice"
    assert "seller-to-buyer goods commercial invoice" in commercial_invoice.suggested_action


def test_multiple_commercial_invoices_are_ambiguous_in_packet_document_checklist() -> None:
    """Multiple commercial invoice records should require reviewer selection."""

    checklist = build_packet_document_checklist(
        DocumentBundle(
            bundle_id="multiple-commercial-invoices",
            documents=[
                DocumentRecord(
                    filename="synthetic_invoice_b.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    page_range=[2],
                ),
                DocumentRecord(
                    filename="synthetic_invoice_a.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    role=DocumentRole.PRIMARY_GOODS_INVOICE,
                    page_range=[1],
                ),
            ],
            primary_goods_document="synthetic_invoice_a.pdf",
        )
    )
    commercial_invoice = _checklist_by_key(checklist)["commercial_invoice"]

    assert commercial_invoice.status == PacketDocumentChecklistStatus.AMBIGUOUS
    assert commercial_invoice.document_refs == [
        "synthetic_invoice_a.pdf",
        "synthetic_invoice_b.pdf",
    ]
    assert commercial_invoice.issue_id == "document_checklist_ambiguous:commercial_invoice"
    assert "Select the seller-to-buyer goods commercial invoice" in commercial_invoice.suggested_action


def test_origin_proof_checklist_status_follows_packet_expectation() -> None:
    """Origin proof should be missing only when expected, otherwise cautious."""

    bundle = build_happy_path_golden_packet().document_bundle

    default_checklist = build_packet_document_checklist(bundle)
    expected_checklist = build_packet_document_checklist(
        bundle,
        expected_document_keys=["origin_proof"],
    )
    not_required_checklist = build_packet_document_checklist(
        bundle,
        not_required_document_keys=["origin-proof"],
    )

    assert (
        _checklist_by_key(default_checklist)["origin_proof"].status
        == PacketDocumentChecklistStatus.NOT_CHECKED
    )
    assert (
        _checklist_by_key(expected_checklist)["origin_proof"].status
        == PacketDocumentChecklistStatus.MISSING
    )
    assert (
        _checklist_by_key(not_required_checklist)["origin_proof"].status
        == PacketDocumentChecklistStatus.NOT_REQUIRED
    )


def test_packet_document_checklist_serializes_through_review_summary() -> None:
    """Checklist output should survive validation and packet review summary serialization."""

    report = DocumentValidationEngine().validate(build_happy_path_golden_packet().document_bundle)
    summary = build_packet_review_summary(report)
    payload = summary.model_dump(mode="json")

    assert payload["document_checklist"]["items"][0] == {
        "key": "commercial_invoice",
        "label": "Commercial invoice",
        "status": "present",
        "document_refs": ["synthetic_invoice.pdf"],
        "issue_id": None,
        "suggested_action": "",
    }
    summary.document_checklist.items[0].document_refs.append("mutated.pdf")
    assert report.document_checklist.items[0].document_refs == ["synthetic_invoice.pdf"]


def test_review_required_golden_packet_surfaces_ocr_and_invoice_issues() -> None:
    """Review fixture is processable but carries explicit OCR/review issues."""

    fixture = build_review_required_golden_packet()

    _assert_common_fixture_shape(fixture)
    assert fixture.validation_report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert fixture.validation_report.can_process is True
    assert fixture.validation_report.review_issue_count == 2
    assert [issue.issue_id for issue in fixture.validation_report.issues] == [
        "ocr_quality:synthetic_invoice.pdf",
        "invoice_total_mismatch",
    ]
    assert all(issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED for issue in fixture.validation_report.issues)
    assert fixture.classification_workbenches[0].review_actions[0].action_id == "confirm_density_evidence"
    assert fixture.classification_workbenches[0].can_advance_to_taric_enrichment is False


def test_blocked_golden_packet_references_only_actual_documents() -> None:
    """Blocked fixture provenance must not point at default happy-path documents."""

    fixture = build_blocked_golden_packet()
    actual_documents = {record.filename for record in fixture.document_bundle.documents}
    referenced_documents = _referenced_source_documents(fixture)

    assert actual_documents == {"synthetic_invoice_a.pdf", "synthetic_invoice_b.pdf"}
    assert referenced_documents <= actual_documents
    assert "synthetic_invoice.pdf" not in referenced_documents
    assert "synthetic_packing_list.pdf" not in referenced_documents
    assert "synthetic_bill_of_lading.pdf" not in referenced_documents


def test_blocked_golden_packet_blocks_without_silent_success() -> None:
    """Blocked fixture preserves issue IDs and prevents downstream advancement."""

    fixture = build_blocked_golden_packet()

    _assert_common_fixture_shape(fixture)
    assert fixture.validation_report.status == DocumentValidationStatus.BLOCKED
    assert fixture.validation_report.can_process is False
    assert fixture.validation_report.requires_primary_invoice_confirmation is True
    assert [issue.severity for issue in fixture.validation_report.issues] == [
        DocumentValidationSeverity.BLOCKING,
        DocumentValidationSeverity.BLOCKING,
    ]
    assert [issue.issue_id for issue in fixture.validation_report.issues] == [
        "multiple_primary_goods_invoices",
        "missing_classification_code:decl-line-blocked-001",
    ]
    assert fixture.classification_workbenches[0].candidates == []
    assert fixture.classification_workbenches[0].can_advance_to_taric_enrichment is False


def test_golden_packets_are_small_synthetic_serializable_contracts() -> None:
    """Fixtures should be directly reusable in export and workflow tests."""

    for fixture in build_all_golden_packet_fixtures():
        bundle_payload = fixture.document_bundle.model_dump(mode="json")
        report_payload = fixture.validation_report.model_dump(mode="json")
        line_payloads = [line.model_dump(mode="json") for line in fixture.normalized_lines]
        workbench_payloads = [workbench.model_dump(mode="json") for workbench in fixture.classification_workbenches]

        assert "synthetic" in fixture.document_bundle.primary_goods_document
        assert "customer" not in str(bundle_payload).lower()
        assert len(str(bundle_payload)) < 50000
        assert report_payload["status"] in {"pass", "review_required", "blocked"}
        assert line_payloads
        assert workbench_payloads


def _assert_common_fixture_shape(fixture: GoldenPacketFixture) -> None:
    primary_documents = [
        record
        for record in fixture.document_bundle.documents
        if record.role == DocumentRole.PRIMARY_GOODS_INVOICE
    ]
    assert primary_documents
    assert fixture.document_bundle.primary_goods_document
    assert fixture.document_bundle.declaration_facts.invoice.invoice_number is not None
    assert fixture.document_bundle.declaration_facts.goods.lines
    assert fixture.normalized_lines
    assert fixture.classification_workbenches
    assert [line.line_id for line in fixture.normalized_lines] == [
        workbench.line_id for workbench in fixture.classification_workbenches
    ]
    for line in fixture.normalized_lines:
        assert line.document_references
        assert line.classification_evidence is not None
        assert line.classification_evidence.primary_form_indicators


def _checklist_by_key(
    checklist: PacketDocumentChecklist,
) -> dict[str, PacketDocumentChecklistItem]:
    return {item.key: item for item in checklist.items}


def _referenced_source_documents(fixture: GoldenPacketFixture) -> set[str]:
    references: set[str] = set()
    bundle = fixture.document_bundle

    for record in bundle.documents:
        references.update(provenance.source_document for provenance in record.provenance)
    for link in bundle.document_links:
        references.add(link.source_filename)
        references.add(link.target_filename)
        references.update(provenance.source_document for provenance in link.evidence)
    for candidate in [*bundle.goods_candidates, *bundle.merged_goods_candidates]:
        references.update(provenance.source_document for provenance in candidate.provenance)
    for fact in bundle.declaration_facts.all_facts():
        references.update(anchor.source_document for anchor in fact.anchors)
    for conflict in [*bundle.conflicts, *bundle.declaration_facts.conflicts]:
        references.update(provenance.source_document for provenance in conflict.provenance)
    for issue in fixture.validation_report.issues:
        references.add(issue.document)

    for line in fixture.normalized_lines:
        references.update(reference.source_document for reference in line.document_references)
        evidence = line.classification_evidence
        if evidence is None:
            continue
        references.update(code.source_document for code in evidence.document_hs_codes)
        for indicator in [
            *evidence.primary_form_indicators,
            *evidence.finished_article_indicators,
            *evidence.intended_use_indicators,
        ]:
            references.add(indicator.source_document)
            references.update(provenance.source_document for provenance in indicator.provenance)
        references.update(provenance.source_document for provenance in evidence.evidence_refs)

    return {reference for reference in references if reference}
