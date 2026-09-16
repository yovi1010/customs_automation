"""Promote goods-line quantities into empty package mass and count slots."""

from __future__ import annotations

from customs_assistant.batch.document_intelligence.measurement_promotion import (
    has_commercial_measurement,
    promote_measurement_families,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    GoodsDeclarationFacts,
    PackageDeclarationFacts,
)


def _anchor(document: str, key: str, excerpt: str) -> DeclarationSourceAnchor:
    return DeclarationSourceAnchor(
        source_document=document,
        field_path=key,
        excerpt=excerpt,
        page_number=1,
        confidence=0.9,
    )


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: object,
    *,
    document: str = "invoice.pdf",
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[_anchor(document, key, f"{key} {value}")],
    )


def _line(
    *,
    quantity: str,
    unit: str,
    line_id: str = "goods-001",
) -> DeclarationGoodsLine:
    return DeclarationGoodsLine(
        line_id=line_id,
        quantity=_fact(f"goods.{line_id}.quantity", DeclarationFactCategory.GOODS, quantity),
        unit=_fact(f"goods.{line_id}.unit", DeclarationFactCategory.GOODS, unit),
    )


def test_mass_quantity_fills_empty_net_weight() -> None:
    """Invoice MT quantity becomes net mass in kilograms when packing mass is absent."""

    facts = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(lines=[_line(quantity="23.375", unit="MT")])
    )
    promote_measurement_families(facts)

    assert facts.packages.net_weight is not None
    assert str(facts.packages.net_weight.value) == "23375 kg"
    assert "Promoted from commercial quantity" in facts.packages.net_weight.notes
    assert facts.packages.gross_weight is None
    assert facts.packages.package_count is None


def test_mass_total_preserves_all_row_sources() -> None:
    from customs_assistant.batch.document_intelligence.models import FieldValueOrigin
    facts = DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=[
        _line(quantity="1000", unit="KG", line_id="one"),
        _line(quantity="2000", unit="KG", line_id="two"),
    ]))
    promote_measurement_families(facts)
    assert facts.packages.net_weight.value_origin == FieldValueOrigin.CALCULATED
    assert len(facts.packages.net_weight.anchors) == 2


def test_incomplete_mass_rows_do_not_become_a_shipment_total() -> None:
    facts = DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=[
        _line(quantity="1000", unit="KG"), DeclarationGoodsLine(line_id="missing"),
    ]))
    promote_measurement_families(facts)
    assert facts.packages.net_weight is None


def test_count_quantity_does_not_become_net_weight() -> None:
    """Piece quantities stay on the goods line and never fill kg."""

    facts = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(lines=[_line(quantity="100", unit="PCS")])
    )
    promote_measurement_families(facts)

    assert facts.packages.net_weight is None
    assert facts.packages.gross_weight is None
    assert facts.packages.package_count is None
    assert has_commercial_measurement(facts) is True


def test_package_quantity_fills_empty_count_not_mass() -> None:
    """Bags become package count/type, not net weight."""

    facts = DeclarationFactBundle(
        goods=GoodsDeclarationFacts(lines=[_line(quantity="935", unit="BAGS")])
    )
    promote_measurement_families(facts)

    assert facts.packages.package_count is not None
    assert str(facts.packages.package_count.value) == "935"
    assert facts.packages.package_type is not None
    assert str(facts.packages.package_type.value) == "BAGS"
    assert facts.packages.net_weight is None


def test_existing_packing_list_mass_is_not_overwritten() -> None:
    """A packing-list net weight wins over an invoice MT quantity."""

    facts = DeclarationFactBundle(
        packages=PackageDeclarationFacts(
            net_weight=_fact(
                "package.net_weight",
                DeclarationFactCategory.PACKAGE,
                "23375 kg",
                document="packing_list.pdf",
            )
        ),
        goods=GoodsDeclarationFacts(lines=[_line(quantity="23.375", unit="MT")]),
    )
    promote_measurement_families(facts)

    assert str(facts.packages.net_weight.value) == "23375 kg"
    assert facts.packages.net_weight.anchors[0].source_document == "packing_list.pdf"
    assert facts.packages.net_weight.notes == ""


def test_empty_packet_has_no_commercial_measurement() -> None:
    """A bundle with neither line quantity nor package mass is incomplete."""

    facts = DeclarationFactBundle()
    promote_measurement_families(facts)
    assert has_commercial_measurement(facts) is False
    assert facts.packages.net_weight is None
