"""Tests for central batch document validation reports."""

from __future__ import annotations

from typing import TYPE_CHECKING

from customs_assistant.batch.decision_trace import build_packet_decision_trace
from customs_assistant.batch.document_intelligence import (
    CountryDeclarationFacts,
    CurrencyDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentRecord,
    DocumentRole,
    DocumentTriageDecision,
    DocumentType,
    DocumentValidationEngine,
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
    DocumentValidationStatus,
    ExtractionProfile,
    GoodsDeclarationFacts,
    InvoiceDeclarationFacts,
    PartyDeclarationFacts,
    SupportingDocumentEvidenceItem,
    SupportingDocumentEvidenceStore,
    SupportingEvidenceBucket,
    TriageDecisionAudit,
)
from customs_assistant.batch.document_intelligence.models import (
    SupportingFactReliability,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyIssue,
    PacketConsistencyIssueType,
    PacketConsistencyReport,
    PacketConsistencySeverity,
    PacketConsistencySourceReference,
    PacketConsistencyStatus,
)
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet

if TYPE_CHECKING:
    import pytest


def _record(
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    **kwargs: object,
) -> DocumentRecord:
    """Return a document record for validation tests."""

    return DocumentRecord(
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.9,
        **kwargs,
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
) -> DeclarationFact:
    """Return a declaration fact."""

    return DeclarationFact(key=key, category=category, value=value)


def _anchored_fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    *,
    source_document: str,
    source_document_type: DocumentType,
) -> DeclarationFact:
    """Return a declaration fact with a source document anchor."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                source_document_type=source_document_type,
            )
        ],
    )


def _triage_decision(
    *,
    filename: str,
    document_type: DocumentType,
    role: DocumentRole,
    evidence_snippets: list[str],
    missing_signals: list[str] | None = None,
) -> DocumentTriageDecision:
    """Return a compact triage decision snapshot for validation tests."""

    profile_by_type = {
        DocumentType.COMMERCIAL_INVOICE: ExtractionProfile.INVOICE,
        DocumentType.PACKING_LIST: ExtractionProfile.PACKING,
    }
    return DocumentTriageDecision(
        filename=filename,
        document_type=document_type,
        role=role,
        confidence=0.88,
        page_range=[1],
        evidence_snippets=evidence_snippets,
        missing_signals=missing_signals or [],
        recommended_extraction_profile=profile_by_type.get(
            document_type,
            ExtractionProfile.GENERIC,
        ),
        needs_human_review=True,
        rationale="Synthetic triage decision for validation.",
    )


def _material_triage_audit(
    *,
    filename: str = "ci.pdf",
    deterministic_type: DocumentType = DocumentType.COMMERCIAL_INVOICE,
    deterministic_role: DocumentRole = DocumentRole.PRIMARY_GOODS_INVOICE,
    llm_type: DocumentType = DocumentType.PACKING_LIST,
    llm_role: DocumentRole = DocumentRole.SUPPORTING_PACKING,
    final_type: DocumentType = DocumentType.COMMERCIAL_INVOICE,
    final_role: DocumentRole = DocumentRole.PRIMARY_GOODS_INVOICE,
    scope: list[str] | None = None,
) -> TriageDecisionAudit:
    """Return a material deterministic-vs-LLM triage audit."""

    disagreement_scope = scope or ["family", "role", "legal_use"]
    return TriageDecisionAudit(
        deterministic=_triage_decision(
            filename=filename,
            document_type=deterministic_type,
            role=deterministic_role,
            evidence_snippets=["Commercial Invoice"],
        ),
        llm=_triage_decision(
            filename=filename,
            document_type=llm_type,
            role=llm_role,
            evidence_snippets=["Packing List"],
        ),
        final=_triage_decision(
            filename=filename,
            document_type=final_type,
            role=final_role,
            evidence_snippets=["Commercial Invoice"],
            missing_signals=["legal_material_triage_disagreement"],
        ),
        disagreement_scope=disagreement_scope,
        final_decision_reason="legal_material_disagreement_needs_review",
    )


def _valid_declaration_facts() -> DeclarationFactBundle:
    """Return declaration facts that satisfy material invoice checks."""

    return DeclarationFactBundle(
        invoice=InvoiceDeclarationFacts(
            invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-1"),
            invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-06-01"),
            goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "100.00"),
            total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00"),
        ),
        parties=PartyDeclarationFacts(
            seller=_fact("party.seller", DeclarationFactCategory.PARTY, "Synthetic Seller"),
            buyer=_fact("party.buyer", DeclarationFactCategory.PARTY, "Synthetic Buyer"),
        ),
    )


def _valid_primary_bundle(**kwargs: object) -> DocumentBundle:
    """Return a minimally valid primary commercial-invoice bundle."""

    documents = kwargs.pop(
        "documents",
        [
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
    )
    declaration_facts = kwargs.pop(
        "declaration_facts",
        _valid_declaration_facts(),
    )
    return DocumentBundle(
        bundle_id="bundle-test",
        documents=documents,
        primary_goods_document="ci.pdf",
        declaration_facts=declaration_facts,
        **kwargs,
    )


def test_validation_blocks_when_no_confirmed_primary_invoice_exists() -> None:
    """Processing must stop without a primary goods commercial invoice."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record("freight.pdf", DocumentType.FREIGHT_INVOICE, DocumentRole.SUPPORTING_TRANSPORT)
            ]
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    assert report.requires_primary_invoice_confirmation is True
    assert any(issue.issue_id == "missing_primary_goods_invoice" for issue in report.issues)


def test_validation_accepts_primary_invoice_when_segment_suffix_differs() -> None:
    """Pinned upload names still confirm the page-segment commercial invoice."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record(
                    "commercial_invoice.pdf#pages=1",
                    DocumentType.COMMERCIAL_INVOICE,
                    DocumentRole.PRIMARY_GOODS_INVOICE,
                    document_id="file-142-pages-1",
                    segment_id="file-142-pages-1",
                )
            ],
            primary_goods_document="commercial_invoice.pdf",
            primary_goods_document_id="file-142-pages-1",
            declaration_facts=_valid_declaration_facts(),
        )
    )

    assert all(issue.issue_id != "missing_primary_goods_invoice" for issue in report.issues)
    assert report.requires_primary_invoice_confirmation is False


def test_blocked_packet_decision_trace_preserves_candidate_and_rejected_facts() -> None:
    """Blocked trace artifacts should carry facts considered before processing stopped."""

    rejected_fact = _fact(
        "invoice.invoice_number",
        DeclarationFactCategory.INVOICE,
        "SYN-REJECTED",
    )
    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact(
                    "invoice.invoice_number",
                    DeclarationFactCategory.INVOICE,
                    "SYN-ACCEPTED",
                )
            ),
            alternatives=[rejected_fact],
        )
    )
    report = DocumentValidationReport(
        status=DocumentValidationStatus.BLOCKED,
        issues=[
            DocumentValidationIssue(
                issue_id="synthetic_blocker",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="invoice.invoice_number",
                document="ci.pdf",
                message="Synthetic blocker before decision.",
                evidence_snippets=["Candidate invoice number was reviewed."],
                suggested_action="Resolve the synthetic blocker.",
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )

    trace = build_packet_decision_trace(
        job_id="trace-validation-blocked",
        status="blocked_before_decision",
        language="en",
        document_bundle=bundle,
        validation_report=report,
        outcome="blocked",
        blocker_reason="Synthetic blocker before decision.",
    )

    assert trace.validation_issues[0].issue_id == "synthetic_blocker"
    assert [fact.value_text for fact in trace.candidate_facts_considered] == [
        "SYN-ACCEPTED",
        "SYN-REJECTED",
    ]
    assert [fact.value_text for fact in trace.rejected_facts] == ["SYN-REJECTED"]


def test_primary_invoice_decision_trace_uses_selection_score_and_reasons() -> None:
    """Primary invoice trace candidates should expose scorer comparison details."""

    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                primary_invoice_selection_score=12.5,
                primary_invoice_selection_reasons=[
                    "title",
                    "seller_buyer",
                    "goods_lines",
                ],
                primary_invoice_selection_decision="selected_strongest_evidence",
            ),
            _record(
                "invoice_reference.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.SUPPORTING_GOODS_DETAIL,
                primary_invoice_selection_score=1.0,
                primary_invoice_selection_reasons=["non_primary_title"],
                primary_invoice_selection_decision="rejected_weak_evidence",
            ),
        ],
    )

    trace = build_packet_decision_trace(
        job_id="trace-primary-invoice-score",
        status="complete",
        language="en",
        document_bundle=bundle,
        validation_report=DocumentValidationEngine().validate(bundle),
        outcome="complete",
    )
    candidates = {
        candidate.filename: candidate for candidate in trace.primary_invoice_candidates
    }

    assert candidates["ci.pdf"].selection_score == 12.5
    assert candidates["ci.pdf"].decision_reason == (
        "selected_strongest_evidence; reasons=title,seller_buyer,goods_lines"
    )
    assert candidates["invoice_reference.pdf"].selection_score == 1.0
    assert candidates["invoice_reference.pdf"].decision_reason == (
        "rejected_weak_evidence; reasons=non_primary_title"
    )


def test_pre_decision_blocks_selected_primary_invoice_without_goods_line() -> None:
    """A selected primary invoice cannot proceed without normalized goods lines."""

    bundle = _valid_primary_bundle()

    report = DocumentValidationEngine().validate_pre_decision(bundle)

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    issue = next(
        issue
        for issue in report.issues
        if issue.issue_id == "pre_decision_no_normalized_goods_lines"
    )
    assert issue.field_key == "goods.line_items"
    assert issue.document == "ci.pdf"
    assert "re-run OCR" in issue.suggested_action


def test_pre_decision_shows_supporting_goods_candidates_for_reviewer_rescue() -> None:
    """Supporting line-like rows should be shown as promotion candidates."""

    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            _record(
                "packing.pdf",
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
        ],
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00")
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=_fact(
                    "currency.transaction_currency",
                    DeclarationFactCategory.CURRENCY,
                    "EUR",
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="support-1",
                        description=_anchored_fact(
                            "goods[1].description",
                            DeclarationFactCategory.GOODS,
                            "Synthetic resin grade A",
                            source_document="packing.pdf",
                            source_document_type=DocumentType.PACKING_LIST,
                        ),
                        quantity=_anchored_fact(
                            "goods[1].quantity",
                            DeclarationFactCategory.GOODS,
                            "1000",
                            source_document="packing.pdf",
                            source_document_type=DocumentType.PACKING_LIST,
                        ),
                        unit=_anchored_fact(
                            "goods[1].unit",
                            DeclarationFactCategory.GOODS,
                            "KG",
                            source_document="packing.pdf",
                            source_document_type=DocumentType.PACKING_LIST,
                        ),
                        source_document_type=DocumentType.PACKING_LIST,
                    )
                ]
            ),
        ),
    )

    report = DocumentValidationEngine().validate_pre_decision(bundle)

    issue = next(
        issue
        for issue in report.issues
        if issue.issue_id == "pre_decision_no_normalized_goods_lines"
    )
    assert report.can_process is False
    assert "supporting-document candidates" in issue.message
    assert "promote a candidate goods line" in issue.suggested_action
    assert issue.evidence_snippets == [
        "Candidate from packing.pdf (packing_list): Synthetic resin grade A | qty 1000 KG"
    ]

    ambiguous_bundle = bundle.model_copy(deep=True)
    ambiguous_bundle.documents.append(
        _record(
            "packing.pdf",
            DocumentType.PACKING_LIST,
            DocumentRole.SUPPORTING_PACKING,
        )
    )
    ambiguous_report = DocumentValidationEngine().validate_pre_decision(ambiguous_bundle)
    ambiguous_issue = next(
        item
        for item in ambiguous_report.issues
        if item.issue_id == "pre_decision_no_normalized_goods_lines"
    )
    assert "supporting-document candidates" not in ambiguous_issue.message
    assert ambiguous_issue.evidence_snippets == []


def test_review_only_store_fact_becomes_traceable_reviewer_rescue() -> None:
    """Review-only support stays visible without silently creating a declaration line."""

    evidence_item = SupportingDocumentEvidenceItem(
        bucket=SupportingEvidenceBucket.QUANTITY_WEIGHT,
        kind="goods_candidate",
        field_key="goods.candidate",
        source_document="packing.pdf",
        source_document_type=DocumentType.PACKING_LIST,
        source_role=DocumentRole.SUPPORTING_PACKING,
        legal_function="packing_weight_presentation_evidence",
        value={
            "description": "Synthetic resin grade B",
            "quantity": 500,
            "unit": "KG",
        },
        excerpt="Synthetic resin grade B 500 KG",
        provenance=[
            EvidenceProvenance(
                source_document="packing.pdf",
                source_type="ocr_table",
                field_path="goods.candidate",
                excerpt="Synthetic resin grade B 500 KG",
                page_number=2,
                table_id="packing-lines",
                row_number=4,
            )
        ],
        usable_for=[DocumentEvidenceUse.REVIEW_ONLY],
        reliability=SupportingFactReliability.REVIEW_ONLY,
        use_explanation=(
            "Visible for reviewer rescue only because the supporting document "
            "was not linked to the primary invoice."
        ),
        can_create_goods_line=False,
    )
    store = SupportingDocumentEvidenceStore()
    store.add_item(evidence_item)
    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
            ),
            _record(
                "packing.pdf",
                DocumentType.PACKING_LIST,
                DocumentRole.SUPPORTING_PACKING,
            ),
        ],
        supporting_evidence_store=store,
    )

    report = DocumentValidationEngine().validate_pre_decision(bundle)
    issue = next(
        issue
        for issue in report.issues
        if issue.issue_id == "pre_decision_no_normalized_goods_lines"
    )
    trace = build_packet_decision_trace(
        job_id="supporting-fact-reliability",
        status="blocked_before_decision",
        language="en",
        document_bundle=bundle,
        validation_report=report,
        outcome="blocked",
    )

    assert bundle.extraction_items() == []
    assert issue.evidence_snippets == [
        "Candidate from packing.pdf (packing_list; reliability=review_only; "
        "allowed_uses=review_only): Synthetic resin grade B | qty 500 KG"
    ]
    assert "reviewer" in issue.suggested_action.casefold()
    assert len(trace.supporting_fact_decisions) == 1
    decision = trace.supporting_fact_decisions[0]
    assert decision.reliability is SupportingFactReliability.REVIEW_ONLY
    assert decision.allowed_uses == [DocumentEvidenceUse.REVIEW_ONLY]
    assert decision.disposition == "reviewer_rescue"
    assert decision.use_explanation == evidence_item.use_explanation
    assert decision.source_refs[0].row_number == 4


def test_pre_decision_allows_valid_primary_invoice_line() -> None:
    """A primary invoice line with description and value can proceed."""

    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00")
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=_fact(
                    "currency.transaction_currency",
                    DeclarationFactCategory.CURRENCY,
                    "EUR",
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="invoice-1",
                        description=_anchored_fact(
                            "goods[1].description",
                            DeclarationFactCategory.GOODS,
                            "Synthetic resin grade A",
                            source_document="ci.pdf",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        value=_anchored_fact(
                            "goods[1].value",
                            DeclarationFactCategory.GOODS,
                            "100.00",
                            source_document="ci.pdf",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        currency=_anchored_fact(
                            "goods[1].currency",
                            DeclarationFactCategory.CURRENCY,
                            "EUR",
                            source_document="ci.pdf",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        source_document_type=DocumentType.COMMERCIAL_INVOICE,
                    )
                ]
            ),
        ),
    )

    report = DocumentValidationEngine().validate_pre_decision(bundle)

    assert report.can_process is True
    assert not any(issue.issue_id.startswith("pre_decision_") for issue in report.issues)


def test_pre_decision_accepts_localized_reviewer_source_for_primary_invoice() -> None:
    """Localized review labels must still resolve to the selected invoice."""

    reviewed_total = DeclarationFact(
        key="invoice.total_amount",
        category=DeclarationFactCategory.INVOICE,
        value="invoice.total_amount=100.00 EUR",
        anchors=[
            DeclarationSourceAnchor(
                source_document="Фактура (ci.pdf, стр. 1)",
                source_type="reviewer_correction",
                field_path="invoice.total_amount",
            )
        ],
    )
    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(total_amount=reviewed_total),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=_anchored_fact(
                    "currency.transaction_currency",
                    DeclarationFactCategory.CURRENCY,
                    "EUR",
                    source_document="ci.pdf#pages=1",
                    source_document_type=DocumentType.COMMERCIAL_INVOICE,
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="invoice-1",
                        description=_anchored_fact(
                            "goods[1].description",
                            DeclarationFactCategory.GOODS,
                            "Synthetic resin grade A",
                            source_document="ci.pdf#pages=1",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        value=_anchored_fact(
                            "goods[1].value",
                            DeclarationFactCategory.GOODS,
                            "100.00",
                            source_document="ci.pdf#pages=1",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        source_document_type=DocumentType.COMMERCIAL_INVOICE,
                    )
                ]
            ),
        ),
    )

    report = DocumentValidationEngine().validate_pre_decision(bundle)

    assert report.can_process is True
    assert not any(
        issue.issue_id == "pre_decision_invoice_value_currency_missing"
        for issue in report.issues
    )


def test_document_approval_blocks_valid_legacy_line_until_extraction_is_checked() -> None:
    """Processing success cannot bypass the stricter approval-run gate."""

    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00")
            ),
            currencies=CurrencyDeclarationFacts(
                transaction_currency=_fact(
                    "currency.transaction_currency",
                    DeclarationFactCategory.CURRENCY,
                    "EUR",
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="invoice-1",
                        description=_anchored_fact(
                            "goods[1].description",
                            DeclarationFactCategory.GOODS,
                            "Synthetic resin grade A",
                            source_document="ci.pdf",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        value=_anchored_fact(
                            "goods[1].value",
                            DeclarationFactCategory.GOODS,
                            "100.00",
                            source_document="ci.pdf",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        currency=_anchored_fact(
                            "goods[1].currency",
                            DeclarationFactCategory.CURRENCY,
                            "EUR",
                            source_document="ci.pdf",
                            source_document_type=DocumentType.COMMERCIAL_INVOICE,
                        ),
                        source_document_type=DocumentType.COMMERCIAL_INVOICE,
                    )
                ]
            ),
        ),
    )

    report = DocumentValidationEngine().validate_for_approval(bundle)

    assert report.can_process is False
    assert report.status is DocumentValidationStatus.BLOCKED
    assert any(issue.issue_id == "invoice_line_extraction_not_checked" for issue in report.issues)


def test_validation_blocks_service_invoice_marked_primary() -> None:
    """Service/freight/payment/customs documents cannot be primary."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record(
                    "service.pdf",
                    DocumentType.SERVICE_INVOICE,
                    DocumentRole.PRIMARY_GOODS_INVOICE,
                )
            ],
            primary_goods_document="service.pdf",
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(issue.issue_id.startswith("invalid_primary_type:") for issue in report.issues)


def test_validation_blocks_multiple_primary_commercial_invoices() -> None:
    """Reviewer must choose one primary invoice when several are marked primary."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record("ci-1.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
                _record("ci-2.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            ],
            primary_goods_document="ci-1.pdf",
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(issue.issue_id == "multiple_primary_goods_invoices" for issue in report.issues)


def test_validation_requires_review_for_scanned_low_quality_primary() -> None:
    """Scanned or low-quality OCR should be review-required, not silent pass."""

    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                page_source_summary="mistral_ocr",
                quality_warnings=["Page 1: low contrast"],
                quality_score=0.42,
            )
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert report.can_process is True
    assert any(issue.field_key == "ocr.routing" for issue in report.issues)
    assert any(issue.field_key == "ocr.quality" for issue in report.issues)


def test_validation_flags_material_invoice_vs_packing_triage_disagreement() -> None:
    """Document type disagreements should become reviewer-visible issues."""

    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
                triage_audits=[_material_triage_audit()],
            )
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert report.can_process is True
    assert report.review_issue_count == 1
    issue = report.issues[0]
    assert issue.issue_id == "triage_disagreement:ci.pdf"
    assert issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
    assert issue.field_key == "document.triage"
    assert issue.document == "ci.pdf"
    assert issue.page_range == [1]
    assert "commercial_invoice" in issue.message
    assert "packing_list" in issue.message
    assert issue.evidence_snippets == ["Commercial Invoice", "Packing List"]
    assert issue.suggested_action == (
        "Confirm the document type and role before relying on extracted fields."
    )


def test_validation_flags_material_role_triage_disagreement() -> None:
    """Document role disagreements should become reviewer-visible issues."""

    audit = _material_triage_audit(
        deterministic_type=DocumentType.COMMERCIAL_INVOICE,
        deterministic_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        llm_type=DocumentType.COMMERCIAL_INVOICE,
        llm_role=DocumentRole.SUPPORTING_VALUATION,
        final_type=DocumentType.COMMERCIAL_INVOICE,
        final_role=DocumentRole.PRIMARY_GOODS_INVOICE,
        scope=["role", "legal_use"],
    )
    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
                triage_audits=[audit],
            )
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    issue = next(
        issue
        for issue in report.issues
        if issue.issue_id == "triage_disagreement:ci.pdf"
    )
    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert "document role" in issue.message
    assert "primary_goods_invoice" in issue.message
    assert "supporting_valuation" in issue.message


def test_validation_ignores_non_disagreed_triage_audit() -> None:
    """Clean deterministic triage audit should not add review issues."""

    decision = _triage_decision(
        filename="ci.pdf",
        document_type=DocumentType.COMMERCIAL_INVOICE,
        role=DocumentRole.PRIMARY_GOODS_INVOICE,
        evidence_snippets=["Commercial Invoice"],
        missing_signals=[],
    )
    audit = TriageDecisionAudit(
        deterministic=decision,
        llm=None,
        final=decision,
        disagreement_scope=[],
        final_decision_reason="deterministic_no_llm_needed",
    )
    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                triage_audits=[audit],
            )
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.PASS
    assert not any(
        issue.issue_id.startswith("triage_disagreement:")
        for issue in report.issues
    )


def test_validation_uses_record_triage_disagreement_scope_without_audit() -> None:
    """Legacy disagreement scope on records should still surface a review issue."""

    bundle = _valid_primary_bundle(
        documents=[
            _record(
                "ci.pdf",
                DocumentType.COMMERCIAL_INVOICE,
                DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[2],
                triage_disagreement_scope=["role"],
            )
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    issue = next(
        issue
        for issue in report.issues
        if issue.issue_id == "triage_disagreement:ci.pdf"
    )
    assert issue.page_range == [2]
    assert "document role" in issue.message


def test_validation_keeps_blocked_aggregation_with_triage_disagreement() -> None:
    """Triage review issues must not downgrade existing blocking issues."""

    report = DocumentValidationEngine().validate(
        DocumentBundle(
            documents=[
                _record(
                    "packing.pdf",
                    DocumentType.PACKING_LIST,
                    DocumentRole.SUPPORTING_PACKING,
                    page_range=[1],
                    triage_audits=[
                        _material_triage_audit(
                            filename="packing.pdf",
                            final_type=DocumentType.PACKING_LIST,
                            final_role=DocumentRole.SUPPORTING_PACKING,
                        )
                    ],
                )
            ],
            declaration_facts=_valid_declaration_facts(),
        )
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    assert report.blocking_issue_count == 1
    assert report.review_issue_count == 1
    assert [issue.issue_id for issue in report.issues] == [
        "missing_primary_goods_invoice",
        "triage_disagreement:packing.pdf",
    ]


def test_validation_blocks_invoice_total_mismatch() -> None:
    """Invoice total and goods value mismatch should create a hard blocker."""

    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-1"),
                invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-06-01"),
                goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "100.00"),
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "150.00"),
            )
        )
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.BLOCKED
    assert any(
        issue.issue_id == "invoice_arithmetic:document_total"
        for issue in report.issues
    )


def test_validation_flags_origin_country_mismatch() -> None:
    """Shipment origin and line origin conflicts should require review."""

    bundle = _valid_primary_bundle(
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-1"),
                invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-06-01"),
                goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "100.00"),
                total_amount=_fact("invoice.total_amount", DeclarationFactCategory.INVOICE, "100.00"),
            ),
            countries=CountryDeclarationFacts(
                origin_country=_fact("country.origin_country", DeclarationFactCategory.COUNTRY, "Turkey")
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="1",
                        origin_country=_fact(
                            "goods[1].origin_country",
                            DeclarationFactCategory.GOODS,
                            "Germany",
                        ),
                    )
                ]
            ),
        )
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert any(issue.issue_id == "origin_country_mismatch" for issue in report.issues)


def test_confirmation_requests_are_review_not_blocking() -> None:
    """V1 allows processing after reviewer confirmation unless a blocking rule fails."""

    bundle = _valid_primary_bundle(missing_information=["invoice_total"])

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert report.can_process is True
    assert all(issue.severity is not DocumentValidationSeverity.BLOCKING for issue in report.issues)


def test_validation_flags_certificate_missing_date_signature_or_stamp() -> None:
    """Certificate-style support docs need visible completeness markers."""

    bundle = _valid_primary_bundle(
        documents=[
            _record("ci.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            _record(
                "coo.pdf",
                DocumentType.CERTIFICATE_OF_ORIGIN,
                DocumentRole.SUPPORTING_ORIGIN,
                facts=[
                    EvidenceFact(
                        key="origin.certificate",
                        value="Certificate of Origin",
                        provenance=[
                            EvidenceProvenance(
                                source_document="coo.pdf",
                                field_path="origin.certificate",
                                excerpt="Certificate of Origin visible front side",
                            )
                        ],
                    )
                ],
            ),
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert report.status == DocumentValidationStatus.REVIEW_REQUIRED
    assert any(
        issue.issue_id.startswith("certificate_markers_missing:")
        for issue in report.issues
    )


def test_validation_skips_certificate_completeness_for_empty_certificate_segment() -> None:
    """Instruction or empty certificate segments should not produce duplicate completeness cards."""

    bundle = _valid_primary_bundle(
        documents=[
            _record("ci.pdf", DocumentType.COMMERCIAL_INVOICE, DocumentRole.PRIMARY_GOODS_INVOICE),
            _record(
                "coo.pdf",
                DocumentType.CERTIFICATE_OF_ORIGIN,
                DocumentRole.SUPPORTING_ORIGIN,
                page_range=[2],
            ),
        ]
    )

    report = DocumentValidationEngine().validate(bundle)

    assert all(
        not issue.issue_id.startswith("certificate_markers_missing:")
        for issue in report.issues
    )


def test_validation_includes_packet_consistency_review_issues() -> None:
    """Packet consistency issues should surface in validation reports."""

    bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    assert bundle.declaration_facts.invoice.goods_value is not None
    assert bundle.declaration_facts.invoice.total_amount is not None
    bundle.declaration_facts.invoice.goods_value.value = "2000.00"
    bundle.declaration_facts.invoice.total_amount.value = "2000.00"

    report = DocumentValidationEngine().validate(bundle)

    issue_ids = [issue.issue_id for issue in report.issues]
    assert issue_ids == [
        "invoice_arithmetic:line_subtotal",
        "packet_consistency:value_mismatch:invoice_total_vs_line_sum",
        "packet_consistency:value_mismatch:invoice_goods_value_vs_line_sum",
        "fact_resolution:invoice.total_amount",
    ]
    assert len(issue_ids) == len(set(issue_ids))
    assert "value_mismatch:invoice_total_vs_line_sum" not in issue_ids
    assert "invoice_total_mismatch" not in issue_ids
    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    assert report.review_issue_count == 3
    assert report.blocking_issue_count == 1

    assert report.issues[0].severity == DocumentValidationSeverity.BLOCKING
    issue = report.issues[1]
    assert issue.severity == DocumentValidationSeverity.REVIEW_REQUIRED
    assert issue.field_key == "invoice.total_amount"
    assert issue.document == "synthetic_invoice.pdf"
    assert issue.page_range == [1]
    assert issue.message == (
        "Invoice total does not reconcile with extracted goods line values."
    )
    assert issue.evidence_snippets == [
        "invoice.total_amount=2000",
        "goods.line_values_sum=1940",
    ]
    assert issue.suggested_action


def test_validation_blocks_for_blocking_packet_consistency_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocking packet consistency issues should block validation."""

    blocking_issue = PacketConsistencyIssue(
        issue_id="missing_document:packing_list",
        severity=PacketConsistencySeverity.BLOCKING,
        issue_type=PacketConsistencyIssueType.MISSING_DOCUMENT,
        field_keys=["packet.consistency"],
        affected_documents=["synthetic_packet"],
        source_references=[
            PacketConsistencySourceReference(
                source_document="synthetic_packet",
                field_key="packet.consistency",
            )
        ],
        explanation="Packing list is missing from the reviewed packet.",
        suggested_action="Upload or request the packing list before completing review.",
    )

    def _fake_review(_reviewer: object, _bundle: DocumentBundle) -> PacketConsistencyReport:
        return PacketConsistencyReport(
            status=PacketConsistencyStatus.BLOCKED,
            issues=[blocking_issue],
        )

    monkeypatch.setattr(
        "customs_assistant.batch.document_intelligence.validation."
        "PacketConsistencyReviewer.review",
        _fake_review,
    )

    report = DocumentValidationEngine().validate(
        build_happy_path_golden_packet().document_bundle
    )

    assert report.status == DocumentValidationStatus.BLOCKED
    assert report.can_process is False
    assert report.blocking_issue_count == 1
    assert report.review_issue_count == 0
    assert [issue.issue_id for issue in report.issues] == [
        "packet_consistency:missing_document:packing_list"
    ]
    assert report.issues[0].severity == DocumentValidationSeverity.BLOCKING
