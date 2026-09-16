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
    exported = xml_path_values(build_work_in_progress_bg415a_xml(j).xml_bytes, individual_fields=True)
    values.pop("BG415A/preparationDateAndTime")
    exported.pop("BG415A/preparationDateAndTime")
    assert values == exported


def test_gross_mass_locale_parser() -> None:
    assert _as_decimal("23.923,00 KGS") == Decimal("23923.00")
    assert _as_decimal("invalid") is None


def packet_job() -> BatchJob:
    """Synthetic packet with explicit commercial roles and incomplete setup."""
    from customs_assistant.batch.document_intelligence.models import DocumentBundle

    j = job()
    j.normalized_declaration_lines = [
        j.normalized_declaration_lines[0].model_copy(
            update={"package_count": "22", "package_type": "PALLET", "origin_country": "Turkey"}
        )
    ]

    def fact(key, category, value):
        return {"key": key, "category": category, "value": value}

    j.document_bundle = DocumentBundle.model_validate(
        {
            "bundle_id": j.job_id,
            "declaration_facts": {
                "parties": {
                    "seller": fact("seller", "party", "Synthetic seller"),
                    "buyer": fact("buyer", "party", "Synthetic buyer"),
                    "exporter": fact("exporter", "party", "Synthetic exporter"),
                },
                "reference_numbers": {
                    "invoice_number": fact("invoice_number", "reference_number", "SYN-001"),
                    "transport_reference": fact("transport_reference", "reference_number", "CMR-001"),
                },
                "transport": {"mode": fact("mode", "transport", "ROAD")},
                "countries": {"destination_country": fact("destination", "country", "DEVNYA / BULGARIA")},
                "incoterms": {
                    "incoterm": fact("incoterm", "incoterm", "CIP"),
                    "named_place": fact("place", "incoterm", "Devnya"),
                },
            },
        }
    )
    return j


def test_packet_fields_survive_incomplete_party_setup() -> None:
    j = packet_job()
    before = j.model_dump_json()
    _, values, sources = _declaration_context(j)
    shipment = "BG415A/CUSDEC/GOODSSHIPMENT"
    assert values["BG415A/DECHEA/TotalPackages"] == "22"
    assert values["BG415A/CUSDEC/EXPORTER/Name"] == "Synthetic exporter"
    assert values[f"{shipment}/BUYER/Name"] == "Synthetic buyer"
    assert values[f"{shipment}/SELLER/Name"] == "Synthetic seller"
    assert f"{shipment}/IMPORTER/Name" not in values
    assert values[f"{shipment}/SupportingDocument/referenceNumber"] == "SYN-001"
    assert values[f"{shipment}/SupportingDocument/type"] == "N380"
    assert values[f"{shipment}/CONSIGNMENT/InlandModeOfTransport"] == "3"
    assert values[f"{shipment}/DeliveryTerms/country"] == "BG"
    assert values[f"{shipment}/GOODITEM[1]/PACKAGING/TypeOfPackages"] == "PX"
    assert values[f"{shipment}/GOODITEM[1]/ORIGIN/CountryOfOrigin"] == "TR"
    views = [
        v
        for _, group in build_declaration_field_views(
            get_bg415a_field_catalog(), xml_values=values, field_sources=sources
        )
        for v in group
    ]
    visible = {v.xml_path: v.value for v in views}
    for suffix in (
        "BUYER/Name",
        "SELLER/Name",
        "SupportingDocument/referenceNumber",
        "CONSIGNMENT/InlandModeOfTransport",
        "DeliveryTerms/country",
        "GOODITEM[1]/ORIGIN/CountryOfOrigin",
    ):
        assert visible[f"{shipment}/{suffix}"] == values[f"{shipment}/{suffix}"]
    assert j.model_dump_json() == before


def test_partial_package_counts_do_not_become_a_shipment_total() -> None:
    j = job()
    j.normalized_declaration_lines[0].package_count = "22"
    _, values, _ = _declaration_context(j)
    assert "BG415A/DECHEA/TotalPackages" not in values


@pytest.mark.parametrize("complete", [False, True])
def test_commercial_roles_and_invoice_references_are_preserved_in_both_export_paths(complete: bool) -> None:
    from customs_assistant.batch.declaration_lines import DeclarationDocumentReference
    from customs_assistant.misv.bg415a.job_adapter import build_bg415a_mapping_context_for_job
    from tests.misv.test_bg415a_job_adapter import _complete_job

    j = packet_job()
    if complete:
        j.bg415a_export_state = _complete_job().bg415a_export_state
    j.normalized_declaration_lines[0].document_references = [
        DeclarationDocumentReference(source_document="invoice.pdf"),
        DeclarationDocumentReference(source_document="packing.pdf"),
    ]
    context = build_bg415a_mapping_context_for_job(j)
    assert [d.reference for d in context.document_groups if d.type_code == "N380"] == ["SYN-001"]
    _, values, _ = _declaration_context(j)
    prefix = "BG415A/CUSDEC/GOODSSHIPMENT"
    assert values[f"{prefix}/BUYER/Name"] == "Synthetic buyer"
    assert values[f"{prefix}/SELLER/Name"] == "Synthetic seller"
    assert values[f"{prefix}/GOODITEM[1]/PACKAGING/TypeOfPackages"] == "PX"
    assert values[f"{prefix}/SupportingDocument/referenceNumber"] == "SYN-001"
    if complete:
        from customs_assistant.misv.bg415a.xsd_validator import validate_bg415a_xml

        result = validate_bg415a_xml(build_work_in_progress_bg415a_xml(j).xml_bytes)
        assert result.valid, result.errors


@pytest.mark.parametrize(
    "country,expected", [("Turkey", "TR"), ("Devnya / Bulgaria", "BG"), ("TR / BG", None), ("8. Observations", None)]
)
def test_country_codes_do_not_guess_through_ambiguity(country: str, expected: str | None) -> None:
    from customs_assistant.misv.bg415a.codes import bg415a_country_code

    assert bg415a_country_code(country) == expected


def test_unknown_coded_fields_stay_unresolved() -> None:
    from customs_assistant.misv.bg415a.codes import bg415a_package_type, bg415a_transport_mode

    assert bg415a_transport_mode("observations and reservations") is None
    assert bg415a_package_type("unknown packing") is None
    assert bg415a_package_type("CT") == "CT"


def test_commercial_parties_do_not_supply_missing_customs_roles() -> None:
    from customs_assistant.misv.bg415a.export_state import (
        Bg415AExportJobState,
        Bg415AProfileParty,
        Bg415AWorkspaceProfile,
    )
    from customs_assistant.misv.bg415a.job_adapter import build_bg415a_mapping_context_for_job

    j = packet_job()
    j.document_bundle.declaration_facts.parties.exporter = None
    j.bg415a_export_state = Bg415AExportJobState(
        reviewer_profile=Bg415AWorkspaceProfile(
            declarant=Bg415AProfileParty(tin="BGDECL001"), importer=Bg415AProfileParty(tin="BGIMP001")
        )
    )
    _, values, _ = _declaration_context(j)
    assert "BG415A/CUSDEC/EXPORTER/Name" not in values
    assert "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/Name" not in values
    assert build_bg415a_mapping_context_for_job(j).parties is None


def test_explicit_profile_eori_takes_precedence_over_extracted_tin() -> None:
    from customs_assistant.batch.document_intelligence.models import DeclarationFact
    from customs_assistant.misv.bg415a.export_state import Bg415AProfileParty
    from customs_assistant.misv.bg415a.job_adapter import _party
    from customs_assistant.misv.bg415a.models import Bg415APartyRole

    fact = DeclarationFact(
        key="party.importer", category="party", value={"name": "Synthetic importer", "tin": "BGOLD12345"}
    )
    party = _party(Bg415APartyRole.IMPORTER, Bg415AProfileParty(eori="BGNEW12345"), fact)
    assert party.tin is None and party.eori == "BGNEW12345"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("RIVERLINKS Ltd", None),
        ("NORTHSTAR CHEMICAL", None),
        ("SYNTHETIC TOOLS INDUSTRIES", None),
        ("Supplier BG123456789 Road", None),
        ("BG123456789", "BG123456789"),
        ("Supplier EORI: BG123456789", "BG123456789"),
        ("VAT: 123456789", "123456789"),
    ],
)
def test_company_words_never_become_party_identifiers(text: str, expected: str | None) -> None:
    from customs_assistant.misv.bg415a.job_adapter import _identifier_from_text

    assert _identifier_from_text(text) == expected


def test_all_repeated_document_references_are_visible() -> None:
    values = xml_path_values(b"""<BG415A><GOODSSHIPMENT>
      <SupportingDocument><referenceNumber>INV-A</referenceNumber><type>N380</type></SupportingDocument>
      <SupportingDocument><referenceNumber>INV-B</referenceNumber><type>N380</type></SupportingDocument>
    </GOODSSHIPMENT></BG415A>""")
    assert values["BG415A/CUSDEC/GOODSSHIPMENT/SupportingDocument/referenceNumber"] == "INV-A; INV-B"
    assert values["BG415A/CUSDEC/GOODSSHIPMENT/SupportingDocument/type"] == "N380; N380"


def test_review_context_keeps_estimates_out_of_filing_xml() -> None:
    from app.pages.batch_flow.declaration import add_declaration_review_context
    from customs_assistant.batch.document_intelligence.models import DeclarationFact
    from customs_assistant.batch.models import ProcessedLineItem

    j = packet_job()
    j.document_bundle.declaration_facts.invoice.invoice_date = DeclarationFact(
        key="invoice_date",
        category="invoice",
        value={"parsed_date": "2026-01-01", "raw_date": "01.01.2026", "status": "parsed"},
    )
    j.items = [
        ProcessedLineItem(
            line_number=1,
            line_id="a",
            source_line_id="a",
            description="Synthetic resin",
            invoice_value=100,
            currency="EUR",
        )
    ]
    _, values, sources = _declaration_context(j)
    sections = add_declaration_review_context(
        build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources), j
    )
    views = [v for _, group in sections for v in group]
    assert any(v.value == "2026-01-01" and v.source_label for v in views)
    estimate = next(v for v in views if v.status == "estimate")
    assert estimate.value == "EUR 100.00"
    assert estimate.form_key == "value_sheet:1" and not estimate.required
    assert not any("StatisticalValue" in path for path in values)
    assert j.items[0].customs_value is None
    j.items[0].currency = "USD"
    sections = add_declaration_review_context([], j)
    assert not any(v.status == "estimate" for _, group in sections for v in group)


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
    j.bg415a_export_state = Bg415AExportJobState(
        procedure_template=Bg415AProcedureTemplate(additional_procedures=("000", "123"))
    )
    _, values, sources = _declaration_context(j)
    sections = build_declaration_field_views(get_bg415a_field_catalog(), xml_values=values, field_sources=sources)
    assert [v.value for _, group in sections for v in group if v.display_name == "Additional procedure"] == [
        "000", "123",
        "000", "123",
    ]
