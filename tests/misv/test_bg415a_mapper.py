from __future__ import annotations

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from customs_assistant.batch.declaration_export import build_declaration_export_package
from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.misv.bg415a.mapper import (
    Bg415ADocumentMapping,
    Bg415AMappingContext,
    Bg415AProcedureMapping,
    map_batch_to_bg415a_draft_declaration,
)
from customs_assistant.misv.bg415a.metadata_profile import load_bg415a_metadata_profile
from customs_assistant.misv.bg415a.models import (
    Bg415ADeliveryTerms,
    Bg415ADocumentGroupType,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"


def test_bg415a_mapper_maps_two_goods_items_in_order() -> None:
    """Normalized BATCH lines become ordered BG415A goods items."""

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=_synthetic_lines(),
        context=_synthetic_context(),
    )

    assert result.declaration is not None
    assert not result.blocking_issues
    goods_items = result.declaration.goods_shipment.goods_items
    assert [item.goods_item_no for item in goods_items] == [1, 2]
    assert [item.line_id for item in goods_items] == ["syn-line-001", "syn-line-002"]
    assert goods_items[0].description == "Synthetic stainless steel fastener kit for machine assembly"
    assert result.declaration.dechea.total_amount_invoiced == Decimal("3350.00")
    assert result.declaration.dechea.total_gross_mass_kg == Decimal("2250.000")
    assert result.declaration.goods_shipment.delivery_terms is not None
    assert result.declaration.goods_shipment.delivery_terms.incoterm == "DAP"


def test_bg415a_mapper_splits_commodity_code() -> None:
    """Ten-digit TARIC candidates split into HS6, CN2, and TARIC2."""

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=[_synthetic_lines()[0]],
        context=_synthetic_context(),
    )

    assert result.declaration is not None
    commodity = result.declaration.goods_shipment.goods_items[0].commodity
    assert commodity.harmonized_system_subheading_code == "731815"
    assert commodity.combined_nomenclature_code == "95"
    assert commodity.taric_code == "00"
    assert commodity.candidate_taric_code == "7318159500"


def test_bg415a_mapper_maps_thousands_separated_decimals() -> None:
    """Comma thousands separators must not corrupt invoice or mass decimals."""

    lines = _synthetic_lines()
    lines[0] = lines[0].model_copy(
        update={
            "value": "1,850.00",
            "gross_mass": "1,250.000",
        }
    )

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=[lines[0]],
        context=_synthetic_context(),
    )

    assert result.declaration is not None
    item = result.declaration.goods_shipment.goods_items[0]
    assert item.invoice_line.value == Decimal("1850.00")
    assert item.measures.gross_mass_kg == Decimal("1250.000")
    assert result.declaration.dechea.total_amount_invoiced == Decimal("1850.00")
    assert result.declaration.dechea.total_gross_mass_kg == Decimal("1250.000")


def test_bg415a_mapper_omits_mixed_currency_invoice_total_with_warning() -> None:
    """Known per-line values remain draftable without inventing a common total."""

    lines = _synthetic_lines()
    lines[1] = lines[1].model_copy(update={"currency": "USD"})

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=lines,
        context=_synthetic_context(),
    )

    assert result.declaration is not None
    assert not result.blocking_issues
    assert result.declaration.dechea.total_amount_invoiced is None
    assert any(
        issue.issue_id == "bg415a_mapper_invoice_total_unavailable"
        and issue.severity == "warning"
        for issue in result.issues
    )


def test_bg415a_mapper_blocks_ambiguous_comma_decimal_values() -> None:
    """Ambiguous comma-only numbers should block instead of being misread."""

    lines = _synthetic_lines()
    lines[0] = lines[0].model_copy(update={"value": "1,850"})

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=[lines[0]],
        context=_synthetic_context(),
    )

    assert result.declaration is None
    assert any(
        issue.field_key == "line.value"
        and issue.line_id == "syn-line-001"
        for issue in result.blocking_issues
    )


def test_bg415a_mapper_preserves_source_line_ids() -> None:
    """Goods items carry normalized line IDs and original source-line provenance."""

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=_synthetic_lines(),
        context=_synthetic_context(),
    )

    assert result.declaration is not None
    first_item = result.declaration.goods_shipment.goods_items[0]
    assert first_item.line_id == "syn-line-001"
    assert "source_line:src-syn-line-001" in first_item.source_references
    assert any("doc_invoice_001" in ref for ref in first_item.source_references)


def test_bg415a_mapper_maps_documents_when_code_and_reference_present() -> None:
    """Customs document groups are emitted only for evidence with code and reference."""

    context = _synthetic_context().model_copy(
        update={
            "document_groups": (
                Bg415ADocumentMapping(
                    line_id="syn-line-001",
                    group_type=Bg415ADocumentGroupType.SUPPORTING_DOCUMENT,
                    type_code="N380",
                    reference="SYN-INV-BG415A-001",
                    document_id="doc_invoice_001",
                    source_references=("fixture:synthetic_batch.json#documents.doc_invoice_001",),
                ),
            )
        }
    )
    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        lines=_synthetic_lines(),
        context=context,
    )

    assert result.declaration is not None
    first_item = result.declaration.goods_shipment.goods_items[0]
    assert len(first_item.supporting_documents) == 1
    assert first_item.supporting_documents[0].type_code == "N380"
    assert first_item.supporting_documents[0].reference == "SYN-INV-BG415A-001"
    assert first_item.supporting_documents[0].document_id == "doc_invoice_001"
    assert result.declaration.goods_shipment.goods_items[1].supporting_documents == ()


def test_bg415a_mapper_reports_missing_required_metadata() -> None:
    """Missing BG415A metadata blocks declaration construction with explicit gaps."""

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=load_bg415a_metadata_profile(None, batch_id="syn-bg415a-batch-001"),
        lines=_synthetic_lines(),
        context=_synthetic_context(),
    )

    assert result.declaration is None
    assert result.blocking_issues
    assert {issue.field_key for issue in result.issues} >= {
        "message_header.sender",
        "declaration_metadata.lodging_office_code",
    }


def test_bg415a_mapper_does_not_mutate_export_package() -> None:
    """Mapping from a DeclarationExportPackage leaves the package untouched."""

    package = build_declaration_export_package(
        declaration_id="syn-bg415a-shipment-001",
        lines=_synthetic_lines(),
    )
    before = deepcopy(package.model_dump())

    result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=_metadata_profile(),
        export_package=package,
        context=_synthetic_context(),
    )

    assert package.model_dump() == before
    assert result.declaration is None
    assert any(issue.field_key == "line.package_type" for issue in result.blocking_issues)


def _metadata_profile():
    result = load_bg415a_metadata_profile(
        _load_fixture("synthetic_metadata.json"),
        batch_id="syn-bg415a-batch-001",
    )
    assert result.profile is not None
    return result.profile


def _synthetic_context() -> Bg415AMappingContext:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = batch["goods_shipment"]
    assert isinstance(goods_shipment, dict)
    items = goods_shipment["goods_items"]
    assert isinstance(items, list)
    delivery_terms = batch["delivery_terms"]
    assert isinstance(delivery_terms, dict)
    procedures = {
        str(item["line_id"]): Bg415AProcedureMapping(
            requested_procedure=str(item["procedure"]["requested"]),
            previous_procedure=str(item["procedure"]["previous"]),
            additional_procedures=tuple(str(code) for code in item["procedure"]["additional"]),
            source_references=(f"fixture:synthetic_batch.json#goods_item.{item['line_id']}.procedure",),
        )
        for item in items
        if isinstance(item, dict) and isinstance(item.get("procedure"), dict)
    }
    return Bg415AMappingContext(
        shipment_id=str(goods_shipment["shipment_id"]),
        lodging_office_country="BG",
        procedure_by_line=procedures,
        delivery_terms=Bg415ADeliveryTerms(
            incoterm=str(delivery_terms["incoterm"]),
            place=str(delivery_terms["place"]),
            country=str(delivery_terms["country"]),
            source_references=("fixture:synthetic_batch.json#delivery_terms",),
        ),
        source_references=("fixture:bg415a_synthetic_standard_import_h1",),
    )


def _synthetic_lines() -> list[NormalizedDeclarationLine]:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = batch["goods_shipment"]
    assert isinstance(goods_shipment, dict)
    items = goods_shipment["goods_items"]
    assert isinstance(items, list)
    lines: list[NormalizedDeclarationLine] = []
    for item in items:
        assert isinstance(item, dict)
        commodity = item["commodity"]
        measures = item["measures"]
        package = item["packages"][0]
        invoice_line = item["invoice_line"]
        origin = item["origin"]
        assert isinstance(commodity, dict)
        assert isinstance(measures, dict)
        assert isinstance(package, dict)
        assert isinstance(invoice_line, dict)
        assert isinstance(origin, dict)
        line_id = str(item["line_id"])
        lines.append(
            NormalizedDeclarationLine(
                line_id=line_id,
                source_line_id=f"src-{line_id}",
                description=str(item["description"]),
                quantity=float(str(invoice_line["quantity"])),
                unit=str(invoice_line["quantity_unit"]),
                net_mass=str(measures["net_mass_kg"]),
                gross_mass=str(measures["gross_mass_kg"]),
                package_count=str(package["count"]),
                package_type=str(package["type"]),
                value=str(invoice_line["value"]),
                currency=str(invoice_line["currency"]),
                origin_country=str(origin["country"]),
                hs_code=str(commodity["candidate_taric_code"]),
                document_references=[
                    DeclarationDocumentReference(
                        source_document="doc_invoice_001",
                        field_path="invoice_line.value",
                        page_number=1,
                    ),
                    DeclarationDocumentReference(
                        source_document="doc_packing_001",
                        field_path="measures.gross_mass_kg",
                        page_number=3,
                    ),
                ],
            )
        )
    return lines


def _load_fixture(name: str) -> dict[str, object]:
    with (FIXTURE_DIR / name).open(encoding="utf-8") as fixture_file:
        payload = json.load(fixture_file)
    assert isinstance(payload, dict)
    return payload
