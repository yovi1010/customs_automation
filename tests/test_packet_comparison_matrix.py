"""Tests for the packet comparison matrix powering the diffs screen."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence import (
    DeclarationFact,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
)
from customs_assistant.batch.document_intelligence.packet_comparison import (
    ComparisonFieldStatus,
    PacketComparisonMatrix,
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)
from tests.fixtures.golden_packet_fixtures import build_happy_path_golden_packet


def _happy_bundle() -> DocumentBundle:
    return build_happy_path_golden_packet().document_bundle.model_copy(deep=True)


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    source_document: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                field_path=key,
                excerpt=f"Synthetic evidence for {key}: {value}",
                page_number=1,
                confidence=0.9,
            )
        ],
    )


def _field(matrix: PacketComparisonMatrix, field_key: str):
    return next(field for field in matrix.fields if field.field_key == field_key)


_EXPERT_CHECKLIST_KEYS = (
    "party.seller",
    "party.buyer",
    "goods.description",
    "transport.vessel_or_vehicle",
    "incoterm.code",
    "invoice.total_amount",
    "package.gross_weight",
    "package.net_weight",
    "country.origin_country",
)


def test_matrix_covers_expert_document_packet_checklist() -> None:
    """The matrix always exposes the broker's nine cross-document fields."""

    matrix = build_packet_comparison_matrix(_happy_bundle())

    keys = [field.field_key for field in matrix.fields]
    for field_key in _EXPERT_CHECKLIST_KEYS:
        assert field_key in keys


def test_matrix_line_scoped_goods_descriptions_count_as_the_checklist_field() -> None:
    """Goods-line description facts feed the expert checklist description row."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, "goods.description")
    assert field.status == ComparisonFieldStatus.MATCH
    assert field.agreed_value


def test_matrix_happy_packet_has_no_mismatches() -> None:
    """A consistent packet produces matches and missing-optional rows only."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)

    assert matrix.mismatch_count == 0
    assert matrix.mismatched_fields == []
    seller = _field(matrix, "party.seller")
    assert seller.status == ComparisonFieldStatus.MATCH
    assert seller.agreed_value
    incoterm = _field(matrix, "incoterm.code")
    assert incoterm.status == ComparisonFieldStatus.MATCH
    assert incoterm.agreed_value == "DAP"


def test_matrix_orders_fields_deterministically() -> None:
    """Field order is stable across repeated builds."""

    bundle = _happy_bundle()

    first = build_packet_comparison_matrix(bundle)
    second = build_packet_comparison_matrix(bundle)

    assert [field.field_key for field in first.fields] == [
        field.field_key for field in second.fields
    ]
    assert first.model_dump() == second.model_dump()


def test_matrix_weight_mismatch_produces_options_with_suggestion() -> None:
    """Conflicting gross weights become a mismatch with a suggested option."""

    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "25680 kg",
                "synthetic_invoice.pdf",
            ),
            _fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "25680 kg",
                "synthetic_packing_list.pdf",
            ),
            _fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "24000 kg",
                "synthetic_cmr.pdf",
            ),
        ]
    )
    consistency = PacketConsistencyReviewer().review(bundle)

    matrix = build_packet_comparison_matrix(bundle, consistency_report=consistency)

    field = _field(matrix, "package.gross_weight")
    assert field.status == ComparisonFieldStatus.MISMATCH
    assert "weight_mismatch:gross_weight" in field.issue_ids
    assert len(field.options) == 2
    suggested = next(option for option in field.options if option.suggested)
    # Two documents support 25680, only one supports 24000.
    assert suggested.value_text == "25680 kg"
    assert suggested.source_documents == [
        "synthetic_invoice.pdf",
        "synthetic_packing_list.pdf",
    ]
    assert field.suggested_option_id == suggested.option_id
    assert field.options[0].suggested is True


def test_matrix_party_name_variants_do_not_mismatch() -> None:
    """Short and full legal party names group into one identity."""

    bundle = _happy_bundle()
    bundle.declaration_facts.parties.seller.value = "Anatolia Chemicals A.S."
    bundle.declaration_facts.alternatives.append(
        _fact(
            "party.exporter",
            DeclarationFactCategory.PARTY,
            "ANATOLIA CHEMICALS",
            "synthetic_atr.pdf",
        )
    )

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, "party.seller")
    assert field.status == ComparisonFieldStatus.MATCH


def test_matrix_missing_insurance_is_reported_not_blocking() -> None:
    """Missing optional insurance appears as a missing, not required, row."""

    bundle = _happy_bundle()

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, "valuation.insurance_amount")
    assert field.status == ComparisonFieldStatus.MISSING
    assert field.required is False
    assert field in matrix.missing_fields


def test_matrix_selected_value_round_trips() -> None:
    """Reviewer selections are carried on the matrix projection."""

    bundle = _happy_bundle()
    bundle.declaration_facts.alternatives.extend(
        [
            _fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "25680 kg",
                "synthetic_packing_list.pdf",
            ),
            _fact(
                "package.gross_weight",
                DeclarationFactCategory.PACKAGE,
                "24000 kg",
                "synthetic_cmr.pdf",
            ),
        ]
    )

    matrix = build_packet_comparison_matrix(
        bundle,
        selected_values={"package.gross_weight": "25680 kg"},
    )

    field = _field(matrix, "package.gross_weight")
    assert field.status == ComparisonFieldStatus.MISMATCH
    assert field.selected_value == "25680 kg"


def test_matrix_description_variants_stay_matched_without_semantic_issue() -> None:
    """Free-text description wording differences alone do not force a choice."""

    bundle = _happy_bundle()
    line = bundle.declaration_facts.goods.lines[0]
    assert line.description is not None
    bundle.declaration_facts.alternatives.append(
        _fact(
            "goods.description",
            DeclarationFactCategory.GOODS,
            f"{line.description.value} (restated)",
            "synthetic_packing_list.pdf",
        )
    )

    matrix = build_packet_comparison_matrix(bundle)

    field = _field(matrix, "goods.description")
    assert field.status == ComparisonFieldStatus.MATCH


def test_matrix_json_round_trip() -> None:
    """The matrix is a stable serializable contract."""

    bundle = _happy_bundle()
    matrix = build_packet_comparison_matrix(bundle)

    rehydrated = PacketComparisonMatrix.model_validate_json(matrix.model_dump_json())

    assert rehydrated == matrix
