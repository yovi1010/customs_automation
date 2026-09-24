"""Backend policy regressions: evidence resolution drives review and approval."""

from customs_assistant.batch.document_intelligence.fact_resolution import resolve_packet_facts
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.core.models import EvidenceConflict
from tests.test_meaningful_packet_review import _packet


def test_rejected_boilerplate_is_not_a_second_approval_conflict() -> None:
    bundle = _packet("Kabul eder")
    bundle.conflicts.append(EvidenceConflict(field_key="party.seller", values=["Example Ltd", "Kabul eder"]))
    resolution = resolve_packet_facts(bundle)
    fact = resolution.fact("party.seller")
    assert fact.state == "resolved_with_warning"
    assert fact.canonical_value == "Example Ltd"
    assert not resolution.matrix.question_fields
    report = DocumentValidationEngine().validate(bundle)
    issue = next(i for i in report.issues if i.issue_id == "bundle_conflict:1")
    assert issue.severity == "info"
    assert issue.blocks_stage == "none"
    assert report.fact_resolution.fact("party.seller") == fact


def test_credible_difference_has_one_shared_decision_with_legacy_ids_preserved() -> None:
    bundle = _packet("Different Ltd")
    bundle.conflicts.append(EvidenceConflict(field_key="party.seller", values=["Example Ltd", "Different Ltd"]))
    report = DocumentValidationEngine().validate(bundle)
    assert report.fact_resolution.fact("party.seller").state == "needs_review"
    question = next(i for i in report.issues if i.issue_id == "fact_resolution:party.seller")
    assert question.blocks_stage == "evidence_approval"
    assert "bundle_conflict:1" in question.related_issue_ids
    assert sum(i.blocks_stage == "evidence_approval" and i.field_key == "party.seller" for i in report.issues) == 1


def test_unrepresented_conflict_and_arithmetic_cannot_be_discarded() -> None:
    bundle = _packet("Example Ltd")
    bundle.conflicts.append(EvidenceConflict(field_key="party.seller", values=["Unseen A Ltd", "Unseen B Ltd"]))
    report = DocumentValidationEngine().validate(bundle)
    assert next(i for i in report.issues if i.issue_id == "bundle_conflict:1").severity != "info"
    assert next(i for i in report.issues if i.issue_id == "bundle_conflict:1").blocks_stage == "filing_export"


def test_empty_optional_field_is_uncertain_not_a_fake_difference() -> None:
    resolution = resolve_packet_facts(_packet("Example Ltd"))
    assert resolution.fact("transport.vessel_or_vehicle").state == "missing_uncertain"
    assert not resolution.matrix.question_fields


def test_resolution_is_deterministic_and_does_not_mutate_evidence() -> None:
    from customs_assistant.batch.document_intelligence.fact_resolution import PacketFactResolution
    bundle = _packet("Kabul eder")
    before = bundle.model_dump_json()
    first = resolve_packet_facts(bundle)
    assert first == resolve_packet_facts(bundle)
    assert PacketFactResolution.model_validate_json(first.model_dump_json()) == first
    assert bundle.model_dump_json() == before


def test_single_source_arithmetic_requires_correction_without_a_diffs_choice() -> None:
    from customs_assistant.batch.document_intelligence import DocumentReconciler, DocumentType

    bundle = DocumentReconciler().reconcile_text(
        "Commercial invoice\nSynthetic granules\n"
        "Truck Loading (CIP Sampletown) 22.000 KG $0.90000 $19.600,00\nTotal CIP $19.600,00",
        filename="synthetic.pdf",
        source_type="synthetic",
        document_type_override=DocumentType.COMMERCIAL_INVOICE,
    )
    resolution = resolve_packet_facts(bundle)
    row = bundle.declaration_facts.goods.lines[0]
    key = f"goods-line:{row.line_id}:line_value"
    assert resolution.fact(key).state == "missing_uncertain"
    assert resolution.arithmetic_checks[0].status == "failed"
    assert str(resolution.arithmetic_checks[0].expected).startswith("19800")
    field = next(f for f in resolution.matrix.fields if f.field_key == key)
    assert field.review_reason == "invoice_arithmetic"
    assert field.action == "confirm_source"
    assert field not in resolution.matrix.question_fields
    report = DocumentValidationEngine().validate(bundle)
    issue = next(i for i in report.issues if i.issue_id == f"fact_resolution:{key}")
    assert issue.blocks_stage == "filing_export"
    assert issue.severity == "review_required"
    assert "19600" in str(row.value.value)
    assert resolve_packet_facts(bundle, selected_values={key: "19600 USD"}).fact(key).state == "missing_uncertain"
    bundle.declaration_facts.goods.lines[0].value.value = "19800 USD"
    assert resolve_packet_facts(bundle, selected_values={key: "19800 USD"}).fact(key).state == "resolved"


def test_approval_rechecks_current_evidence_and_does_not_trust_a_stale_report() -> None:
    bundle = _packet("Example Ltd")
    engine = DocumentValidationEngine()
    stale = engine.validate(bundle)
    bundle.declaration_facts.alternatives[0].value = "Different Ltd"
    current = engine.validate_for_approval(bundle, existing_report=stale)
    assert current.fact_resolution.fact("party.seller").state == "needs_review"
    assert any(i.issue_id == "fact_resolution:party.seller" for i in current.issues)
    bundle.declaration_facts.alternatives[0].value = "Example Ltd"
    corrected = engine.validate_for_approval(bundle, existing_report=current)
    assert not any(i.issue_id == "fact_resolution:party.seller" for i in corrected.issues)


def test_external_blockers_survive_revalidation() -> None:
    from customs_assistant.batch.document_intelligence.validation import (
        DocumentValidationIssue,
        DocumentValidationReport,
    )

    external = DocumentValidationIssue(issue_id="invoice_external_policy", severity="blocking", message="External rule")
    report = DocumentValidationEngine().validate_for_approval(
        _packet("Example Ltd"),
        existing_report=DocumentValidationReport(issues=[external]),
    )
    assert external in report.issues
    assert not report.can_process


def test_queue_and_readiness_consume_the_same_field_decision() -> None:
    from customs_assistant.batch.document_intelligence.packet_readiness import build_packet_readiness_state
    from customs_assistant.batch.document_intelligence.review_queue import build_review_queue

    report = DocumentValidationEngine().validate(_packet("Different Ltd"))
    queue = build_review_queue(report)
    item = next(i for i in queue.items if i.issue_id == "fact_resolution:party.seller")
    assert item.blocks_stage == "evidence_approval"
    assert item.issue_id in build_packet_readiness_state(queue).open_review_issue_ids


def test_explicit_pick_of_existing_value_resolves_both_comparison_and_approval() -> None:
    from app.routes.batch_flow_resolution import (
        apply_diff_value_pick,
        comparison_matrix_for_job,
        ensure_job_packet_review_state,
    )
    from customs_assistant.batch.document_intelligence.approval_gate import build_material_approval_gate
    from customs_assistant.batch.models import BatchJob

    bundle = _packet("Different Ltd")
    seller = bundle.declaration_facts.parties.seller
    job = BatchJob(job_id="canonical-approval", owner_id="synthetic-owner", document_bundle=bundle)
    ensure_job_packet_review_state(job)
    assert any(f.field_key == "party.seller" for f in comparison_matrix_for_job(job).question_fields)
    assert not build_material_approval_gate(job).can_approve
    apply_diff_value_pick(job, actor_id="reviewer", field_key="party.seller", value=str(seller.value))
    assert not any(f.field_key == "party.seller" for f in comparison_matrix_for_job(job).question_fields)
    assert not any(b.issue_id == "fact_resolution:party.seller" for b in build_material_approval_gate(job).blockers)
    assert job.packet_snapshot_ledger.active_approval is None


def test_resolution_keeps_unchecked_arithmetic_explicit() -> None:
    from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet

    resolution = resolve_packet_facts(build_happy_path_golden_packet().document_bundle)
    assert resolution.arithmetic_checks
    assert all(check.status == "not_checked" for check in resolution.arithmetic_checks)


def test_resolved_queue_flag_cannot_waive_current_fact_conflict() -> None:
    from app.routes.batch_flow_resolution import ensure_job_packet_review_state
    from customs_assistant.batch.document_intelligence.approval_gate import build_material_approval_gate
    from customs_assistant.batch.document_intelligence.review_queue import build_review_queue
    from customs_assistant.batch.models import BatchJob

    job = BatchJob(job_id="canonical-no-waiver", owner_id="owner", document_bundle=_packet("Different Ltd"))
    ensure_job_packet_review_state(job)
    job.packet_review_queue = build_review_queue(DocumentValidationEngine().validate(job.document_bundle))
    for item in job.packet_review_queue.items:
        item.status = "accepted"
    gate = build_material_approval_gate(job)
    assert any(b.issue_id == "fact_resolution:party.seller" for b in gate.blockers)
    assert not gate.can_approve


def test_goods_subtotal_and_tax_inclusive_total_are_different_field_roles() -> None:
    from tests.test_meaningful_packet_review import _fact

    bundle = _packet("Example Ltd")
    invoice = bundle.declaration_facts.invoice
    invoice.goods_value = _fact("invoice.goods_value", "100", "invoice.pdf")
    invoice.total_amount = _fact("invoice.total_amount", "120", "invoice.pdf")
    invoice.tax_amount = _fact("invoice.tax_amount", "20", "invoice.pdf")
    resolution = resolve_packet_facts(bundle)
    assert not any(f.field_key == "invoice.total_amount" for f in resolution.matrix.question_fields)
    assert resolution.fact("invoice.total_amount").canonical_value == "120"
