"""Shared freight policy tests for valuation flows."""

from __future__ import annotations

from decimal import Decimal

from customs_assistant.valuation.freight_policy import (
    UNSPLIT_FREIGHT_ASSUMPTION_CODE,
    UNSPLIT_FREIGHT_WARNING,
    apply_unsplit_freight_policy,
)


def test_split_freight_policy_preserves_split_amounts() -> None:
    """Split freight keeps both pre-EU and intra-EU amounts."""

    result = apply_unsplit_freight_policy(
        freight_to_eu_border=Decimal("1200"),
        freight_internal_eu=Decimal("300"),
        freight_split_detected=True,
        freight_total=Decimal("1500"),
    )

    assert result.freight_to_eu_border == Decimal("1200")
    assert result.freight_internal_eu == Decimal("300")
    assert result.freight_split_detected is True
    assert result.warnings == []
    assert result.requires_review is False
    assert result.assumption_code is None


def test_unsplit_freight_policy_applies_total_to_border_with_review_assumption() -> None:
    """Lump-sum freight is applied conservatively and flagged for review."""

    result = apply_unsplit_freight_policy(
        freight_to_eu_border=None,
        freight_internal_eu=None,
        freight_split_detected=False,
        freight_total=Decimal("1500"),
    )

    assert result.freight_to_eu_border == Decimal("1500")
    assert result.freight_internal_eu is None
    assert result.freight_split_detected is False
    assert result.warnings == [UNSPLIT_FREIGHT_WARNING]
    assert result.requires_review is True
    assert result.assumption_code == UNSPLIT_FREIGHT_ASSUMPTION_CODE


def test_unsplit_freight_policy_preserves_existing_border_freight() -> None:
    """Manual or explicit border freight is not overwritten by a total."""

    result = apply_unsplit_freight_policy(
        freight_to_eu_border=Decimal("999"),
        freight_internal_eu=None,
        freight_split_detected=False,
        freight_total=Decimal("1500"),
    )

    assert result.freight_to_eu_border == Decimal("999")
    assert result.freight_internal_eu is None
    assert result.warnings == []
    assert result.requires_review is False
    assert result.assumption_code is None


def test_unsplit_freight_policy_ignores_missing_or_zero_total() -> None:
    """No assumption is created when there is no usable freight total."""

    missing = apply_unsplit_freight_policy(
        freight_to_eu_border=None,
        freight_internal_eu=None,
        freight_split_detected=False,
        freight_total=None,
    )
    zero = apply_unsplit_freight_policy(
        freight_to_eu_border=None,
        freight_internal_eu=None,
        freight_split_detected=False,
        freight_total=Decimal("0"),
    )

    assert missing.freight_to_eu_border is None
    assert missing.requires_review is False
    assert zero.freight_to_eu_border is None
    assert zero.requires_review is False
