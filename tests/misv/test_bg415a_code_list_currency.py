from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from customs_assistant.misv.bg415a.business_rules import (
    CodeListSnapshot,
    ConformanceStatus,
    evaluate_bg415a_business_rules,
)
from customs_assistant.misv.bg415a.models import Bg415ADraftDeclaration
from tests.misv.test_bg415a_models import _synthetic_declaration_payload

NOW = datetime(2026, 7, 12, tzinfo=UTC)


def _evaluate(snapshot: CodeListSnapshot | None, *, expected_version: str | None = None) -> ConformanceStatus:
    declaration = Bg415ADraftDeclaration.model_validate(_synthetic_declaration_payload())
    results = evaluate_bg415a_business_rules(
        declaration,
        currency_codes=snapshot,
        evaluated_at=NOW,
        expected_currency_version=expected_version,
    )
    return next(result.status for result in results if result.rule_id == "BG415A.BR.CURRENCY.001")


def _snapshot(
    values: frozenset[str], *, valid_until: datetime | None = None, availability: str = "available"
) -> CodeListSnapshot:
    return CodeListSnapshot.build(
        list_id="currency",
        version="synthetic-v1",
        retrieved_at=NOW - timedelta(hours=1),
        valid_until=valid_until or NOW + timedelta(days=1),
        values=values,
        source_reference="synthetic offline code list",
        availability=availability,
    )


def test_currency_current_stale_unavailable_and_mismatch() -> None:
    assert _evaluate(_snapshot(frozenset({"EUR"}))) is ConformanceStatus.PASSED
    assert _evaluate(_snapshot(frozenset({"USD"}))) is ConformanceStatus.FAILED
    assert (
        _evaluate(_snapshot(frozenset({"EUR"}), valid_until=NOW - timedelta(seconds=1)))
        is ConformanceStatus.NOT_CHECKED
    )
    assert _evaluate(_snapshot(frozenset(), availability="unavailable")) is ConformanceStatus.NOT_CHECKED
    assert _evaluate(None) is ConformanceStatus.NOT_CHECKED


def test_currency_future_wrong_pin_and_tamper_are_rejected() -> None:
    future = _snapshot(frozenset({"EUR"})).model_copy(update={"retrieved_at": NOW + timedelta(seconds=1)})
    wrong_id = _snapshot(frozenset({"EUR"})).model_copy(update={"list_id": "not-currency"})
    current = _snapshot(frozenset({"EUR"}))

    assert _evaluate(future) is ConformanceStatus.NOT_CHECKED
    assert _evaluate(wrong_id) is ConformanceStatus.NOT_CHECKED
    assert _evaluate(current, expected_version="other-version") is ConformanceStatus.NOT_CHECKED
    with pytest.raises(ValueError, match="digest"):
        CodeListSnapshot.model_validate(
            {**current.model_dump(), "values": ["USD"], "content_sha256": current.content_sha256}
        )
