"""Tests for broker-facing batch decision synthesis."""

from __future__ import annotations

from unittest.mock import AsyncMock
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from customs_assistant.batch.decision_synthesis import EvidenceTableEntry, build_batch_decision_synthesis
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
    DocumentCodeCandidateExpansion,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceIndicator,
    ClassificationEvidenceProfile,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentType,
    GoodsDeclarationFacts,
    IncotermDeclarationFacts,
    InvoiceDeclarationFacts,
    PackageDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.models import BatchJob, JobStatus, ProcessedLineItem, UploadedInvoice
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.core.models import ConfidenceLevel, EvidenceProvenance, ValuationResult

from .batch_set1_helpers import FakeClassifier, hostalen_classification_result, hostalen_document_bundle


def test_set_1_like_hostalen_synthesis_is_auditable_and_serializable() -> None:
    """SET_1-like workflow outputs produce the expected broker synthesis."""

    line = _hostalen_line()
    workbench = _hostalen_workbench()
    item = ProcessedLineItem(
        line_number=1,
        description=line.description,
        taric_code="3901209000",
        taric_description="Polyethylene having a specific gravity of 0.94 or more, other",
        classification_candidate_confirmed=True,
        origin_country="DE",
        origin_reasoning="Certificate of Origin documents identify Germany as the origin country.",
        origin_evidence=[
            "A.TR evidence is movement/free-circulation evidence, not product-origin proof.",
        ],
        invoice_value=25712.50,
        customs_value=25712.50,
        currency="EUR",
        incoterm="DAP Sofia",
        valuation_method_used="Method A - Transaction Value",
        valuation_review_required_assumptions=[
            "DAP Sofia; no separable post-border deduction evidenced.",
        ],
    )

    synthesis = build_batch_decision_synthesis(
        shipment_id="set-1-hostalen",
        normalized_lines=[line],
        processed_items=[item],
        classification_workbenches=[workbench],
        document_facts=_hostalen_facts(),
        created_at=datetime(2026, 6, 17, tzinfo=UTC),
    )

    assert synthesis.model_dump_json()
    assert synthesis.remaining_blockers == []
    assert synthesis.shipment_summary == "1 line(s) synthesized with no remaining blockers."

    line_summary = synthesis.line_summaries[0]
    assert line_summary.selected_taric_code == "3901209000"
    assert "Hostalen CRP 100 Black" in line_summary.product_identity_summary
    assert "bags" in line_summary.product_identity_summary
    assert "pallets" in line_summary.product_identity_summary
    assert "3901209000" in line_summary.classification_reasoning
    assert "0.959 g/cm3" in line_summary.classification_reasoning
    assert "935 bags / 17 pallets" in line_summary.classification_reasoning
    assert "39012090" in line_summary.classification_reasoning

    rejected = {alternative.code: alternative for alternative in line_summary.rejected_alternatives}
    assert "3917211010" in rejected
    assert "no finished pipe dimensions" in rejected["3917211010"].reason.lower()
    assert "bags/pallets of HDPE material".casefold() in rejected["3917211010"].reason.casefold()

    assert "Germany / DE" in line_summary.origin_summary
    assert "A.TR evidence is movement/free-circulation evidence, not product-origin proof" in (
        line_summary.origin_summary
    )
    assert "25,712.50 EUR" in line_summary.valuation_summary
    assert "Method A - Transaction Value" in line_summary.valuation_summary
    assert "DAP Sofia" in line_summary.valuation_summary
    assert "no separable post-border deduction" in line_summary.valuation_summary
    assert line_summary.readiness_status == "ready"

    evidence_values = " ".join(entry.value for entry in line_summary.evidence_table)
    assert "39012090" in evidence_values
    assert "0.959 g/cm3" in evidence_values
    assert "935 bags / 17 pallets" in evidence_values
    assert "25712.50" in evidence_values or "25,712.50" in evidence_values
    assert any(
        entry.fact_key == "goods.document_hs_code" and entry.used_for_decision
        for entry in line_summary.evidence_table
    )


def test_synthesis_does_not_select_non_declarable_document_code() -> None:
    """A selected 8-digit document code remains review evidence, not selected TARIC."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-soap",
        source_line_id="goods-soap",
        description="Soap Noodles 80/20",
        hs_code="34012090",
    )
    item = ProcessedLineItem(
        line_number=1,
        line_id=line.line_id,
        description=line.description,
        taric_code="34012090",
        classification_candidate_confirmed=False,
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="34012030",
                description="Document-supplied historical CN",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
                reasoning="Printed on a supporting transport document.",
                selected=True,
            ),
            DeclarationClassificationCandidate(
                rank=2,
                taric_code="3401209000",
                description="Soap in other forms: Other",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Candidate requiring reviewer approval.",
            ),
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )

    synthesis = build_batch_decision_synthesis(
        shipment_id="set-6-soap",
        normalized_lines=[line],
        processed_items=[item],
        classification_workbenches=[workbench],
    )

    line_summary = synthesis.line_summaries[0]
    assert line_summary.selected_taric_code == "34012090"
    rejected_codes = {alternative.code for alternative in line_summary.rejected_alternatives}
    assert "34012030" in rejected_codes
    assert "3401209000" in rejected_codes


@pytest.mark.asyncio
async def test_batch_processor_document_bundle_synthesis_preserves_evidence_and_rejected_pipe() -> None:
    """The hardened processor route carries SET_1 evidence into decision synthesis."""

    bundle = hostalen_document_bundle()
    processor = BatchProcessor(
        requests_per_minute=999,
        declaration_classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=_FakeExpansionProvider(),
        declaration_valuation_provider=_FakeValuationProvider(),
    )
    processor.extractor.extract_items = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy extraction")
    )
    processor.classifier.classify_item = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy classification")
    )
    processor.valuator.extract_supporting_context = AsyncMock(
        side_effect=AssertionError("document-bundle route must not extract supporting context")
    )
    invoice = UploadedInvoice(
        filename="set1.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.PASS,
            can_process=True,
        ),
    )
    job_id = "set1-synthesis-job"
    processor.jobs[job_id] = BatchJob(job_id=job_id)

    await processor._process_job(job_id, invoice)

    job = processor.jobs[job_id]
    assert job.status == JobStatus.COMPLETE
    assert job.job_id == job_id
    synthesis = job.decision_synthesis
    assert synthesis is not None
    assert synthesis.shipment_id in {bundle.bundle_id, job_id}
    assert synthesis.shipment_id == bundle.bundle_id
    assert len(synthesis.line_summaries) == 1

    line = synthesis.line_summaries[0]
    assert line.selected_taric_code == "3901209000"
    rejected = {alternative.code: alternative for alternative in line.rejected_alternatives}
    assert "3917211010" in rejected
    rejected_reason = rejected["3917211010"].reason.casefold()
    assert "no finished pipe dimensions" in rejected_reason
    assert "bags/pallets" in rejected_reason
    assert "density 0.959" in rejected_reason

    evidence = line.evidence_table
    evidence_text = " ".join(
        f"{entry.fact_key} {entry.value} {entry.excerpt}"
        for entry in evidence
    ).casefold()
    assert any(
        entry.fact_key in {"goods.density", "goods.density_value"}
        and "0.959" in _entry_text(entry)
        for entry in evidence
    )
    assert any(
        entry.fact_key == "goods.document_hs_code"
        and "39012090" in _entry_text(entry)
        for entry in evidence
    )
    assert any(
        entry.fact_key.startswith("package.")
        and "bags" in _entry_text(entry)
        and "pallet" in _entry_text(entry)
        for entry in evidence
    )
    assert any(
        entry.fact_key in {"invoice.goods_value", "invoice.total_amount", "valuation.customs_value"}
        and ("25712.50 eur" in _entry_text(entry) or "25,712.50 eur" in _entry_text(entry))
        for entry in evidence
    )
    assert "39012090" in evidence_text
    assert "0.959" in evidence_text

    non_rejected_claim_text = " ".join(
        [
            line.product_identity_summary,
            line.classification_decision,
            line.selected_taric_description,
            line.origin_summary,
            line.valuation_summary,
            line.regulatory_summary,
        ]
    ).replace("-", " ").casefold()
    assert "finished pipe" not in non_rejected_claim_text


def _entry_text(entry: EvidenceTableEntry) -> str:
    """Return searchable text for one synthesis evidence entry."""

    return f"{entry.fact_key} {entry.value} {entry.excerpt or ''}".casefold()


class _FakeExpansionProvider:
    """Fake document-code expansion provider used instead of live TARIC."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand SET_1's source CN code to the expected TARIC code."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polymers of ethylene, specific gravity >= 0.94",
                source_document="Bill_of_Landing.pdf",
                confidence=0.9,
            )
        ]


class _FakeValuationProvider:
    """Fake declaration valuation provider used instead of live duty/FX calls."""

    async def calculate(self, valuation_input: object, item_info: object) -> ValuationResult:
        """Return a deterministic Method A valuation result."""

        _ = item_info
        customs_value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
        )


def _hostalen_line() -> NormalizedDeclarationLine:
    evidence_ref = EvidenceProvenance(
        source_document="inspection_certificate.pdf",
        source_type=DocumentType.INSPECTION_CERTIFICATE.value,
        field_path="goods.density_value",
        excerpt="Hostalen CRP 100 Black density 0.959 g/cm3",
        page_number=1,
        confidence=0.93,
    )
    return NormalizedDeclarationLine(
        line_id="decl-line-hostalen",
        source_line_id="goods-1",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        quantity=Decimal("23.375"),
        unit="MT",
        net_mass="23,375 kg",
        gross_mass="23,923 kg",
        package_count="935 bags",
        package_type="bags on pallets",
        value="25,712.50 EUR",
        currency="EUR",
        origin_country="DE",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-hostalen",
            trade_name="Hostalen CRP 100 Black",
            material_family="polyethylene",
            polymer_type="HDPE",
            grade_or_application="pipe grade / for pipe applications",
            physical_form="primary-form material",
            packaging_summary="935 bags / 17 pallets",
            package_count="935 bags",
            package_type="bags on pallets",
            net_weight="23,375 kg",
            gross_weight="23,923 kg",
            density_value=Decimal("0.959"),
            density_unit="g/cm3",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="Bill_of_Landing.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    page_number=1,
                    excerpt="HS CODE: 39012090",
                    confidence=0.91,
                    role="transport",
                )
            ],
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="bags on pallets",
                    source_document="packing_list.pdf",
                    field_path="package.physical_presentation",
                    excerpt="935 bags / 17 pallets",
                    page_number=1,
                    confidence=0.9,
                )
            ],
            finished_article_indicators=[],
            intended_use_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="intended_use",
                    value="HDPE PIPE is application wording, not article presentation",
                    source_document="commercial_invoice.pdf",
                    field_path="goods.description",
                    excerpt="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                    page_number=1,
                    confidence=0.86,
                )
            ],
            evidence_refs=[evidence_ref],
            summary="HDPE/polyethylene primary-form material in bags on pallets.",
        ),
    )


def _hostalen_workbench() -> DeclarationClassificationWorkbench:
    return DeclarationClassificationWorkbench(
        line_id="decl-line-hostalen",
        source_line_id="goods-1",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        origin_country="DE",
        source_hs_code="39012090",
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, other",
                source=DeclarationClassificationCandidateSource.DETERMINISTIC_RULE,
                reasoning=(
                    "Heading 3901 applies because goods are polymers of ethylene in primary "
                    "form and density 0.959 g/cm3 supports subheading 3901.20."
                ),
                selected=True,
            ),
            DeclarationClassificationCandidate(
                rank=2,
                taric_code="3917211010",
                description="Rigid tubes, pipes and hoses of polymers of ethylene",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning=(
                    "Rejected because there are no finished pipe dimensions, pieces, coils, "
                    "bundles, lengths, or diameters; the decisive evidence shows "
                    "bags/pallets of HDPE material and density 0.959 g/cm3 supports "
                    "heading 3901.20."
                ),
            ),
        ],
        confidence=ConfidenceLevel.HIGH,
        gir_reasoning="Heading 3901 applies because the goods are polymers of ethylene in primary form.",
        decision=DeclarationClassificationDecision(
            status=DeclarationClassificationDecisionStatus.APPROVED,
            selected_taric_code="3901209000",
            reviewer="broker",
            notes="SET_1 golden decision.",
        ),
        can_advance_to_taric_enrichment=True,
    )


def _hostalen_facts() -> DeclarationFactBundle:
    return DeclarationFactBundle(
        packages=PackageDeclarationFacts(
            package_count=_fact(
                "package.package_count",
                DeclarationFactCategory.PACKAGE,
                "935 bags / 17 pallets",
                DocumentType.PACKING_LIST,
                "packing_list.pdf",
                "935 bags / 17 pallets",
            ),
            gross_weight=_fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "23,923 kg",
                DocumentType.PACKING_LIST,
                "packing_list.pdf",
                "Gross weight 23,923 kg",
            ),
            net_weight=_fact(
                "package.net_weight",
                DeclarationFactCategory.PACKAGE,
                "23,375 kg",
                DocumentType.PACKING_LIST,
                "packing_list.pdf",
                "Net weight 23,375 kg",
            ),
        ),
        invoice=InvoiceDeclarationFacts(
            goods_value=_fact(
                "invoice.goods_value",
                DeclarationFactCategory.INVOICE,
                "25712.50 EUR",
                DocumentType.COMMERCIAL_INVOICE,
                "commercial_invoice.pdf",
                "Total amount 25,712.50 EUR",
            )
        ),
        incoterms=IncotermDeclarationFacts(
            incoterm=_fact(
                "incoterm.incoterm",
                DeclarationFactCategory.INCOTERM,
                "DAP Sofia",
                DocumentType.COMMERCIAL_INVOICE,
                "commercial_invoice.pdf",
                "DAP Sofia",
            )
        ),
        countries=CountryDeclarationFacts(
            origin_country=_fact(
                "country.origin_country",
                DeclarationFactCategory.COUNTRY,
                "Germany / DE",
                DocumentType.CERTIFICATE_OF_ORIGIN,
                "certificat_origin.pdf",
                "Country of origin: Germany",
            )
        ),
        goods=GoodsDeclarationFacts(
            lines=[
                DeclarationGoodsLine(
                    line_id="goods-1",
                    description=_fact(
                        "goods.description",
                        DeclarationFactCategory.GOODS,
                        "Hostalen CRP 100 Black",
                        DocumentType.COMMERCIAL_INVOICE,
                        "commercial_invoice.pdf",
                        "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                    ),
                    hs_code=_fact(
                        "goods.document_hs_code",
                        DeclarationFactCategory.GOODS,
                        "39012090",
                        DocumentType.BILL_OF_LADING,
                        "Bill_of_Landing.pdf",
                        "HS CODE: 39012090",
                    ),
                )
            ]
        ),
        alternatives=[
            _fact(
                "origin.atr_legal_function",
                DeclarationFactCategory.COUNTRY,
                "movement/free-circulation evidence, not product-origin proof",
                DocumentType.ATR_MOVEMENT_CERTIFICATE,
                "A_TR.pdf",
                "A.TR movement certificate",
            )
        ],
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: str,
    document_type: DocumentType,
    source_document: str,
    excerpt: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type=document_type.value,
                field_path=key,
                excerpt=excerpt,
                page_number=1,
                confidence=0.9,
            )
        ],
        material=True,
    )


def test_synthesis_without_taric_enrichment_says_checks_not_run() -> None:
    """TARIC must not be reported as clean when enrichment never ran."""

    synthesis = build_batch_decision_synthesis(
        shipment_id="no-taric",
        normalized_lines=[_hostalen_line()],
        created_at=datetime(2026, 6, 17, tzinfo=UTC),
    )

    summary = synthesis.line_summaries[0].regulatory_summary
    assert "TARIC/NTM checks not run" in summary
    assert summary != "No regulatory blockers identified."
