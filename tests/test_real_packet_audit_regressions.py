"""Synthetic regressions for the September packet audit; no customer data/providers."""
# ruff: noqa: RUF001 -- Multilingual synthetic form text is intentional.

import pytest


def test_scan_exposes_every_supported_document_type() -> None:
    from app.pages.batch_flow.scan import FLOW_SCAN_TYPE_VALUES
    from customs_assistant.batch.document_intelligence.models import DocumentType

    assert {kind.value for kind in DocumentType} <= set(FLOW_SCAN_TYPE_VALUES)


def test_scan_unknown_can_be_replaced_by_recognized_type_but_manual_other_is_preserved() -> None:
    from app.pages.batch_flow.routes import _seed_scan_file_types

    files = ((11, "unfamiliar-name.pdf", "completed", False),)
    assert (
        _seed_scan_file_types(
            {"flow_scan_file_types": {"11": "unknown"}}, files, triage_types={11: "safety_data_sheet"}
        )[11]
        == "safety_data_sheet"
    )
    assert (
        _seed_scan_file_types({}, files, triage_types={11: "safety_data_sheet"}, review_state_types={11: "other"})[11]
        == "other"
    )
    assert (
        _seed_scan_file_types({}, files, triage_types={11: "safety_data_sheet"}, review_state_types={11: "unknown"})[11]
        == "unknown"
    )


@pytest.mark.parametrize(
    "text",
    [
        "За попълване на отговорност на изпращача графи 1 до 15. Оградени графи се попълват от превозвача.",
        "To be completed under the responsibility of the sender",
        "A remplir sous la responsabilité de l'expéditeur",
        "PB1234CA/PB5678EH",
    ],
)
def test_form_instructions_and_vehicle_pairs_are_not_party_options(text: str) -> None:
    from tests.test_meaningful_packet_review import _field, _packet

    field = _field(_packet(text))
    assert not field.requires_question
    assert field.rejected_sources


@pytest.mark.parametrize("text", ["新材料株式会社", "123 Materials Ltd", "A&B", "Иван Петров"])
def test_unfamiliar_party_names_are_not_rejected(text: str) -> None:
    from customs_assistant.batch.document_intelligence.field_evidence import party_evidence_rejection

    assert party_evidence_rejection(text) is None


def test_model_comparison_prompt_contains_the_typed_response_contract() -> None:
    from customs_assistant.classification.evidence_comparison import comparison_response_schema

    schema = comparison_response_schema()
    assert schema["$defs"]["CandidateAssessment"]["properties"]["missing_information"]["type"] == "array"
    assert "official_candidates" not in schema["properties"]


def test_comparison_accepts_scalar_prose_without_discarding_uncertainty() -> None:
    from customs_assistant.classification.evidence_comparison import parse_comparison_response

    decision = parse_comparison_response("""{"selected_code":"3401209000","candidates":[{
      "code":"3401209000","decisive_requirement":"physical form","status":"unresolved",
      "missing_information":"Confirm physical form","inferences":"May be paste",
      "explanation":"Physical form has not been established"}],"questions":null}""")
    assert decision.candidates[0].missing_information == ["Confirm physical form"]
    assert decision.candidates[0].inferences == ["May be paste"]
    assert decision.status == "needs_review"


def test_price_basis_survives_schema_and_coverage_conversion() -> None:
    from customs_assistant.batch.document_intelligence.models import GoodsLineCandidate, SchemaLineItem

    for model in (SchemaLineItem, GoodsLineCandidate):
        row = model(description="Synthetic mineral", quantity=20240, unit="kg", unit_price=275, unit_price_unit="ton")
        assert row.model_dump()["unit_price_unit"] == "ton"


def test_schema_invoice_totals_respect_price_basis() -> None:
    from customs_assistant.batch.document_intelligence.models import (
        DocumentType,
        SchemaExtractionResult,
        SchemaLineItem,
    )
    from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent

    row = SchemaLineItem(
        description="Synthetic mineral",
        quantity=20240,
        unit="kg",
        unit_price=275,
        unit_price_unit="ton",
        line_value=5566,
        currency="USD",
    )
    extraction = SchemaExtractionResult(document_type=DocumentType.COMMERCIAL_INVOICE, line_items=[row])
    issues = DocumentObjectExtractionAgent(enabled=True)._line_total_issues(
        extraction, get_review_schema(DocumentType.COMMERCIAL_INVOICE)
    )
    assert not any(i.rule_id == "invoice_arithmetic:line_quantity_unit_price" for i in issues)


@pytest.mark.asyncio
async def test_parent_from_flat_cache_never_reaches_leaf_comparison() -> None:
    import json
    from unittest.mock import AsyncMock

    from customs_assistant.classification.evidence_comparison import compare_candidates
    from customs_assistant.core.models import ClassificationResult, Item

    retrieve = AsyncMock(
        return_value=[
            ("3401200000", "Soap: Soap in other forms"),
            ("3401201000", "Soap: Soap in other forms: Granules"),
            ("3401209000", "Soap: Soap in other forms: Other"),
        ]
    )
    generate = AsyncMock(return_value='{"selected_code":"3401209000","candidates":[]}')
    result = ClassificationResult(
        taric_code="3401209000",
        taric_code_formatted="3401209000",
        description="Other",
        confidence="medium",
        reasoning="Provisional",
    )
    await compare_candidates(Item(description="Soap"), result, retrieve=retrieve, generate=generate)
    candidates = json.loads(generate.call_args.kwargs["prompt"])["official_candidates"]
    assert {c["code"] for c in candidates} == {"3401201000", "3401209000"}


def test_manual_selection_does_not_reuse_model_explanation() -> None:
    from customs_assistant.batch.declaration_classification import (
        DeclarationClassificationWorkbench,
        synchronize_manual_classification,
    )
    from customs_assistant.batch.models import BatchJob, BatchReviewerOverrideRecord, ProcessedLineItem

    job = BatchJob(
        job_id="synthetic",
        items=[
            ProcessedLineItem(
                line_number=1,
                line_id="line-1",
                description="Soap",
                taric_code="3401201000",
                classification_reasoning="Other is selected",
                valuation_override_records=[
                    BatchReviewerOverrideRecord(
                        override_id="manual",
                        field_path="taric_code",
                        new_value="3401201000",
                        old_value="3401209000",
                        reviewer_identity="reviewer",
                        reason="manual",
                        scope="item",
                    )
                ],
            )
        ],
        declaration_classification_workbenches=[
            DeclarationClassificationWorkbench(line_id="line-1", source_line_id="source-1", description="Soap")
        ],
    )
    synchronize_manual_classification(job, item_index=0)
    assert job.declaration_classification_workbenches[0].candidate_comparison.selected_code == "3401201000"
    assert job.declaration_classification_workbenches[0].decision.status != "approved"
    assert "Other is selected" not in job.items[0].classification_reasoning


def test_linked_document_code_is_attributed_even_when_review_only() -> None:
    from customs_assistant.batch.declaration_classification import (
        ClassificationEvidenceDossier,
        add_linked_packet_evidence,
    )
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentLink, DocumentRecord
    from customs_assistant.core.models import EvidenceFact

    dossier = ClassificationEvidenceDossier(line_id="one", product_description="Synthetic soap")
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="notice.pdf",
                document_type="tariff_notice",
                usable_for=["review_only"],
                facts=[EvidenceFact(key="goods.document_hs_code", value="34012010")],
            )
        ],
        document_links=[
            DocumentLink(source_filename="notice.pdf", target_filename="invoice.pdf", relation="product", scope="item")
        ],
    )
    from tests.test_stable_classification_links import linked_bundle

    template = linked_bundle()
    notice = bundle.documents[0].model_copy(update={"document_id": "spec"})
    invoice = template.documents[0].model_copy(update={"filename": "invoice.pdf"})
    bundle.documents = [invoice, notice]
    bundle.primary_goods_document = invoice.filename
    bundle.primary_goods_document_id = invoice.document_id
    bundle.entity_graph = template.entity_graph
    bundle.document_links = []
    add_linked_packet_evidence(dossier, bundle, source_document="invoice.pdf", single_product=True)
    assert dossier.candidate_codes[0].code == "34012010"
    assert dossier.candidate_codes[0].usable_for == ["review_only"]
    assert not dossier.product_profile.facts


def test_ambiguous_packet_does_not_promote_technical_facts() -> None:
    from customs_assistant.batch.declaration_classification import (
        ClassificationEvidenceDossier,
        add_linked_packet_evidence,
    )
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, DocumentLink, DocumentRecord
    from customs_assistant.core.models import EvidenceFact

    dossier = ClassificationEvidenceDossier(line_id="one", product_description="Synthetic")
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="spec.pdf",
                document_type="technical_sheet",
                usable_for=["classification"],
                facts=[EvidenceFact(key="goods.product_form", value="granules")],
            )
        ],
        document_links=[
            DocumentLink(source_filename="spec.pdf", target_filename="invoice.pdf", relation="product", scope="item")
        ],
    )
    add_linked_packet_evidence(dossier, bundle, source_document="invoice.pdf", single_product=False)
    assert not dossier.facts


def test_reviewed_amount_can_resolve_with_printed_tonne_price() -> None:
    from customs_assistant.batch.document_intelligence.fact_resolution import resolve_packet_facts
    from customs_assistant.batch.document_intelligence.models import (
        DeclarationGoodsLine,
        DocumentBundle,
        GoodsLineCandidate,
    )
    from tests.test_meaningful_packet_review import _fact

    bundle = DocumentBundle()
    line = DeclarationGoodsLine(
        line_id="one",
        description=_fact("goods.description", "Synthetic", "invoice.pdf"),
        quantity=_fact("goods.quantity", "20240", "invoice.pdf"),
        unit=_fact("goods.unit", "kg", "invoice.pdf"),
        value=_fact("goods.line_value", "55", "invoice.pdf"),
        currency=_fact("goods.currency", "USD", "invoice.pdf"),
        source_candidate_ids=["candidate"],
        supporting_facts=[_fact("goods.unit_price", "275", "invoice.pdf")],
    )
    bundle.declaration_facts.goods.lines = [line]
    bundle.invoice_line_extraction.candidates = [
        GoodsLineCandidate(
            candidate_id="candidate",
            description="Synthetic",
            quantity=20240,
            unit="kg",
            unit_price=275,
            unit_price_unit="ton",
            value=5566,
            currency="USD",
        )
    ]
    assert resolve_packet_facts(bundle).arithmetic_checks[0].status == "failed"
    line.value.value = "5566"
    assert resolve_packet_facts(bundle).arithmetic_checks[0].status == "passed"
