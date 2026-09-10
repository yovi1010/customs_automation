"""Offline regression coverage for reviewed draft declaration prefill."""

import socket
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fasthtml.common import to_xml

from app.i18n import set_lang
from app.pages.batch_flow.declaration import build_declaration_field_views, xml_path_values
from app.pages.batch_flow.routes import _declaration_context
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.models import BatchJob
from customs_assistant.misv.bg415a.field_catalog import get_bg415a_field_catalog
from customs_assistant.misv.bg415a.wip_export import _as_decimal, build_work_in_progress_bg415a_xml


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail if declaration building tries to contact an external service."""

    def deny(*args, **kwargs):
        raise AssertionError("Declaration prefill must be offline")

    monkeypatch.setattr(socket.socket, "connect", deny)


def job() -> BatchJob:
    return BatchJob(
        job_id="prefill-synthetic",
        normalized_declaration_lines=[
            NormalizedDeclarationLine(
                line_id="a",
                source_line_id="a",
                description="Synthetic resin",
                hs_code="3901209000",
                gross_mass="23.923,00 KGS",
                net_mass="23375 kg",
                value="100",
                currency="EUR",
            ),
            NormalizedDeclarationLine(
                line_id="b",
                source_line_id="b",
                description="Synthetic bolts",
                hs_code="7318159000",
                gross_mass="12 kg",
                value="20",
                currency="EUR",
            ),
        ],
    )


def test_incomplete_setup_still_prefills_every_goods_item() -> None:
    j = job()
    _, values, sources = _declaration_context(j)
    sections = build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources)
    descriptions = [v.value for _, group in sections for v in group if v.display_name == "Description of goods"]
    assert descriptions == ["Synthetic resin", "Synthetic bolts"]
    assert values["BG415A/DECHEA/TotalGrossMassKg"] == "23935"
    assert not any(v.required for _, group in sections for v in group if v.display_name == "Authentication")
    exported = xml_path_values(build_work_in_progress_bg415a_xml(j).xml_bytes)
    values.pop("BG415A/preparationDateAndTime")
    exported.pop("BG415A/preparationDateAndTime")
    assert values == exported


def test_gross_mass_locale_parser() -> None:
    assert _as_decimal("23.923,00 KGS") == Decimal("23923.00")
    assert _as_decimal("invalid") is None


def test_empty_job_keeps_missing_fields_without_crashing() -> None:
    _, values, sources = _declaration_context(BatchJob(job_id="empty-prefill"))
    assert not values
    sections = build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources)
    assert any(v.status == "missing" for _, group in sections for v in group)


def test_rendered_sections_do_not_borrow_missing_values_from_other_items() -> None:
    from app.pages.batch_flow.declaration import render_declaration_body

    j = job()
    _, values, sources = _declaration_context(j)
    sections = build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources)
    items = [(key, group) for key, group in sections if key.startswith("flow.decl_section_gooditem:")]
    assert [key for key, _ in items] == ["flow.decl_section_gooditem:1", "flow.decl_section_gooditem:2"]
    assert next(v.value for v in items[1][1] if v.display_name == "Net mass (kg)") == ""
    set_lang("en")
    html = to_xml(render_declaration_body(j.job_id, sections, missing_required=1))
    assert "Goods item 1" in html and "Goods item 2" in html
    assert "Synthetic resin" in html and "Synthetic bolts" in html
    assert "Draft classification" in html


def test_saved_form_edit_is_audited_and_reaches_completed_xml(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.pages.batch_flow import routes
    from tests.misv.test_bg415a_job_adapter import _complete_job

    j = _complete_job()
    saved = []
    monkeypatch.setattr(
        routes, "_appmain", lambda: SimpleNamespace(batch_processor=SimpleNamespace(save_authorized_job=saved.append))
    )
    path = "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/Name"
    assert routes._persist_declaration_field({}, j, path, "Synthetic reviewed importer")
    assert saved == [j]
    assert j.bg415a_export_state.setup_audit_commands[-1].field_key == "importer_name"
    _, values, sources = _declaration_context(j)
    assert values[path] == "Synthetic reviewed importer"
    assert xml_path_values(build_work_in_progress_bg415a_xml(j).xml_bytes)[path] == values[path]
    sections = build_declaration_field_views(
        get_bg415a_field_catalog(),
        xml_values=values,
        field_sources=sources,
        reviewer_edited_paths=routes._reviewer_edited_paths(j),
    )
    assert next(v.status for _, group in sections for v in group if v.xml_path == path) == "user"


def test_current_draft_edits_replace_stale_normalized_values() -> None:
    from customs_assistant.batch.models import ProcessedLineItem

    j = job()
    j.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="b",
            source_line_id="b",
            description="Reviewed bolts",
            taric_code="7318159000",
            gross_weight="15 kg",
        )
    ]
    _, values, sources = _declaration_context(j)
    sections = build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources)
    assert [v.value for _, group in sections for v in group if v.display_name == "Description of goods"] == [
        "Reviewed bolts"
    ]


def test_partial_weight_total_stays_missing() -> None:
    j = job()
    j.normalized_declaration_lines[1] = j.normalized_declaration_lines[1].model_copy(update={"gross_mass": None})
    values = xml_path_values(build_work_in_progress_bg415a_xml(j).xml_bytes)
    assert "BG415A/DECHEA/TotalGrossMassKg" not in values


def test_multiple_additional_procedures_are_all_visible() -> None:
    from customs_assistant.misv.bg415a.export_state import Bg415AExportJobState, Bg415AProcedureTemplate
    j = job()
    j.bg415a_export_state = Bg415AExportJobState(procedure_template=Bg415AProcedureTemplate(
        additional_procedures=("000", "123")))
    _, values, sources = _declaration_context(j)
    sections = build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources)
    assert [v.value for _, group in sections for v in group if v.display_name == "Additional procedure"] == ["000 123", "000 123"]
