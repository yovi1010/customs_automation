"""Golden packet regression tests for the batch workflow."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from customs_assistant.batch.document_intelligence.snapshots import ReviewedPacketSnapshot
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationIssue,
    DocumentValidationReport,
    DocumentValidationSeverity,
)
from customs_assistant.batch.domain_failures import DecisionDomain, DomainFailureOutcome
from customs_assistant.batch.line_set_integrity import (
    LineSetIntegrityIssue,
    LineSetIntegrityReport,
    LineSetIntegrityStatus,
)
from customs_assistant.batch.models import JobStatus
from customs_assistant.batch.workflow_navigation import BatchWorkflowStage
from customs_assistant.misv.bg415a.snapshot_export import (
    Bg415ASnapshotExportStore,
    export_approved_bg415a_snapshot,
)
from tests.misv.test_bg415a_snapshot_gate import (
    NOW,
    _approval_inputs,
    _current_ledger,
    _draft,
)
from tests.regression.packet_runner import (
    _decision_rows,
    _workflow_snapshot,
    assert_packet_snapshot_matches,
    build_packet_comparison_report,
    load_expected_snapshot,
    run_packet_regression,
    run_packet_regression_report,
)
from tests.test_batch_action_readiness import _filing
from tests.test_customs_decision_table_projection import _resolved_job

PACKET_FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "packets"


async def _assert_packet_expected(packet_id: str) -> None:
    packet_dir = PACKET_FIXTURE_ROOT / packet_id
    result = await run_packet_regression(packet_dir)
    assert_packet_snapshot_matches(result.snapshot, load_expected_snapshot(packet_dir))


def test_packet_comparison_report_is_stable_for_mismatches() -> None:
    """Comparison reports should expose deterministic changed paths and diffs."""

    expected = {
        "packet_id": "SET_X",
        "normalized_declaration_lines": [
            {"line_id": "decl-line-001", "currency": "EUR"}
        ],
        "removed_section": {"status": "present"},
    }
    actual = {
        "packet_id": "SET_X",
        "normalized_declaration_lines": [
            {"line_id": "decl-line-001", "currency": "USD"}
        ],
        "added_section": {"status": "present"},
    }

    report = build_packet_comparison_report(actual, expected)

    assert report.packet_id == "SET_X"
    assert report.matches is False
    assert report.mismatch_count == 3
    assert report.added_paths == ["added_section"]
    assert report.removed_paths == ["removed_section"]
    assert report.changed_paths == ["normalized_declaration_lines[0].currency"]
    assert "--- expected_snapshot.json" in report.diff
    assert "+++ actual_snapshot" in report.diff
    assert '-      "currency": "EUR"' in report.diff
    assert '+      "currency": "USD"' in report.diff


def test_packet_comparison_report_matches_identical_snapshots() -> None:
    """Identical snapshots should produce an empty comparison report."""

    snapshot = {
        "packet_id": "SET_X",
        "normalized_declaration_lines": [{"line_id": "decl-line-001"}],
    }

    report = build_packet_comparison_report(snapshot, snapshot)

    assert report.packet_id == "SET_X"
    assert report.matches is True
    assert report.mismatch_count == 0
    assert report.added_paths == []
    assert report.removed_paths == []
    assert report.changed_paths == []
    assert report.diff == ""


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set5_pvc_expected_outcome() -> None:
    """SET_5 PVC packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_5")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_soap_noodles_expected_outcome() -> None:
    """SET_6 soap noodles packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_6")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_runner_produces_matching_comparison_report() -> None:
    """The fixture runner should load SET_6 and report a stable match."""

    report = await run_packet_regression_report(PACKET_FIXTURE_ROOT / "SET_6")

    assert report.packet_id == "SET_6"
    assert report.matches is True
    assert report.mismatch_count == 0
    assert report.added_paths == []
    assert report.removed_paths == []
    assert report.changed_paths == []
    assert report.diff == ""


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set6_acceptance_guardrails_are_explicit() -> None:
    """SET_6 should keep invoice, goods, currency, support docs, and TARIC safe."""

    result = await run_packet_regression(PACKET_FIXTURE_ROOT / "SET_6")
    snapshot = result.snapshot

    primary_scopes = snapshot["primary_invoice_segments"]
    assert len(primary_scopes) == 1
    assert primary_scopes[0]["selected_primary_document"] == "SET_6_synthetic_packet.pdf#pages=1"

    documents_by_type = {
        document["document_type"]: document
        for document in snapshot["document_types_roles"]
    }
    assert documents_by_type["commercial_invoice"]["role"] == "primary_goods_invoice"
    assert documents_by_type["commercial_invoice"]["is_primary"] is True
    assert documents_by_type["credit_note"]["role"] == "supporting_valuation"
    assert documents_by_type["credit_note"]["is_primary"] is False
    assert documents_by_type["atr_movement_certificate"]["role"] == "supporting_origin"
    assert documents_by_type["atr_movement_certificate"]["is_primary"] is False

    candidates = snapshot["goods_line_candidates"]
    assert len(candidates) == 1
    assert candidates[0]["description"] == "Soap Noodles 80/20"
    assert candidates[0]["currency"] == "USD"
    assert candidates[0]["source_document_type"] == "commercial_invoice"

    lines = snapshot["normalized_declaration_lines"]
    assert len(lines) == 1
    assert lines[0]["description"] == "Soap Noodles 80/20"
    assert lines[0]["currency"] == "USD"
    assert lines[0]["hs_code"] == "3401201000"

    workbenches = snapshot["classification_workbench_candidates"]
    assert len(workbenches) == 1
    assert workbenches[0]["selected_candidate"] == "3401201000"
    assert workbenches[0]["decision_status"] == "pending"
    assert workbenches[0]["can_advance_to_taric_enrichment"] is False

    taric_state = snapshot["taric_enrichment_state"]
    assert len(taric_state) == 1
    assert taric_state[0]["status"] == "not_checked"
    assert taric_state[0].get("effective_duty_rate") is None
    assert snapshot["canonical_readiness"]["status"] == "blocked"
    assert "completeness.decl-line-001.classification.approval" in snapshot[
        "canonical_readiness"
    ]["issue_ids"]

    workflow = snapshot["workflow"]
    assert workflow["allowed_actions"] == []
    for action in ("confirm_classification", "confirm_origin", "confirm_valuation"):
        assert {"approved_handoff.not_available", "approved_handoff.snapshot_not_approved"} <= set(
            workflow["blocked_actions"][action]
        )


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set7_eps_expected_outcome() -> None:
    """SET_7 EPS packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_7")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set7_adversarial_coas_stay_technical_and_create_no_goods() -> None:
    """Five invoice grades remain rows while five COAs remain technical evidence."""

    snapshot = (await run_packet_regression(PACKET_FIXTURE_ROOT / "SET_7")).snapshot
    documents = snapshot["document_types_roles"]
    coa_documents = [
        document
        for document in documents
        if document["document_type"] == "certificate_of_analysis"
    ]

    assert len(coa_documents) == 5
    assert all(document["role"] == "supporting_goods_detail" for document in coa_documents)
    assert len(snapshot["goods_line_candidates"]) == 5
    assert all(
        candidate["source_document_type"] == "commercial_invoice"
        for candidate in snapshot["goods_line_candidates"]
    )


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set8_phosphoric_acid_expected_outcome() -> None:
    """SET_8 phosphoric acid packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_8")


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set8_two_row_money_and_fail_closed_readiness_guardrails() -> None:
    """SET_8 preserves both source rows and cannot report canonical ready."""

    snapshot = (await run_packet_regression(PACKET_FIXTURE_ROOT / "SET_8")).snapshot
    candidates = snapshot["goods_line_candidates"]
    lines = snapshot["normalized_declaration_lines"]

    assert len(candidates) == len(lines) == 2
    assert [row["line_id"] for row in candidates] == ["goods-001", "goods-002"]
    assert [row["source_line_id"] for row in lines] == [
        "goods-001",
        "goods-002",
    ]
    assert len({row["source_line_id"] for row in lines}) == 2
    assert [(row["quantity"], row["unit"], row["value"]) for row in candidates] == [
        ("13.3", "MT", "10773.0 USD"),
        ("39.6", "MT", "31086.0 USD"),
    ]
    assert sum(Decimal(str(row["quantity"])) for row in candidates) == Decimal("52.9")
    assert sum(Decimal(str(row["value"]).split()[0]) for row in candidates) == Decimal("41859")
    assert {line["hs_code"] for line in lines} == {"2809200010"}
    worksheet = snapshot["valuation_worksheet"]
    assert worksheet["total_customs_value_eur"] == "35801.33"
    assert worksheet["total_customs_value_declaration_currency"] == "70021.32"
    assert {
        line["exchange_rate_used"]
        for line in worksheet["lines"]
    } == {"0.85528394594622231993578173972175495825301790032876"}
    assert snapshot["canonical_readiness"]["status"] != "ready"
    assert all(
        item["status"] != "checked"
        or item["effective_duty_rate"] is not None
        for item in snapshot["taric_enrichment_state"]
    )


@pytest.mark.packet_regression
@pytest.mark.asyncio
async def test_set9_perlite_expected_outcome() -> None:
    """SET_9 perlite packet should match the golden declaration snapshot."""

    await _assert_packet_expected("SET_9")


@pytest.mark.packet_regression
@pytest.mark.asyncio
@pytest.mark.parametrize("packet_id", ("SET_5", "SET_6", "SET_7", "SET_8", "SET_9"))
async def test_set_workflow_snapshots_are_compact_and_keep_all_decision_cells(
    packet_id: str,
) -> None:
    """Golden packets retain metadata-only workflow state and four decision cells."""

    snapshot = (await run_packet_regression(PACKET_FIXTURE_ROOT / packet_id)).snapshot
    workflow = snapshot["workflow"]
    rows = snapshot["decision_rows"]

    # These offline packets have neither reviewed handoffs nor duty enrichment.
    # Keep those safety contracts independent of the replaceable JSON snapshots.
    assert snapshot["canonical_readiness"]["status"] == "blocked"
    assert workflow["bg415a_status"] == "blocked"
    assert workflow["allowed_actions"] == []
    for action in ("confirm_classification", "confirm_origin", "confirm_valuation"):
        assert {
            "approved_handoff.not_available",
            "approved_handoff.snapshot_not_approved",
        } <= set(workflow["blocked_actions"][action])
    for row in rows:
        assert row["duty_state"] == "not_checked"
        assert row["duty_rate_percent"] is None
        assert row["duty_amount"] is None

    assert set(workflow) == {
        "visible_stage",
        "allowed_actions",
        "blocked_actions",
        "manual_review_document_count",
        "domain_statuses",
        "bg415a_status",
    }
    assert workflow["visible_stage"] in {stage.value for stage in BatchWorkflowStage}
    assert workflow["manual_review_document_count"] >= 0
    assert set(workflow["domain_statuses"]) == {
        "classification",
        "origin",
        "valuation",
        "regulatory",
    }
    assert workflow["bg415a_status"] in {"ready", "blocked", "not_checked"}
    assert len(rows) == len(snapshot["normalized_declaration_lines"])
    assert [row["line_id"] for row in rows] == [
        line["line_id"] for line in snapshot["normalized_declaration_lines"]
    ]
    for row in rows:
        assert set(row) == {
            "line_id",
            "taric_code",
            "classification_state",
            "origin_country_code",
            "origin_state",
            "duty_rate_percent",
            "duty_amount",
            "duty_currency",
            "duty_state",
            "customs_value",
            "customs_value_currency",
            "customs_value_state",
            "declaration_status",
        }
        if row["duty_rate_percent"] in {"0", "0.0", "0.00"}:
            assert row["duty_state"] not in {"not_checked", "requires_input", "blocked"}
        if row["duty_amount"] in {"0", "0.0", "0.00"}:
            assert row["duty_state"] not in {"not_checked", "requires_input", "blocked"}
        assert not {
            "description",
            "evidence",
            "ocr",
            "prompt",
            "name",
            "address",
            "invoice_amount",
            "invoice_value",
        } & set(row)


@pytest.mark.packet_regression
def test_workflow_scenarios_keep_independent_gates_and_stale_export_protection(
    tmp_path: Path,
) -> None:
    """Seven synthetic workflow states remain offline release-gate coverage."""

    clean = _resolved_job()
    clean_workflow = _workflow_snapshot(clean)
    assert clean_workflow["visible_stage"] == "customs_decisions"
    assert "confirm_classification" in clean_workflow["allowed_actions"]

    supporting_ocr_failure = _resolved_job()
    supporting_ocr_failure.packet_review_queue = SimpleNamespace(
        items=[
            SimpleNamespace(
                status="open",
                severity="review_required",
                affected_documents=["supporting-atr"],
            )
        ]
    )
    supporting_ocr_failure.document_validation_report = DocumentValidationReport(
        issues=[
            DocumentValidationIssue(
                issue_id="ocr_quality:synthetic-atr:1",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="ocr.quality",
                document="synthetic-atr",
                message="Supporting A.TR OCR is unusable.",
            )
        ],
        blocking_issue_count=1,
        can_process=False,
    )
    supporting_ocr_failure.declaration_origin_preferences = []
    supporting_ocr_failure.items[0] = supporting_ocr_failure.items[0].model_copy(
        update={
            "origin_country": None,
            "origin_decision_id": None,
            "filing_readiness": _filing(origin_finality="requires_input"),
        }
    )
    supporting_workflow = _workflow_snapshot(supporting_ocr_failure)
    assert "confirm_classification" in supporting_workflow["allowed_actions"]
    assert supporting_workflow["domain_statuses"]["origin"] == "not_checked"
    assert "confirm_origin" in supporting_workflow["blocked_actions"]
    assert "approve_for_declaration" in supporting_workflow["blocked_actions"]
    assert supporting_workflow["manual_review_document_count"] == 1
    assert supporting_workflow["bg415a_status"] == "blocked"

    origin_conflict = _resolved_job()
    origin_conflict.items[0] = origin_conflict.items[0].model_copy(
        update={
            "origin_country": None,
            "origin_decision_id": None,
            "filing_readiness": _filing(origin_finality="requires_input"),
        }
    )
    origin_workflow = _workflow_snapshot(origin_conflict)
    assert "confirm_classification" in origin_workflow["allowed_actions"]
    assert "confirm_origin" in origin_workflow["blocked_actions"]
    assert "approve_for_declaration" in origin_workflow["blocked_actions"]

    valuation_conflict = _resolved_job()
    valuation_conflict.items[0].filing_readiness = _filing(valuation_finality="requires_input")
    valuation_workflow = _workflow_snapshot(valuation_conflict)
    assert "confirm_classification" in valuation_workflow["allowed_actions"]
    assert "confirm_origin" in valuation_workflow["allowed_actions"]
    assert "confirm_valuation" in valuation_workflow["blocked_actions"]
    assert "approve_for_declaration" in valuation_workflow["blocked_actions"]

    isolated_line = _resolved_job()
    blocked_item = isolated_line.items[0].model_copy(
        update={
            "line_id": "line-isolated",
            "taric_code": None,
            "classification_failure_code": "classification.timeout",
        }
    )
    isolated_line.items.append(blocked_item)
    blocked_line = isolated_line.normalized_declaration_lines[0].model_copy(
        update={"line_id": "line-isolated", "source_line_id": "source-line-isolated"}
    )
    isolated_line.normalized_declaration_lines.append(blocked_line)
    isolated_line.domain_failures = [
        DomainFailureOutcome(
            domain=DecisionDomain.CLASSIFICATION,
            code="classification.timeout",
            retryable=True,
            safe_message="Synthetic isolated classification failure.",
            stage="regression.synthetic",
            source_snapshot_id=isolated_line.packet_snapshot_ledger.current_snapshot.snapshot_id,
            source_snapshot_sha256=isolated_line.packet_snapshot_ledger.current_snapshot.content_sha256,
            affected_line_ids=["line-isolated"],
        )
    ]
    isolated_rows = _decision_rows(isolated_line)
    assert isolated_line.line_set_integrity.status.value == "ready"
    assert [row["line_id"] for row in isolated_rows] == [
        isolated_line.normalized_declaration_lines[0].line_id,
        "line-isolated",
    ]
    assert isolated_rows[0]["taric_code"] == "3901209000"
    assert isolated_rows[1]["classification_state"] == "blocked"

    global_integrity_failure = _resolved_job()
    global_integrity_failure.status = JobStatus.BLOCKED_BEFORE_DECISION
    global_integrity_failure.line_set_integrity = LineSetIntegrityReport(
        status=LineSetIntegrityStatus.BLOCKED,
        issues=(
            LineSetIntegrityIssue(
                issue_id="line_set.ownership_ambiguous",
                code="line_set.ownership_ambiguous",
                severity="blocking",
                reason="Synthetic global line ownership ambiguity.",
                reviewer_action="Resolve line ownership before customs decisions.",
            ),
        ),
    )
    global_workflow = _workflow_snapshot(global_integrity_failure)
    assert global_workflow["visible_stage"] == "goods"
    assert "confirm_classification" in global_workflow["blocked_actions"]
    assert "line_set.ownership_ambiguous" in global_workflow["blocked_actions"][
        "confirm_classification"
    ]

    missing_metadata = _resolved_job()
    metadata_workflow = _workflow_snapshot(missing_metadata)
    assert metadata_workflow["visible_stage"] == "customs_decisions"
    assert metadata_workflow["bg415a_status"] == "blocked"
    assert "create_bg415a_snapshot" in metadata_workflow["blocked_actions"]

    material_edit = _resolved_job()
    material_edit.items[0].filing_readiness = _filing(
        classification_finality="requires_input",
    )
    material_edit_workflow = _workflow_snapshot(material_edit)
    assert "confirm_classification" in material_edit_workflow["blocked_actions"]
    assert material_edit_workflow["bg415a_status"] == "blocked"

    # The BWF-008 export guard must reject an exact old approval when a material
    # packet revision becomes current; no synthetic approval-state mutation is
    # used for this release-gate assertion.
    store = Bg415ASnapshotExportStore(tmp_path / "material-edit.sqlite")
    draft = _draft()
    ledger = _current_ledger(draft)
    store.save_snapshot(draft)
    store.approve(
        draft,
        **_approval_inputs(draft),
        actor_id="reviewer",
        reason="checked before material edit",
        approved_at=NOW,
    )
    acknowledgement = store.record_acknowledgement(
        snapshot=draft,
        actor_id="reviewer",
        acknowledgement_id="material-edit-acknowledgement",
    )
    prior = ledger.current_snapshot
    edited_packet = ReviewedPacketSnapshot.build(
        snapshot_id="packet-after-material-edit",
        packet_id=prior.packet_id,
        owner_id=prior.owner_id,
        revision=prior.revision + 1,
        base_artifact_hashes=dict(prior.base_artifact_hashes),
        command_log_position=prior.command_log_position,
        reviewed_values={
            **prior.reviewed_values,
            "goods.line-1.description": "materially edited synthetic goods",
        },
        reviewed_links=prior.reviewed_links,
        actor_id="reviewer",
        created_at=NOW,
    )
    stale_export = export_approved_bg415a_snapshot(
        store=store,
        snapshot_id=draft.snapshot_id,
        owner_id=draft.owner_id,
        tenant_id=draft.tenant_id,
        actor_id="reviewer",
        acknowledgement_id=acknowledgement.acknowledgement_id,
        current_ledger=ledger.add_snapshot(edited_packet),
    )
    assert stale_export.xml_bytes is None
    assert any("stale" in error.lower() for error in stale_export.errors)
