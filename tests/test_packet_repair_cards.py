"""Repair cards use cached evidence and audited, revision-checked actions."""
import json
import pytest
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
from fasthtml.core import to_xml

from app.pages.batch_flow import routes
from app.pages.batch_flow.packet_issues import render_packet_repairs, repair_issues
from customs_assistant.core.models import ConfirmationRequest, EvidenceFact, EvidenceProvenance
from tests.test_draft_manual_workflow_regressions import _completed_preview_job


def tax_job():
    job = _completed_preview_job()
    job.document_bundle.confirmation_requests = [ConfirmationRequest(confirmation_id="tax", field_key="invoice.tax_amount",
        proposed_value="133.00 BGN", question="Review tax", reason="Tax evidence is not a usable amount/currency pair.",
        evidence=[EvidenceFact(key="invoice.tax_amount", value="133.00 BGN", provenance=[EvidenceProvenance(source_document="service.pdf", page_number=2)])])]
    return job


def test_tax_card_has_field_source_reason_and_actions():
    soup = BeautifulSoup(to_xml(render_packet_repairs(tax_job(), include_confirmations=True)), "html.parser")
    assert "133.00 BGN" in soup.get_text()
    assert "service.pdf" in soup.get_text()
    assert "2" in soup.get_text()
    assert {b.get("value") for b in soup.select('button[name="action"]')} == {"confirm", "correct", "reject"}
    assert not soup.select_one('input[name="reason"]').has_attr('required')
    assert "package.row." not in soup.get_text()


def test_diffs_summary_counts_single_value_confirmation_cards():
    from app.pages.batch_flow.diffs import _diffs_summary
    from customs_assistant.batch.document_intelligence.packet_comparison import PacketComparisonMatrix
    soup = BeautifulSoup(to_xml(_diffs_summary(PacketComparisonMatrix(), additional_reviews=2)), "html.parser")
    assert "2" in soup.h1.get_text()


@pytest.mark.parametrize("reason", ["Checked service invoice page 2", ""])
def test_confirm_tax_does_not_promote_excluded_amount_or_approve_packet(tmp_path, monkeypatch, reason):
    import app.main as app_main
    from starlette.testclient import TestClient
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
    job = tax_job()
    repository = BatchJobRepository(tmp_path / "tax.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    processor.decision_pipeline.run = AsyncMock(side_effect=AssertionError("No paid calls"))
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    issue = next(i for i in repair_issues(job) if i.confirmation_id == "tax")
    before_tax = job.document_bundle.declaration_facts.invoice.tax_amount
    with TestClient(app_main.app) as client:
        response = client.post(f"/batch/flow/{job.job_id}/diffs/repair", data={"issue_id": issue.issue_id,
            "expected_revision": routes._log_revision(job), "action": "confirm", "value": "133.00 BGN", "reason": reason})
        assert response.status_code == 200
    saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    projected = project_reviewed_packet(saved.document_bundle, saved.packet_snapshot_ledger.current_snapshot)
    assert projected.confirmation_requests[0].status == "confirmed"
    assert projected.declaration_facts.invoice.tax_amount == before_tax
    assert saved.packet_snapshot_ledger.active_approval is None
    assert not any(i.confirmation_id == "tax" for i in repair_issues(saved))
    processor.decision_pipeline.run.assert_not_called()


def test_package_repairs_deduplicate_validation_and_consistency():
    from tests.test_packet_discrepancy_regressions import packet_rows
    job = tax_job()
    job.document_bundle.declaration_facts.packages = packet_rows().declaration_facts.packages
    issues = repair_issues(job)
    ids = [i.issue_id for i in issues]
    assert len(ids) == len(set(ids))
    missing = [i for i in issues if "package_row_incomplete" in i.issue_id]
    assert all(len(i.field_keys) == 2 for i in missing)
    assert "package.row." not in BeautifulSoup(to_xml(render_packet_repairs(job)), "html.parser").get_text()


def test_measure_edits_reject_invalid_values_and_convert_explicit_units():
    import pytest
    from app.pages.batch_flow.packet_issues import normalize_repair_value
    assert normalize_repair_value("net_mass", "2 t") == "2000"
    assert normalize_repair_value("package_count", "404") == "404"
    assert normalize_repair_value("net_mass", "2 000,50") == "2000.50"
    assert normalize_repair_value("quantity", "1,5") == "1.5"
    for field, value in [("net_mass", "nonsense"), ("package_count", "1.5"), ("gross_mass", "-1"), ("quantity", "NaN")]:
        with pytest.raises(ValueError):
            normalize_repair_value(field, value)


def test_package_breakdown_correction_updates_exact_rows_and_resolves(tmp_path, monkeypatch):
    import app.main as app_main
    from starlette.testclient import TestClient
    from customs_assistant.batch.orchestration import BatchJobRepository
    from customs_assistant.batch.processor import BatchProcessor
    from tests.test_packet_discrepancy_regressions import packet_rows
    from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
    job = tax_job()
    job.document_bundle.declaration_facts.packages = packet_rows().declaration_facts.packages
    repository = BatchJobRepository(tmp_path / "breakdown.sqlite")
    repository[job.job_id] = job
    processor = BatchProcessor(job_repository=repository)
    monkeypatch.setattr(app_main, "batch_processor", processor)
    monkeypatch.setattr(routes, "_flow_job", lambda *_: repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id))
    issue = next(i for i in repair_issues(job) if "composition" in i.issue_id)
    form = {"issue_id": issue.issue_id, "expected_revision": routes._log_revision(job)}
    for field in issue.field_keys:
        form[field] = "388" if "p1].package_count" in field or "b1].package_count" in field else "16" if field.endswith("package_count") else "DRUMS" if "1]" in field else "IBCS"
    with TestClient(app_main.app) as client:
        assert client.post(f"/batch/flow/{job.job_id}/diffs/repair", data=form).status_code == 200
    saved = repository.get_scoped(job.job_id, owner_id=job.owner_id, tenant_id=job.tenant_id)
    assert not any("composition" in i.issue_id for i in repair_issues(saved))
    projected = project_reviewed_packet(saved.document_bundle, saved.packet_snapshot_ledger.current_snapshot)
    row = next(r for r in projected.declaration_facts.packages.rows if r.row_id == "p1")
    assert str(row.package_count.value) == "388"
    assert row.package_count.anchors[0].source_document == "packing.pdf"
    assert saved.document_bundle.declaration_facts.packages.rows[2].package_count.value == 380
