"""Review corrections and extraction provenance must survive the UI boundary."""

from unittest.mock import patch

from fasthtml.common import to_xml

from app.pages.batch_flow.draft import _row_source_actions, render_origin_sheet
from app.routes.batch_flow_resolution import comparison_matrix_for_job, ensure_job_packet_review_state
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.core.models import EvidenceProvenance
from customs_assistant.batch.declaration_lines import _document_references_for_line
from customs_assistant.batch.document_intelligence.models import (
    DeclarationGoodsLine, DeclarationFact, DeclarationFactCategory, DeclarationSourceAnchor,
)
from customs_assistant.batch.document_intelligence.packet_consistency import PacketConsistencyReviewer
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginPreferenceResult, DeclarationOriginPreferenceStatus, attach_batch_origin_recommendation,
)
from customs_assistant.origin.batch_recommendation import BatchOriginRecommendation
from customs_assistant.batch.decision_pipeline import _apply_declaration_origin_to_item
from customs_assistant.core.config import ModelConfig, LLMProvider
from customs_assistant.classification.classifier import TARICClassifier
from tests.test_packet_comparison_matrix import _fact, _happy_bundle


def test_route_corrections_survive_snapshot_projection() -> None:
    import inspect
    from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet_with_outcomes

    job = BatchJob(job_id="route-review", document_bundle=_happy_bundle())
    ensure_job_packet_review_state(job)
    snapshot = job.packet_snapshot_ledger.current_snapshot
    values = {key: getattr(snapshot, key) for key in inspect.signature(type(snapshot).build).parameters}
    values.update(snapshot_id="route-corrected", revision=snapshot.revision + 1,
                  reviewed_values={"transport.route_from": "Port A", "transport.route_to": "Port B"})
    projection = project_reviewed_packet_with_outcomes(job.document_bundle, type(snapshot).build(**values))
    assert not projection.rejected_corrections
    assert projection.effective_bundle.declaration_facts.transport.route_from.value == "Port A"
    assert projection.effective_bundle.declaration_facts.transport.route_to.value == "Port B"


def test_review_correction_recomputes_consistency() -> None:
    bundle = _happy_bundle()
    bundle.declaration_facts.packages.net_weight = _fact("package.net_weight", DeclarationFactCategory.PACKAGE, "1000 KG", "packing.pdf")
    bundle.declaration_facts.packages.gross_weight = _fact("package.gross_weight", DeclarationFactCategory.PACKAGE, "1100 KG", "packing.pdf")
    job = BatchJob(job_id="review-correction", document_bundle=bundle,
                   packet_consistency_report=PacketConsistencyReviewer().review(bundle))
    ensure_job_packet_review_state(job)
    import inspect
    snapshot = job.packet_snapshot_ledger.current_snapshot
    values = {key: getattr(snapshot, key) for key in inspect.signature(type(snapshot).build).parameters}
    values.update(snapshot_id="corrected", revision=snapshot.revision + 1, reviewed_values={"package.net_weight": "1200 KG"})
    job.packet_snapshot_ledger = job.packet_snapshot_ledger.add_snapshot(type(snapshot).build(**values))
    matrix = comparison_matrix_for_job(job)
    field = next(field for field in matrix.fields if field.field_key == "package.net_weight")
    assert field.status.value == "mismatch"
    from app.routes.batch_review_surface import _rerun_review_validation
    from types import SimpleNamespace
    _rerun_review_validation(job, SimpleNamespace())
    assert any("package.net_weight" in issue.field_keys for issue in job.packet_consistency_report.issues)


def test_failed_semantic_check_is_visible_and_duplicate_severity_cannot_be_hidden() -> None:
    from app.pages.batch_flow.diffs import render_flow_diffs_body
    from customs_assistant.batch.document_intelligence.packet_consistency import (
        PacketCheckOutcome, PacketConsistencyReport, PacketConsistencyIssue,
        merge_packet_consistency_reports,
    )
    job = BatchJob(job_id="semantic", document_bundle=_happy_bundle(), packet_consistency_report=PacketConsistencyReport(
        check_outcomes={"semantic": PacketCheckOutcome(reason="failed")}))
    matrix = comparison_matrix_for_job(job)
    assert matrix.check_outcomes["semantic"].reason == "failed"
    assert "alert-warning" in to_xml(render_flow_diffs_body(job.job_id, matrix))
    low = PacketConsistencyIssue(issue_id="same", severity="info", issue_type="field_mismatch",
                                materiality="informational", explanation="Wording", suggested_action="Review")
    high = low.model_copy(update={"severity": type(low.severity)("blocking"), "materiality": type(low.materiality)("material")})
    merged = merge_packet_consistency_reports(PacketConsistencyReport(issues=[low]), PacketConsistencyReport(issues=[high]))
    assert merged.issues[0].severity == "blocking"
    assert merged.issues[0].materiality == "material"


def test_source_metadata_survives_declaration_line_normalization() -> None:
    anchor = DeclarationSourceAnchor(source_document="invoice.pdf", source_document_id="doc-1",
        field_path="goods.description", excerpt="Synthetic widgets", page_number=1,
        table_id="table-1", row_number=2, line_number=1, source_region="region-1")
    line = DeclarationGoodsLine(line_id="line-1", description=DeclarationFact(
        key="goods.description", category=DeclarationFactCategory.GOODS, value="Synthetic widgets", anchors=[anchor]))
    result = _document_references_for_line(line)[0].to_provenance()
    assert (result.table_id, result.row_number, result.source_region) == ("table-1", 2, "region-1")


def test_two_source_regions_for_same_field_are_not_deduplicated() -> None:
    anchors = [DeclarationSourceAnchor(source_document="invoice.pdf", field_path="goods.description",
        page_number=page, source_region=f"region-{page}", cell_ids=[f"cell-{page}"])
        for page in (1, 2)]
    line = DeclarationGoodsLine(line_id="line-1", description=DeclarationFact(
        key="goods.description", category=DeclarationFactCategory.GOODS, value="Synthetic goods", anchors=anchors))
    references = _document_references_for_line(line)
    assert len(references) == 2
    assert references[1].to_provenance().cell_ids == ["cell-2"]


def test_failed_model_extraction_is_visible_on_scan_after_restart() -> None:
    from app.pages.batch_flow.scan import build_scan_view
    from customs_assistant.batch.document_intelligence.models import ExtractionRunTrace
    bundle = _happy_bundle()
    record = bundle.documents[0]
    bundle.extraction_run_traces.append(ExtractionRunTrace(run_id="failed", document_id=record.document_id,
        schema_document_type=record.document_type, schema_role=record.role,
        prompt_version="test", extractor_version="test", terminal_status="failed"))
    job = BatchJob(job_id="failed-scan", status="blocked_before_decision", document_bundle=bundle)
    view = build_scan_view(ocr_files=[(1, record.filename, "pending", True)], job=job,
                           matrix=comparison_matrix_for_job(job))
    assert view.error_message
    assert view.documents[0].status == "done"


def test_real_goods_field_aliases_have_draft_sources() -> None:
    job = BatchJob(job_id="citation")
    for source_key, display_key in [("goods.value", "customs_value"), ("goods.package_count", "package_count")]:
        item = ProcessedLineItem(line_number=1, description="Synthetic goods", source_provenance=[
            EvidenceProvenance(source_document="invoice.pdf", field_path=source_key, page_number=1)])
        assert _row_source_actions(job, item, display_key)


def test_origin_advice_and_disagreement_reach_draft_without_changing_eligibility() -> None:
    origin = DeclarationOriginPreferenceResult(line_id="line-1", taric_code="7318159500",
        status=DeclarationOriginPreferenceStatus.DOES_NOT_QUALIFY,
        non_preferential_origin_country="CN", summary="Deterministic finding")
    advice = BatchOriginRecommendation(snapshot_sha256="a" * 64, line_id="line-1",
        status="recommended", supported_non_preferential_origin="TR",
        reason="Evidence needs a country review", observation_citations=("obs-origin-1",))
    origin = attach_batch_origin_recommendation(origin, advice)
    item = ProcessedLineItem(line_number=1, description="Synthetic goods")
    _apply_declaration_origin_to_item(item, origin)
    html = to_xml(render_origin_sheet("origin", item, job=BatchJob(job_id="origin")))
    assert "Evidence needs a country review" in html
    assert "obs-origin-1" in html
    assert item.origin_review_required
    assert not item.preference_eligible


def test_shared_classifier_honors_configuration() -> None:
    class Captured(Exception):
        pass

    def capture(*args, **kwargs):
        assert kwargs["config"].model == "configured-model"
        raise Captured

    with patch("customs_assistant.classification.classifier.get_classification_config",
               return_value=ModelConfig(provider=LLMProvider.GOOGLE, model="configured-model")), \
         patch("customs_assistant.classification.classifier.get_llm_provider", side_effect=capture):
        try:
            TARICClassifier()
        except Captured:
            pass



def test_transport_caption_and_container_detail_are_not_shipment_conflicts():
    from customs_assistant.batch.document_intelligence.packet_consistency import (
        _collect_observations, _is_container_detail_weight_observation, _FactObservation)
    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.append(_fact("transport.vessel_or_vehicle",
        DeclarationFactCategory.TRANSPORT, "VOYAGE NO. FLAG", "bill.pdf"))
    assert not any(o.value == "VOYAGE NO. FLAG" for o in _collect_observations(bundle))
    observation = _FactObservation(field_key="package.gross_weight", value="25000",
        source_document="bill.pdf", excerpt="FCL / FCL/20GP/25000.000KGS/25.500M3")
    assert _is_container_detail_weight_observation(observation, field_key="package.gross_weight", detail_keys=set())
