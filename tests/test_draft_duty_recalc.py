"""Duty percent lookup and amount calc after draft TARIC/origin edits."""

from __future__ import annotations

from datetime import date

import pytest

from customs_assistant.batch.draft_duty import (
    apply_looked_up_duty_rate,
    apply_manual_duty_percent,
    parse_duty_percent,
    recalculate_line_duty_amount,
    refresh_line_duty_from_taric,
)
from customs_assistant.batch.duty_treatment import (
    EU_ORIGIN_NO_IMPORT_DUTY,
    EU_TR_CUSTOMS_UNION_ATR,
    PREFERENTIAL_AGREEMENT,
)
from customs_assistant.batch.models import (
    BatchReviewerOverrideRecord,
    ItemStatus,
    ProcessedLineItem,
)
from customs_assistant.batch.origin_precedence import apply_effective_origin
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.core.duty_service import (
    DutyResult,
    TaricConditionEvidenceInput,
    TaricDutyLookupOutcome,
    TaricDutyMeasure,
)


def _item(**overrides: object) -> ProcessedLineItem:
    payload: dict[str, object] = {
        "line_number": 1,
        "description": "HDPE pipe",
        "taric_code": "3917219000",
        "origin_country": "DE",
        "customs_value": 25712.50,
        "currency": "EUR",
        "status": ItemStatus.SUCCESS,
    }
    payload.update(overrides)
    return ProcessedLineItem(**payload)


class _FakeDutyService:
    def __init__(
        self,
        result: DutyResult | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.result = result if result is not None else DutyResult(rate=6.5, source="taric")
        self.error = error
        self.calls: list[tuple[str, str]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        language: str | None = None,
        reference_date: date | str | None = None,
        condition_evidence: TaricConditionEvidenceInput | None = None,
    ) -> DutyResult:
        _ = language, reference_date, condition_evidence
        self.calls.append((taric_code, origin_country))
        if self.error is not None:
            raise self.error
        return self.result


def test_parse_duty_percent_accepts_comma_and_clear() -> None:
    assert parse_duty_percent("6,5") == 6.5
    assert parse_duty_percent("12%") == 12.0
    assert parse_duty_percent("  ") is None


def test_parse_duty_percent_rejects_negative() -> None:
    with pytest.raises(ValueError, match="invalid_duty_percent"):
        parse_duty_percent("-1")


@pytest.mark.asyncio
async def test_lookup_applies_rate_and_amount_for_taric_and_origin() -> None:
    item = _item(duty_rate_override=12.0, duty_rate=12.0)
    service = _FakeDutyService(DutyResult(rate=6.5, source="taric"))

    result = await refresh_line_duty_from_taric(item, duty_service=service)

    assert service.calls == [("3917219000", "DE")]
    assert result is not None
    assert item.duty_rate == 6.5
    assert item.duty_rate_override is None
    assert item.duty_amount == 1671.31


@pytest.mark.asyncio
async def test_lookup_skips_when_origin_missing() -> None:
    """Missing origin skips the provider and invalidates an old calculated rate."""
    item = _item(origin_country=None, duty_rate=5.0)
    service = _FakeDutyService()

    result = await refresh_line_duty_from_taric(item, duty_service=service)

    assert result is None
    assert service.calls == []
    assert item.duty_rate is None
    assert item.duty_treatment_review_required


@pytest.mark.asyncio
async def test_explicit_unknown_origin_does_not_fall_back_or_query_taric() -> None:
    """An explicit unknown remains null even where a packet default exists."""

    item = _item(origin_country="DE")
    item.origin_override_records.append(
        BatchReviewerOverrideRecord(
            override_id="origin-unknown",
            field_path="origin_country",
            old_value="DE",
            new_value=None,
            reason="flow_draft_manual_override",
        )
    )
    service = _FakeDutyService()

    changed = apply_effective_origin(item, packet_default="DE")
    result = await refresh_line_duty_from_taric(item, duty_service=service)

    assert changed is True
    assert item.origin_country is None
    assert item.origin_country_source == "explicit"
    assert result is None
    assert service.calls == []


def test_pipeline_precedence_keeps_explicit_and_source_origins() -> None:
    """Pipeline inputs use explicit/source origin before the packet default."""

    from customs_assistant.batch.decision_pipeline import (
        _apply_prior_line_origin_precedence,
    )

    explicit = _item(line_id="decl-1", source_line_id="goods-1", origin_country="JP")
    explicit.origin_override_records.append(
        BatchReviewerOverrideRecord(
            override_id="origin-jp",
            field_path="origin_country",
            old_value="DE",
            new_value="JP",
            reason="flow_draft_manual_override",
        )
    )
    inherited = _item(
        line_id="decl-2",
        source_line_id="goods-2",
        origin_country="DE",
        origin_country_source="packet_default",
    )
    source = _item(line_id="decl-3", source_line_id="goods-3", origin_country="CN")
    lines = [
        NormalizedDeclarationLine(line_id="decl-1", source_line_id="goods-1", description="A", origin_country="DE"),
        NormalizedDeclarationLine(line_id="decl-2", source_line_id="goods-2", description="B", origin_country="DE"),
        NormalizedDeclarationLine(line_id="decl-3", source_line_id="goods-3", description="C", origin_country="CN"),
    ]

    projected = _apply_prior_line_origin_precedence(
        lines,
        prior_items=[explicit, inherited, source],
        packet_default="TR",
    )

    assert [line.origin_country for line in projected] == ["JP", "TR", "CN"]


@pytest.mark.asyncio
async def test_lookup_clears_rate_when_taric_returns_none() -> None:
    item = _item(duty_rate=6.5, duty_amount=100.0, origin_country="CN")
    service = _FakeDutyService(DutyResult(rate=None, source="taric"))

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate is None
    assert item.duty_amount is None


@pytest.mark.asyncio
async def test_eu_origin_no_measure_is_indicative_zero_exempted() -> None:
    item = _item(origin_country="DE", duty_rate=None)
    service = _FakeDutyService(
        DutyResult(
            rate=None,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.NO_MEASURE,
        )
    )

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_basis == EU_ORIGIN_NO_IMPORT_DUTY
    assert "exempted" in (item.duty_breakdown or "").lower()


@pytest.mark.asyncio
async def test_non_eu_no_measure_stays_empty() -> None:
    item = _item(origin_country="CN")
    service = _FakeDutyService(
        DutyResult(
            rate=None,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.NO_MEASURE,
        )
    )

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate is None
    assert item.duty_treatment_basis != EU_ORIGIN_NO_IMPORT_DUTY


@pytest.mark.asyncio
async def test_upstream_failure_marks_official_lookup_trail() -> None:
    item = _item(duty_rate=6.5, duty_amount=1671.31)
    service = _FakeDutyService(
        DutyResult(
            rate=None,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.UPSTREAM_FAILURE,
        )
    )

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate is None
    assert item.duty_amount is None
    assert "taric_duty" in item.missing_information
    assert "Retry TARIC/NTM enrichment" in item.regulatory_warnings
    assert "lookup failed" in (item.duty_breakdown or "").lower()


@pytest.mark.asyncio
async def test_lookup_applies_zero_ad_valorem_rate() -> None:
    item = _item(origin_country="TR", duty_rate=None)
    service = _FakeDutyService(
        DutyResult(
            rate=0.0,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION,
        )
    )

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert "taric_duty" not in item.missing_information


@pytest.mark.asyncio
async def test_upstream_failure_with_official_rate_still_stores_percent() -> None:
    item = _item(origin_country="CN", duty_rate=None)
    service = _FakeDutyService(
        DutyResult(
            rate=6.5,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.UPSTREAM_FAILURE,
            lookup_error_code="supplemental_lookup_failed",
        )
    )

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate == 6.5
    assert item.duty_amount == 1671.31


@pytest.mark.asyncio
async def test_successful_lookup_clears_previous_unavailable_trail() -> None:
    item = _item(
        taric_code="3901209000",
        missing_information=["taric_duty"],
        regulatory_warnings=["Retry TARIC/NTM enrichment"],
    )
    service = _FakeDutyService(
        DutyResult(
            rate=6.5,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION,
        )
    )

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate == 6.5
    assert "taric_duty" not in item.missing_information
    assert "Retry TARIC/NTM enrichment" not in item.regulatory_warnings


@pytest.mark.asyncio
async def test_atr_cu_measure_looks_up_dispatch_not_origin() -> None:
    item = _item(taric_code="3901209000", origin_country="DE", proof_of_origin="A.TR")
    service = _FakeDutyService(
        DutyResult(
            rate=0.0,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.SUCCESSFUL_DETERMINATION,
            selected_measure=TaricDutyMeasure(
                measure_type_id=106,
                description="Customs Union Duty",
                duty_rate=0.0,
                regulation_id="D0142/96",
            ),
        )
    )

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        dispatch_country="TR",
        proof_types=["A.TR"],
    )

    assert service.calls == [("3901209000", "TR")]
    assert item.origin_country == "DE"
    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_treatment_basis != EU_ORIGIN_NO_IMPORT_DUTY


@pytest.mark.asyncio
async def test_atr_without_dispatch_does_not_eu_exempt_or_invent_tr() -> None:
    item = _item(taric_code="3901209000", origin_country="DE", proof_of_origin="A.TR")
    service = _FakeDutyService(
        DutyResult(
            rate=None,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.NO_MEASURE,
        )
    )

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        dispatch_country=None,
        proof_types=["A.TR"],
    )

    assert service.calls == [("3901209000", "DE")]
    assert item.duty_rate is None
    assert item.duty_treatment_basis != EU_ORIGIN_NO_IMPORT_DUTY
    assert item.duty_treatment_basis != EU_TR_CUSTOMS_UNION_ATR


@pytest.mark.asyncio
async def test_third_country_dispatch_does_not_eu_exempt_eu_origin() -> None:
    item = _item(origin_country="DE")
    service = _FakeDutyService(
        DutyResult(
            rate=None,
            source="eu_taric_soap",
            lookup_outcome=TaricDutyLookupOutcome.NO_MEASURE,
        )
    )

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        dispatch_country="CN",
        proof_types=[],
    )

    assert service.calls == [("3917219000", "DE")]
    assert item.duty_rate is None
    assert item.duty_treatment_basis != EU_ORIGIN_NO_IMPORT_DUTY


@pytest.mark.asyncio
async def test_eur1_looks_up_origin_not_dispatch() -> None:
    item = _item(
        taric_code="7318159500",
        origin_country="GB",
        proof_of_origin="EUR.1",
        preference_eligible=True,
        preference_agreement="EU-UK Trade and Cooperation Agreement",
    )
    service = _FakeDutyService(DutyResult(rate=6.5, source="taric"))

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        dispatch_country="TR",
        proof_types=["EUR.1"],
    )

    assert service.calls == [("7318159500", "GB")]
    assert item.duty_rate == 0.0
    assert item.duty_treatment_basis == PREFERENTIAL_AGREEMENT
    assert item.duty_treatment_basis != EU_TR_CUSTOMS_UNION_ATR


@pytest.mark.asyncio
async def test_no_proof_mfn_looks_up_origin() -> None:
    item = _item(taric_code="2809200010", origin_country="CN")
    service = _FakeDutyService(DutyResult(rate=5.5, source="taric"))

    await refresh_line_duty_from_taric(
        item,
        duty_service=service,
        dispatch_country="CN",
        proof_types=[],
    )

    assert service.calls == [("2809200010", "CN")]
    assert item.duty_rate == 5.5
    assert item.duty_treatment_basis not in {
        EU_TR_CUSTOMS_UNION_ATR,
        EU_ORIGIN_NO_IMPORT_DUTY,
        PREFERENTIAL_AGREEMENT,
    }


@pytest.mark.asyncio
async def test_lookup_clears_non_ad_valorem_sentinel() -> None:
    item = _item(duty_rate=6.5)
    service = _FakeDutyService(DutyResult(rate=-1.0, source="taric"))

    await refresh_line_duty_from_taric(item, duty_service=service)

    assert item.duty_rate is None
    assert item.duty_amount is None


@pytest.mark.asyncio
async def test_lookup_failure_leaves_percent_empty() -> None:
    item = _item(duty_rate=6.5)
    service = _FakeDutyService(error=RuntimeError("upstream"))

    result = await refresh_line_duty_from_taric(item, duty_service=service)

    assert result is None
    assert item.duty_rate is None
    assert item.duty_amount is None


def test_manual_percent_recomputes_amount() -> None:
    item = _item()
    apply_manual_duty_percent(item, 6.5)
    assert item.duty_rate_override == 6.5
    assert item.duty_rate == 6.5
    assert item.duty_amount == 1671.31


def test_value_change_recomputes_amount_from_existing_rate() -> None:
    item = _item(duty_rate=10.0, customs_value=100.0)
    item.customs_value = 200.0
    recalculate_line_duty_amount(item)
    assert item.duty_amount == 20.0


def test_looked_up_rate_replaces_manual_override() -> None:
    item = _item(duty_rate_override=12.0, duty_rate=12.0)
    apply_looked_up_duty_rate(item, 0.0)
    assert item.duty_rate_override is None
    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
