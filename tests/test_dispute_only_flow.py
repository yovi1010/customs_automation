"""Broker review interrupts only for material cross-document disagreements."""
from bs4 import BeautifulSoup
from fasthtml.core import to_xml

from app.pages.batch_flow.packet_issues import render_packet_repairs
from customs_assistant.batch.document_intelligence.packet_comparison import (
    PacketComparisonField, ComparisonSourceValue, ComparisonValueOption,
)
from tests.test_packet_repair_cards import tax_job
from tests.test_packet_discrepancy_regressions import packet_rows
import pytest
from unittest.mock import AsyncMock, Mock


def test_single_document_ambiguity_does_not_interrupt_draft():
    field = PacketComparisonField(field_key="package.package_count", label_en="Packages", label_bg="Packages",
        status="mismatch", independent_source_count=1,
        sources=[ComparisonSourceValue(source_document="bill.pdf", value_text="16")],
        options=[ComparisonValueOption(option_id="a", value_text="16"),
                 ComparisonValueOption(option_id="b", value_text="404")])
    assert not field.requires_question
    assert field.action == "confirm_source"
    from app.pages.batch_flow.diffs import _questions_panel
    from customs_assistant.batch.document_intelligence.packet_comparison import PacketComparisonMatrix
    assert 'type="radio"' not in to_xml(_questions_panel("job", PacketComparisonMatrix(fields=[field])))


def test_diffs_omits_single_value_confirmations():
    html = to_xml(render_packet_repairs(tax_job()))
    assert "133.00" not in html
    assert 'name="reason"' not in html


def test_package_dispute_is_a_compact_source_choice():
    job = tax_job()
    job.document_bundle.declaration_facts.packages = packet_rows().declaration_facts.packages
    soup = BeautifulSoup(to_xml(render_packet_repairs(job)), "html.parser")
    choices = soup.select('button[name="source_document"]')
    assert len(choices) == 2
    assert not soup.select('input[name^="package.rows"]')
    assert "388" in soup.get_text() and "380" in soup.get_text()


def test_explicit_diffs_navigation_is_not_redirected(tmp_path, monkeypatch):
    import app.main as app_main
    from app.pages.batch_flow import routes
    from starlette.testclient import TestClient
    job = tax_job()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    monkeypatch.setattr(routes, "_flow_ready_for_draft", lambda *_: True)
    with TestClient(app_main.app) as client:
        response = client.get(f"/batch/flow/{job.job_id}/diffs", follow_redirects=False)
    assert response.status_code == 200
    assert 'flow-diffs-body' in response.text


def test_source_choice_keeps_raw_evidence_and_updates_reviewed_breakdown():
    from app.pages.batch_flow.packet_issues import apply_package_source_choice, dispute_issues
    from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
    job = tax_job()
    job.document_bundle.declaration_facts.packages = packet_rows().declaration_facts.packages
    original = job.document_bundle.model_dump_json()
    command_count = len(job.packet_review_command_log.commands)
    issue = dispute_issues(job)[0]
    apply_package_source_choice(job, issue, "packing.pdf", actor_id="broker")
    assert job.document_bundle.model_dump_json() == original
    assert not dispute_issues(job)
    reviewed = project_reviewed_packet(job.document_bundle, job.packet_snapshot_ledger.current_snapshot)
    assert str(reviewed.declaration_facts.packages.rows[0].package_count.value) == "380"
    assert all(c.reason == "package_breakdown_source_choice:packing.pdf" for c in job.packet_review_command_log.commands[command_count:])
    assert job.packet_snapshot_ledger.active_approval is None


@pytest.mark.asyncio
async def test_verification_checks_extracted_values_not_obsolete_deterministic_draft():
    from customs_assistant.batch.document_intelligence.structured_extraction import DocumentObjectExtractionAgent
    from customs_assistant.batch.document_intelligence.models import DocumentBundle, FieldVerificationBatch, DocumentType
    from customs_assistant.batch.document_intelligence.review_schemas import get_review_schema
    base, extracted = DocumentBundle(), DocumentBundle(bundle_id="new-extraction")
    verifier = Mock(verify=AsyncMock(return_value=FieldVerificationBatch()))
    agent = DocumentObjectExtractionAgent(llm_provider=Mock(), verify_material_fields=True, material_field_verifier=verifier)
    agent._material_verification_candidates = Mock(return_value=[])
    await agent._verify_material_fields_if_needed(ocr_text="OCR markdown", candidate_bundle=base,
        output_bundle=extracted, filename="bill.pdf", schema=get_review_schema(DocumentType.BILL_OF_LADING), language="en")
    assert agent._material_verification_candidates.call_args.args[0] is extracted


@pytest.mark.asyncio
async def test_valuation_input_failure_does_not_discard_classification_or_skip_taric():
    from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
    from customs_assistant.batch.models import BatchJob
    from tests.batch_set1_helpers import hostalen_document_bundle, FakeClassifier, hostalen_classification_result
    from tests.test_batch_decision_pipeline import FakeExpansionProvider
    bundle = hostalen_document_bundle()
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(side_effect=ValueError("Synthetic missing valuation input"))
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])
    result = await pipeline.run(job=BatchJob(job_id="partial-draft"), document_bundle=bundle, provisional=True,
        classifier=FakeClassifier(hostalen_classification_result()), document_code_expansion_provider=FakeExpansionProvider())
    assert result.processed_items[0].taric_code == "3901209000"
    assert result.valuation_worksheet is None
    pipeline._enrich_taric_lines.assert_awaited_once()
    assert any(f.domain == "valuation" for f in result.domain_failures)


def test_failed_draft_prefills_existing_packet_weights_and_sources():
    from customs_assistant.batch.models import BatchJob
    from app.routes.batch_flow_resolution import ensure_job_packet_review_state
    from tests.batch_set1_helpers import hostalen_document_bundle
    bundle = hostalen_document_bundle()
    job = BatchJob(job_id="source-prefill", document_bundle=bundle)
    ensure_job_packet_review_state(job)
    items = job.provisional_draft_items()
    assert items[0].net_mass
    assert items[0].gross_mass
    assert items[0].source_provenance
    assert not items[0].taric_code


@pytest.mark.parametrize("text, expected", [("13300.00KGS", "13300.00"), ("13.3MT", "13300"), ("500g", "0.5")])
def test_mass_units_attached_to_ocr_numbers_are_recognized(text, expected):
    from decimal import Decimal
    from customs_assistant.core.measurement_units import to_kg
    assert to_kg(text, text) == Decimal(expected)
