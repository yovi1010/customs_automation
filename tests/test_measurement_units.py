"""Unit-family lexicon: aliases, conversion, and no-guess unknowns."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.core.measurement_units import (
    MeasurementFamily,
    canonical_unit,
    classify_unit,
    format_kg,
    to_kg,
)


def test_mass_aliases_classify_and_convert() -> None:
    """Kilogram and metric-ton tokens are mass and convert to kg."""

    assert classify_unit("KGS") is MeasurementFamily.MASS
    assert classify_unit("kgm") is MeasurementFamily.MASS
    assert canonical_unit("KGS") == "KG"
    assert to_kg("23.375", "MT") == Decimal("23375")
    assert to_kg(Decimal("23.375"), "tonnes") == Decimal("23375")
    assert format_kg(Decimal("23375")) == "23375 kg"
    assert to_kg("1000", "G") == Decimal("1")


def test_count_aliases_never_convert_to_kg() -> None:
    """Piece units are count and must not become a mass."""

    assert classify_unit("PCS") is MeasurementFamily.COUNT
    assert classify_unit("pieces") is MeasurementFamily.COUNT
    assert canonical_unit("PCE") == "PCS"
    assert to_kg("100", "PCS") is None
    assert to_kg("100", "units") is None


def test_package_and_volume_families() -> None:
    """Bags/colli are packages; litres are volume; neither converts to kg."""

    assert classify_unit("935 BAGS") is MeasurementFamily.PACKAGES
    assert canonical_unit("colli") == "COLLI"
    assert classify_unit("L") is MeasurementFamily.VOLUME
    assert classify_unit("m3") is MeasurementFamily.VOLUME
    assert to_kg("935", "BAGS") is None
    assert to_kg("200", "L") is None


def test_unknown_unit_is_not_guessed() -> None:
    """Tokens outside the lexicon stay unknown and do not convert."""

    assert classify_unit("XYZ") is MeasurementFamily.UNKNOWN
    assert classify_unit("CT") is MeasurementFamily.UNKNOWN
    assert canonical_unit("XYZ") == ""
    assert to_kg("10", "XYZ") is None
    assert to_kg("10", "") is None
    assert to_kg(None, "KG") is None
