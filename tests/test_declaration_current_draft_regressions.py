"""Declaration and unsigned XML use current reviewed inputs, before approval."""
from bs4 import BeautifulSoup
from fasthtml.common import to_xml
import pytest

from app.pages.batch_flow.routes import _declaration_context, _draft_body
from app.routes.batch_flow_resolution import ensure_job_packet_review_state
from customs_assistant.batch.models import BatchJob, ProvisionalDecisionPreview
from customs_assistant.batch.provisional_decision import preview_input_hash
from customs_assistant.misv.bg415a.wip_export import build_work_in_progress_bg415a_xml
from app.pages.batch_flow.declaration import xml_path_values
from tests.batch_set1_helpers import hostalen_document_bundle


def extracted_job():
    job = BatchJob(job_id="current-declaration", document_bundle=hostalen_document_bundle())
    ensure_job_packet_review_state(job)
    assert not job.items and not job.normalized_declaration_lines
    return job


@pytest.mark.parametrize("completed", [False, True])
def test_declaration_and_download_prefill_without_approved_items(completed):
    job = extracted_job()
    if completed:
        items = job.provisional_draft_items()
        items[0].taric_code = "3901209000"
        job.provisional_decision_preview = ProvisionalDecisionPreview(
            snapshot_sha256=job.packet_snapshot_ledger.current_snapshot.content_sha256,
            input_sha256=preview_input_hash(job), status="completed", items=items)
    before = job.model_dump_json()
    _, values, _ = _declaration_context(job)
    assert values["BG415A/DECHEA/TotalNumberOfItems"] == "1"
    assert values["BG415A/DECHEA/TotalAmountInvoiced"]
    assert values["BG415A/DECHEA/TotalGrossMassKg"]
    assert values["BG415A/CUSDEC/GOODSSHIPMENT/DeliveryTerms/incotermCode"] == "DAP"
    exported = xml_path_values(build_work_in_progress_bg415a_xml(job).xml_bytes, individual_fields=True)
    values.pop("BG415A/preparationDateAndTime")
    exported.pop("BG415A/preparationDateAndTime")
    assert values == exported
    if completed:
        assert values["BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM[1]/Commodity/CommodityCode/taricCode"] == "00"
    assert job.model_dump_json() == before


def test_uncalculated_row_wraps_inputs_and_sources_in_stacking_cells():
    job = extracted_job()
    soup = BeautifulSoup(to_xml(_draft_body({}, job, auto_quote=False)), "html.parser")
    for cell in soup.select("table.flow-data tbody td"):
        if cell.select("input"):
            assert cell.select_one(":scope > .flow-edit-cell")


def test_header_sources_are_document_links_not_internal_paths():
    from app.pages.batch_flow.routes import _declaration_body
    job = extracted_job()
    for index, record in enumerate(job.document_bundle.documents, 40):
        record.source_file_id = index
    soup = BeautifulSoup(to_xml(_declaration_body(job)), "html.parser")
    assert soup.select('a[href*="/batch/flow/file/"][href*="preview?page="]')
    incoterm = next(row for row in soup.select('.flow-field-row') if 'Incoterm' in row.get_text())
    assert incoterm.select('a[href*="preview?page="]')


def test_failed_diffs_save_does_not_mutate_cached_review(monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace
    from starlette.testclient import TestClient
    import app.main as main
    from app.pages.batch_flow import routes
    job = extracted_job()
    before = job.packet_review_command_log.model_dump_json()
    monkeypatch.setattr(routes, "_flow_job", lambda *_: job)
    processor = SimpleNamespace(save_reviewed_job=Mock(side_effect=RuntimeError("Synthetic save conflict")), save_authorized_job=Mock())
    monkeypatch.setattr(main, "batch_processor", processor)
    with TestClient(main.app) as client:
        response = client.post(f"/batch/flow/{job.job_id}/diffs/pick", data={"field_key": "package.package_count", "value": "999"})
    assert response.status_code == 200
    assert job.packet_review_command_log.model_dump_json() == before


def test_diffs_choices_disable_continue_until_saved():
    from app.pages.batch_flow.diffs import _questions_panel
    from customs_assistant.batch.document_intelligence.packet_comparison import PacketComparisonMatrix, PacketComparisonField, ComparisonValueOption, ComparisonSourceValue
    matrix = PacketComparisonMatrix(fields=[PacketComparisonField(field_key="package.package_count", label_en="Count", label_bg="Count", status="mismatch",
        sources=[ComparisonSourceValue(source_document="a.pdf", value_text="9"), ComparisonSourceValue(source_document="b.pdf", value_text="10")],
        options=[ComparisonValueOption(option_id="a",value_text="9"), ComparisonValueOption(option_id="b",value_text="10")])])
    soup = BeautifulSoup(to_xml(_questions_panel("job", matrix)), "html.parser")
    radios = soup.select('input[type="radio"]')
    assert radios and all("#flow-diffs-footer button" in r.get("hx-disabled-elt", "") for r in radios)
