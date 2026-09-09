"""Place goods-line quantities into package slots by measurement family."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    FieldValueOrigin,
)
from customs_assistant.core.measurement_units import (
    COMMERCIAL_FAMILIES,
    MeasurementFamily,
    canonical_unit,
    classify_unit,
    format_kg,
    parse_amount,
    to_kg,
)

_PROMOTION_NET_NOTE = "Promoted from commercial quantity."
_PROMOTION_PACKAGE_NOTE = "Promoted from commercial package quantity."


def _fact_text(fact: DeclarationFact | None) -> str:
    if fact is None or fact.value is None:
        return ""
    return str(fact.value).strip()


def _line_unit_text(line: DeclarationGoodsLine) -> str:
    unit = _fact_text(line.unit)
    if unit:
        return unit
    return _fact_text(line.quantity)


def _line_family(line: DeclarationGoodsLine) -> MeasurementFamily:
    return classify_unit(_line_unit_text(line))


def _copy_anchors(
    source: DeclarationFact | None,
    *,
    field_path: str,
) -> list[DeclarationSourceAnchor]:
    if source is None or not source.anchors:
        return [
            DeclarationSourceAnchor(
                source_document="bundle",
                field_path=field_path,
                excerpt=_PROMOTION_NET_NOTE,
            )
        ]
    copied: list[DeclarationSourceAnchor] = []
    for anchor in source.anchors:
        copied.append(
            anchor.model_copy(
                update={"field_path": field_path},
                deep=True,
            )
        )
    return copied


def _promoted_fact(
    *,
    key: str,
    label: str,
    value: str,
    source: DeclarationFact | None,
    notes: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.PACKAGE,
        value=value,
        label=label,
        confidence=source.confidence if source is not None else 0.68,
        anchors=_copy_anchors(source, field_path=key),
        material=True,
        requires_confirmation=True,
        notes=notes,
        value_origin=FieldValueOrigin.CALCULATED,
    )


def has_commercial_measurement(facts: DeclarationFactBundle) -> bool:
    """Return whether the packet has a usable commercial quantity or mass.

    Args:
        facts: Reconciled declaration fact bundle.

    Returns:
        True when a goods-line mass/count/volume quantity exists or a package
        mass/count fact is already populated.
    """

    packages = facts.packages
    if (
        packages.net_weight is not None
        or packages.gross_weight is not None
        or packages.package_count is not None
    ):
        return True
    for line in facts.goods.lines:
        if _line_family(line) in COMMERCIAL_FAMILIES and parse_amount(
            line.quantity.value if line.quantity is not None else None
        ) is not None:
            return True
    return False


def promote_measurement_families(facts: DeclarationFactBundle) -> None:
    """Fill empty package mass/count slots from goods-line quantities.

    Mass-family line quantities become ``package.net_weight`` in kilograms when
    that slot is empty. Package-family quantities become ``package.package_count``
    (and type) when empty. Count and volume never write into mass.

    Args:
        facts: Declaration fact bundle mutated in place.
    """

    mass_total = Decimal("0")
    mass_source: DeclarationFact | None = None
    mass_found = False
    mass_sources: list[DeclarationFact] = []
    package_total = Decimal("0")
    package_source: DeclarationFact | None = None
    package_types: set[str] = set()

    for line in facts.goods.lines:
        family = _line_family(line)
        quantity = line.quantity
        if quantity is None:
            continue
        unit_text = _line_unit_text(line)
        if family is MeasurementFamily.MASS:
            kilograms = to_kg(quantity.value, unit_text)
            if kilograms is None:
                continue
            mass_total += kilograms
            mass_found = True
            mass_sources.append(quantity)
            if mass_source is None:
                mass_source = quantity
            continue
        if family is MeasurementFamily.PACKAGES:
            amount = parse_amount(quantity.value)
            if amount is None:
                continue
            package_total += amount
            package_types.add(canonical_unit(unit_text))
            if package_source is None:
                package_source = quantity

    if mass_found and len(mass_sources) == len(facts.goods.lines) and facts.packages.net_weight is None:
        facts.packages.net_weight = _promoted_fact(
            key="package.net_weight",
            label="Net weight",
            value=format_kg(mass_total),
            source=mass_source,
            notes=_PROMOTION_NET_NOTE,
        )
        facts.packages.net_weight.anchors = [
            anchor
            for source in mass_sources
            for anchor in _copy_anchors(source, field_path="package.net_weight")
        ]
        facts.packages.net_weight.confidence = min(source.confidence for source in mass_sources)

    if package_source is not None and facts.packages.package_count is None:
        count_text = format(package_total.normalize(), "f")
        if "." in count_text:
            count_text = count_text.rstrip("0").rstrip(".")
        facts.packages.package_count = _promoted_fact(
            key="package.package_count",
            label="Package count",
            value=count_text or "0",
            source=package_source,
            notes=_PROMOTION_PACKAGE_NOTE,
        )
        if facts.packages.package_type is None and len(package_types) == 1:
            package_type = next(iter(package_types))
            facts.packages.package_type = _promoted_fact(
                key="package.package_type",
                label="Package type",
                value=package_type,
                source=package_source,
                notes=_PROMOTION_PACKAGE_NOTE,
            )
