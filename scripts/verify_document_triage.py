"""Run document-triage acceptance checks with isolated storage and mock providers."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

SUITES = (
    "test_draft_valuation_estimate.py",
    "test_draft_valuation_routes.py",
    "test_diffs_browser_interactions.py",
    "test_diffs_interactions.py",
    "test_duty_estimate.py",
    "test_flow_calculation_handoff.py",
    "test_batch_approved_stage_resume.py",
    "test_canonical_fact_resolution.py",
    "test_packet_readiness_lifecycle.py",
    "test_batch_action_readiness.py",
    "test_batch_domain_readiness.py",
    "test_document_validation_report.py",
    "test_packet_review_queue_backend.py",
    "test_batch_readiness_workflow.py",
    "test_meaningful_packet_review.py",
    "test_provisional_draft_review.py",
    "test_packet_comparison_matrix.py",
    "test_extraction_evidence_pack.py",
    "test_audit_batch_020_line_set_integrity.py",
    "test_invoice_total_reconciliation.py",
    "test_invoice_recovery_state_machine.py",
    "test_targeted_extraction_repair.py",
    "test_targeted_extraction_repair_integration.py",
    "test_extraction_candidate_review.py",
    "test_document_triage_classifier.py",
    "test_document_ai_quality_metrics.py",
    "test_batch_flow_screens.py",
    "test_batch_flow_diffs_design.py",
    "test_flow_revised_draft_refresh.py",
    "test_flow_reviewed_input_handoff.py",
    "test_flow_goods_row_identity.py",
    "test_flow_document_inclusion.py",
    "test_flow_unknown_origin.py",
    "test_vertical_packet_review_workflow.py",
    "test_set8_material_approval_gate.py",
    "test_snapshot_approval_gate.py",
    "test_spr_052_declaration_fact_extraction.py",
    "test_ticket_337_bulgarian_party_extraction.py",
    "test_document_reconciler_p1_020.py",
    "test_declaration_fact_merge_policy.py",
)


def main() -> int:
    """Run the acceptance suite without opening the operator's saved jobs."""
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="customs-triage-check-") as temporary:
        directory = Path(temporary).resolve()
        if not directory.is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise RuntimeError("Test storage must stay inside the temporary directory.")
        environment = dict(os.environ)
        environment.update(
            CUSTOMS_USE_MOCK_LLM="true",
            CUSTOMS_BATCH_JOB_REPOSITORY_PATH=str(directory / "jobs.sqlite"),
            CUSTOMS_BATCH_FILE_REPOSITORY_PATH=str(directory / "files.sqlite"),
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                *(f"tests/{name}" for name in SUITES),
                "-q",
                "--tb=short",
                "--show-capture=no",
                *sys.argv[1:],
            ],
            cwd=root,
            env=environment,
            check=False,
        )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
