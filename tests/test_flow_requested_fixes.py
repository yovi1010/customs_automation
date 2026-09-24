"""Regression coverage for reviewer-requested draft fixes."""

from types import SimpleNamespace

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.draft import _line_measure_chip, render_taric_sheet
from app.pages.batch_flow.scan import render_document_preview
from customs_assistant.core.models import Alternative


def test_preview_backdrop_removes_itself() -> None:
    html = to_xml(render_document_preview(1, "synthetic.pdf", "application/pdf"))
    assert "this.innerHTML=''" not in html
    assert "this.remove()" in html


def test_taric_alternative_keeps_code_description_and_rejection() -> None:
    set_lang("en")
    item = SimpleNamespace(
        line_number=1,
        taric_code="3901200000",
        classification_reasoning="Density supports this heading.",
        alternatives=[
            Alternative(
                code="3901101000",
                description="Official alternative definition",
                reason_rejected="Density excludes this candidate",
            )
        ],
    )
    html = to_xml(render_taric_sheet("job", item))
    from bs4 import BeautifulSoup

    assert "3901101000" in BeautifulSoup(html, "html.parser").get_text("", strip=True)
    assert "Official alternative definition" in html
    assert "Density excludes this candidate" in html
    assert "HS6" in html and "CN8" in html and "TARIC10" in html


def test_weight_cell_removes_unit_but_keeps_raw_evidence() -> None:
    html = to_xml(_line_measure_chip("job", 1, "net_mass", "23375 kg", "source"))
    assert 'value="23 375,00"' in html
    assert 'data-original="23 375,00"' in html


def test_all_declaration_fields_are_editable_and_line_scoped() -> None:
    from app.pages.batch_flow.declaration import build_declaration_field_views
    from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog

    path = "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM[2]/Commodity/GOODSMEASURE/GrossMassKg"
    views = [
        v
        for _, rows in build_declaration_field_views(
            get_bg415a_field_catalog(), xml_values={path: "50"}, field_sources={}
        )
        for v in rows
    ]
    assert all(v.form_key for v in views)
    assert next(v for v in views if v.xml_path == path).value == "50"


def test_declaration_edits_persist_export_and_audit(monkeypatch) -> None:
    from lxml import etree

    import app.pages.batch_flow.routes as routes
    from customs_assistant.misv.bg415a.job_adapter import bg415a_export_state_for_job
    from customs_assistant.misv.bg415a.wip_export import build_work_in_progress_bg415a_xml
    from tests.test_batch_flow_draft_xml_export import _incomplete_job

    job = _incomplete_job("editable-draft")
    saved = []
    monkeypatch.setattr(
        routes,
        "_appmain",
        lambda: SimpleNamespace(
            batch_processor=SimpleNamespace(save_authorized_job=lambda job: saved.append(job.model_copy(deep=True)))
        ),
    )
    total = "BG415A/DECHEA/TotalGrossMassKg"
    line = "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM[1]/Commodity/GOODSMEASURE/GrossMassKg"
    assert routes._persist_declaration_field({}, job, total, "23 923,00")
    assert routes._persist_declaration_field({}, job, line, "24000")
    state = bg415a_export_state_for_job(job)
    assert len(state.setup_audit_commands) == 2
    assert state.setup_audit_commands[-1].field_key == line
    assert saved[-1].bg415a_export_state.declaration_field_overrides[total] == "23923.00"
    root = etree.fromstring(build_work_in_progress_bg415a_xml(job).xml_bytes)
    assert root.findtext("DECHEA/TotalGrossMassKg") == "23923.00"
    assert root.findtext("GOODSSHIPMENT/GOODITEM/Commodity/GOODSMEASURE/GrossMassKg") == "24000"
    assert routes._persist_declaration_field({}, job, total, "")
    assert routes._declaration_context(job)[1][total] == ""
    assert not routes._persist_declaration_field({}, job, total, "NaN")
    assert not routes._persist_declaration_field({}, job, line.replace("[1]", "[99]"), "1")
    assert not routes._persist_declaration_field({}, job, "BG415A/../injected", "1")


def test_declaration_repeated_fields_are_individual() -> None:
    from lxml import etree

    from app.pages.batch_flow.declaration import build_declaration_field_views, xml_path_values
    from customs_assistant.misv.bg415a.declaration_edits import apply_declaration_edits
    from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog

    root = etree.fromstring(
        b"<BG415A><GOODSSHIPMENT><GOODITEM><Commodity><descriptionOfGoods>One</descriptionOfGoods></Commodity></GOODITEM><GOODITEM><Commodity><descriptionOfGoods>Two</descriptionOfGoods></Commodity></GOODITEM></GOODSSHIPMENT></BG415A>"
    )
    path = "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM[2]/Commodity/descriptionOfGoods"
    apply_declaration_edits(root, {path: "Changed"})
    assert root.findall("GOODSSHIPMENT/GOODITEM")[0].findtext("Commodity/descriptionOfGoods") == "One"
    values = xml_path_values(etree.tostring(root), individual_fields=True)
    views = [
        v
        for _, rows in build_declaration_field_views(
            get_bg415a_field_catalog(), xml_values=values, field_sources={}, reviewer_edited_paths=frozenset({path})
        )
        for v in rows
    ]
    assert next(v for v in views if v.xml_path == path).status == "user"


def test_duty_zero_is_distinct_from_unavailable() -> None:
    from app.pages.batch_flow.draft import _duty_cell

    set_lang("en")
    zero = to_xml(_duty_cell("job", SimpleNamespace(line_number=1, duty_rate=0)))
    missing = to_xml(_duty_cell("job", SimpleNamespace(line_number=1, duty_rate=None)))
    assert "0%" in zero
    assert "Rate unavailable" in missing
    assert "<details" in zero


def test_taric_sheet_uses_workbench_reasoning_and_exact_definitions() -> None:
    set_lang("en")
    item = SimpleNamespace(line_number=1, line_id="line-1", taric_code=None)
    candidate = SimpleNamespace(
        taric_code="3901200000", description="Candidate definition", selected=True, reasoning="Candidate reason"
    )
    alternative = SimpleNamespace(
        taric_code="3901101000",
        description="Alternative definition",
        selected=False,
        reasoning="Lower density excluded",
    )
    workbench = SimpleNamespace(
        candidates=[candidate, alternative], gir_reasoning="Full recorded classification reasoning"
    )
    html = to_xml(render_taric_sheet("job", item, workbench=workbench, definitions={"390120": "Exact HS definition"}))
    assert "Full recorded classification reasoning" in html
    assert "Lower density excluded" in html
    assert "Exact HS definition" in html
    assert 'value="3901200000"' in html
    assert "No exact definition" in html


def test_full_declaration_route_edits_totals_and_rejects_invalid_without_losing_form(monkeypatch) -> None:
    from starlette.testclient import TestClient

    import app.main as app_main
    from customs_assistant.batch.processor import BatchProcessor
    from tests.batch_session_scope import bind_job_to_client
    from tests.test_batch_flow_draft_xml_export import _incomplete_job

    processor = BatchProcessor()
    monkeypatch.setattr(app_main, "batch_processor", processor)
    with TestClient(app_main.app) as client:
        job = bind_job_to_client(client, _incomplete_job("declaration-edit-route"))
        processor.jobs[job.job_id] = job
        url = f"/batch/flow/{job.job_id}/declaration/field"
        response = client.post(url, data={"xml_path": "BG415A/DECHEA/TotalAmountInvoiced", "value": "25000,50"})
        assert response.status_code == 200
        assert 'value="25000.50"' in response.text
        exported = client.get(f"/batch/flow/{job.job_id}/export/xml")
        assert b"<TotalAmountInvoiced>25000.50</TotalAmountInvoiced>" in exported.content
        invalid = client.post(url, data={"xml_path": "BG415A/DECHEA/TotalAmountInvoiced", "value": "invalid"})
        assert invalid.headers["hx-retarget"] == "#flow-decl-error"
        assert invalid.headers["hx-reswap"] == "innerHTML"


def test_declaration_packet_context_uses_review_corrections(monkeypatch) -> None:
    import app.pages.batch_flow.routes as routes
    from customs_assistant.misv.bg415a.job_adapter import effective_document_bundle_for_job
    from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet
    from tests.misv.test_bg415a_job_adapter import _complete_job

    job = _complete_job()
    job.document_bundle = build_happy_path_golden_packet().document_bundle.model_copy(deep=True)
    monkeypatch.setattr(
        routes,
        "_appmain",
        lambda: SimpleNamespace(batch_processor=SimpleNamespace(save_reviewed_job=lambda job, **kwargs: True)),
    )
    assert routes._persist_declaration_field({}, job, "packet.transport.vessel_or_vehicle", "REVIEWED VEHICLE")
    reviewed = effective_document_bundle_for_job(job)
    assert reviewed.declaration_facts.transport.vessel_or_vehicle.value == "REVIEWED VEHICLE"
    assert job.packet_review_command_log.commands[-1].field_key == "transport.vessel_or_vehicle"


def test_value_sheet_can_save_back_to_full_declaration() -> None:
    from app.pages.batch_flow.draft import render_value_sheet
    from tests.test_batch_flow_draft_xml_export import _incomplete_job

    job = _incomplete_job("declaration-valuation")
    html = to_xml(render_value_sheet(job.job_id, job.items[0], job=job, target="#flow-decl-body"))
    assert 'hx-target="#flow-decl-body"' in html
    assert 'hx-target="#flow-draft-body"' not in html


def test_duty_cell_surfaces_known_standard_rate_with_missing_procedure() -> None:
    from app.pages.batch_flow.draft import _duty_cell
    from customs_assistant.batch.models import ProcessedLineItem
    from tests.test_duty_estimate import base, enrichment

    set_lang("en")
    snapshot = enrichment([base()])
    item = ProcessedLineItem(
        line_number=1,
        description="Synthetic",
        taric_code=snapshot.taric_code,
        origin_country="CN",
        currency="EUR",
        invoice_value=100,
        duty_taric_snapshot=snapshot,
    )
    job = SimpleNamespace(regulatory_context=snapshot.regulatory_context)
    html = to_xml(_duty_cell("job", item, job=job))
    assert "6.5% · Standard rate" in html
    assert "customs procedure" in html
    stale = to_xml(
        _duty_cell(
            "job",
            item,
            job=SimpleNamespace(regulatory_context=snapshot.regulatory_context, decision_outputs_stale=True),
        )
    )
    assert "6.5%" not in stale
    assert "Inputs changed" in stale
    assert "flow-duty-retry" in stale
    assert "flow-duty-unavailable" in stale
    assert "Enter duty rate manually" in stale


def test_missing_repeated_document_fields_keep_their_occurrence() -> None:
    from app.pages.batch_flow.declaration import build_declaration_field_views, xml_path_values
    from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog

    values = xml_path_values(
        b"<BG415A><GOODSSHIPMENT><SupportingDocument><type>N380</type></SupportingDocument><SupportingDocument><type>N720</type></SupportingDocument></GOODSSHIPMENT></BG415A>",
        individual_fields=True,
    )
    views = [
        v
        for _, rows in build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources={})
        for v in rows
    ]
    references = [
        v.xml_path
        for v in views
        if ("GOODITEM" not in v.xml_path
        and v.xml_path.endswith("SupportingDocument[1]/referenceNumber"))
        or v.xml_path.endswith("SupportingDocument[2]/referenceNumber")
    ]
    assert len(references) == 2
