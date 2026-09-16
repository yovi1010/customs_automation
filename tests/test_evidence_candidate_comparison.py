"""Offline regressions for evidence-backed candidate comparison."""

import pytest
from customs_assistant.core.classification_evidence import (
    ProductFact,
    ProductProfile,
    OfficialCandidate,
    CandidateAssessment,
    EvidenceComparison,
)
from customs_assistant.classification.evidence_comparison import validate_comparison


def test_invented_fact_reference_is_rejected():
    profile = ProductProfile(
        facts=[
            ProductFact(
                reference="f1",
                category="physical_form",
                field="physical_form",
                value="granules",
                source_document="spec.pdf",
            )
        ]
    )
    candidates = [
        OfficialCandidate(
            code="3401201000",
            description="Flakes, wafers, granules or powders",
            parent_path=["3401 Soap", "340120 Soap in other forms"],
            declarable=True,
        )
    ]
    decision = EvidenceComparison(
        selected_code="3401201000",
        candidates=[
            CandidateAssessment(
                code="3401201000",
                decisive_requirement="granules",
                supporting_fact_refs=["invented"],
                status="supported",
                explanation="solid granules",
            )
        ],
    )
    assert "unknown_fact_reference" in validate_comparison(decision, candidates, profile)


def test_missing_specific_sibling_is_incomplete():
    candidates = [
        OfficialCandidate(
            code=code, description=description, parent_path=["340120 Soap in other forms"], declarable=True
        )
        for code, description in [("3401201000", "Flakes, wafers, granules or powders"), ("3401209000", "Other")]
    ]
    decision = EvidenceComparison(
        selected_code="3401209000",
        candidates=[
            CandidateAssessment(
                code="3401209000",
                decisive_requirement="other form",
                status="unresolved",
                missing_information=["physical form"],
                explanation="form absent",
            )
        ],
    )
    assert "incomplete_candidate_comparison" in validate_comparison(decision, candidates, ProductProfile())


def test_unsupported_leaf_cannot_be_accepted():
    candidate = OfficialCandidate(
        code="3401200000", description="Soap in other forms", parent_path=["3401 Soap"], declarable=False
    )
    decision = EvidenceComparison(
        selected_code=candidate.code,
        candidates=[
            CandidateAssessment(
                code=candidate.code, decisive_requirement="soap", status="supported", explanation="soap"
            )
        ],
    )
    assert "selected_code_not_verified_leaf" in validate_comparison(decision, [candidate], ProductProfile())


@pytest.mark.asyncio
async def test_official_soap_siblings_reach_one_comparison_call():
    import json
    from unittest.mock import AsyncMock
    from customs_assistant.classification.evidence_comparison import compare_candidates
    from customs_assistant.core.models import Item, ClassificationResult

    item = Item(
        description="Soap granules",
        product_profile=ProductProfile(
            facts=[
                ProductFact(
                    reference="f1",
                    category="physical_form",
                    field="physical_form",
                    value="granules",
                    source_document="spec.pdf",
                )
            ]
        ),
    )
    result = ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401209000",
        description="Other",
        confidence="high",
        reasoning="provisional",
    )
    retrieve = AsyncMock(
        return_value=[
            ("3401201000", "Soap: Soap in other forms: Flakes, wafers, granules or powders"),
            ("3401209000", "Soap: Soap in other forms: Other"),
        ]
    )
    generate = AsyncMock(
        return_value=json.dumps(
            {
                "selected_code": "3401201000",
                "candidates": [
                    {
                        "code": "3401201000",
                        "decisive_requirement": "granules",
                        "supporting_fact_refs": ["f1"],
                        "status": "supported",
                        "explanation": "The documented granular form meets the specific sibling.",
                    },
                    {
                        "code": "3401209000",
                        "decisive_requirement": "not the specific forms",
                        "conflicting_fact_refs": ["f1"],
                        "status": "contradicted",
                        "explanation": "Granules are expressly covered by the specific sibling.",
                    },
                ],
            }
        )
    )
    output = await compare_candidates(item, result, retrieve=retrieve, generate=generate)
    assert output.taric_code == "3401201000"
    assert output.evidence_comparison.status == "ready"
    assert generate.await_count == 1
    assert "Flakes, wafers" in generate.call_args.kwargs["prompt"]
    assert "3401209000" in generate.call_args.kwargs["prompt"]


def test_technical_recovery_requires_item_link():
    from customs_assistant.batch.document_intelligence.technical_recovery import recovery_disposition
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord

    doc = DocumentRecord(filename="spec.pdf", document_type="technical_sheet", usable_for=["classification"])
    assert recovery_disposition(DocumentBundle(documents=[doc]), doc, "readable") == "product_lot_linkage_failure"


@pytest.mark.asyncio
async def test_technical_recovery_is_once_and_does_not_mutate_approved_input():
    from unittest.mock import AsyncMock
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord, DocumentLink
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent

    bundle = DocumentBundle(
        documents=[DocumentRecord(filename="spec.pdf", document_type="technical_sheet", usable_for=["classification"])],
        document_links=[
            DocumentLink(
                source_filename="spec.pdf",
                target_filename="invoice.pdf",
                relation="product",
                scope="item",
                usable_for=["classification"],
            )
        ],
    )
    from tests.test_stable_classification_links import linked_bundle

    template = linked_bundle()
    spec = bundle.documents[0].model_copy(update={"document_id": "spec"})
    bundle.documents = [template.documents[0], spec]
    bundle.primary_goods_document = template.primary_goods_document
    bundle.primary_goods_document_id = template.primary_goods_document_id
    bundle.entity_graph = template.entity_graph
    bundle.document_links = []
    agent = DocumentObjectExtractionAgent(enabled=True)
    agent.extract = AsyncMock(return_value=None)
    assert (
        await agent.recover_technical_facts(bundle=bundle, filename="spec.pdf", cached_text="readable", approved=True)
        is bundle
    )
    agent.extract.assert_not_awaited()
    recovered = await agent.recover_technical_facts(bundle=bundle, filename="spec.pdf", cached_text="readable")
    assert len(recovered.technical_recovery_attempts) == 1
    assert recovered.technical_recovery_attempts[0].status == "failed"
    assert not bundle.technical_recovery_attempts
    await agent.recover_technical_facts(bundle=recovered, filename="spec.pdf", cached_text="readable")
    assert agent.extract.await_count == 1


@pytest.mark.parametrize("failure", ["provider", "malformed", "invented"])
@pytest.mark.asyncio
async def test_comparison_failures_preserve_provisional_code(failure):
    from unittest.mock import AsyncMock
    from customs_assistant.core.models import Item, ClassificationResult
    from customs_assistant.classification.evidence_comparison import compare_candidates

    generate = AsyncMock(return_value="bad json")
    if failure == "provider":
        generate.side_effect = RuntimeError("unavailable")
    if failure == "invented":
        generate.return_value = '{"selected_code":"9999999999","candidates":[]}'
    result = ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401209000",
        description="Other",
        confidence="high",
        reasoning="provisional",
    )
    retrieve = AsyncMock(return_value=[("3401201000", "Soap: Granules"), ("3401209000", "Soap: Other")])
    output = await compare_candidates(Item(description="soap"), result, retrieve=retrieve, generate=generate)
    assert output.taric_code == "3401209000"
    assert output.reasoning == "provisional"
    assert output.requires_final_confirmation
    assert generate.await_count == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("composition", "polyethylene 97%"),
        ("physical_form", "woven fabric"),
        ("intended_use", "solely for industrial filtration"),
    ],
)
def test_structured_facts_reach_deterministic_validation(field, value):
    from customs_assistant.core.models import Item
    from customs_assistant.classification.decision_engine import ClassificationDecisionEngine

    fact = ProductFact(reference="source-1", category=field, field=field, value=value, source_document="technical.pdf")
    facts = ClassificationDecisionEngine().build_fact_set(
        Item(description="Synthetic goods", product_profile=ProductProfile(facts=[fact]))
    )
    assert facts.facts[field] == value.casefold()
    assert facts.fact_sources[field] == "source-1"


@pytest.mark.asyncio
async def test_candidate_limit_does_not_claim_complete_coverage():
    from unittest.mock import AsyncMock
    from customs_assistant.core.models import Item, ClassificationResult
    from customs_assistant.classification.evidence_comparison import compare_candidates

    result = ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401209000",
        description="Other",
        confidence="high",
        reasoning="provisional",
    )
    rows = [(str(3401200000 + i), "Parent: Candidate") for i in range(51)]
    output = await compare_candidates(
        Item(description="synthetic"),
        result,
        retrieve=AsyncMock(return_value=rows),
        generate=AsyncMock(return_value="{}"),
    )
    assert len(output.evidence_comparison.official_candidates) == 50
    assert not output.evidence_comparison.candidate_coverage_complete
    assert "candidate_coverage_incomplete" in output.evidence_comparison.failures


def test_popup_displays_comparison_states_and_source_refs():
    from types import SimpleNamespace
    from fasthtml.core import to_xml
    from app.i18n import set_lang
    from app.pages.batch_flow.draft import render_taric_sheet

    set_lang("en")
    comparison = EvidenceComparison(
        candidates=[
            CandidateAssessment(
                code=str(3401201000 + i),
                decisive_requirement="form",
                status=status,
                explanation="Reason",
                supporting_fact_refs=["f1"],
            )
            for i, status in enumerate(("supported", "contradicted", "unresolved"))
        ],
        facts=[
            ProductFact(
                reference="f1",
                category="physical_form",
                field="physical_form",
                value="granules",
                source_document="spec.pdf",
            )
        ],
    )
    html = to_xml(
        render_taric_sheet(
            "job",
            SimpleNamespace(line_number=1, taric_code="3401201000"),
            workbench=SimpleNamespace(candidate_comparison=SimpleNamespace(evidence_comparison=comparison)),
        )
    )
    assert "Candidate comparison" in html and "Evidence coverage" in html
    assert all(status in html for status in ("Supported", "Contradicted", "Unresolved"))
    assert "spec.pdf" in html


@pytest.mark.asyncio
async def test_technical_recovery_uses_typed_schema_rows():
    from unittest.mock import AsyncMock
    from customs_assistant.batch.document_intelligence.models import (
        DocumentBundle,
        DocumentRecord,
        DocumentLink,
        EvidenceProvenance,
    )
    from customs_assistant.batch.document_intelligence.structured_extraction import (
        DocumentObjectExtractionAgent,
        SchemaExtractionResult,
        SchemaLineItem,
    )

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="spec.pdf",
                document_type="certificate_of_analysis",
                role="supporting_goods_detail",
                usable_for=["classification"],
            )
        ],
        document_links=[
            DocumentLink(
                source_filename="spec.pdf",
                target_filename="invoice.pdf",
                relation="product",
                scope="item",
                usable_for=["classification"],
            )
        ],
    )
    from tests.test_stable_classification_links import linked_bundle

    template = linked_bundle()
    spec = bundle.documents[0].model_copy(update={"document_id": "spec"})
    bundle.documents = [template.documents[0], spec]
    bundle.primary_goods_document = template.primary_goods_document
    bundle.primary_goods_document_id = template.primary_goods_document_id
    bundle.entity_graph = template.entity_graph
    bundle.document_links = []
    agent = DocumentObjectExtractionAgent(enabled=True)
    agent.extract = AsyncMock(
        return_value=SchemaExtractionResult(
            document_type="certificate_of_analysis",
            role="supporting_goods_detail",
            line_items=[
                SchemaLineItem(
                    description="Synthetic polymer",
                    analyte="Density",
                    analysis_result="0.95",
                    analysis_unit="g/cm3",
                    source_excerpt="Density 0.95 g/cm3",
                    source_provenance=[
                        EvidenceProvenance(
                            source_document="spec.pdf",
                            field_path="analysis.density",
                            page_number=1,
                            excerpt="Density 0.95 g/cm3",
                        )
                    ],
                )
            ],
        )
    )
    result = await agent.recover_technical_facts(
        bundle=bundle, filename="spec.pdf", cached_text="Synthetic polymer Density 0.95 g/cm3"
    )
    assert result.technical_recovery_attempts[0].status == "recovered"
    assert result.declaration_facts.technical_analysis_rows[0].analyte == "Density"
    assert not bundle.declaration_facts.technical_analysis_rows


@pytest.mark.parametrize("disposition", ["review_only", "unreadable", "ambiguous", "authority_pending"])
@pytest.mark.asyncio
async def test_ineligible_technical_evidence_never_calls_provider(disposition):
    from unittest.mock import AsyncMock
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentRecord, DocumentLink
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent

    doc = DocumentRecord(
        filename="spec.pdf",
        document_type="technical_sheet",
        usable_for=["review_only"] if disposition == "review_only" else ["classification"],
        triage_needs_human_review=disposition == "authority_pending",
    )
    bundle = DocumentBundle(
        documents=[doc],
        document_links=[
            DocumentLink(
                source_filename="spec.pdf",
                target_filename="invoice.pdf",
                relation="product",
                scope="item",
                applicability="needs_review" if disposition == "ambiguous" else "linked",
                usable_for=["classification"],
            )
        ],
    )
    agent = DocumentObjectExtractionAgent(enabled=True)
    agent.extract = AsyncMock()
    output = await agent.recover_technical_facts(
        bundle=bundle, filename="spec.pdf", cached_text="" if disposition == "unreadable" else "readable"
    )
    assert output is bundle
    agent.extract.assert_not_awaited()


@pytest.mark.asyncio
async def test_deterministic_contradiction_cannot_swap_compared_code(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from customs_assistant.classification.classifier import TARICClassifier
    from customs_assistant.classification.decision_engine import ClassificationDecisionEngine
    from customs_assistant.classification.decision_models import CandidateSelectionDecision, ClassificationCandidate
    from customs_assistant.core.models import ClassificationResult, Item

    classifier = object.__new__(TARICClassifier)
    classifier.decision_engine = ClassificationDecisionEngine()
    classifier._enumerate_deterministic_candidates = AsyncMock(
        return_value=[ClassificationCandidate(taric_code="3917211000", description="Rigid polyethylene tubes")]
    )
    classifier.decision_engine.evaluate = MagicMock(
        return_value=CandidateSelectionDecision(
            selected_code="3901209000",
            decision_source="chapter39_primary_form_guardrail",
            rule_notes=["Primary form evidence contradicts tubes"],
        )
    )
    monkeypatch.setattr(
        "customs_assistant.classification.classifier.get_config",
        lambda: SimpleNamespace(
            classification_deterministic_candidate_pipeline_enabled=True,
            classification_max_candidate_children=50,
            classification_confidence_gate_enabled=True,
        ),
    )
    result = ClassificationResult(
        taric_code="3917211000",
        taric_code_formatted="3917211000",
        description="Tubes",
        confidence="high",
        reasoning="Compared tube explanation",
        evidence_comparison=EvidenceComparison(selected_code="3917211000", status="ready"),
    )
    output = await classifier._apply_deterministic_candidate_pipeline(Item(description="polyethylene granules"), result)
    assert output.taric_code == "3917211000"
    assert output.reasoning == "Compared tube explanation"
    assert output.needs_clarification
    assert output.evidence_comparison.status == "needs_review"
    assert "deterministic_selection_conflict" in output.evidence_comparison.failures


def test_historical_results_have_no_new_validation_claim():
    from customs_assistant.core.models import ClassificationResult

    old = ClassificationResult.model_validate(
        dict(
            taric_code="3401209000",
            taric_code_formatted="3401209000",
            description="Other",
            confidence="medium",
            reasoning="Historical",
        )
    )
    assert old.evidence_comparison is None


def test_dossier_coverage_survives_serialization():
    from customs_assistant.batch.declaration_classification import ClassificationEvidenceDossier
    from customs_assistant.core.classification_evidence import DocumentCoverage

    dossier = ClassificationEvidenceDossier(
        line_id="one",
        product_description="Synthetic",
        product_profile=ProductProfile(
            coverage=[DocumentCoverage(source_document="unreadable.pdf", status="unreadable", reason="unreadable")]
        ),
    )
    restored = ClassificationEvidenceDossier.model_validate_json(dossier.model_dump_json())
    assert restored.product_profile.coverage[0].source_document == "unreadable.pdf"


@pytest.mark.asyncio
async def test_evidence_identity_changes_classification_cache():
    from tests.test_classifier import _build_wired_classifier, _llm_json
    from customs_assistant.costs.per_decision_estimator import decision_cache
    from customs_assistant.core.models import Item

    decision_cache.clear()
    classifier = _build_wired_classifier(_llm_json("3401209000"), "## Chapter 34")
    for form in ("granules", "paste"):
        await classifier.classify(
            Item(
                description="same description",
                product_profile=ProductProfile(
                    facts=[
                        ProductFact(
                            reference="f1",
                            category="physical_form",
                            field="physical_form",
                            value=form,
                            source_document="spec.pdf",
                        )
                    ]
                ),
            )
        )
    assert classifier.llm.generate.await_count == 2


@pytest.mark.asyncio
async def test_missing_official_definitions_never_call_model():
    from unittest.mock import AsyncMock
    from customs_assistant.classification.evidence_comparison import compare_candidates
    from customs_assistant.core.models import Item, ClassificationResult

    result = ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401209000",
        description="Other",
        confidence="high",
        reasoning="Provisional",
    )
    generate = AsyncMock()
    output = await compare_candidates(
        Item(description="soap"), result, retrieve=AsyncMock(return_value=[]), generate=generate
    )
    generate.assert_not_awaited()
    assert output.needs_clarification
    assert "official_definitions_missing" in output.evidence_comparison.failures


@pytest.mark.asyncio
async def test_ambiguous_goods_keep_focused_question():
    import json
    from unittest.mock import AsyncMock
    from customs_assistant.classification.evidence_comparison import compare_candidates
    from customs_assistant.core.models import Item, ClassificationResult

    result = ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401209000",
        description="Other",
        confidence="high",
        reasoning="Provisional",
    )
    response = {
        "selected_code": "3401209000",
        "candidates": [
            {
                "code": code,
                "decisive_requirement": "physical form",
                "status": "unresolved",
                "missing_information": ["Is the product granular or a paste?"],
                "explanation": "No physical form is documented.",
            }
            for code in ("3401201000", "3401209000")
        ],
        "questions": ["Is the product granular or a paste?"],
    }
    output = await compare_candidates(
        Item(description="soap"),
        result,
        retrieve=AsyncMock(return_value=[("3401201000", "Soap: Granules"), ("3401209000", "Soap: Other")]),
        generate=AsyncMock(return_value=json.dumps(response)),
    )
    assert output.needs_clarification
    assert output.clarification_question == "Is the product granular or a paste?"
    assert output.taric_code == "3401209000"
