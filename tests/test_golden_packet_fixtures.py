"""Executable tests for synthetic golden packet fixtures."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DocumentRole,
    DocumentValidationEngine,
    DocumentValidationSeverity,
    DocumentValidationStatus,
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
