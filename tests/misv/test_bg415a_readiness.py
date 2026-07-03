from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from customs_assistant.batch.declaration_lines import (
    DeclarationDocumentReference,
    NormalizedDeclarationLine,
)
from customs_assistant.misv.bg415a.mapper import (
    Bg415AMappingContext,
    Bg415AMappingResult,
    Bg415AProcedureMapping,
    map_batch_to_bg415a_draft_declaration,
)
from customs_assistant.misv.bg415a.metadata_profile import (
    build_missing_metadata_profile_result,
    load_bg415a_metadata_profile,
)
from customs_assistant.misv.bg415a.readiness import (
    Bg415AReadinessIssue,
    Bg415AReadinessIssueSeverity,
    Bg415AReadinessIssueStatus,
    Bg415AReadinessResult,
    Bg415AReadinessStatus,
    evaluate_bg415a_readiness,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "bg415a"
BATCH_ID = "syn-bg415a-batch-001"


def test_bg415a_readiness_blocks_missing_message_header() -> None:
    """Missing BG415A message header metadata blocks draft XML generation."""

    mapping_result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=build_missing_metadata_profile_result(
            batch_id=BATCH_ID,
            missing_field_keys=("message_header.sender",),
        )
    )

    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)

    _assert_blocked(readiness)
    issue = _issue_by_field(readiness, "BG415A/Sender")
    assert issue.issue_id == "bg415a_mapper_bg415a_metadata_missing_sender"
    assert issue.status == Bg415AReadinessIssueStatus.BLOCKED
    _assert_issue_contract(issue)


def test_bg415a_readiness_blocks_missing_importer() -> None:
    """A mapper-level missing importer issue remains blocking in readiness."""

    metadata = _load_fixture("synthetic_metadata.json")
    party_metadata = _require_dict(metadata["party_metadata"])
    party_metadata.pop("importer_tin")

    mapping_result = _mapping_result(metadata=metadata)

    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)

    _assert_blocked(readiness)
    issue = _issue_by_field(readiness, "BG415A/CUSDEC/GOODSSHIPMENT/IMPORTER/TIN")
    assert issue.issue_id == "bg415a_mapper_missing_importer_tin"
    assert issue.status_impact == Bg415AReadinessStatus.BLOCKED
    _assert_issue_contract(issue)


def test_bg415a_readiness_blocks_missing_lodging_office() -> None:
    """Missing lodging office metadata blocks draft XML generation."""

    mapping_result = map_batch_to_bg415a_draft_declaration(
        metadata_profile=build_missing_metadata_profile_result(
            batch_id=BATCH_ID,
            missing_field_keys=("declaration_metadata.lodging_office_code",),
        )
    )

    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)

    _assert_blocked(readiness)
    issue = _issue_by_field(readiness, "BG415A/CUSDEC/LODGINGOFFICE/CustOfficeCode")
    assert issue.issue_id == "bg415a_mapper_bg415a_metadata_missing_lodging_office"
    assert issue.severity == Bg415AReadinessIssueSeverity.BLOCKING
    _assert_issue_contract(issue)


def test_bg415a_readiness_blocks_invalid_commodity_code() -> None:
    """Invalid commodity code splits are surfaced as blocking mapper issues."""

    lines = _synthetic_lines()
    lines[0] = lines[0].model_copy(update={"hs_code": "73181595"})
    mapping_result = _mapping_result(lines=lines)

    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)

    _assert_blocked(readiness)
    issue = _issue_by_field(
        readiness,
        "BG415A/CUSDEC/GOODSSHIPMENT/GOODITEM/Commodity/CommodityCode",
    )
    assert issue.line_id == "syn-line-001"
    assert issue.issue_id == "bg415a_mapper_missing_syn-line-001_line_commodity_code"
    _assert_issue_contract(issue)


def test_bg415a_readiness_blocks_non_positive_gross_mass() -> None:
    """RBG198 blocks populated gross mass values that are not greater than zero."""

    lines = _synthetic_lines()
    lines[0] = lines[0].model_copy(update={"gross_mass": "0"})
    mapping_result = _mapping_result(lines=lines)
    assert mapping_result.declaration is not None

    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)

    _assert_blocked(readiness)
    issue = _issue_by_id(readiness, "bg415a_readiness_non_positive_gross_mass_syn_line_001")
    assert issue.field_path.endswith("GOODSMEASURE/GrossMassKg")
    assert issue.source_reference == "rule:RBG198"
    assert issue.line_id == "syn-line-001"
    _assert_issue_contract(issue)


def test_bg415a_readiness_warns_when_taric_currentness_not_checked() -> None:
    """TARIC/NTM currentness remains an explicit needs-review not-checked issue."""

    readiness = evaluate_bg415a_readiness(mapping_result=_mapping_result())

    issue = _issue_by_id(readiness, "bg415a_taric_ntm_not_checked")
    assert readiness.status == Bg415AReadinessStatus.NEEDS_REVIEW
    assert readiness.requires_acknowledgement is True
    assert issue.severity == Bg415AReadinessIssueSeverity.NEEDS_REVIEW
    assert issue.status == Bg415AReadinessIssueStatus.NOT_CHECKED
    assert issue.status_impact == Bg415AReadinessStatus.NEEDS_REVIEW
    _assert_issue_contract(issue)


def test_bg415a_readiness_surfaces_unimplemented_workbook_rules() -> None:
    """Workbook-dependent rules are visible instead of being treated as passed."""

    readiness = evaluate_bg415a_readiness(mapping_result=_mapping_result())

    issue = _issue_by_id(readiness, "bg415a_workbook_dependent_rules_not_checked")
    assert issue.status == Bg415AReadinessIssueStatus.NOT_CHECKED
    assert issue.status_impact == Bg415AReadinessStatus.NEEDS_REVIEW
    assert "EO_Messages_5.07.xlsx" in issue.source_reference
    _assert_issue_contract(issue)


def test_bg415a_readiness_reaches_ready_or_review_for_fixture() -> None:
    """Complete synthetic fixture reaches review-only local draft generation readiness."""

    expected = _load_fixture("expected_readiness_ready_or_review.json")
    expected_readiness = _require_dict(expected["readiness"])
    mapping_result = _mapping_result()

    readiness = evaluate_bg415a_readiness(mapping_result=mapping_result)
    repeated = evaluate_bg415a_readiness(mapping_result=mapping_result)

    assert readiness.status == expected_readiness["status"]
    assert readiness.draft_xml_generation_status == expected_readiness["draft_xml_generation_status"]
    assert readiness.can_generate_xml is True
    assert readiness.can_generate_draft_xml is expected_readiness["can_generate_draft_xml"]
    assert readiness.can_submit is expected_readiness["can_submit"]
    assert readiness.review_required is expected_readiness["review_required"]
    assert readiness.requires_acknowledgement is True
    assert not readiness.blocking_issues
    assert _issue_by_id(readiness, "bg415a_taric_ntm_not_checked")
    assert readiness.model_dump(mode="json") == repeated.model_dump(mode="json")


def _mapping_result(
    *,
    metadata: dict[str, Any] | None = None,
    lines: list[NormalizedDeclarationLine] | None = None,
) -> Bg415AMappingResult:
    metadata_result = load_bg415a_metadata_profile(
        metadata or _load_fixture("synthetic_metadata.json"),
        batch_id=BATCH_ID,
    )
    assert metadata_result.profile is not None
    return map_batch_to_bg415a_draft_declaration(
        metadata_profile=metadata_result.profile,
        lines=lines or _synthetic_lines(),
        context=_synthetic_context(),
    )


def _synthetic_context() -> Bg415AMappingContext:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = _require_dict(batch["goods_shipment"])
    items = _require_list(goods_shipment["goods_items"])
    procedures = {
        str(item["line_id"]): Bg415AProcedureMapping(
            requested_procedure=str(_require_dict(item["procedure"])["requested"]),
            previous_procedure=str(_require_dict(item["procedure"])["previous"]),
            additional_procedures=tuple(
                str(code) for code in _require_list(_require_dict(item["procedure"])["additional"])
            ),
            source_references=(f"fixture:synthetic_batch.json#goods_item.{item['line_id']}.procedure",),
        )
        for item in map(_require_dict, items)
    }
    return Bg415AMappingContext(
        shipment_id=str(goods_shipment["shipment_id"]),
        procedure_by_line=procedures,
        source_references=("fixture:bg415a_synthetic_standard_import_h1",),
    )


def _synthetic_lines() -> list[NormalizedDeclarationLine]:
    batch = _load_fixture("synthetic_batch.json")
    goods_shipment = _require_dict(batch["goods_shipment"])
    lines: list[NormalizedDeclarationLine] = []
    for item in map(_require_dict, _require_list(goods_shipment["goods_items"])):
        commodity = _require_dict(item["commodity"])
        measures = _require_dict(item["measures"])
        package = _require_dict(_require_list(item["packages"])[0])
        invoice_line = _require_dict(item["invoice_line"])
        origin = _require_dict(item["origin"])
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


def _assert_blocked(readiness: Bg415AReadinessResult) -> None:
    assert readiness.status == Bg415AReadinessStatus.BLOCKED
    assert readiness.draft_xml_generation_status == "blocked"
    assert readiness.can_generate_xml is False
    assert readiness.can_generate_draft_xml is False
    assert readiness.requires_acknowledgement is False
    assert readiness.blocking_issues


def _assert_issue_contract(issue: Bg415AReadinessIssue) -> None:
    assert issue.issue_id
    assert issue.severity
    assert issue.status_impact
    assert issue.field_path
    assert issue.source_reference
    assert issue.message
    assert issue.suggested_reviewer_action
    assert isinstance(issue.source_provenance, tuple)


def _issue_by_id(readiness: Bg415AReadinessResult, issue_id: str) -> Bg415AReadinessIssue:
    for issue in readiness.issues:
        if issue.issue_id == issue_id:
            return issue
    raise AssertionError(f"Missing readiness issue: {issue_id}")


def _issue_by_field(readiness: Bg415AReadinessResult, field_path: str) -> Bg415AReadinessIssue:
    for issue in readiness.issues:
        if issue.field_path == field_path:
            return issue
    raise AssertionError(f"Missing readiness issue for field: {field_path}")


def _load_fixture(name: str) -> dict[str, Any]:
    fixture_path = FIXTURE_DIR / name
    with fixture_path.open(encoding="utf-8") as fixture_file:
        payload = json.load(fixture_file)
    assert isinstance(payload, dict)
    return payload


def _require_dict(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return value


def _require_list(value: object) -> list[Any]:
    assert isinstance(value, list)
    return value
