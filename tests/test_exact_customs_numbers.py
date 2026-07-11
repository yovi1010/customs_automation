"""Exact locale-aware customs number contract tests."""

from __future__ import annotations

import warnings
from decimal import Decimal

import pytest

from customs_assistant.batch.document_intelligence.models import GoodsLineCandidate
from customs_assistant.core.observations import ExactCustomsNumber


@pytest.mark.parametrize(
    ("token", "locale", "expected"),
    [
        ("1.234,56", "de-DE", Decimal("1234.56")),
        ("1,234.56", "en-US", Decimal("1234.56")),
        ("1 234,560", "bg-BG", Decimal("1234.560")),
        ("1'234.56", "de-CH", Decimal("1234.56")),
        ("-118,80", "bg-BG", Decimal("-118.80")),
        ("(118.80)", "en-US", Decimal("-118.80")),
        ("0.123456789", "en-US", Decimal("0.123456789")),
    ],
)
def test_exact_number_parsing(token: str, locale: str, expected: Decimal) -> None:
    number = ExactCustomsNumber.parse(token, locale=locale, currency="EUR")

    assert number.value == expected
    assert number.canonical == format(expected, "f")
    assert number.scale == max(-expected.as_tuple().exponent, 0)
    assert number.raw_token == token


def test_ambiguous_form_requires_review() -> None:
    number = ExactCustomsNumber.parse("1,234", locale=None)

    assert number.value is None
    assert number.ambiguous is True
    assert number.requires_review is True


def test_currency_mismatch_and_explicit_rounding() -> None:
    number = ExactCustomsNumber.parse("12.345", locale="en-US", currency="USD")
    rounded = number.quantize(Decimal("0.01"), currency="EUR")

    assert rounded.value == Decimal("12.35")
    assert rounded.currency_mismatch is True
    assert rounded.rounding_applied is True


def test_legacy_float_migration_warns_without_logging_value() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        number = ExactCustomsNumber.from_legacy_float(0.1, currency="EUR")

    assert number.value == Decimal("0.1")
    assert len(caught) == 1
    assert "legacy binary float" in str(caught[0].message)
    assert "0.1" not in str(caught[0].message)


def test_legacy_goods_line_float_serializes_exact_contract() -> None:
    line = GoodsLineCandidate.model_validate({"description": "Synthetic goods", "value": 0.1, "currency": "EUR"})

    payload = line.model_dump(mode="json")
    assert payload["exact_value"]["canonical"] == "0.1"
    assert payload["exact_value"]["value"] == "0.1"
